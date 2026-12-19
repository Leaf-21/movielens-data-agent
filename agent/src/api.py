#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Agent API 服务（成员B负责的三条接口 + 追问扩展）

契约依据：docs/迭代一/分工/接口规范文档.md
  第 4/5 节   POST /api/tasks                 创建任务（异步）
  第 6 节     GET  /api/tasks/{task_id}       查询状态
  第 13 节    GET  /api/tasks/{task_id}/result 最终评估结果
  第 18 节    这三条由成员B负责
  第 20 节    接口变更须先改文档 —— 本服务新增的两个只读辅助接口
              （GET /api/tasks 列表、GET /health）与追问接口
              （POST /api/tasks/{task_id}/ask）均已在接口文档中登记。

实现：标准库 ThreadingHTTPServer，与成员A服务层同选型（零第三方依赖）。

HTTP 状态码约定与成员A一致：
  业务失败（参数不合法、任务不存在、Hadoop 出错）返回 HTTP 200 +
  {status:"FAILED", error:{...}}，调用方统一按 JSON 解析；
  协议级错误（未知路径、请求体不是 JSON）才用 4xx。

启动：
  python3 agent/src/api.py --port 8090
  环境变量 ML_HADOOP_URL 指向成员A服务（默认 http://127.0.0.1:8080）
