#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
迭代四 Harness 通用任务执行器（前端输入 Prompt + 选择标准/PTC 模式）。

与正式 E1-E8 实验复用同一套 Harness 执行器（standard.py / ptc.py）、真实单类型
工具通道（real_tools.py）、模型客户端（model_client.py）与 usage 统计（usage.py）：
  · 前端 POST /api/harness/tasks 创建 task_type=harness 任务；
  · 调度线程池执行本模块 run_task()；
  · 按用户选择的模式运行 STANDARD 或 PTC，Artifacts 落盘到
    reports/iter4/web_<task_id>/，包含 prompt/transcript/trajectory/usage 等；
  · 真实 Token 统计与工具调用明细写入任务 result，供前端展示。
"""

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

import models  # noqa: E402
from harness import model_client, ptc, real_tools, standard  # noqa: E402

# 通用网页任务注入给模型的运行环境固定参数说明（不写入用户原始 Prompt 文本）
HARNESS_SYSTEM_CONTEXT = (
    '当前运行环境是迭代四 Harness，可选工具只有两个单类型工具：\n'
    '  - evaluate_pca_for_genre\n'
    '  - evaluate_kmeans_for_genre\n'
    '调用任一工具时必须原样传入以下 5 个字段（每次只允许一个 genre）：\n'
    '  data_version=movielens-1m-v2-clean-v1\n'
    '  profile_version=profile-iter4-v1\n'
    '  split_id=split-iter4-v1\n'
    '  t1=974862386\n'
    'genre 使用用户任务中指定的电影类型（仅限 Action、Adventure、Animation、Comedy、'
    'Crime、Drama、Horror、Romance、Sci-Fi、Thriller 之一）。\n'
    '不要自行计算或编造任何数值；最终回答中的数值必须原样来自工具返回结果。'
)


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


def _tool_call_summary(artifact_dir):
    """从 trajectory.jsonl 提取实际工具调用明细（只读记录，不改写数值）。"""
    path = os.path.join(artifact_dir, 'trajectory.jsonl')
    rows = []
    for r in _read_jsonl(path):
        rows.append({
            'call_seq': r.get('call_seq'),
            'business_call_index': r.get('business_call_index'),
            'tool_name': r.get('tool_name'),
            'genre': r.get('genre'),
            'executed': r.get('executed'),
            'status': r.get('status'),
            'duration_ms': r.get('duration_ms'),
            'report_uri': r.get('report_uri'),
            'detail_uri': r.get('detail_uri'),
            'error': r.get('error'),
        })
    return rows


def _usage_requests(artifact_dir):
    path = os.path.join(artifact_dir, 'usage_requests.jsonl')
    rows = []
    for r in _read_jsonl(path):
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


def _update_final(store, task_id, **kwargs):
    """终态落账；若用户已取消导致记录已终态，不覆盖。"""
    try:
        store.update(task_id, **kwargs)
    except (KeyError, RuntimeError):
        pass


def run_task(store, task_id, results_dir):
    """执行一个前端创建的 Harness 任务（STANDARD / PTC）。"""
    rec = store.get(task_id)
    if rec is None:
        return
    plan = rec.get('plan') or {}
    task_type = plan.get('task_type') or rec.get('task_type') or 'harness'
    mode = str(plan.get('mode') or 'STANDARD').upper()
    prompt = plan.get('prompt') or rec.get('prompt') or ''
    tool_hint = plan.get('tool_hint')
    run_id = plan.get('run_id') or ('web_%s' % task_id)
    t0 = time.time()
    artifact_dir = os.path.join(
        _REPO_ROOT, 'reports', 'iter4', run_id, 'artifacts')
    try:
        store.update(
            task_id, status=models.RUNNING, stage=models.HARNESS_RUN,
            message='正在执行 Harness %s 模式任务（模型调用与单类型工具执行中）'
                    % ('标准' if mode == 'STANDARD' else 'PTC'))
    except (KeyError, RuntimeError):
        return

    try:
        registry = real_tools.build_real_registry(repo_root_path=_REPO_ROOT)
        if tool_hint:
            # 只暴露当前所选方向对应的单类型工具（聚类→K-means，降维→PCA）
            registry._specs = {
                k: v for k, v in registry._specs.items() if k == tool_hint}
        model_call = model_client.make_model_call({
            'model_id': plan.get('model_id'),
            'model_parameters': plan.get('model_parameters') or {},
            # Web Harness 任务的 PTC/批量 Prompt 推理可能超过默认 60s；
            # 单次模型调用超时独立设置为 300s（不影响模型/工具/算法参数）。
            'timeout_s': float(plan.get('llm_timeout_s') or 300.0),
        })
        system_context = HARNESS_SYSTEM_CONTEXT
        if tool_hint:
            system_context += (
                '\n当前所选分析任务必须使用单类型工具 %s，不得改用其他工具。'
                % tool_hint)
        config = {
            'experiment_id': task_id,
            'run_id': run_id,
            'mode': mode,
            'prompt_text': prompt,
            'model_id': plan.get('model_id'),
            'model_parameters': plan.get('model_parameters') or {},
            'max_rounds': int(plan.get('max_rounds') or 20),
            'ptc_timeout_s': float(plan.get('ptc_timeout_s') or 300),
            'system_context': system_context,
        }
        if mode == 'PTC':
            harness_result = ptc.run_ptc_experiment(
                config, registry, model_call, artifact_dir,
                timeout_s=config['ptc_timeout_s'])
        elif mode == 'STANDARD':
            harness_result = standard.run_standard_experiment(
                config, registry, model_call, artifact_dir)
        else:
            raise ValueError('不支持的 Harness 执行模式: %s' % mode)

        usage_summary = harness_result.get('usage_summary') or {}
        verification = harness_result.get('verification') or {}
        tool_calls = _tool_call_summary(artifact_dir)
        bad_tools = [t for t in tool_calls
                     if t.get('executed') and t.get('status') != 'SUCCESS']
        status = harness_result.get('status') or 'FAILED'
        error = harness_result.get('error')
        if status == 'SUCCESS' and bad_tools:
            status = 'FAILED'
            error = {
                'code': 'HARNESS_TOOL_FAILED',
                'message': '实际工具调用返回非 SUCCESS：%s' % ', '.join(
                    sorted({str(t.get('status')) for t in bad_tools})),
                'details': {'failed_tool_calls': bad_tools[:5]},
            }
        task_result = {
            'task_id': task_id,
            'task_type': task_type,
            'runner': 'harness',
            'status': status,
            'mode': mode,
            'tool_hint': tool_hint,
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
            'execution': {
                'mode': 'harness_%s' % mode.lower(),
                'total_wall_ms': int((time.time() - t0) * 1000),
            },
        }
        _write_result_file(results_dir, task_id, task_result)
        if status == 'SUCCESS':
            _update_final(
                store, task_id, status=models.SUCCESS,
                stage=models.COMPLETED,
                message='Harness %s 模式任务完成：输入 %s / 输出 %s / 总 %s tokens'
                        % ('标准' if mode == 'STANDARD' else 'PTC',
                           usage_summary.get('input_tokens_total'),
                           usage_summary.get('output_tokens_total'),
                           usage_summary.get('total_tokens_total')),
                set_result=True, result=task_result, set_error=True, error=None)
        else:
            if not isinstance(error, dict):
                error = {'code': 'HARNESS_TASK_FAILED',
                         'message': 'Harness 任务执行失败'}
            error.setdefault('stage', models.HARNESS_RUN)
            _update_final(
                store, task_id, status=models.FAILED,
                stage=models.HARNESS_RUN,
                message='Harness 任务失败：%s' % error.get('message', ''),
                set_result=True, result=task_result, set_error=True, error=error)
    except Exception as e:
        detail = traceback.format_exc()[-2000:]
        error = {
            'code': 'HARNESS_EXECUTION_ERROR',
            'message': 'Harness 任务执行异常: %s: %s' % (type(e).__name__, e),
            'stage': models.HARNESS_RUN, 'detail': detail,
        }
        partial = {
            'task_id': task_id, 'task_type': task_type,
            'runner': 'harness', 'status': models.FAILED,
            'mode': mode, 'tool_hint': tool_hint, 'prompt': prompt,
            'routing_trace': plan.get('planner_trace'),
            'error': error,
            'usage': {}, 'tool_calls': [],
            'artifact_dir': artifact_dir,
            'execution': {'mode': 'harness_%s' % mode.lower(),
                          'total_wall_ms': int((time.time() - t0) * 1000)},
        }
        _write_result_file(results_dir, task_id, partial)
        _update_final(
            store, task_id, status=models.FAILED, stage=models.HARNESS_RUN,
            message='Harness 任务执行异常: %s' % e,
            set_result=True, result=partial, set_error=True, error=error)


__all__ = ['run_task', 'HARNESS_SYSTEM_CONTEXT']
