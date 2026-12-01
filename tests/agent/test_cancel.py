# -*- coding: utf-8 -*-
"""任务终止（cancel）测试：协作式取消 + 状态落账。

不访问网络：用桩 store / 桩子进程验证取消语义。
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

import analysis_runner as AR          # noqa: E402
import models                         # noqa: E402
from errors import TASK_CANCELLED     # noqa: E402


class _FakeStore(object):
    def __init__(self):
        self.recs = {}
        self._l = threading.RLock()

    def create(self, tid, **kw):
        self.recs[tid] = dict({'task_id': tid, 'status': 'PENDING'}, **kw)

    def get(self, tid):
        with self._l:
            r = self.recs.get(tid)
            return dict(r) if r else None

    def update(self, tid, **kw):
        with self._l:
            self.recs[tid].update(kw)
            return dict(self.recs[tid])


class TestCancelPrimitives(unittest.TestCase):

    def setUp(self):
        self.tid = 'task_cancel_test_%d' % int(time.time() * 1000)
        AR.clear_cancel(self.tid)

    def tearDown(self):
        AR.clear_cancel(self.tid)

    def test_initially_not_cancelled(self):
        self.assertFalse(AR.is_cancelled(self.tid))

    def test_cancel_sets_flag(self):
        AR.cancel_task(self.tid)
        self.assertTrue(AR.is_cancelled(self.tid))

    def test_check_cancel_raises(self):
        AR.cancel_task(self.tid)
        with self.assertRaises(AR.TaskCancelled):
            AR._check_cancel(self.tid)

    def test_clear_resets(self):
        AR.cancel_task(self.tid)
        AR.clear_cancel(self.tid)
        self.assertFalse(AR.is_cancelled(self.tid))

    def test_cancel_kills_running_subprocess(self):
        """真正终止：杀掉正在跑的子进程。"""
        proc = __import__('subprocess').Popen(
            [sys.executable, '-c', 'import time; time.sleep(60)'])
        AR._register_proc(self.tid, proc)
        try:
            AR.cancel_task(self.tid)
            deadline = time.time() + 3
            while time.time() < deadline and proc.poll() is None:
                time.sleep(0.02)
            self.assertIsNotNone(proc.poll(), '子进程未被终止')
            # 退出码的符号取决于平台：
            #   POSIX  —— terminate() 发 SIGTERM，Python 记录 returncode = -15
            #   Windows —— TerminateProcess() 无信号概念，Python 记录
            #              returncode = 1（本仓库测试在 WSL 共享路径下由
            #              Windows python.exe 执行，实测即为 1）
            # 语义断言保持一致：子进程必须被本进程外的方式终止，而不是自然退出（0）。
            if os.name == 'nt':
                self.assertEqual(proc.returncode, 1,
                                 '子进程应被 TerminateProcess 终止（退出码 1）')
            else:
                self.assertLess(proc.returncode, 0, '子进程应被信号终止')
        finally:
            if proc.poll() is None:
                proc.kill()
            AR._unregister_proc(self.tid, proc)


class TestCancelState(unittest.TestCase):
    """store.cancel 落账为 FAILED/TASK_CANCELLED。"""

    def setUp(self):
        from store import TaskStore
        import tempfile
        self.dir = tempfile.TemporaryDirectory()
        self.store = TaskStore(self.dir.name)

    def tearDown(self):
        self.dir.cleanup()

    def test_cancel_pending_task(self):
        self.store.create('t1', 'x', {'task_type': 'cleaning'})
        ok = self.store.cancel('t1', '任务已被用户终止')
        self.assertTrue(ok)
        rec = self.store.get('t1')
        self.assertEqual(rec['status'], models.FAILED)
        self.assertEqual(rec['error']['code'], TASK_CANCELLED)

    def test_cancel_terminal_task_returns_false(self):
        self.store.create('t2', 'x', {'task_type': 'cleaning'})
        self.store.update('t2', status=models.RUNNING)
        self.store.update('t2', status=models.SUCCESS)
        self.assertFalse(self.store.cancel('t2'))

    def test_cancel_nonexistent(self):
        self.assertFalse(self.store.cancel('nope'))


if __name__ == '__main__':
    unittest.main()

