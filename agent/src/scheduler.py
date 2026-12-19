#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
任务调度器（Agent"任务调度"交付物）

模型：**两条通道**，按任务是否需要清洗工作目录分流。

  1) 清洗类（cleaning）—— 单工作线程 + FIFO，严格串行。
     成员A的清洗阶段会把产物写进 **全局共享** 的
     `work_dir/clean` 与 `CLEAN_DATA_DIR`（见 hadoop/src/driver.py）。
     两个清洗任务并行必然互相覆盖工作目录，结果不可信，
     因此这类任务**必须串行**，这不是保守，是当前产物布局的硬约束。

  2) 分析类（clustering / classification / dimensionality_reduction /
     graph_mining …）—— **并发线程池**。
     每个分析任务的工作目录按 task_id 隔离
     （`agent/runtime/analysis/<task_id>/`，见 analysis_runner._task_workdir），
     工具本体在 `python3 -I` 子进程里跑、各自读写自己的 request/result 文件，
     彼此不共享可变状态，因此可以真正并行。

调度器仍是一个 Thread，但它只做分发：清洗任务丢给串行 worker，
分析任务交给池里的空闲线程。对外接口（submit / stop）保持不变。

之所以要支持并发：图谱/聚类这类分析动辄十几秒到几分钟，串行排队会让
"同时提交多个任务"变成纯等待，前端显示的在跑任务与实际不符。

每次阶段跳转都写 store（落盘），前端轮询即可拿到实时进度：
  PENDING -> RUNNING(PARSE_REQUEST) -> BEFORE_SCORE -> [CLEANING
  -> AFTER_SCORE] -> GENERATE_REPORT -> SUCCESS(COMPLETED)

失败语义（接口规范第 6 / 15 / 23 节）：
  任一环节失败 -> FAILED，写明环节 + 错误码 + 原因 + 指引；
  已经成功的环节的结果以"部分结果"形式保留（缺失字段为 null），
  绝不生成占位数值。
