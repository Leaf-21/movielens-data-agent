# -*- coding: utf-8 -*-
"""多轮对话测试：同一任务内的上下文传递与截断。

关注两点：
  1. history 真的被拼进提示（否则"那第二个呢"无法理解）；
  2. history 只取最近若干轮，且**不改变证据约束** ——
     数字仍只能来自 result JSON，历史不能成为新的数字来源。
"""

import os
import sys
import unittest
from unittest import mock

import _paths  # noqa: F401

_SRC = _paths.AGENT_SRC
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)


class _Env(object):
    """把凭据清空后注入一个可用配置，避免本机 .env 干扰。"""

    def _enable(self, llm):
        ctx = mock.patch.dict(os.environ, {
            'ML_LLM_PROVIDER': 'openai',
            'ML_LLM_API_KEY': 'k-1234567890',
            'ML_LLM_MODEL': 'test-model',
        }, clear=False)
        ctx.start()
        self.addCleanup(ctx.stop)
        for k in ('ML_LLM_DISABLE',):
            os.environ.pop(k, None)


class TestHistoryInPrompt(_Env, unittest.TestCase):

    def setUp(self):
        import llm
        self.llm = llm

    def test_history_included_in_user_message(self):
        self._enable(self.llm)
        captured = {}

        def fake_call(system, user, **kw):
            captured['user'] = user
            return 'ok'

        with mock.patch.object(self.llm, '_call', side_effect=fake_call):
            self.llm.answer_question(
                '那第二个呢？', {'groups': [1, 2]},
                history=[{'role': 'user', 'text': '分成几个群体？'},
                         {'role': 'assistant', 'text': '分成 3 个群体。'}])
        user = captured.get('user') or ''
        self.assertIn('分成几个群体？', user, '历史提问应出现在提示中')
        self.assertIn('分成 3 个群体', user, '历史回答应出现在提示中')
        self.assertIn('那第二个呢？', user, '当前问题必须在')

    def test_history_capped(self):
        """超过上限时只保留最近若干轮。"""
        self._enable(self.llm)
        captured = {}

        def fake_call(system, user, **kw):
            captured['user'] = user
            return 'ok'

        many = [{'role': 'user', 'text': 'Q%d' % i} for i in range(30)]
        with mock.patch.object(self.llm, '_call', side_effect=fake_call):
            self.llm.answer_question('现在的问题', {}, history=many)
        user = captured.get('user') or ''
        self.assertIn('Q29', user, '最近的应保留')
        self.assertNotIn('Q0', user, '最早的应被截断')
        self.assertLessEqual(
            user.count('Q'), self.llm.MAX_HISTORY_TURNS + 1,
            '保留条数不应超过上限')

    def test_no_history_still_works(self):
        """不传历史时行为与单轮一致。"""
        self._enable(self.llm)
        captured = {}

        def fake_call(system, user, **kw):
            captured['user'] = user
            return 'ok'

        with mock.patch.object(self.llm, '_call', side_effect=fake_call):
            self.llm.answer_question('简单问题', {'a': 1})
        user = captured.get('user') or ''
        self.assertIn('简单问题', user)
        self.assertNotIn('此前的对话', user, '无历史时不应出现历史段')

    def test_evidence_still_present_with_history(self):
        """带了历史也必须保留证据段 —— 数字只能来自证据。"""
        self._enable(self.llm)
        captured = {}

        def fake_call(system, user, **kw):
            captured['user'] = user
            return 'ok'

        with mock.patch.object(self.llm, '_call', side_effect=fake_call):
            self.llm.answer_question(
                '追问', {'before_score': {'overall': 0.8123}},
                history=[{'role': 'user', 'text': '之前的问题'}])
        user = captured.get('user') or ''
        self.assertIn('任务结果 JSON', user, '证据段必须存在')
        self.assertIn('0.8123', user, '真实数值应在证据里')

    def test_empty_history_entries_ignored(self):
        self._enable(self.llm)
        captured = {}

        def fake_call(system, user, **kw):
            captured['user'] = user
            return 'ok'

        with mock.patch.object(self.llm, '_call', side_effect=fake_call):
            self.llm.answer_question(
                'q', {}, history=[{'role': 'user', 'text': ''},
                                  {'role': 'user'},
                                  'not-a-dict'])
        user = captured.get('user') or ''
        self.assertNotIn('此前的对话', user, '空历史不应产生历史段')


class TestExplainerPassesHistory(unittest.TestCase):

    def test_answer_forwards_history(self):
        import explainer
        rec = {'status': 'SUCCESS', 'task_type': 'cleaning',
               'plan': {'do_clean': True}, 'result': {}}
        hist = [{'role': 'user', 'text': '前一个问题'}]
        with mock.patch.object(explainer.llm, 'enabled', return_value=True):
            with mock.patch.object(explainer, 'build_evidence', return_value={}):
                with mock.patch.object(explainer.llm, 'answer_question',
                                       return_value='答案') as m:
                    text, source = explainer.answer(rec, '问题', history=hist)
        self.assertEqual(text, '答案')
        self.assertEqual(source, 'llm')
        _, kwargs = m.call_args
        self.assertEqual(kwargs.get('history'), hist,
                         'history 必须透传给 llm.answer_question')


if __name__ == '__main__':
    unittest.main()