"""

import argparse
import json
from urllib.parse import parse_qsl
import os
import re
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)
_TOOLS_DIR = os.path.join(os.path.dirname(_SRC_DIR), 'tools')
for _p in (_TOOLS_DIR, os.path.join(_TOOLS_DIR, 'clustering')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# 在导入 config 之前加载 .env：config 在模块级读取 ML_AGENT_HOST/PORT 等，
# 晚于导入再加载就来不及了。.env 缺失时静默跳过（可选能力）。
import dotenv                # noqa: E402
dotenv.load()

import config                # noqa: E402
import files_api             # noqa: E402  文件浏览（只读、白名单）
import models                # noqa: E402
import parser as req_parser  # noqa: E402
import router_v3 as nl_router_v3   # noqa: E402  迭代三计划构建
import agent_planner         # noqa: E402  大模型工具调用规划器
import graph_state              # noqa: E402  图谱前置检查
import registry              # noqa: E402
import tool_catalog          # noqa: E402
import explainer             # noqa: E402
import llm                   # noqa: E402
from harness import model_client as harness_model_client  # noqa: E402
from harness import real_tools as harness_real_tools      # noqa: E402
from errors import (build_error_response, INVALID_REQUEST,  # noqa: E402
                    AGENT_EXECUTION_ERROR)
from hadoop_tool import HadoopTool       # noqa: E402
from store import TaskStore              # noqa: E402
from scheduler import PipelineScheduler  # noqa: E402
from common import AnalysisError         # noqa: E402

# task_id 允许 1-64 个字母数字及 _ . -（与 hadoop_tool 白名单一致）
_TASK_ID = r'[A-Za-z0-9_.\-]{1,64}'
RE_TASK = re.compile(r'^/api/tasks/(%s)$' % _TASK_ID)
RE_RESULT = re.compile(r'^/api/tasks/(%s)/result$' % _TASK_ID)
RE_ASK = re.compile(r'^/api/tasks/(%s)/ask$' % _TASK_ID)
RE_CANCEL = re.compile(r'^/api/tasks/(%s)/cancel$' % _TASK_ID)
RE_DIALOG = re.compile(r'^/api/tasks/(%s)/dialog$' % _TASK_ID)
# 迭代二接口扩展规范 §2.2：三类分析任务共用 GET 状态/结果接口
RE_ANALYSIS_V3 = re.compile(
    r'^/api/analysis/(graph-mining|link-analysis|recommendation)/tasks$')
RE_ANALYSIS = re.compile(r'^/api/analysis/(clustering|classification|'
                         r'dimensionality-reduction)/tasks$')

MAX_PROMPT_LEN = 2000
# Harness 任务的 Prompt 直接来自实验模板/用户输入，放宽到 8000 字符
MAX_HARNESS_PROMPT_LEN = 8000

# 由 serve() 注入
G = {}


class Handler(BaseHTTPRequestHandler):

    # ---------------- 基础 ----------------

    def _send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False, indent=2).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _fail(self, task_id, stage, code, message, detail=None, status=200):
        resp = build_error_response(task_id, stage, code, message, detail)
        self._send_json(resp, status=status)

    def _read_body(self):
        length = int(self.headers.get('Content-Length') or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode('utf-8'))
        except (ValueError, UnicodeDecodeError) as e:
            raise ValueError('请求体不是合法 JSON: %s' % e)

    # ---------------- POST ----------------

    def do_POST(self):
        path = self.path.split('?', 1)[0].rstrip('/') or self.path
        try:
            if path == '/api/tasks':
                self._create_task()
            elif path == '/api/agent/tasks':
                self._create_agent_task()
            elif path == '/api/agent/chat':
                self._agent_chat()
            elif path == '/api/harness/tasks':
                self._create_harness_task()
            elif RE_ANALYSIS_V3.match(path):
                self._create_analysis_task_v3(RE_ANALYSIS_V3.match(path).group(1))
            elif RE_ANALYSIS.match(path):
                self._create_analysis_task(RE_ANALYSIS.match(path).group(1))
            elif RE_ASK.match(path):
                self._ask(RE_ASK.match(path).group(1))
            elif RE_CANCEL.match(path):
                self._cancel(RE_CANCEL.match(path).group(1))
            else:
                self._fail(None, models.PARSE_REQUEST, INVALID_REQUEST,
                           '未知接口路径: POST %s' % path,
                           '可用接口: POST /api/agent/tasks, POST /api/agent/chat, '
                           'POST /api/harness/tasks, POST /api/tasks, '
                           'POST /api/analysis/'
                           '{clustering|classification|dimensionality-reduction}/tasks, '
                           'POST /api/analysis/'
                           '{graph-mining|link-analysis|recommendation}/tasks, '
                           'POST /api/tasks/{task_id}/ask',
                           'POST /api/tasks/{task_id}/cancel', status=404)
        except ValueError as e:  # JSON 解析类错误 -> 400 协议级
            self._fail(None, models.PARSE_REQUEST, INVALID_REQUEST, str(e),
                       status=400)
        except Exception as e:
            self._fail(None, models.PARSE_REQUEST, AGENT_EXECUTION_ERROR,
                       'Agent 服务内部错误: %s' % e,
                       traceback.format_exc()[-2000:])

    @staticmethod
    def _normalize_harness_mode(req):
        raw = req.get('execution_mode')
        if raw in (None, ''):
            raw = req.get('mode')
        mode = str(raw if raw is not None else 'standard').strip().lower()
        if mode in ('standard', 'std'):
            return 'STANDARD'
        if mode in ('ptc', 'programmatic', 'programmatic_tool_calling'):
            return 'PTC'
        raise AnalysisError(
            INVALID_REQUEST,
            'execution_mode 必须是 standard 或 ptc，当前为: %r' % (raw,),
            {'execution_mode': raw})

    def _start_harness_task(self, req, task_type='harness', tool_hint=None,
                            planner_trace=None, planner_notes=None):
        """创建迭代四 Harness 任务（可挂到已有任务类型 clustering / dimensionality_reduction）。"""
        prompt = req.get('prompt') or req.get('query') or ''
        if not isinstance(prompt, str) or not prompt.strip():
            raise AnalysisError(INVALID_REQUEST,
                                '缺少必填字段 prompt（请输入实验 Prompt）')
        prompt = prompt.strip()
        if len(prompt) > MAX_HARNESS_PROMPT_LEN:
            raise AnalysisError(
                INVALID_REQUEST,
                'prompt 超过 %d 字符上限' % MAX_HARNESS_PROMPT_LEN)
        mode = self._normalize_harness_mode(req)

        if not llm.enabled():
            raise AnalysisError(
                'LLM_UNAVAILABLE',
                '大模型未接入或已禁用，无法执行 Harness 任务；请配置 ML_LLM_* 后重试')
        model_id = harness_model_client.default_model_id()
        if not model_id:
            raise AnalysisError('LLM_UNAVAILABLE',
                                '无法获取当前接入的模型标识，请检查 .env 配置')
        tool_status = harness_real_tools.describe_real_tool_status(
            repo_root_path=os.path.dirname(os.path.dirname(_SRC_DIR)))
        available = [k for k, v in tool_status.items() if v.get('available')]
        if tool_hint:
            available = [tool_hint] if tool_status.get(
                tool_hint, {}).get('available') else []
        if not available:
            raise AnalysisError(
                'ALGORITHM_NOT_READY',
                '迭代四真实单类型工具未接入（%s）'
                % (tool_hint or 'evaluate_pca_for_genre / evaluate_kmeans_for_genre 均不可用'),
                tool_status)

        max_tokens = req.get('max_tokens', 8192)
        try:
            max_tokens = int(max_tokens) if max_tokens is not None else 8192
        except (TypeError, ValueError):
            max_tokens = 8192
        if max_tokens <= 0:
            max_tokens = 8192
        model_parameters = {'max_tokens': max_tokens}
        if req.get('temperature') is not None:
            try:
                model_parameters['temperature'] = float(req.get('temperature'))
            except (TypeError, ValueError):
                pass

        store = G['store']
        task_id = store.new_task_id()
        run_id = 'web_%s' % task_id
        plan = {
            'task_type': task_type,
            'runner': 'harness',
            'mode': mode,
            'prompt': prompt,
            'run_id': run_id,
            'model_id': model_id,
            'model_parameters': model_parameters,
            'max_rounds': 20,
            'ptc_timeout_s': 300.0,
            'llm_timeout_s': 300.0,
            'tools_available': available,
            'tool_hint': tool_hint,
            'analysis_engine': 'iter4',
            'planner_trace': planner_trace,
            'notes': ([
                '任务类型：%s' % task_type,
                '执行模式：%s' % mode,
                '实际工具：%s' % (tool_hint or '、'.join(available)),
                '模型：%s（max_tokens=%d）' % (model_id, max_tokens),
            ] + list(planner_notes or []))[:6],
        }
        label = 'Harness' if task_type == 'harness' else task_type
        store.create(
            task_id, prompt, plan, task_type=task_type,
            message='%s 任务已创建（%s 模式），等待调度' % (label, mode))
        G['scheduler'].submit(task_id)
        return {
            'task_id': task_id,
            'task_type': task_type,
            'mode': mode,
            'analysis_engine': 'iter4',
            'status': models.PENDING,
            'message': '%s 任务已创建（%s 模式），等待调度' % (label, mode),
            'prompt': prompt,
            'model_id': model_id,
            'model_parameters': model_parameters,
            'tools': available,
            'understanding': plan['notes'],
            'algorithms': [],
            'requested_user_ids': [],
            'tool_calls': [],
            'llm': {
                'provider': (llm.display_name() or {}).get('provider'),
                'model': model_id,
            },
        }

    def _request_mode(self, req):
        """请求是否显式携带执行模式；未携带返回 None（保持旧调用语义）。"""
        if req.get('execution_mode') is None and req.get('mode') is None:
            return None
        return self._normalize_harness_mode(req)

    @staticmethod
    def _old_task_types():
        return ('cleaning', 'classification', 'clustering',
                'dimensionality_reduction', 'graph_mining',
                'link_analysis', 'recommendation')

    def _start_mode_task(self, req, task_type, mode='PTC',
                         planner_trace=None, planner_notes=None,
                         request_context=None, prompt=None):
        """创建旧任务类别（迭代一/二/三）的 PTC 模式任务。"""
        task_type = ('dimensionality_reduction'
                     if task_type in ('dimensionality-reduction',)
                     else task_type)
        if task_type not in self._old_task_types():
            raise AnalysisError(INVALID_REQUEST,
                                '不支持的模式任务类型: %r' % (task_type,))
        mode = self._normalize_harness_mode({'execution_mode': mode})
        if mode != 'PTC':
            raise AnalysisError(INVALID_REQUEST,
                                '通用模式执行器当前仅用于 PTC 任务')
        text = prompt if prompt is not None else (
            req.get('prompt') or req.get('query') or '')
        if not isinstance(text, str) or not text.strip():
            raise AnalysisError(INVALID_REQUEST,
                                '缺少必填字段 prompt/query（请输入任务需求）')
        text = text.strip()
        if len(text) > MAX_HARNESS_PROMPT_LEN:
            raise AnalysisError(
                INVALID_REQUEST,
                'prompt 超过 %d 字符上限' % MAX_HARNESS_PROMPT_LEN)

        if not llm.enabled():
            raise AnalysisError(
                'LLM_UNAVAILABLE',
                '大模型未接入或已禁用，无法执行 PTC 模式任务；请配置 ML_LLM_* 后重试')
        model_id = harness_model_client.default_model_id()
        if not model_id:
            raise AnalysisError('LLM_UNAVAILABLE',
                                '无法获取当前接入的模型标识，请检查 .env 配置')

        if task_type == 'cleaning':
            tools = [tool_catalog.CLEANING_TOOL_NAME]
        else:
            acfg = config.load_analysis()
            tools = [t['function']['name']
                     for t in tool_catalog.openai_tools(task_type, acfg)]
            if not tools:
                raise AnalysisError(
                    'ALGORITHM_NOT_READY',
                    '类别 %s 尚无已登记算法' % task_type)

        if request_context is None:
            request_context = {
                k: v for k, v in req.items()
                if k not in ('query', 'prompt', 'history', 'execution_mode',
                             'mode', 'task_type_hint', 'task_id',
                             'current_task_id', 'analysis_engine')
            }
        if not isinstance(request_context, dict):
            request_context = {}
        if task_type in ('clustering', 'dimensionality_reduction'):
            request_context = dict(request_context)
            request_context.setdefault(
                'analysis_engine', req.get('analysis_engine') or 'iter2')
        if task_type == 'classification':
            request_context = dict(request_context)
            if request_context.get('user_id') is None:
                ids = request_context.get('user_ids')
                if isinstance(ids, list) and ids:
                    request_context['user_id'] = ids[0]

        max_tokens = req.get('max_tokens', 8192)
        try:
            max_tokens = int(max_tokens) if max_tokens is not None else 8192
        except (TypeError, ValueError):
            max_tokens = 8192
        if max_tokens <= 0:
            max_tokens = 8192
        model_parameters = {'max_tokens': max_tokens}
        if req.get('temperature') is not None:
            try:
                model_parameters['temperature'] = float(req.get('temperature'))
            except (TypeError, ValueError):
                pass

        store = G['store']
        task_id = store.new_task_id()
        run_id = 'web_%s' % task_id
        engine = req.get('analysis_engine')
        plan = {
            'task_type': task_type,
            'runner': 'mode',
            'mode': mode,
            'prompt': text,
            'run_id': run_id,
            'model_id': model_id,
            'model_parameters': model_parameters,
            'max_rounds': 20,
            'ptc_timeout_s': 300.0,
            'llm_timeout_s': 300.0,
            'tools_available': tools,
            'request_context': request_context,
            'planner_trace': planner_trace,
            'notes': ([
                '任务类型：%s' % task_type,
                '执行模式：%s' % mode,
                '可用工具：%s' % '、'.join(tools),
                '模型：%s（max_tokens=%d）' % (model_id, max_tokens),
            ] + list(planner_notes or []))[:6],
        }
        if task_type in ('clustering', 'dimensionality_reduction'):
            plan['analysis_engine'] = engine or 'iter2'
        store.create(task_id, text, plan, task_type=task_type,
                     message='%s 任务已创建（%s 模式），等待调度'
                             % (task_type, mode))
        G['scheduler'].submit(task_id)
        return {
            'task_id': task_id,
            'task_type': task_type,
            'mode': mode,
            'status': models.PENDING,
            'message': '%s 任务已创建（%s 模式），等待调度'
                       % (task_type, mode),
            'prompt': text,
            'model_id': model_id,
            'model_parameters': model_parameters,
            'tools': tools,
            'understanding': plan['notes'],
            'algorithms': [],
            'requested_user_ids': [],
            'tool_calls': [],
            'llm': {
                'provider': (llm.display_name() or {}).get('provider'),
                'model': model_id,
            },
            'analysis_engine': plan.get('analysis_engine'),
        }

    def _create_harness_task(self):
        """POST /api/harness/tasks：前端直接输入 Prompt 并选择标准/PTC 模式。"""
        req = self._read_body()
        if not isinstance(req, dict):
            raise ValueError('请求体必须是 JSON 对象')
        try:
            resp = self._start_harness_task(req)
        except AnalysisError as e:
            self._fail(None, models.PARSE_REQUEST, e.code, e.message,
                       json.dumps(e.details, ensure_ascii=False)
                       if e.details else None)
            return
        self._send_json(resp)

    def _start_agent_task(self, req):
        """校验、规划并创建统一自然语言任务，返回创建响应 dict。"""
        hint = req.get('task_type_hint')
        hint_norm = ('dimensionality_reduction'
                     if hint == 'dimensionality-reduction' else hint)
        req_mode = self._request_mode(req)
        engine = req.get('analysis_engine')
        if hint_norm == 'harness':
            return self._start_harness_task(req)
        if (hint_norm in ('clustering', 'dimensionality_reduction')
                and req_mode is not None and engine != 'iter2'):
            tool_hint = {
                'clustering': 'evaluate_kmeans_for_genre',
                'dimensionality_reduction': 'evaluate_pca_for_genre',
            }.get(hint_norm)
            return self._start_harness_task(
                req, task_type=hint_norm, tool_hint=tool_hint)
        if (hint_norm in self._old_task_types() and req_mode == 'PTC'):
            if hint_norm in nl_router_v3.ANALYSIS_CATEGORIES_V3:
                graph_state.check(requested_version=req.get('graph_version'))
            return self._start_mode_task(
                req, hint_norm, mode='PTC',
                prompt=req.get('query') or req.get('prompt'))
        plan = agent_planner.plan_unified(req)
        if plan.get('runner') == 'harness':
            resp = self._start_harness_task(
                req, task_type=plan.get('task_type') or 'harness',
                tool_hint=plan.get('tool_hint'),
                planner_trace=plan.get('agent_trace'),
                planner_notes=plan.get('notes'))
            resp['auto_routed'] = True
            return resp
        category = plan['task_type']
        if category in self._old_task_types() and req_mode == 'PTC':
            if category in nl_router_v3.ANALYSIS_CATEGORIES_V3:
                graph_state.check(requested_version=plan.get('graph_version'))
            resp = self._start_mode_task(
                req, category, mode='PTC',
                planner_trace=plan.get('agent_trace'),
                planner_notes=plan.get('notes'),
                prompt=req.get('query') or req.get('prompt'))
            resp['auto_routed'] = True
            return resp
        if category == 'chat':
            # 无关信息/问候：也建立普通对话任务并直接完成，保留消息与回复
            store = G['store']
            task_id = store.new_task_id()
            prompt = req.get('query') or req.get('prompt') or ''
            reply = plan.get('reply') or ''
            trace = plan.get('agent_trace') or {}
            store.create(task_id, prompt, plan, task_type='chat',
                         message='正在生成对话回复')
            store.update(task_id, status=models.RUNNING,
                         stage=models.PARSE_REQUEST,
                         message='正在生成对话回复')
            result = {
                'task_id': task_id,
                'task_type': 'chat',
                'status': models.SUCCESS,
                'prompt': prompt,
                'answer': reply,
                'understanding': plan.get('notes') or [],
                'agent_trace': trace,
                'created_at': store.get(task_id)['created_at'],
            }
            store.update(task_id, status=models.SUCCESS, stage=models.COMPLETED,
                         message='对话回复已生成', set_result=True, result=result,
                         set_error=True, error=None)
            store.append_dialog(task_id, prompt, reply, source='llm')
            return {
                'task_id': task_id,
                'task_type': 'chat',
                'status': models.SUCCESS,
                'message': '对话回复已生成',
                'understanding': plan.get('notes') or [],
                'algorithms': [],
                'requested_user_ids': [],
                'tool_calls': [],
                'llm': {'provider': trace.get('provider'),
                        'model': trace.get('model')},
                'answer': reply,
                'graph_version': None,
                'graph_status': None,
            }
        if req_mode is not None:
            plan['mode'] = req_mode
        if category in ('clustering', 'dimensionality_reduction'):
            plan['analysis_engine'] = engine or 'iter2'
        if category in nl_router_v3.ANALYSIS_CATEGORIES_V3:
            gst = graph_state.check(requested_version=plan.get('graph_version'))
            plan['graph_status'] = {
                'graph_version': gst.get('graph_version'),
                'schema_version': gst.get('schema_version'),
                'train_cutoff': gst.get('train_cutoff'),
                'entity_counts': gst.get('entity_counts'),
                'relationship_counts': gst.get('relationship_counts'),
            }
        else:
            plan['graph_status'] = None

        store = G['store']
        task_id = store.new_task_id()
        prompt = req.get('query') or req.get('prompt') or '（自然语言请求）'
        store.create(task_id, prompt, plan, task_type=category)
        G['scheduler'].submit(task_id)
        trace = plan.get('agent_trace') or {}
        requested_user_ids = plan.get('user_ids') or []
        if not requested_user_ids and plan.get('user_id') is not None:
            requested_user_ids = [plan['user_id']]
        resp = {
            'task_id': task_id,
            'task_type': category,
            'status': models.PENDING,
            'message': '任务已创建（%s），等待调度' % category,
            'understanding': plan.get('notes') or [],
            'algorithms': plan.get('algorithms') or [],
            'requested_user_ids': requested_user_ids,
            'tool_calls': trace.get('tool_calls') or [],
            'llm': {'provider': trace.get('provider'),
                    'model': trace.get('model')},
            'graph_version': plan.get('graph_version') or
                             (plan.get('graph_status') or {}).get('graph_version'),
            'graph_status': plan.get('graph_status'),
            'mode': plan.get('mode'),
            'analysis_engine': plan.get('analysis_engine'),
        }
        if category == 'cleaning':
            resp['do_clean'] = plan.get('do_clean')
        return resp

    def _create_agent_task(self):
        """
        统一自然语言入口：POST /api/agent/tasks
        由大模型识别一句话需求属于哪个任务类别（清洗/聚类/分类/降维/图挖掘/
        链接分析/推荐），并通过 tool_calls 选择工具；失败在建档前返回，不造僵尸任务。
        """
        req = self._read_body()
        if not isinstance(req, dict):
            raise ValueError('请求体必须是 JSON 对象')
        try:
            resp = self._start_agent_task(req)
        except AnalysisError as e:
            self._fail(None, models.PARSE_REQUEST, e.code, e.message,
                       json.dumps(e.details, ensure_ascii=False)
                       if e.details else None)
            return
        except graph_state.GraphNotReady as e:
            self._fail(None, e.stage, e.code, e.message,
                       json.dumps(e.details, ensure_ascii=False)
                       if e.details else None)
            return
        self._send_json(resp)

    def _agent_chat(self):
        """
        统一对话入口：POST /api/agent/chat
        body: {query, task_id?}
          · 当前任务存在时，由大模型判断这次输入是继续讨论该任务（followup）
            还是发起新任务（new_task）；
          · new_task 会创建新任务并返回创建响应（action=new_task）；
          · followup 走 /ask 相同的回答与持久化逻辑（action=followup）。
        """
        req = self._read_body()
        if not isinstance(req, dict):
            raise ValueError('请求体必须是 JSON 对象')
        query = req.get('query') or req.get('prompt') or ''
        if not isinstance(query, str) or not query.strip():
            self._fail(None, models.PARSE_REQUEST, INVALID_REQUEST,
                       '缺少必填字段 query（字符串）')
            return
        hint = req.get('task_type_hint')
        hint_norm = ('dimensionality_reduction'
                     if hint == 'dimensionality-reduction' else hint)
        harness_hint = (hint_norm == 'harness' or (
            req.get('execution_mode') is not None or req.get('mode') is not None))
        max_len = MAX_HARNESS_PROMPT_LEN if harness_hint else MAX_PROMPT_LEN
        if len(query) > max_len:
            self._fail(None, models.PARSE_REQUEST, INVALID_REQUEST,
                       'query 超过 %d 字符上限' % max_len)
            return
        query = query.strip()
        task_id = req.get('task_id') or req.get('current_task_id')
        rec = G['store'].get(task_id) if task_id else None

        action = 'new_task'
        structured_req = {
            k: v for k, v in req.items()
            if k not in ('task_id', 'current_task_id', 'history', 'prompt')
        }
        structured_req['query'] = query
        if rec is not None:
            action = 'followup'
            current_type = (rec.get('task_type')
                            or (rec.get('plan') or {}).get('task_type'))
            hint = req.get('task_type_hint')
            hint_norm = ('dimensionality_reduction'
                         if hint == 'dimensionality-reduction' else hint)
            # 前端手动切换了任务类型（且与当前任务类型不同）时，明确按新任务处理，
            # 并携带输入框上半部分设定的参数。
            if (isinstance(hint_norm, str) and hint_norm not in ('', 'auto')
                    and hint_norm != current_type):
                action = 'new_task'
            elif (isinstance(hint_norm, str)
                  and hint_norm not in ('', 'auto')
                  and hint_norm == current_type
                  and (req.get('execution_mode') is not None
                       or req.get('mode') is not None)):
                # 同一任务类型下切换了标准/PTC 执行模式时按新任务处理
                try:
                    hint_mode = self._normalize_harness_mode(req)
                except AnalysisError:
                    hint_mode = None
                cur_mode = (rec.get('plan') or {}).get('mode')
                if hint_mode and cur_mode and hint_mode != cur_mode:
                    action = 'new_task'
            elif llm.enabled():
                context = {
                    'task_id': rec.get('task_id'),
                    'task_type': current_type,
                    'status': rec.get('status'),
                    'stage': rec.get('stage'),
                    'prompt': rec.get('prompt'),
                    'error': rec.get('error'),
                    'dialog_tail': (rec.get('dialog') or [])[-4:],
                }
                verdict = llm.classify_chat_action(query, context)
                if verdict is None:
                    self._fail(
                        None, models.PARSE_REQUEST, 'LLM_UNAVAILABLE',
                        '大模型调用失败，无法判断是继续当前对话还是发起新任务')
                    return
                action = verdict['action']

        if action == 'new_task':
            try:
                resp = self._start_agent_task(structured_req)
            except AnalysisError as e:
                self._fail(None, models.PARSE_REQUEST, e.code, e.message,
                           json.dumps(e.details, ensure_ascii=False)
                           if e.details else None)
                return
            except graph_state.GraphNotReady as e:
                self._fail(None, e.stage, e.code, e.message,
                           json.dumps(e.details, ensure_ascii=False)
                           if e.details else None)
                return
            resp['action'] = 'new_task'
            self._send_json(resp)
            return

        resp = self._followup_response(
            rec['task_id'], query,
            req.get('history') if isinstance(req, dict) else None)
        if resp is None:
            self._fail(rec.get('task_id'), models.PARSE_REQUEST, INVALID_REQUEST,
                       '任务不存在: %s' % rec.get('task_id'))
            return
        self._send_json(resp)

    def _create_analysis_task(self, url_category):
        """
        迭代二：POST /api/analysis/{类别}/tasks（接口扩展规范 §四）。
        校验全部在建档前完成——业务失败返回 200 + FAILED（task_id 为 null），
        不制造"必然失败的僵尸任务"；分类/降维在成员A/C工具合入并登记前
        一律 MODEL_NOT_FOUND（registry 单一真源）。
        """
        req = self._read_body()
        if not isinstance(req, dict):
            raise ValueError('请求体必须是 JSON 对象')
        # 迭代四：PCA / 聚类任务选择标准或 PTC 模式时走 Harness 真实单类型工具；
        # 未传 execution_mode 的旧请求保持原迭代二计划校验路径（兼容旧测试/客户端）。
        norm_category = ('dimensionality_reduction'
                         if url_category == 'dimensionality-reduction'
                         else url_category)
        try:
            req_mode = self._request_mode(req)
        except AnalysisError as e:
            self._fail(None, models.PARSE_REQUEST, e.code, e.message,
                       json.dumps(e.details, ensure_ascii=False)
                       if e.details else None)
            return
        engine = req.get('analysis_engine')
        if (norm_category in ('clustering', 'dimensionality_reduction')
                and req_mode is not None and engine != 'iter2'):
            tool_hint = ('evaluate_kmeans_for_genre'
                         if norm_category == 'clustering'
                         else 'evaluate_pca_for_genre')
            try:
                resp = self._start_harness_task(
                    req, task_type=norm_category, tool_hint=tool_hint)
            except AnalysisError as e:
                self._fail(None, models.PARSE_REQUEST, e.code, e.message,
                           json.dumps(e.details, ensure_ascii=False)
                           if e.details else None)
                return
            self._send_json(resp)
            return
        if req_mode == 'PTC':
            try:
                resp = self._start_mode_task(
                    req, norm_category, mode='PTC')
            except AnalysisError as e:
                self._fail(None, models.PARSE_REQUEST, e.code, e.message,
                           json.dumps(e.details, ensure_ascii=False)
                           if e.details else None)
                return
            self._send_json(resp)
            return
        try:
            plan = agent_planner.plan_analysis(url_category, req)
        except AnalysisError as e:
            self._fail(None, models.PARSE_REQUEST, e.code, e.message,
                       json.dumps(e.details, ensure_ascii=False)
                       if e.details else None)
            return
        if req_mode is not None:
            plan['mode'] = req_mode
        if norm_category in ('clustering', 'dimensionality_reduction'):
            plan['analysis_engine'] = engine or 'iter2'
        store = G['store']
        task_id = store.new_task_id()
        prompt = req.get('query') or req.get('prompt') or \
            '（结构化请求）%s %s 用户%s' % (url_category, plan['algorithms'],
                                          plan['user_ids'])
        store.create(task_id, prompt, plan, task_type=plan['task_type'])
        G['scheduler'].submit(task_id)
        trace = plan.get('agent_trace') or {}
        self._send_json({
            'task_id': task_id,
            'task_type': plan['task_type'],
            'status': models.PENDING,
            'message': '分析任务已创建，等待调度',
            'understanding': plan['notes'],
            'algorithms': plan['algorithms'],
            'requested_user_ids': plan['user_ids'],
            'tool_calls': trace.get('tool_calls') or [],
            'llm': {'provider': trace.get('provider'),
                    'model': trace.get('model')},
            'mode': plan.get('mode'),
            'analysis_engine': plan.get('analysis_engine'),
        })

    def _create_analysis_task_v3(self, url_category):
        """
        迭代三：POST /api/analysis/{graph-mining|link-analysis|recommendation}/tasks
        （迭代三接口规范 §5/§6 + 任务书 §3.3）。

        与迭代二的关键差异：**建任务前先做图谱前置检查**。
        图谱未就绪返回 HTTP 200 + FAILED + GRAPH_NOT_READY，
        task_id 为 null —— 不造僵尸任务，也不降级为示例数据。
        """
        req = self._read_body()
        if not isinstance(req, dict):
            raise ValueError('请求体必须是 JSON 对象')
        try:
            req_mode = self._request_mode(req)
        except AnalysisError as e:
            self._fail(None, models.PARSE_REQUEST, e.code, e.message,
                       json.dumps(e.details, ensure_ascii=False)
                       if e.details else None)
            return
        if req_mode == 'PTC':
            category = nl_router_v3.URL_CATEGORY_V3.get(url_category)
            try:
                gst = graph_state.check(
                    requested_version=req.get('graph_version'))
                resp = self._start_mode_task(req, category, mode='PTC')
            except AnalysisError as e:
                self._fail(None, models.PARSE_REQUEST, e.code, e.message,
                           json.dumps(e.details, ensure_ascii=False)
                           if e.details else None)
                return
            except graph_state.GraphNotReady as e:
                self._fail(None, e.stage, e.code, e.message,
                           json.dumps(e.details, ensure_ascii=False)
                           if e.details else None)
                return
            resp['graph_version'] = gst.get('graph_version')
            resp['graph_status'] = {
                'graph_version': gst.get('graph_version'),
                'schema_version': gst.get('schema_version'),
                'train_cutoff': gst.get('train_cutoff'),
                'entity_counts': gst.get('entity_counts'),
                'relationship_counts': gst.get('relationship_counts'),
            }
            self._send_json(resp)
            return

        # ---- 1) 大模型识别输入并调用工具（失败直接返回不可用，不降级）----
        try:
            plan = agent_planner.plan_analysis(url_category, req)
        except AnalysisError as e:
            self._fail(None, models.PARSE_REQUEST, e.code, e.message,
                       json.dumps(e.details, ensure_ascii=False)
                       if e.details else None)
            return
        if req_mode is not None:
            plan['mode'] = req_mode

        category = plan['task_type']

        # ---- 1.5) 未接入的类别：建任务前就拒绝 ----
        # plan_not_implemented 返回 _pending=True（算法已登记但执行器未接）。
        # 若照常建档，任务会跑进执行器再因缺依赖失败，既浪费时间又留下僵尸任务。
        if plan.get('_pending'):
            self._fail(
                None, models.PARSE_REQUEST, 'ALGORITHM_NOT_READY',
                '类别 %s 已登记算法 %s，但执行器尚未接入；'
                '请等待对应成员交付完整工具后再提交。'
                % (category, ', '.join(plan.get('algorithms') or []) or '（无）'))
            return

        # ---- 2) 图谱前置检查（推荐/图挖掘/链接分析三类都要）----
        if category in nl_router_v3.ANALYSIS_CATEGORIES_V3:
            try:
                gst = graph_state.check(requested_version=plan.get('graph_version'))
            except graph_state.GraphNotReady as e:
                # 图谱未就绪是**终态 NOT_READY**，不是系统故障；
                # 但仍按接口规范以 HTTP200 + FAILED + error 返回，便于前端统一解析。
                self._fail(None, e.stage, e.code, e.message,
                           json.dumps(e.details, ensure_ascii=False)
                           if e.details else None)
                return
            plan['graph_status'] = {
                'graph_version': gst.get('graph_version'),
                'schema_version': gst.get('schema_version'),
                'train_cutoff': gst.get('train_cutoff'),
                'entity_counts': gst.get('entity_counts'),
                'relationship_counts': gst.get('relationship_counts'),
            }
        else:
            plan['graph_status'] = None

        # ---- 3) 建档并提交 ----
        store = G['store']
        task_id = store.new_task_id()
        prompt = req.get('query') or req.get('prompt') or \
            '（结构化请求）%s %s' % (url_category, plan.get('algorithms'))
        store.create(task_id, prompt, plan, task_type=category)
        G['scheduler'].submit(task_id)
        trace = plan.get('agent_trace') or {}
        self._send_json({
            'task_id': task_id,
            'task_type': category,
            'status': models.PENDING,
            'message': '迭代三分析任务已创建，等待调度',
            'understanding': plan.get('notes') or [],
            'algorithms': plan.get('algorithms') or [],
            'graph_version': plan.get('graph_version') or
                             (plan.get('graph_status') or {}).get('graph_version'),
            'graph_status': plan.get('graph_status'),
            'tool_calls': trace.get('tool_calls') or [],
            'llm': {'provider': trace.get('provider'),
                    'model': trace.get('model')},
            'mode': plan.get('mode'),
        })

    def _create_task(self):
        req = self._read_body()
        if not isinstance(req, dict):
            raise ValueError('请求体必须是 JSON 对象')
        try:
            req_mode = self._request_mode(req)
        except AnalysisError as e:
            self._fail(None, models.PARSE_REQUEST, e.code, e.message,
                       json.dumps(e.details, ensure_ascii=False)
                       if e.details else None)
            return

        # ---- prompt（必填，接口规范第 4 节）----
        prompt = req.get('prompt')
        if not isinstance(prompt, str) or not prompt.strip():
            self._fail(None, models.PARSE_REQUEST, INVALID_REQUEST,
                       '缺少必填字段 prompt（用户自然语言需求，非空字符串）')
            return
        max_len = (MAX_HARNESS_PROMPT_LEN if req_mode is not None
                   else MAX_PROMPT_LEN)
        if len(prompt) > max_len:
            self._fail(None, models.PARSE_REQUEST, INVALID_REQUEST,
                       'prompt 超过 %d 字符上限' % max_len)
            return

        cfg = config.load_rules()

        # ---- data_version（必填，第 16 节：未登记版本直接拒绝）----
        if 'data_version' not in req:
            self._fail(None, models.PARSE_REQUEST, INVALID_REQUEST,
                       '缺少必填字段 data_version')
            return
        dv, err = config.validate_data_version(req.get('data_version'), cfg)
        if err:
            self._fail(None, models.BEFORE_SCORE, err['code'], err['message'],
                       err.get('detail'))
            return

        # ---- rule_version（可选，"default"=登记的默认方案）----
        rv, err = config.validate_rule_version(req.get('rule_version'), cfg)
        if err:
            self._fail(None, models.CLEANING, err['code'], err['message'],
                       err.get('detail'))
            return

        # ---- score_config（可选，第 9 节结构：维度 -> bool）----
        sc = req.get('score_config')
        if sc is not None:
            if not isinstance(sc, dict) or any(
                    k not in models.DIM_ORDER or not isinstance(v, bool)
                    for k, v in sc.items()):
                self._fail(None, models.PARSE_REQUEST, INVALID_REQUEST,
                           'score_config 必须是 null 或 {维度名: bool} 对象',
                           '维度名取值: %s' % list(models.DIM_ORDER))
                return

        if req_mode == 'PTC':
            try:
                resp = self._start_mode_task(
                    req, 'cleaning', mode='PTC',
                    prompt=prompt,
                    request_context={
                        'data_version': dv,
                        'rule_version': rv,
                        'score_config': sc,
                    })
            except AnalysisError as e:
                self._fail(None, models.PARSE_REQUEST, e.code, e.message,
                           json.dumps(e.details, ensure_ascii=False)
                           if e.details else None)
                return
            self._send_json(resp)
            return

        # ---- 解析 + 建档 + 入队（自然语言统一由大模型解析）----
        try:
            plan = req_parser.build_plan(prompt, dv, rv, sc)
        except AnalysisError as e:
            self._fail(None, models.PARSE_REQUEST, e.code, e.message,
                       json.dumps(e.details, ensure_ascii=False)
                       if e.details else None)
            return
        if req_mode is not None:
            plan['mode'] = req_mode
        store = G['store']
        task_id = store.new_task_id()
        store.create(task_id, prompt, plan)
        G['scheduler'].submit(task_id)

        self._send_json({
            'task_id': task_id,
            'task_type': 'cleaning',
            'mode': plan.get('mode'),
            'status': models.PENDING,
            'message': '任务已创建',
            # 附加字段：让用户立刻看到 Agent 理解成了什么（接口文档已登记）
            'understanding': plan['notes'],
        })

    def _followup_response(self, task_id, question, client_history=None):
        """生成一条追问回答并持久化到任务对话；任务不存在返回 None。"""
        rec = G['store'].get(task_id)
        if rec is None:
            return None
        history = None
        stored = rec.get('dialog') or []
        if stored:
            history = [{'role': m.get('role', 'user'),
                        'text': m.get('text', '')}
                       for m in stored if isinstance(m, dict)]
        elif isinstance(client_history, list):
            history = client_history
        answer, source = explainer.answer(rec, question, history=history)
        G['store'].append_dialog(task_id, question, answer, source)
        return {'task_id': task_id, 'question': question, 'answer': answer,
                'source': source, 'action': 'followup'}

    def _ask(self, task_id):
        req = self._read_body()
        question = (req or {}).get('question') if isinstance(req, dict) else None
        if not isinstance(question, str) or not question.strip():
            self._fail(task_id, models.PARSE_REQUEST, INVALID_REQUEST,
                       '缺少必填字段 question（字符串）')
            return
        rec = G['store'].get(task_id)
        if rec is None:
            self._fail(task_id, models.PARSE_REQUEST, INVALID_REQUEST,
                       '任务不存在: %s' % task_id)
            return
        client_history = req.get('history') if isinstance(req, dict) else None
        resp = self._followup_response(task_id, question.strip(), client_history)
        if resp is None:
            self._fail(task_id, models.PARSE_REQUEST, INVALID_REQUEST,
                       '任务不存在: %s' % task_id)
            return
        resp.pop('action', None)
        self._send_json(resp)

    def _cancel(self, task_id):
        """用户主动终止任务。

        只对 PENDING/RUNNING 有效；终态任务返回明确提示，不改动结果。
        终止是协作式的：置取消事件 + 杀掉当前子进程，执行体在下一个
        检查点把状态落为 FAILED/TASK_CANCELLED。
        """
        rec = G['store'].get(task_id)
        if rec is None:
            self._fail(task_id, models.PARSE_REQUEST, INVALID_REQUEST,
                       '任务不存在: %s' % task_id)
            return
        import models as _m
        if _m.is_terminal(rec.get('status')):
            self._send_json({'task_id': task_id, 'status': rec['status'],
                             'cancelled': False,
                             'message': '任务已处于终态 %s，无法终止'
                                        % rec['status']})
            return
        # 调度器置事件，执行体（analysis_runner）杀子进程并落账
        G['scheduler'].cancel(task_id)
        # 立即把 PENDING 的任务落为 FAILED（它还没进执行体，不会自己落账）
        if rec.get('status') == models.PENDING:
            try:
                G['store'].cancel(task_id, '任务已被用户终止（排队中取消）')
            except Exception:
                pass
        self._send_json({'task_id': task_id, 'status': 'FAILED',
                         'cancelled': True,
                         'message': '已请求终止任务，状态将在执行体中落账'})

    # ---------------- GET ----------------

    def do_GET(self):
        path = self.path.split('?', 1)[0].rstrip('/') or self.path
        try:
            if path == '/health':
                self._health()
            elif path == '/api/tasks':
                self._send_json({'status': models.SUCCESS,
                                 'tasks': G['store'].list_summary()})
            elif RE_RESULT.match(path):
                self._result(RE_RESULT.match(path).group(1))
            elif RE_DIALOG.match(path):
                self._dialog(RE_DIALOG.match(path).group(1))
            elif RE_TASK.match(path):
                self._status(RE_TASK.match(path).group(1))
            elif path == '/api/graph/status':
                self._graph_status()
            elif path == '/api/files':
                self._files_list()
            elif path == '/api/files/read':
                self._files_read()
            else:
                self._fail(None, models.PARSE_REQUEST, INVALID_REQUEST,
                           '未知接口路径: GET %s' % path,
                           '可用接口: POST /api/tasks, POST /api/agent/tasks, '
                           'GET /api/tasks, GET /api/tasks/{task_id}, '
                           'GET /api/tasks/{task_id}/result, '
                           'GET /api/tasks/{task_id}/dialog, GET /health, '
                           'GET /api/graph/status, '
                           'GET /api/files, GET /api/files/read',
                           status=404)
        except Exception as e:
            self._fail(None, models.PARSE_REQUEST, AGENT_EXECUTION_ERROR,
                       'Agent 服务内部错误: %s' % e,
                       traceback.format_exc()[-2000:])

    def _status(self, task_id):
        rec = G['store'].get(task_id)
        if rec is None:
            self._fail(task_id, models.PARSE_REQUEST, INVALID_REQUEST,
                       '任务不存在: %s' % task_id)
            return
        resp = {
            'task_id': task_id,
            'task_type': rec.get('task_type')
                         or rec.get('plan', {}).get('task_type', 'cleaning'),
            'status': rec['status'],
            'stage': rec['stage'],
            'message': rec['message'],
        }
        if rec['status'] == models.FAILED and rec.get('error'):
            resp['error'] = rec['error']
        # 执行状态也要能追溯本次输入图谱版本：计划里已有，直接回传；
        # 未指定版本的旧任务不伪造，前端不显示该行。
        plan = rec.get('plan') or {}
        if plan.get('mode'):
            resp['mode'] = plan['mode']
        if plan.get('analysis_engine'):
            resp['analysis_engine'] = plan['analysis_engine']
        if plan.get('graph_version'):
            resp['graph_version'] = plan['graph_version']
        pos = G['store'].queue_position(task_id)
        if pos is not None:
            resp['queue_position'] = pos
        self._send_json(resp)

    def _dialog(self, task_id):
        rec = G['store'].get(task_id)
        if rec is None:
            self._fail(task_id, models.PARSE_REQUEST, INVALID_REQUEST,
                       '任务不存在: %s' % task_id)
            return
        self._send_json({
            'task_id': task_id,
            'status': rec['status'],
            'dialog': G['store'].get_dialog(task_id) or [],
        })

    def _result(self, task_id):
        rec = G['store'].get(task_id)
        if rec is None:
            self._fail(task_id, models.PARSE_REQUEST, INVALID_REQUEST,
                       '任务不存在: %s' % task_id)
            return
        status = rec['status']
        if status in (models.PENDING, models.RUNNING):
            # 执行中只回状态，不回任何数值（接口规范第 2.2 节）
            self._send_json({'task_id': task_id, 'status': status,
                             'stage': rec['stage'], 'message': rec['message'],
                             '_note': '任务尚未完成，结果暂不可得'})
            return
        if status == models.FAILED:
            resp = {'task_id': task_id, 'status': models.FAILED,
                    'stage': rec['stage'], 'message': rec['message'],
                    'error': rec.get('error')}
            # 失败时如实附带已完成环节的部分结果（缺失字段为 null）
            if rec.get('result'):
                resp['partial_result'] = rec['result']
            self._send_json(resp)
            return
        # SUCCESS：返回第 13 节完整结果
        self._send_json(rec['result'] or {
            'task_id': task_id, 'status': models.SUCCESS,
            '_note': '结果文件缺失（异常状态），请查看任务记录'})

    # ---------------- 文件浏览（右侧「文件」面板） ----------------

    def _query(self):
        """解析 query string，返回 dict（同名参数取最后一个）。"""
        q = self.path.split('?', 1)[1] if '?' in self.path else ''
        out = {}
        for k, v in parse_qsl(q, keep_blank_values=True):
            out[k] = v
        return out

    def _files_list(self):
        """列目录。GET /api/files?root=raw&path=sub/dir"""
        qs = self._query()
        root = qs.get('root') or 'raw'
        rel = qs.get('path') or ''
        res = files_api.list_dir(root, rel)
        if not res.get('ok'):
            self._fail(None, models.PARSE_REQUEST, INVALID_REQUEST,
                       res.get('error') or '列目录失败')
            return
        self._send_json({
            'status': models.SUCCESS,
            'root': res['root'],
            'label': res['label'],
            'path': res['path'],
            'roots': files_api.list_roots(),
            'entries': res['entries'],
        })

    def _files_read(self):
        """读文件预览。GET /api/files/read?root=raw&path=movies.dat"""
        qs = self._query()
        root = qs.get('root') or 'raw'
        rel = qs.get('path') or ''
        if not rel:
            self._fail(None, models.PARSE_REQUEST, INVALID_REQUEST,
                       '缺少 path 参数')
            return
        res = files_api.read_file(root, rel)
        if not res.get('ok'):
            self._fail(None, models.PARSE_REQUEST, INVALID_REQUEST,
                       res.get('error') or '读取文件失败')
            return
        self._send_json(dict(res, status=models.SUCCESS))

    def _health(self):
        cfg = None
        try:
            cfg = config.load_rules()
        except Exception:
            pass
        analysis = {}
        try:
            acfg = config.load_analysis()
            # 按类别暴露已登记且可独立调用的算法名，供前端算法下拉框
            # 图形化选择。来源与工具注册同一真源（analysis.json），
            # 前端不硬编码算法名；新增工具登记后页面自动可选。
            # 迭代二类别恒在下发列表里（即使为空，前端也按类别渲染）；
            # 迭代三类别只在真的登记了算法时才出现，避免下拉框里冒出
            # "推荐/图谱构建"这类尚由成员A 交付的空类别（2026-12-01 成员C）。
            cats = list(registry.CATEGORIES_V2)
            cats += [c for c in registry.CATEGORIES_V3
                     if registry.algorithm_names(c, acfg)]
            available_algorithms = {
                c: registry.algorithm_names(c, acfg) for c in cats
            }
            # 每个算法的可调参数定义（来源 analysis.json，与后端校验同一真源）。
            # 只取 allowed_parameters 中登记的项：timeout_s 等运行控制项
            # 属于算法条目 parameters，但不在用户可提交白名单内，**不下发**。
            # 前端据此渲染图形化参数控件，避免手写 JSON 与错误示例。
            allowed = acfg.get('allowed_parameters', {})
            algorithm_params = {}
            for category, algos in available_algorithms.items():
                for algo in algos:
                    spec = allowed.get(algo, {})
                    if not spec:
                        continue
                    entry = (acfg.get('algorithms', {}).get(category, {})
                             .get(algo, {}))
                    defaults = entry.get('parameters', {}) if isinstance(entry, dict) else {}
                    algorithm_params[algo] = {
                        key: {'range': rng,
                              'default': defaults.get(key)}
                        for key, rng in spec.items()
                    }
            analysis = {'analysis_version': acfg['analysis_version'],
                        'profile_version': acfg['profile_version'],
                        'registered_tools': registry.implemented_tools(acfg),
                        'available_algorithms': available_algorithms,
                        'algorithm_params': algorithm_params}
        except Exception as e:
            analysis = {'error': str(e)}
        self._send_json({
            'status': models.SUCCESS,
            'service': 'movielens-agent',
            'port': G.get('port'),
            'hadoop_url': G['tool'].base_url,
            'rule_version': cfg.get('rule_version') if cfg else None,
            'llm_enabled': bool(explainer.llm.enabled()),
            # 接入的大模型名称，供前端直接展示（模型名 + 服务商）。
            # 未配置时为 None，前端据此显示"未接入"，绝不臆造一个名字。
            'llm_name': explainer.llm.display_name(),
            'llm': explainer.llm.diagnose(),
            'analysis': analysis,
            'scheduler': {'queue_size': G['scheduler'].q.qsize(),
                          'pending': G['store'].pending_ids(),
                          # 并发观测：分析任务走线程池可并行，
                          # 清洗任务受全局工作目录限制仍串行。
                          'max_workers': getattr(G['scheduler'], 'max_workers', 1),
                          'running': (G['scheduler'].running_ids()
                                      if hasattr(G['scheduler'], 'running_ids')
                                      else [])},
        })

    def _graph_status(self):
        """GET /api/graph/status：图谱状态与校验结果（前端"图谱状态"区）。

        契约见 docs/迭代三/分工/迭代三接口规范.md；数据来源是成员A 产出的
        agent/artifacts/knowledge_graph/status.json。本接口只做读取与六项前置
        检查，**不构造任何替代图谱**。未就绪时仍返回 200，
        status=NOT_READY + error，前端据此禁用三类分析入口并显示原因。
        """
        acfg = config.load_analysis()
        try:
            st = graph_state.check(acfg=acfg)
        except graph_state.GraphNotReady as e:
            self._send_json({
                'status': models.NOT_READY,
                'graph_version': graph_state.graph_version(acfg),
                'registered_graph_version':
                    (acfg.get('graph') or {}).get('graph_version'),
                'schema_version': (acfg.get('graph') or {}).get('schema_version'),
                'error': e.to_error_dict(),
                'checked_at': config.now_iso(),
            })
            return
        # 只下发归一化后的字段；manifest 原文（含 anomalies 明细）可能较大，
        # 且 __source__ 之类的内部字段不应出现在接口契约里。
        graph = {k: v for k, v in st.items() if not k.startswith('__')}
        graph['registered_graph_version'] = \
            (acfg.get('graph') or {}).get('graph_version')
        graph['schema_version'] = (st.get('schema_version')
                                   or (acfg.get('graph') or {}).get('schema_version'))
        graph['source'] = st.get('__source__')
        # T1/T2 与数据版本来自唯一规则文件（hadoop/config/rules.json），
        # 不从页面或 status.json 猜测；图谱状态区需要这些边界做追溯。
        rules = config.load_rules()
        split = rules.get('time') or {}
        graph['data_version'] = rules.get('output_version') or rules.get('data_version')
        graph['T1'] = split.get('T1') or st.get('train_cutoff')
        graph['T2'] = split.get('T2')
        graph['T1_epoch'] = split.get('T1_epoch')
        graph['T2_epoch'] = split.get('T2_epoch')
        # 开发用测试图必须自带标记，前端会打醒目的黄色横幅（不得进最终报告）
        graph['dev_fixture'] = bool(
            st.get('dev_fixture')
            or str(st.get('graph_version', '')).startswith('dev-'))
        self._send_json({
            'status': models.SUCCESS,
            'graph_version': st.get('graph_version'),
            'dev_fixture': graph['dev_fixture'],
            'graph': graph,
            'checked_at': config.now_iso(),
        })

    def log_message(self, fmt, *args):
        sys.stderr.write('[agent] %s - %s\n'
                         % (self.address_string(), fmt % args))

def make_server(store, tool, scheduler, host, port):
    G['store'] = store
    G['tool'] = tool
    G['scheduler'] = scheduler
    G['port'] = port
    httpd = ThreadingHTTPServer((host, port), Handler)
    return httpd


def serve(host, port, hadoop_url):
    cfg = config.load_rules()  # 启动即校验规则文件可用，缺位置直接报错退出
    store = TaskStore(config.TASKS_DIR)
    recovered = store.load()
    tool = HadoopTool(base_url=hadoop_url)
    scheduler = PipelineScheduler(store, tool)
    scheduler.start()
    httpd = make_server(store, tool, scheduler, host, port)

    print('=' * 62)
    print(' MovieLens Agent 服务（成员B）')
    print('   监听地址 : http://%s:%d' % (host, port))
    print('   Hadoop   : %s' % tool.base_url)
    print('   规则版本 : %s' % cfg['rule_version'])
    print('   数据版本 : %s -> %s' % (cfg['input_version'], cfg['output_version']))
    print('   T1/T2    : %s / %s（epoch %s / %s）' % (
        cfg['time']['T1'], cfg['time']['T2'],
        cfg['time']['T1_epoch'], cfg['time']['T2_epoch']))
    try:
        acfg = config.load_analysis()
        print('   分析口径 : %s / %s（已注册工具: %s）' % (
            acfg['analysis_version'], acfg['profile_version'],
            '、'.join(registry.implemented_tools(acfg))))
    except Exception as e:
        print('   分析配置 : 读取失败 ->', e)
    if recovered:
        print('   恢复提醒 : 上次运行有 %d 个未完成任务，已如实标记为中断失败' % recovered)
    print('-' * 62)
    print('   POST /api/tasks')
    print('   POST /api/analysis/{clustering|classification|dimensionality-reduction}/tasks')
    print('   GET  /api/tasks')
    print('   GET  /api/tasks/{task_id}')
    print('   GET  /api/tasks/{task_id}/result')
    print('   POST /api/tasks/{task_id}/ask')
    print('   GET  /health')
    print('=' * 62)
    print(' 停止服务请按 Ctrl+C')
    sys.stdout.flush()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print('\n[agent] 收到中断，正在停止 ...')
    finally:
        scheduler.stop()
        httpd.server_close()
    return 0


def main():
    ap = argparse.ArgumentParser(
        description='Agent API 服务（对应 docs/迭代一/分工/接口规范文档.md 第 4/6/13/18 节）')
    ap.add_argument('--host', default=config.AGENT_HOST)
    ap.add_argument('--port', type=int, default=config.AGENT_PORT)
    ap.add_argument('--hadoop-url',
        default=os.environ.get('ML_HADOOP_URL', 'http://127.0.0.1:8080'),
        help='成员A Hadoop 服务地址')
    args = ap.parse_args()
    return serve(args.host, args.port, args.hadoop_url)


if __name__ == '__main__':
    sys.exit(main())
