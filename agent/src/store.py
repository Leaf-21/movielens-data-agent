#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
任务状态存储与状态机管理

对应分工文档"状态管理"交付物。

设计：
  · 内存 dict + 线程锁：调度线程与 HTTP 线程并发读写。
  · 每次状态变更原子落盘到 agent/runtime/tasks/{task_id}.json
    （先写 .tmp 再 rename），保证崩溃后重启可恢复到最后一个状态。
  · 重启恢复：磁盘上仍处于 PENDING/RUNNING 的任务【不假装能继续】，
    一律改写为 FAILED（code=AGENT_EXECUTION_ERROR，说明中断环节）。
    依据接口规范第 2.2 节 —— 宁可如实报失败，不产生虚假进度。
  · 任务状态机的合法迁移集中在本模块校验（models.STATUSES/STAGES），
    调度层无法把任务跳到一个非法状态。

task_id 形如 task_20260926_0001（日期 + 当日序号），与成员A状态文件
reports/quality-report/{task_id}.json 使用同一标识，三个环节天然对齐。
"""

import datetime
import json
import os
import shutil
import threading
import time
import uuid

try:
    from models import (PENDING, RUNNING, SUCCESS, FAILED, is_terminal,
                        COMPLETED)
except ImportError:  # pragma: no cover
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from models import (PENDING, RUNNING, SUCCESS, FAILED, is_terminal,
                        COMPLETED)


def _atomic_write_json(path, obj):
    """原子写任务记录。

    两个坑（Windows 实测）：
      1. 固定用 `<path>.tmp` 时，API 线程与调度线程同时更新同一任务会互相
         截断同一个临时文件，后写者的 os.replace 可能拿到 WinError 5/32；
      2. 仓库放在 OneDrive 同步目录下，同步进程会短暂占用文件，
         os.replace 偶发 `[WinError 5] 拒绝访问`。
    所以每次用唯一临时文件名，并对 replace 做短暂重试。
    """
    tmp = '%s.tmp.%d.%s' % (path, os.getpid(), uuid.uuid4().hex[:8])
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
        last = None
        for attempt in range(8):
            try:
                os.replace(tmp, path)
                return
            except OSError as exc:
                last = exc
                if getattr(exc, 'winerror', None) not in (5, 32) and attempt < 4:
                    raise
                time.sleep(0.02 * (attempt + 1))
        # 极端情况下目标文件被长期占用：退回"先写临时文件再复制"，
        # 保证记录不丢（非原子，但内容完整）。
        shutil.copyfile(tmp, path)
        os.remove(tmp)
        if last is not None:
            return
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


class TaskStore(object):
    """线程安全的任务表；record 是普通 dict，字段见 create()。"""

    def __init__(self, tasks_dir, now_fn=None):
        self.tasks_dir = tasks_dir
        self._lock = threading.RLock()
        self._tasks = {}
        self._reserved = set()  # 已发放但未落账的 id，防止并发创建撞号
        self._now = now_fn or (lambda: datetime.datetime.now(datetime.timezone.utc))
        os.makedirs(tasks_dir, exist_ok=True)

    # ------------------------------------------------------------------
    # 启动恢复
    # ------------------------------------------------------------------

    def load(self):
        """加载历史任务记录；未完成任务如实标记为中断失败。"""
        recovered = 0
        with self._lock:
            for name in sorted(os.listdir(self.tasks_dir)):
                if not name.endswith('.json'):
                    continue
                p = os.path.join(self.tasks_dir, name)
                try:
                    with open(p, 'r', encoding='utf-8') as f:
                        rec = json.load(f)
                except (ValueError, OSError):
                    continue  # 损坏的记录不阻塞启动，也不计入可查任务
                if rec.get('status') in (PENDING, RUNNING):
                    stage = rec.get('stage') or '未知环节'
                    rec['status'] = FAILED
                    rec['message'] = ('任务失败：Agent 服务在 %s 环节运行期间被重启，'
                                      '该任务已中断，无法继续。请重新提交。' % stage)
                    rec['error'] = {
                        'code': 'AGENT_EXECUTION_ERROR',
                        'message': '服务重启导致任务中断',
                        'stage': stage,
                    }
                    _atomic_write_json(p, rec)
                    recovered += 1
                rec.setdefault('dialog', [])
                self._tasks[rec['task_id']] = rec
        return recovered

    # ------------------------------------------------------------------
    # 标识生成
    # ------------------------------------------------------------------

    def new_task_id(self):
        """task_YYYYMMDD_NNNN，当日序号递增。"""
        day = self._now().strftime('%Y%m%d')
        prefix = 'task_%s_' % day
        with self._lock:
            seq = 1 + sum(1 for t in self._tasks
                          if t.startswith(prefix))
            while (prefix + '%04d' % seq) in self._tasks or \
                    (prefix + '%04d' % seq) in self._reserved:
                seq += 1
            tid = prefix + '%04d' % seq
            self._reserved.add(tid)
            return tid

    # ------------------------------------------------------------------
    # CRUD
    # ------------------------------------------------------------------

    def create(self, task_id, prompt, plan, message='任务已创建，等待调度',
               task_type='cleaning'):
        rec = {
            'task_id': task_id,
            'task_type': task_type,
            'status': PENDING,
            'stage': None,
            'message': message,
            'prompt': prompt,
            'plan': plan,
            'error': None,
            'result': None,
            'dialog': [],
            'created_at': self._now().strftime('%Y-%m-%dT%H:%M:%SZ'),
            'updated_at': self._now().strftime('%Y-%m-%dT%H:%M:%SZ'),
        }
        with self._lock:
            if task_id in self._tasks:
                raise ValueError('task_id 已存在: %s' % task_id)
            self._reserved.discard(task_id)
            self._tasks[task_id] = rec
            self._persist(rec)
        return rec

    def _persist(self, rec):
        _atomic_write_json(os.path.join(self.tasks_dir, rec['task_id'] + '.json'), rec)

    def get(self, task_id):
        with self._lock:
            rec = self._tasks.get(task_id)
            return dict(rec) if rec else None

    def update(self, task_id, status=None, stage=None, message=None,
               error=None, result=None, set_error=False, set_result=False):
        """
        状态迁移入口。

        合法迁移：
          PENDING -> RUNNING / FAILED
          RUNNING -> RUNNING(换阶段) / SUCCESS / FAILED
          SUCCESS/FAILED 为终态，拒绝再改（防止结果被覆盖）。
        error/result 需显式 set_* 标志才能写入/清空 —— 因为 None 本身
        是合法取值（如成功任务 error=None），不能用"缺省即不动"表达。
        """
        with self._lock:
            rec = self._tasks.get(task_id)
            if rec is None:
                raise KeyError('任务不存在: %s' % task_id)
            if is_terminal(rec['status']):
                raise RuntimeError('任务 %s 已处于终态 %s，拒绝迁移' %
                                   (task_id, rec['status']))
            if status is not None:
                ok = {
                    PENDING: {RUNNING, FAILED},
                    RUNNING: {RUNNING, SUCCESS, FAILED},
                }[rec['status']]
                if status not in ok:
                    raise RuntimeError('非法状态迁移: %s -> %s' %
                                       (rec['status'], status))
                rec['status'] = status
            if stage is not None:
                rec['stage'] = stage
            if message is not None:
                rec['message'] = message
            if set_error:
                rec['error'] = error
            if set_result:
                rec['result'] = result
            rec['updated_at'] = self._now().strftime('%Y-%m-%dT%H:%M:%SZ')
            self._persist(rec)
            return dict(rec)

    def cancel(self, task_id, reason='任务已被用户终止'):

        """
        用户主动终止任务。

        状态语义：终止属于"未成功完成"，落为 FAILED 并带
        code=TASK_CANCELLED（与接口规范第 2.2 节"失败必须带登记码"一致）。
        只有 PENDING/RUNNING 可取消；终态任务返回 False，不改动记录。
        返回是否真的取消了。
        """
        with self._lock:
            rec = self._tasks.get(task_id)
            if rec is None:
                return False
            if is_terminal(rec['status']):
                return False
            rec['status'] = FAILED
            rec['stage'] = rec.get('stage')
            rec['message'] = reason
            rec['error'] = {'code': 'TASK_CANCELLED', 'message': reason,
                            'stage': rec.get('stage')}
            rec['updated_at'] = self._now().strftime('%Y-%m-%dT%H:%M:%SZ')
            self._persist(rec)
            return True

    def get_dialog(self, task_id):
        """返回某任务已持久化的对话（用户/助手轮次列表）。"""
        with self._lock:
            rec = self._tasks.get(task_id)
            if rec is None:
                return None
            return [dict(m) for m in (rec.get('dialog') or [])]

    def append_dialog(self, task_id, question, answer, source=None):
        """追加一轮对话并原子落盘；终态任务也允许保存对话。"""
        now = self._now().strftime('%Y-%m-%dT%H:%M:%SZ')
        with self._lock:
            rec = self._tasks.get(task_id)
            if rec is None:
                return None
            dialog = rec.setdefault('dialog', [])
            dialog.append({
                'role': 'user',
                'text': question,
                'source': None,
                'created_at': now,
            })
            dialog.append({
                'role': 'assistant',
                'text': answer,
                'source': source,
                'created_at': now,
            })
            rec['updated_at'] = now
            self._persist(rec)
            return [dict(m) for m in dialog]

    def list_summary(self):
        """
        供 GET /api/tasks 使用的轻量列表（不含 result 大对象）。

        `prompt` 只截取前 120 字符作为标题，避免把整段需求塞进列表；
        前端左侧栏用它显示"这个任务在干什么"。`error_code` 便于列表里
        直接标出失败原因，无需再逐个拉详情。
        """
        with self._lock:
            out = []
            for rec in sorted(self._tasks.values(),
                              key=lambda r: r['created_at']):
                prompt = rec.get('prompt') or ''
                prompt_full = prompt
                if len(prompt) > 120:
                    prompt = prompt[:120] + '…'
                err = rec.get('error') or {}
                row = {k: rec.get(k) for k in
                       ('task_id', 'task_type', 'status', 'stage', 'message',
                        'created_at', 'updated_at')}
                row['prompt'] = prompt
                # 列表标题仍用截断 prompt 保持紧凑；完整历史输入单独返回，
                # 供前端切回历史任务时在主区完整展示。
                row['prompt_full'] = prompt_full
                row['error_code'] = err.get('code') if isinstance(err, dict) else None
                plan = rec.get('plan') or {}
                if plan.get('mode'):
                    row['mode'] = plan.get('mode')
                if plan.get('analysis_engine'):
                    row['analysis_engine'] = plan.get('analysis_engine')
                # 轻量 Token 摘要：供前端右侧 Token 面板展示每个任务的真实消耗
                result = rec.get('result') or {}
                usage = result.get('usage') or result.get('usage_summary') or {}
                if isinstance(usage, dict) and usage:
                    row['usage'] = {
                        'input_tokens_total': usage.get('input_tokens_total'),
                        'output_tokens_total': usage.get('output_tokens_total'),
                        'total_tokens_total': usage.get('total_tokens_total'),
                        'model_request_count': usage.get('model_request_count'),
                        'tool_call_count': usage.get('tool_call_count'),
                        'usage_complete': usage.get('usage_complete'),
                        'tokens_status': usage.get('tokens_status'),
                    }
                rt = result.get('routing_trace') or {}
                rtu = rt.get('usage') if isinstance(rt, dict) else None
                if isinstance(rtu, dict) and rtu:
                    row['routing_usage'] = {
                        'input_tokens': rtu.get('prompt_tokens', rtu.get('input_tokens')),
                        'output_tokens': rtu.get('completion_tokens', rtu.get('output_tokens')),
                        'total_tokens': rtu.get('total_tokens'),
                        'model': rt.get('model'),
                    }
                out.append(row)
            return out

    def pending_ids(self):
        """队列快照：仍在排队的任务（PENDING），按创建顺序。"""
        with self._lock:
            return [r['task_id'] for r in
                    sorted(self._tasks.values(), key=lambda x: x['created_at'])
                    if r['status'] == PENDING]

    def queue_position(self, task_id):
        """任务在等待队列中的位置（1 起）；不在队列返回 None。"""
        ids = self.pending_ids()
        return ids.index(task_id) + 1 if task_id in ids else None
