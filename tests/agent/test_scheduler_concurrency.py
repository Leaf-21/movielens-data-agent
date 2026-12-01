# -*- coding: utf-8 -*-
"""调度器并发测试（成员B）：双通道分流与并行执行。

背景：清洗任务的产物写进**全局共享**的 work_dir/clean，
并行会互相覆盖，因此必须串行；分析任务的工作目录按 task_id 隔离，
可以真正并行。本文件锁住这条设计约束，避免以后被"顺手改成全并行"。

不访问网络：用桩任务替换执行体，只验证调度行为。
"""

import os
import sys
import threading
import time
import unittest

import _paths  # noqa: F401

_SRC = os.path.join(_paths.AGENT_SRC)
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import scheduler as sched_mod            # noqa: E402


class _FakeStore(object):
    """最小 store：只支持调度器用到的 get/update/list。"""

    def __init__(self, records):
        self._r = dict(records)
        self._lock = threading.RLock()

    def get(self, task_id):
        with self._lock:
            return dict(self._r.get(task_id) or {}) or None

    def update(self, task_id, **kw):
        with self._lock:
            if task_id not in self._r:
                raise KeyError(task_id)
            self._r[task_id].update(kw)
            return dict(self._r[task_id])


class TestChannelRouting(unittest.TestCase):
    """submit 必须按任务类型分流：cleaning 进串行队列，其余进并发池。"""

    def _mk(self, types):
        recs = {tid: {'task_id': tid, 'task_type': t, 'status': 'PENDING'}
                for tid, t in types.items()}
        store = _FakeStore(recs)
        s = sched_mod.PipelineScheduler(store, tool=None, max_workers=4)
        return s, store

    def test_cleaning_goes_to_serial_queue(self):
        """cleaning 必须进串行队列（不启动线程，只验证分流结果）。"""
        s, _ = self._mk({'t1': 'cleaning'})
        s.submit('t1')
        self.assertEqual(s.q.qsize(), 1,
                         'cleaning 任务应进入串行队列')
        self.assertEqual(s.running_ids(), [],
                         'cleaning 任务不应进入并发池')

    def test_analysis_not_in_serial_queue(self):
        """分析任务不得进串行队列，必须交给并发池。"""
        s, store = self._mk({'t2': 'clustering'})
        # 用桩替换执行体：本测试只关心"是否进串行队列"，
        # 不该真的去跑分析任务（假 store 没有 plan，会抛 KeyError 污染输出）。
        orig = sched_mod.analysis_runner.run_task
        sched_mod.analysis_runner.run_task = (
            lambda st, tid, rd: st.update(tid, status='SUCCESS'))
        try:
            s.submit('t2')
            self.assertEqual(s.q.qsize(), 0,
                             'analysis 任务不应进入串行队列')
        finally:
            s.stop()
            sched_mod.analysis_runner.run_task = orig

    def test_default_max_workers(self):
        s, _ = self._mk({})
        self.assertEqual(s.max_workers, sched_mod.DEFAULT_MAX_WORKERS)
        self.assertGreaterEqual(s.max_workers, 1)


class TestParallelExecution(unittest.TestCase):
    """分析任务必须能真正并行（同时处于执行中）。"""

    def test_three_analysis_run_concurrently(self):
        # 用桩执行体记录并发峰值
        active = {'now': 0, 'peak': 0}
        lock = threading.Lock()
        done = threading.Event()
        results = []

        def fake_run(store, task_id, results_dir):
            with lock:
                active['now'] += 1
                active['peak'] = max(active['peak'], active['now'])
            try:
                time.sleep(0.35)          # 足够三个线程重叠
            finally:
                with lock:
                    active['now'] -= 1
                    results.append(task_id)
                    if len(results) == 3:
                        done.set()
            store.update(task_id, status='SUCCESS')

        recs = {t: {'task_id': t, 'task_type': 'clustering', 'status': 'PENDING'}
                for t in ('a', 'b', 'c')}
        store = _FakeStore(recs)
        s = sched_mod.PipelineScheduler(store, tool=None, max_workers=4)

        orig = sched_mod.analysis_runner.run_task
        sched_mod.analysis_runner.run_task = fake_run
        try:
            for t in recs:
                s.submit(t)
            self.assertTrue(done.wait(6), '三个分析任务未在预期时间内完成')
            # 并发峰值必须 > 1，否则说明还是串行
            self.assertGreaterEqual(active['peak'], 2,
                                    '分析任务没有并行执行（峰值仅 %d）'
                                    % active['peak'])
        finally:
            sched_mod.analysis_runner.run_task = orig
            s.stop()

    def test_serial_channel_stays_serial(self):
        """两个 cleaning 任务必须先后执行，不能重叠。"""
        active = {'now': 0, 'peak': 0}
        lock = threading.Lock()

        # 只统计本测试实例产生的事件：按 id 过滤，避免与其它测试的
        # PipelineScheduler 实例互相污染计数（此前踩过）。
        def fake_exec(self, task_id):
            if task_id not in ('c1', 'c2'):
                return orig_exec(self, task_id)
            with lock:
                active['now'] += 1
                active['peak'] = max(active['peak'], active['now'])
            try:
                time.sleep(0.2)
            finally:
                with lock:
                    active['now'] -= 1
            self.store.update(task_id, status='SUCCESS')

        recs = {t: {'task_id': t, 'task_type': 'cleaning', 'status': 'PENDING',
                    'plan': {}}
                for t in ('c1', 'c2')}
        store = _FakeStore(recs)
        s = sched_mod.PipelineScheduler(store, tool=None, max_workers=4)

        orig_exec = sched_mod.PipelineScheduler._execute
        sched_mod.PipelineScheduler._execute = fake_exec
        try:
            s.start()
            for t in recs:
                s.submit(t)
            deadline = time.time() + 6
            while time.time() < deadline:
                if all(store.get(t)['status'] == 'SUCCESS' for t in recs):
                    break
                time.sleep(0.05)
            self.assertEqual(active['peak'], 1,
                             'cleaning 任务出现并行（峰值 %d），会写乱共享工作目录'
                             % active['peak'])
        finally:
            s.stop()
            sched_mod.PipelineScheduler._execute = orig_exec


class TestRunningObservability(unittest.TestCase):
    """running_ids 供 /health 与前端观测并行度。"""

    def test_running_ids_tracks_lifecycle(self):
        started = threading.Event()
        release = threading.Event()

        def fake_run(store, task_id, results_dir):
            started.set()
            release.wait(3)
            store.update(task_id, status='SUCCESS')

        store = _FakeStore({'x': {'task_id': 'x', 'task_type': 'clustering',
                                  'status': 'PENDING'}})
        s = sched_mod.PipelineScheduler(store, tool=None, max_workers=2)
        orig = sched_mod.analysis_runner.run_task
        sched_mod.analysis_runner.run_task = fake_run
        try:
            s.submit('x')
            self.assertTrue(started.wait(3))
            self.assertIn('x', s.running_ids())
            release.set()
            deadline = time.time() + 3
            while time.time() < deadline and s.running_ids():
                time.sleep(0.02)
            self.assertEqual(s.running_ids(), [])
        finally:
            sched_mod.analysis_runner.run_task = orig
            s.stop()


if __name__ == '__main__':
    unittest.main()
