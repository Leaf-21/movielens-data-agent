#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
通用 PTC 任务执行器（迭代一/二/三旧任务：清洗、分类、聚类、降维、图挖掘、链接分析、推荐）。

与迭代四 Harness 单类型工具不同，旧任务仍使用 analysis_runner / HadoopTool 的
确定性执行链路。本模块只负责：
  · 按任务类别暴露已登记旧工具（tool_catalog 单一真源）；
  · 让模型生成 TypeScript 程序，通过 invokeTool 调用这些旧工具；
  · 由本模块的适配器把每次调用交给 analysis_runner / Hadoop 执行，保留真实信封；
  · 记录真实 Token usage、工具调用轨迹与最终回答，任务结果结构与前端兼容。

标准模式（STANDARD）仍走现有 agent_planner + analysis_runner/Hadoop 路径，
只在计划与结果里补充 mode/usage 元数据；本模块只执行 PTC 模式。
"""

import datetime
import hashlib
import json
import os
import sys
import time
import traceback

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
_AGENT_DIR = os.path.dirname(_SRC_DIR)
_REPO_ROOT = os.path.dirname(_AGENT_DIR)
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)
for _p in (os.path.join(_AGENT_DIR, 'tools'),
           os.path.join(_AGENT_DIR, 'tools', 'clustering')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import agent_planner  # noqa: E402
import analysis_runner  # noqa: E402
import config  # noqa: E402
import graph_state  # noqa: E402
import models  # noqa: E402
import registry  # noqa: E402
import result_builder  # noqa: E402
import tool_catalog  # noqa: E402
from common import AnalysisError  # noqa: E402
from harness import model_client, ptc, usage as harness_usage  # noqa: E402
from hadoop_tool import HadoopTool, HadoopToolError  # noqa: E402
from errors import AgentError  # noqa: E402


_URL_REVERSE = {v: k for k, v in tool_catalog.URL_CATEGORY_ALL.items()}


def _utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime(
        '%Y-%m-%dT%H:%M:%S.%fZ')


def _canonical_sha256(obj):
    try:
        data = json.dumps(obj, ensure_ascii=False, sort_keys=True,
                          separators=(',', ':'), default=str).encode('utf-8')
        return hashlib.sha256(data).hexdigest()
    except Exception:
        return None


def _read_jsonl(path):
    rows = []
    if not os.path.isfile(path):
        return rows
    with open(path, 'r', encoding='utf-8') as f:
        for line in f:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def _write_result_file(results_dir, task_id, result):
    os.makedirs(results_dir, exist_ok=True)
    path = os.path.join(results_dir, task_id + '.json')
    tmp = path + '.tmp.%d' % os.getpid()
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _update_final(store, task_id, **kwargs):
    try:
        store.update(task_id, **kwargs)
    except (KeyError, RuntimeError):
        pass


def _usage_requests(artifact_dir):
    rows = []
    for r in _read_jsonl(os.path.join(artifact_dir, 'usage_requests.jsonl')):
        rows.append({
            'request_index': len(rows) + 1,
            'request_id': r.get('request_id'),
            'timestamp': r.get('timestamp'),
            'input_tokens': r.get('input_tokens'),
            'output_tokens': r.get('output_tokens'),
            'total_tokens': r.get('total_tokens'),
            'total_tokens_source': r.get('total_tokens_source'),
            'usage_status': r.get('usage_status'),
            'missing_fields': r.get('missing_fields') or [],
            'model_id': r.get('model_id'),
            'response_model': r.get('response_model'),
        })
    return rows


def _tool_call_summary(records):
    rows = []
    for r in records:
        rows.append({
            'call_seq': r.get('call_seq'),
            'business_call_index': r.get('business_call_index'),
            'tool_name': r.get('tool_name'),
            'algorithm': r.get('algorithm'),
            'genre': None,
            'executed': r.get('executed'),
            'status': r.get('status'),
            'duration_ms': r.get('duration_ms'),
            'report_uri': r.get('report_uri'),
            'detail_uri': r.get('detail_uri'),
            'error': r.get('error'),
        })
    return rows


def _error_envelope(category, tool_name, algo, code, message, details=None,
                    status='FAILED'):
    return {
        'status': status,
        'tool_name': tool_name,
        'algorithm': algo,
        'category': category,
        'metrics': {},
        'summary': {},
        'error': {'code': code, 'message': message,
                  'details': details or {}},
    }


class _DummyStore(object):
    """只用于复用 analysis_runner._profile_stage 的进度通知。"""

    def update(self, *args, **kwargs):
        return None


class _RegistryShim(object):
    """ptc.run_ptc_experiment 只需要 api_descriptions；接口文本由本模块提供。"""

    def __init__(self, tools):
        self._tools = tools

    def api_descriptions(self):
        out = []
        for t in self._tools:
            fn = t.get('function') or {}
            out.append({
                'name': fn.get('name'),
                'description': fn.get('description'),
                'input_schema': fn.get('parameters'),
            })
        return out


def _tools_for_category(category):
    if category == 'cleaning':
        return [tool_catalog.cleaning_tool()]
    return tool_catalog.openai_tools(category)


def _ptc_interface_text(category, tools):
    descriptions = []
    for t in tools:
        fn = t.get('function') or {}
        descriptions.append({
            'name': fn.get('name'),
            'description': fn.get('description'),
            'input_schema': fn.get('parameters'),
        })
    label = '数据清洗与质量评估' if category == 'cleaning' else \
        tool_catalog.CATEGORY_LABELS.get(category, category)
    lines = [
        '你是 PTC（Programmatic Tool Calling）模式下的程序生成器。',
        '当前任务类别：%s（%s）。' % (category, label),
        '请生成一段可擦除语法子集的 TypeScript 程序，由运行环境通过 Node v22 直接执行。',
        '运行环境只提供以下全局异步函数：',
        '  await invokeTool(toolName: string, input: object): Promise<ToolResult>',
        '只能调用下列白名单工具，工具名和参数必须原样使用：',
        '工具返回真实统一信封（包含 status、metrics 或各算法结果字段）；',
        '程序必须通过 invokeTool 调用相应工具，不得自行编造任何数值或结果。',
        '如果用户输入和结构化字段都缺少工具必填参数（如 user_id/movie_id/user_ids），',
        '不要调用工具，直接输出摘要 {"status":"INVALID_REQUEST","missing_fields":[...],"message":"缺少的必填参数说明"}。',
        '最终回答/摘要只用 console.log(JSON.stringify(summary)) 或 export default summary 输出；',
        '摘要应包含任务要求的关键指标与必要的真实字段，不要把完整大数组返回给模型。',
        '禁止使用 import/require、process、fs、网络、Shell、eval、Function、Buffer 等能力。',
        '可用工具与入参 schema（JSON）：',
        json.dumps(descriptions, ensure_ascii=False, indent=2),
    ]
    return '\n'.join(lines) + '\n'


def _system_context(category, context):
    lines = [
        '当前运行环境是通用 PTC 任务执行器，任务类别为 %s。' % category,
        '每次只执行当前类别下的已登记工具；工具会完成真实计算。',
        '不得自行计算或编造任何数值；最终回答中的数值必须来自工具返回结果。',
        '【请求结构化字段（JSON；与用户表述冲突时以此为准）】',
        json.dumps(context or {}, ensure_ascii=False, indent=2, default=str),
    ]
    if category == 'cleaning':
        lines.append(
            '请调用 cleaning_pipeline；do_clean=true 表示完整清洗流程，'
            'false 表示只做清洗前质量评估。')
    elif category == 'link_analysis':
        lines.append(
            '链接分析目标三选一（target_movie_id / target_user_id / topic）；'
            'random_walk 必须提供种子，pagerank 可不提供目标。')
    elif category == 'recommendation':
        lines.append('推荐必须提供 user_id，不得编造用户。')
    elif category == 'classification':
        lines.append('分类必须提供 user_id 与 movie_id，不得编造。')
    elif category == 'clustering':
        lines.append('聚类必须提供 user_ids，不得编造用户 ID。')
    return '\n'.join(lines) + '\n'


def _ensure_profile(task_id, state=None):
    if state is not None and state.get('_profile_ready'):
        return
    analysis_runner._profile_stage(_DummyStore(), task_id)
    if state is not None:
        state['_profile_ready'] = True


def _require_state(state, keys, stage):
    if not state or any(k not in state or state[k] is None for k in keys):
        raise AnalysisError(
            'QUALITY_SCORE_ERROR',
            'Hadoop 阶段返回成功，但状态交接文件缺少 %s，结果不可信' % list(keys),
            {'stage': stage, 'actual_keys': sorted(state.keys()) if state else []})


def _run_cleaning_tool(task_id, args, context):
    cfg = config.load_rules()
    dv_raw = args.get('data_version') or context.get('data_version') \
        or cfg.get('input_version')
    dv, err = config.validate_data_version(dv_raw, cfg)
    if err:
        raise AnalysisError('VERSION_MISMATCH', err.get('message', str(err)),
                            err.get('detail'))
    rv_raw = args.get('rule_version') or context.get('rule_version') \
        or 'default'
    rv, err = config.validate_rule_version(rv_raw, cfg)
    if err:
        raise AnalysisError('VERSION_MISMATCH', err.get('message', str(err)),
                            err.get('detail'))
    score_config = context.get('score_config')
    do_clean = bool(args.get('do_clean'))
    tool = HadoopTool()
    state = None
    tool.quality_score_before(task_id, dv, score_config)
    state = tool.read_state(task_id)
    _require_state(state, ('before_metrics', 'before_scores'), 'BEFORE_SCORE')
    if do_clean:
        tool.clean_dataset(task_id, dv, rv)
        state = tool.read_state(task_id)
        _require_state(state, ('clean_statistics',), 'CLEANING')
        tool.quality_score_after(task_id, cfg['output_version'], score_config)
        state = tool.read_state(task_id)
        _require_state(state, ('after_metrics', 'after_scores'), 'AFTER_SCORE')
    result = result_builder.build(task_id, state, cfg, do_clean)
    result['status'] = models.SUCCESS
    result['mode'] = 'PTC'
    return result


class LegacyToolAdapter(object):
    """把旧任务工具包装成 PTC invokeTool 可调用的适配器。"""

    def __init__(self, category, task_id, context, trajectory_path=None):
        self.category = category
        self.task_id = task_id
        self.context = dict(context or {})
        self.trajectory_path = trajectory_path
        self.records = []
        self.full_results = []
        self.plans = []
        self.log_lines = []
        self._profile_state = {}
        self._seen = set()
        if trajectory_path:
            parent = os.path.dirname(os.path.abspath(trajectory_path))
            if parent:
                os.makedirs(parent, exist_ok=True)

    def _append_record(self, record):
        self.records.append(record)
        if self.trajectory_path:
            with open(self.trajectory_path, 'a', encoding='utf-8') as f:
                f.write(json.dumps(record, ensure_ascii=False) + '\n')

    def records_since(self, start_index):
        return self.records[start_index:]

    def write_trajectory(self, path=None):
        target = path or self.trajectory_path
        if not target:
            raise ValueError('未指定轨迹输出路径')
        parent = os.path.dirname(os.path.abspath(target))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(target, 'w', encoding='utf-8') as f:
            for rec in self.records:
                f.write(json.dumps(rec, ensure_ascii=False) + '\n')
        return target

    def stats(self):
        executed = [r for r in self.records if r.get('executed')]
        statuses = {}
        for r in executed:
            st = r.get('status') or 'UNKNOWN'
            statuses[st] = statuses.get(st, 0) + 1
        return {
            'attempt_count': len(self.records),
            'business_tool_call_count': len(executed),
            'rejected_call_count': len(self.records) - len(executed),
            'status_counts': statuses,
            'total_tool_duration_ms': sum(
                r.get('duration_ms', 0) for r in executed),
            'tool_durations_ms': [r.get('duration_ms') for r in executed],
        }

    def _merge_context_args(self, args, props):
        merged = dict(args)
        for k, v in self.context.items():
            if k in props and v is not None:
                merged[k] = v
        # 分类工具 schema 使用单数 user_id；兼容请求只给 user_ids 的情况。
        if (self.category == 'classification' and 'user_id' in props
                and merged.get('user_id') is None):
            ids = self.context.get('user_ids')
            if isinstance(ids, list) and ids:
                merged['user_id'] = ids[0]
        return merged

    def invoke_tool(self, tool_name, tool_input):
        seq = len(self.records) + 1
        started_at = _utc_now()
        t0 = time.perf_counter()
        raw = tool_input if isinstance(tool_input, dict) else {}
        algo = None
        result = None
        executed = False
        error = None
        try:
            if not isinstance(tool_input, dict):
                raise AnalysisError('INVALID_TOOL_CALL',
                                    '工具入参必须是 JSON 对象')
            if self.category == 'cleaning':
                if tool_name != tool_catalog.CLEANING_TOOL_NAME:
                    raise AnalysisError(
                        'INVALID_TOOL_CALL',
                        '清洗任务只允许调用 %s，收到 %r'
                        % (tool_catalog.CLEANING_TOOL_NAME, tool_name))
                args = dict(tool_input)
                args.setdefault('data_version',
                                self.context.get('data_version')
                                or config.load_rules().get('input_version'))
                args.setdefault('rule_version',
                                self.context.get('rule_version') or 'default')
                args = tool_catalog.validate_cleaning_arguments(args)
                result = _run_cleaning_tool(self.task_id, args, self.context)
                self.full_results.append(result)
                executed = True
            else:
                acfg = config.load_analysis()
                algo = tool_catalog.resolve_tool(self.category, tool_name, acfg)
                if algo is None:
                    raise AnalysisError(
                        'INVALID_TOOL_CALL',
                        '工具 %r 不属于类别 %s；可用: %s'
                        % (tool_name, self.category,
                           [registry.tool_name(self.category, a, acfg)
                            for a in registry.algorithm_names(self.category, acfg)]))
                schema = tool_catalog.tool_input_schema(
                    self.category, algo, acfg)
                args = self._merge_context_args(
                    tool_input, schema.get('properties') or {})
                args = tool_catalog.validate_tool_arguments(
                    self.category, algo, args, acfg)
                dedup_key = (tool_name, json.dumps(
                    args, ensure_ascii=False, sort_keys=True, default=str))
                if dedup_key in self._seen:
                    raise AnalysisError(
                        'INVALID_TOOL_CALL',
                        '重复调用相同工具/参数: %s' % tool_name)
                self._seen.add(dedup_key)
                slug = _URL_REVERSE.get(self.category)
                plan = agent_planner._single_plan(
                    slug, self.category, algo, args)
                if self.category in getattr(
                        analysis_runner, 'PUBLISH_CATEGORIES', ()) or \
                        self.category in ('graph_mining', 'link_analysis',
                                          'recommendation'):
                    graph_state.check(requested_version=plan.get('graph_version'))
                if self.category in analysis_runner.PROFILE_CATEGORIES:
                    _ensure_profile(self.task_id, self._profile_state)
                entry = registry.require(self.category, algo, acfg)
                payload = analysis_runner.tool_payload(
                    self.category, plan, algo)
                result = analysis_runner._run_tool_subprocess(
                    entry, algo, self.task_id, payload, self.log_lines,
                    category=self.category)
                # 旧分析工具信封通常只有算法结果字段，没有顶层 status；
                # _run_tool_subprocess 已确认进程成功且信封无 error，这里补
                # 标准 status 供 PTC 程序与轨迹判定使用（不改写任何业务数值）。
                if (isinstance(result, dict) and not result.get('status')
                        and not result.get('error')):
                    result = dict(result)
                    result['status'] = 'SUCCESS'
                self.plans.append(plan)
                self.full_results.append(result)
                executed = True
        except AnalysisError as e:
            error = {'code': e.code, 'message': e.message,
                     'details': e.details or {}}
            result = _error_envelope(
                self.category, tool_name, algo, e.code, e.message,
                e.details or {},
                status='FAILED')
        except graph_state.GraphNotReady as e:
            error = {'code': e.code, 'message': e.message,
                     'details': e.details or {}}
            result = _error_envelope(
                self.category, tool_name, algo, e.code, e.message,
                e.details or {}, status='FAILED')
        except Exception as e:
            error = {'code': 'TOOL_EXECUTION_ERROR',
                     'message': '%s: %s' % (type(e).__name__, e)}
            result = _error_envelope(
                self.category, tool_name, algo, error['code'],
                error['message'], {}, status='FAILED')

        if not isinstance(result, dict):
            error = {'code': 'INVALID_TOOL_RESULT',
                     'message': '工具返回值不是对象'}
            result = _error_envelope(
                self.category, tool_name, algo, 'INVALID_TOOL_RESULT',
                error['message'], {}, status='FAILED')
        duration_ms = int(round((time.perf_counter() - t0) * 1000))
        rec = {
            'call_seq': seq,
            'business_call_index': (
                sum(1 for r in self.records if r.get('executed')) + 1
                if executed else None),
            'experiment_run_id': 'mode_%s' % self.task_id,
            'tool_name': tool_name,
            'algorithm': algo,
            'category': self.category,
            'genre': None,
            'input_summary': {
                k: v for k, v in (raw.items()
                                  if isinstance(raw, dict) else [])
                if k not in ('query', 'prompt')
            },
            'injected': {'experiment_run_id': 'mode_%s' % self.task_id},
            'overridden_input_fields': [],
            'started_at': started_at,
            'ended_at': _utc_now(),
            'duration_ms': duration_ms,
            'executed': executed,
            'status': result.get('status'),
            'report_uri': result.get('report_uri'),
            'detail_uri': result.get('detail_uri'),
            'error': error if error is not None else result.get('error'),
            'result_sha256': _canonical_sha256(result),
        }
        self._append_record(rec)
        return result


def _task_metadata_from_plan(plan):
    tb = config.time_boundaries(config.load_rules())
    requested = plan.get('user_ids') or []
    if not requested and plan.get('user_id') is not None:
        requested = [plan['user_id']]
    return {
        'data_version': plan.get('data_version'),
        'profile_version': plan.get('profile_version'),
        'graph_version': plan.get('graph_version'),
        'projection_version': plan.get('projection_version'),
        'target': plan.get('target'),
        'T1': tb['T1'], 'T2': tb['T2'],
        'T1_epoch': tb['T1_epoch'], 'T2_epoch': tb['T2_epoch'],
        'requested_user_ids': requested,
    }


def run_task(store, task_id, results_dir):
    """执行一个旧任务类别的 PTC 模式任务。"""
    rec = store.get(task_id)
    if rec is None:
        return
    plan = rec.get('plan') or {}
    category = plan.get('task_type') or rec.get('task_type') or 'cleaning'
    mode = str(plan.get('mode') or 'PTC').upper()
    prompt = plan.get('prompt') or rec.get('prompt') or ''
    context = plan.get('request_context')
    if not isinstance(context, dict):
        context = {}
    run_id = plan.get('run_id') or ('web_%s' % task_id)
    t0 = time.time()
    artifact_dir = os.path.join(
        _REPO_ROOT, 'reports', 'modes', run_id, 'artifacts')
    try:
        store.update(
            task_id, status=models.RUNNING, stage=models.HARNESS_RUN,
            message='正在执行 %s 模式任务（模型生成程序与真实工具执行中）'
                    % ('标准' if mode == 'STANDARD' else 'PTC'))
    except (KeyError, RuntimeError):
        return

    try:
        tools = _tools_for_category(category)
        if not tools:
            raise AnalysisError('ALGORITHM_NOT_READY',
                                '类别 %s 尚无已登记算法' % category)
        os.makedirs(artifact_dir, exist_ok=True)
        trajectory_path = os.path.join(artifact_dir, 'trajectory.jsonl')
        if os.path.exists(trajectory_path):
            os.remove(trajectory_path)
        adapter = LegacyToolAdapter(
            category, task_id, context, trajectory_path=trajectory_path)
        model_call = model_client.make_model_call({
            'model_id': plan.get('model_id'),
            'model_parameters': plan.get('model_parameters') or {},
            'timeout_s': float(plan.get('llm_timeout_s') or 300.0),
        })
        interface_text = _ptc_interface_text(category, tools)
        system_context = _system_context(category, context)
        config_dict = {
            'experiment_id': task_id,
            'run_id': run_id,
            'mode': mode,
            'prompt_text': prompt,
            'model_id': plan.get('model_id'),
            'model_parameters': plan.get('model_parameters') or {},
            'max_rounds': int(plan.get('max_rounds') or 20),
            'ptc_timeout_s': float(plan.get('ptc_timeout_s') or 300),
            'ptc_interface_text': interface_text,
            'system_context': system_context,
        }
        if mode != 'PTC':
            raise ValueError('mode_runner 仅支持 PTC 模式，收到 %s' % mode)
        harness_result = ptc.run_ptc_experiment(
            config_dict, _RegistryShim(tools), model_call, artifact_dir,
            timeout_s=config_dict['ptc_timeout_s'], adapter=adapter)

        usage_summary = harness_result.get('usage_summary') or {}
        verification = harness_result.get('verification') or {}
        tool_calls = _tool_call_summary(adapter.records)
        bad_tools = [t for t in tool_calls if t.get('status') != 'SUCCESS']
        status = harness_result.get('status') or 'FAILED'
        error = harness_result.get('error')
        if status == 'SUCCESS' and bad_tools:
            status = 'FAILED'
            error = {
                'code': 'MODE_TOOL_FAILED',
                'message': '实际工具调用返回非 SUCCESS：%s' % ', '.join(
                    sorted({str(t.get('status')) for t in bad_tools})),
                'details': {'failed_tool_calls': bad_tools[:5]},
            }
        if status == 'SUCCESS' and not adapter.full_results:
            status = 'FAILED'
            summary = harness_result.get('ptc_summary')
            msg = None
            missing = None
            if isinstance(summary, dict):
                missing = summary.get('missing_fields')
                requested_tool = summary.get('requested_tool')
                if requested_tool in ('evaluate_kmeans_for_genre',
                                      'evaluate_pca_for_genre') \
                        and plan.get('analysis_engine') == 'iter2':
                    msg_hint = (' 当前「分析功能」选择的是迭代二（仅暴露旧用户级工具）；'
                                '如需执行迭代四单类型评估，请切换为「迭代四：单类型评估」后重试。')
                else:
                    msg_hint = ''
                raw_msg = summary.get('message') or summary.get('error')
                if isinstance(raw_msg, dict):
                    raw_msg = raw_msg.get('message')
                if isinstance(raw_msg, str) and raw_msg.strip():
                    msg = raw_msg.strip() + msg_hint
                elif isinstance(missing, list) and missing:
                    msg = ('缺少必填参数: %s'
                           % '、'.join(str(x) for x in missing)) + msg_hint
            if msg:
                error = {
                    'code': 'INVALID_REQUEST',
                    'message': msg[:500],
                    'details': {'ptc_summary': summary},
                }
            else:
                error = {
                    'code': 'MODE_NO_TOOL_RESULT',
                    'message': 'PTC 程序未成功调用任何任务工具，无法产生真实结果',
                    'details': {'ptc_summary': summary},
                }

        task_result = {
            'task_id': task_id,
            'task_type': category,
            'runner': 'harness',
            'status': status,
            'mode': mode,
            'prompt': prompt,
            'model_id': harness_result.get('model_id') or plan.get('model_id'),
            'model_parameters': harness_result.get('model_parameters') or {},
            'answer': harness_result.get('final_answer') or '',
            'final_answer': harness_result.get('final_answer') or '',
            'usage': usage_summary,
            'usage_summary': usage_summary,
            'usage_requests': _usage_requests(artifact_dir),
            'verification': verification,
            'tool_calls': tool_calls,
            'routing_trace': plan.get('planner_trace'),
            'events': harness_result.get('events') or [],
            'warnings': harness_result.get('warnings') or [],
            'artifact_dir': artifact_dir,
            'files': harness_result.get('files') or {},
            'error': error,
            'created_at': rec.get('created_at'),
            'analysis_engine': plan.get('analysis_engine'),
            'execution': {
                'mode': 'mode_%s' % mode.lower(),
                'total_wall_ms': int((time.time() - t0) * 1000),
            },
        }
        if category == 'cleaning':
            if adapter.full_results:
                clean_res = adapter.full_results[0]
                task_result['cleaning_result'] = clean_res
                for k, v in clean_res.items():
                    if k not in ('task_id', 'status', 'task_type', 'mode'):
                        task_result[k] = v
        else:
            acfg = config.load_analysis()
            task_result['analysis_version'] = acfg.get('analysis_version')
            task_result['results'] = list(adapter.full_results)
            if adapter.plans:
                meta = _task_metadata_from_plan(adapter.plans[0])
                task_result.update(meta)
            task_result['result_versions'] = {
                r.get('algorithm_tool'): r.get('result_version')
                for r in adapter.full_results
                if isinstance(r, dict) and r.get('algorithm_tool')}
            task_result['code_version'] = (
                adapter.full_results[0].get('code_version')
                if adapter.full_results and isinstance(
                    adapter.full_results[0], dict) else None)
            task_result['understanding'] = [
                '执行模式：PTC',
                '实际工具调用：%s' % (
                    '、'.join(str(t.get('tool_name')) for t in tool_calls)
                    or '无'),
            ]

        _write_result_file(results_dir, task_id, task_result)
        if status == 'SUCCESS':
            _update_final(
                store, task_id, status=models.SUCCESS,
                stage=models.COMPLETED,
                message='%s 模式任务完成：输入 %s / 输出 %s / 总 %s tokens'
                        % ('标准' if mode == 'STANDARD' else 'PTC',
                           usage_summary.get('input_tokens_total'),
                           usage_summary.get('output_tokens_total'),
                           usage_summary.get('total_tokens_total')),
                set_result=True, result=task_result, set_error=True, error=None)
        else:
            if not isinstance(error, dict):
                error = {'code': 'MODE_TASK_FAILED',
                         'message': 'PTC 模式任务执行失败'}
            error.setdefault('stage', models.HARNESS_RUN)
            _update_final(
                store, task_id, status=models.FAILED,
                stage=models.HARNESS_RUN,
                message='PTC 模式任务失败：%s' % error.get('message', ''),
                set_result=True, result=task_result, set_error=True, error=error)
    except Exception as e:
        detail = traceback.format_exc()[-2000:]
        error = {
            'code': 'MODE_EXECUTION_ERROR',
            'message': 'PTC 模式任务执行异常: %s: %s' % (type(e).__name__, e),
            'stage': models.HARNESS_RUN, 'detail': detail,
        }
        partial = {
            'task_id': task_id, 'task_type': category,
            'runner': 'harness', 'status': models.FAILED,
            'mode': mode, 'prompt': prompt,
            'routing_trace': plan.get('planner_trace'),
            'error': error,
            'usage': {}, 'tool_calls': [],
            'artifact_dir': artifact_dir,
            'execution': {'mode': 'mode_%s' % mode.lower(),
                          'total_wall_ms': int((time.time() - t0) * 1000)},
        }
        _write_result_file(results_dir, task_id, partial)
        _update_final(
            store, task_id, status=models.FAILED, stage=models.HARNESS_RUN,
            message='PTC 模式任务执行异常: %s' % e,
            set_result=True, result=partial, set_error=True, error=error)


__all__ = ['run_task', 'LegacyToolAdapter']
