# -*- coding: utf-8 -*-
"""需求解析单测：自然语言统一由大模型解析（无关键词规则）。"""

import unittest
from unittest import mock

import _paths  # noqa: F401
import llm  # noqa: E402
import parser as req_parser  # noqa: E402
from common import AnalysisError  # noqa: E402


def _verdict(**kw):
    base = {'do_clean': True, 'focus_dimensions': [],
            'data_version': None, 'rule_version': None,
            'confidence': 'high'}
    base.update(kw)
    return base


class TestBuildPlan(unittest.TestCase):

    def test_llm_full_pipeline(self):
        with mock.patch.object(llm, 'classify_intent',
                               return_value=_verdict(do_clean=True)):
            plan = req_parser.build_plan(
                '请使用默认规则清洗 MovieLens 1M，评估清洗前后的五个数据质量维度。',
                'movielens-1m-v2', 'rule-v2')
        self.assertTrue(plan['do_clean'])
        self.assertEqual(plan['clean_intent_source'], 'llm')
        self.assertTrue(plan['llm_used'])
        self.assertEqual(plan['data_version'], 'movielens-1m-v2')
        self.assertEqual(plan['rule_version'], 'rule-v2')

    def test_llm_evaluate_only(self):
        with mock.patch.object(llm, 'classify_intent',
                               return_value=_verdict(do_clean=False)):
            plan = req_parser.build_plan('只评估数据质量，不清洗',
                                         'movielens-1m-v2', 'rule-v2')
        self.assertFalse(plan['do_clean'])
        self.assertEqual(plan['clean_intent_source'], 'llm')

    def test_llm_unavailable_returns_error_not_default(self):
        with mock.patch.object(llm, 'classify_intent', return_value=None), \
                mock.patch.object(llm, 'diagnose',
                                  return_value={'reason': '未配置任何凭据'}):
            with self.assertRaises(AnalysisError) as cm:
                req_parser.build_plan('帮我处理一下这批 MovieLens 数据',
                                      'movielens-1m-v2', 'rule-v2')
        self.assertEqual(cm.exception.code, 'LLM_UNAVAILABLE')
        self.assertIn('未配置任何凭据', cm.exception.message)

    def test_focus_dimensions_are_filtered_and_ordered(self):
        with mock.patch.object(
                llm, 'classify_intent',
                return_value=_verdict(focus_dimensions=[
                    'unique', 'bogus', 'complete', 'accurate'])):
            plan = req_parser.build_plan(
                '重点看完整性和重复问题', 'movielens-1m-v2', 'rule-v2')
        self.assertEqual(plan['focus_dimensions'],
                         ['accurate', 'complete', 'unique'])
        self.assertTrue(any('用户关注维度' in n for n in plan['notes']))

    def test_versions_from_prompt_recorded_but_request_wins(self):
        with mock.patch.object(
                llm, 'classify_intent',
                return_value=_verdict(data_version='movielens-1m-v2',
                                      rule_version='rule-v3')):
            plan = req_parser.build_plan(
                '用 rule-v3 清洗 movielens-1m-v2', 'movielens-1m-v2', 'rule-v2')
        self.assertEqual(plan['rule_version'], 'rule-v2')  # 请求字段优先
        self.assertTrue(any('rule-v3' in n for n in plan['notes']))

    def test_score_config_passthrough(self):
        sc = {'accurate': True, 'complete': True, 'unique': True,
              'up_to_date': True, 'consistent': True}
        with mock.patch.object(llm, 'classify_intent',
                               return_value=_verdict(do_clean=True)):
            plan = req_parser.build_plan('清洗', 'movielens-1m-v2',
                                         'rule-v2', sc)
        self.assertEqual(plan['score_config'], sc)


if __name__ == '__main__':
    unittest.main()