"""

import concurrent.futures
import os
import queue
import sys
import threading
import traceback

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

# hadoop_tool 位于 agent/tools/（成员B交付清单指定目录），
# 先入 path 再以顶层模块导入，避免包结构差异影响联调。
_TOOLS_DIR = os.path.join(os.path.dirname(_SRC_DIR), 'tools')
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

import config                        # noqa: E402
import models                        # noqa: E402
from errors import AgentError        # noqa: E402
from hadoop_tool import HadoopToolError  # noqa: E402
import result_builder                # noqa: E402
import explainer                     # noqa: E402
import analysis_runner               # noqa: E402
import harness_runner                # noqa: E402
import mode_runner                   # noqa: E402


#: 需要独占全局工作目录的任务类型（必须串行）
SERIAL_TASK_TYPES = ('cleaning',)

#: 分析任务并发上限。取 4 是基于实测：单任务多为 CPU/IO 混合，
#: 再高只会让子进程互相抢核而拖慢整体，且用户也难以同时盯住更多任务。
DEFAULT_MAX_WORKERS = 4


class PipelineScheduler(threading.Thread):
    """
    双通道调度器：
      · `cleaning` 走 `_serial_q`，由本线程自己按 FIFO 逐个执行；
      · 其余分析任务走线程池，可真正并行。

    对外接口（submit / stop / q / _task_type）保持兼容，
    现有调用方与测试无需改动。
    """

    def __init__(self, store, tool, results_dir=None, name='agent-scheduler',
                 max_workers=DEFAULT_MAX_WORKERS):
        super(PipelineScheduler, self).__init__(name=name, daemon=True)
        self.store = store
        self.tool = tool
        #: 兼容既有语义：`q` 只统计"尚未开始执行的清洗任务"。
        #: 分析任务一旦提交即进入线程池，不再排队等待。
        self.q = queue.Queue()
        self.results_dir = results_dir or config.RESULTS_DIR
        os.makedirs(self.results_dir, exist_ok=True)
        self._stop = threading.Event()
        self._max_workers = max(1, int(max_workers))
        self._pool = None
        self._pool_lock = threading.Lock()
        #: 正在执行中的任务（供 /health 等观测）
        self._running = set()
        self._running_lock = threading.Lock()
        #: task_id -> threading.Event，用户终止任务时置位，
        #: 执行体在阶段边界/子进程启动前检查并协作式退出。
        self._cancel_events = {}
        self._cancel_lock = threading.Lock()

    # ------------------------------------------------------------------

    def _ensure_pool(self):
        with self._pool_lock:
            if self._pool is None:
                self._pool = concurrent.futures.ThreadPoolExecutor(
                    max_workers=self._max_workers,
                    thread_name_prefix='agent-analysis')
            return self._pool

    @property
    def max_workers(self):
        return self._max_workers

    def running_ids(self):
        with self._running_lock:
            return sorted(self._running)

    def is_cancelled(self, task_id):
        """执行体轮询这个方法，判断是否被用户终止。"""
        with self._cancel_lock:
            ev = self._cancel_events.get(task_id)
            return bool(ev and ev.is_set())

    def cancel(self, task_id):
        """
        请求终止任务。返回是否成功登记取消请求。

        统一走 analysis_runner.cancel_task()：它同时
          1) 置取消事件（执行体在阶段边界检查后退出并落账）；
          2) 杀掉该任务当前运行的子进程（t-SNE 等长任务立即中断）。
        这里保留一份 event 供 is_cancelled/旧调用兼容，但真正的
        取消状态以 analysis_runner 那套为准。终态任务不登记。
        """
        rec = self.store.get(task_id)
        if rec is None:
            return False
        import models as _m
        if _m.is_terminal(rec.get('status')):
            return False
        # 兼容：本地 event 也置上（有些测试/调用方可能查它）
        with self._cancel_lock:
            ev = self._cancel_events.setdefault(task_id, threading.Event())
            ev.set()
        # 真正的取消：统一到执行体
        return analysis_runner.cancel_task(task_id)

    def clear_cancel(self, task_id):
        with self._cancel_lock:
            self._cancel_events.pop(task_id, None)

    def submit(self, task_id):
        """提交任务：清洗进串行队列，其余直接进并发池。"""
        rec = self.store.get(task_id) or {}
        plan = rec.get('plan') or {}
        # 清洗的 PTC/标准模式任务走通用执行器，不占用 Hadoop 清洗串行工作线程；
        # 无 mode 的旧清洗任务继续保持原来的串行语义。
        mode_task = (plan.get('runner') == 'mode'
                     or plan.get('runner') == 'harness')
        if self._task_type(task_id) in SERIAL_TASK_TYPES and not mode_task:
            self.q.put(task_id)
        else:
            self._submit_analysis(task_id)

    def _submit_analysis(self, task_id):
        pool = self._ensure_pool()
        with self._running_lock:
            self._running.add(task_id)
        try:
            pool.submit(self._run_analysis, task_id)
        except RuntimeError:
            # 池已关闭（服务正在退出）：把任务标为失败，但不静默丢弃
            with self._running_lock:
                self._running.discard(task_id)
            self._mark_unstarted(task_id, '服务正在关闭，任务未执行')

    def _run_analysis(self, task_id):
        try:
            rec = self.store.get(task_id) or {}
            plan = rec.get('plan') or {}
            if (self._task_type(task_id) == 'harness'
                    or plan.get('runner') == 'harness'):
                harness_runner.run_task(self.store, task_id, self.results_dir)
            elif plan.get('runner') == 'mode':
                mode_runner.run_task(self.store, task_id, self.results_dir)
            else:
                analysis_runner.run_task(self.store, task_id, self.results_dir)
        except Exception:
            traceback.print_exc()
        finally:
            # 若执行体异常退出未清理取消标记，这里兜底
            analysis_runner.clear_cancel(task_id)
            self.clear_cancel(task_id)
            with self._running_lock:
                self._running.discard(task_id)

    def _mark_unstarted(self, task_id, reason):
        try:
            self.store.update(task_id, status=models.FAILED,
                              message=reason, set_error=True,
                              error={'code': 'AGENT_EXECUTION_ERROR',
                                     'message': reason,
                                     'stage': models.PARSE_REQUEST})
        except (KeyError, RuntimeError):
            pass

    def stop(self):
        self._stop.set()
        try:
            self.q.put_nowait(None)
        except Exception:
            pass
        with self._pool_lock:
            if self._pool is not None:
                # 已在跑的分析任务允许跑完，新任务不再接收
                self._pool.shutdown(wait=False)

    def run(self):
        """本线程只负责串行执行清洗类任务，其余已在 submit 时派发。"""
        while not self._stop.is_set():
            task_id = self.q.get()
            if task_id is None:
                break
            try:
                self._execute(task_id)
            except Exception:  # 调度器自身绝不允许因单任务异常而退出
                traceback.print_exc()
            finally:
                self.q.task_done()

    def _task_type(self, task_id):
        rec = self.store.get(task_id)
        if rec is None:
            return 'cleaning'
        return rec.get('task_type') or rec.get('plan', {}).get('task_type',
                                                               'cleaning')

    # ------------------------------------------------------------------

    def _set(self, task_id, **kw):
        self.store.update(task_id, **kw)

    def _execute(self, task_id):
        rec = self.store.get(task_id)
        if rec is None:
            return
        plan = rec['plan']
        cfg = config.load_rules()
        stage = models.PARSE_REQUEST
        state = None
        try:
            self._set(task_id, status=models.RUNNING, stage=stage,
                      message=models.STAGE_MESSAGES[stage])

            # ---- 1. 清洗前评分（接口规范第 9 节）----
            stage = models.BEFORE_SCORE
            self._set(task_id, stage=stage,
                      message=models.STAGE_MESSAGES[stage])
            self.tool.quality_score_before(task_id, plan['data_version'],
                                           plan.get('score_config'))
            state = self.tool.read_state(task_id)
            self._require_state(state, ('before_metrics', 'before_scores'), stage)

            # ---- 2/3. 清洗 + 清洗后评分（第 10 / 11 节）----
            if plan['do_clean']:
                stage = models.CLEANING
                self._set(task_id, stage=stage,
                          message=models.STAGE_MESSAGES[stage])
                self.tool.clean_dataset(task_id, plan['data_version'],
                                        plan['rule_version'])
                state = self.tool.read_state(task_id)
                self._require_state(state, ('clean_statistics',), stage)

                stage = models.AFTER_SCORE
                self._set(task_id, stage=stage,
                          message=models.STAGE_MESSAGES[stage])
                # after 接口按第 11 节示例传清洗后版本
                self.tool.quality_score_after(task_id, cfg['output_version'],
                                              plan.get('score_config'))
                state = self.tool.read_state(task_id)
                self._require_state(state, ('after_metrics', 'after_scores'), stage)

            # ---- 4. 汇总与报告（第 13 / 14 节）----
            stage = models.GENERATE_REPORT
            self._set(task_id, stage=stage, message=models.STAGE_MESSAGES[stage])
            result = result_builder.build(task_id, state, cfg, plan['do_clean'])
            result['status'] = models.SUCCESS
            if plan.get('mode'):
                result['mode'] = plan['mode']
            trace = plan.get('agent_trace') or {}
            if isinstance(trace, dict) and trace.get('source') == 'llm_tool_calls':
                try:
                    from harness import usage as harness_usage
                    rec_u, summary_u = harness_usage.summarize_agent_trace(
                        trace, task_id, plan.get('mode') or 'STANDARD', 1)
                    result['usage'] = summary_u
                    result['usage_summary'] = summary_u
                    result['usage_requests'] = [{
                        'request_index': 1,
                        'request_id': rec_u.get('request_id'),
                        'timestamp': rec_u.get('timestamp'),
                        'input_tokens': rec_u.get('input_tokens'),
                        'output_tokens': rec_u.get('output_tokens'),
                        'total_tokens': rec_u.get('total_tokens'),
                        'total_tokens_source': rec_u.get('total_tokens_source'),
                        'usage_status': rec_u.get('usage_status'),
                        'missing_fields': rec_u.get('missing_fields') or [],
                        'model_id': rec_u.get('model_id'),
                        'response_model': rec_u.get('response_model'),
                    }]
                except Exception:
                    pass
            self._write_result_file(task_id, result)

            b_overall = (result['before_score'] or {}).get('overall')
            a_overall = (result.get('after_score') or {}).get('overall')
            msg = '任务执行完成'
            if b_overall is not None:
                msg += '（清洗前综合分 %.4f%s）' % (
                    b_overall,
                    '' if a_overall is None else ' → 清洗后 %.4f' % a_overall)
            self._set(task_id, status=models.SUCCESS, stage=models.COMPLETED,
                      message=msg, set_result=True, result=result,
                      set_error=True, error=None)

        except HadoopToolError as e:
            self._fail(task_id, stage, {'code': e.code, 'message': e.message,
                                        'stage': e.stage or stage,
                                        'detail': e.detail}, state, plan)
        except AgentError as e:
            self._fail(task_id, stage, e.to_dict(), state, plan)
        except Exception as e:
            self._fail(task_id, stage, {
                'code': 'AGENT_EXECUTION_ERROR',
                'message': 'Agent 执行失败: %s' % e,
                'stage': stage,
                'detail': traceback.format_exc()[-2000:],
            }, state, plan)

    # ------------------------------------------------------------------

    def _require_state(self, state, keys, stage):
        """
        状态文件校验：HTTP 响应成功但交接文件缺关键内容时，
        结果不可信，按接口规范第 2.2 节直接失败，不做任何补救。
        """
        if not state or any(k not in state or state[k] is None for k in keys):
            raise AgentError(
                stage, 'QUALITY_SCORE_ERROR',
                'Hadoop 阶段返回成功，但状态交接文件缺少 %s，结果不可信' % list(keys),
                '期望文件: reports/quality-report/<task_id>.json；'
                '实际内容键: %s' % (sorted(state.keys()) if state else '文件不存在'))

    def _fail(self, task_id, stage, err, state, plan):
        """失败落账：写错误 + 如实保留部分结果。"""
        partial = None
        if state and state.get('before_metrics'):
            try:
                cfg = config.load_rules()
                partial = result_builder.build(task_id, state, cfg,
                                               plan.get('do_clean', True))
                partial['status'] = models.FAILED
                partial['_note'] = ('部分结果：%s 环节失败，尚未执行的环节为 null。'
                                    % err.get('stage', stage))
                self._write_result_file(task_id, partial)
            except Exception:
                partial = None
        msg = '任务失败（环节 %s）：%s。%s' % (
            err.get('stage', stage), err.get('message', ''),
            explainer.FAILURE_GUIDANCE.get(err.get('code', ''), ''))
        try:
            self._set(task_id, status=models.FAILED, stage=err.get('stage', stage),
                      message=msg, set_error=True, error=err,
                      set_result=True, result=partial)
        except (KeyError, RuntimeError):
            pass  # 任务已被外部改写为终态时不覆盖

    def _write_result_file(self, task_id, result):
        import json
        p = os.path.join(self.results_dir, task_id + '.json')
        with open(p, 'w', encoding='utf-8') as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
