# -*- coding: utf-8 -*-
"""链接分析接入测试（成员C）：注册表 → 路由计划 → runner payload → 子进程信封。

覆盖的是 Agent 侧的三段接缝，工具算法本身由 test_link_analysis.py 覆盖：
  1) analysis.json 登记后，registry 能解析出工具文件（真源一致）；
  2) router_v3 能产出 link_analysis 计划，并在目标/算法/版本上正确拒绝；
  3) analysis_runner.tool_payload + _run_tool_subprocess 能真正跑出信封，
     且信封通过 required_env_keys('link_analysis') 的校验。

注意：生产路径由工具自己调用成员B 的投影构建器（需要 hadoop/output/clean）；
本机没有清洗快照，因此第 3 段用 tests/fixtures 的开发小图代替投影文件，
这**只是开发/CI 的替代输入**，不改变工具本身的契约。
"""

import json
import os
import sys
import unittest

import _paths

_LINK_DIR = os.path.join(_paths.AGENT_TOOLS, 'link_analysis')
if _LINK_DIR not in sys.path:
    sys.path.insert(0, _LINK_DIR)

import analysis_runner                                     # noqa: E402
import config                                              # noqa: E402
import registry                                            # noqa: E402
import router_v3                                           # noqa: E402
from common import AnalysisError                           # noqa: E402

FIXTURE = os.path.join(_paths.REPO_DIR, 'tests', 'fixtures',
                       'link_analysis_dev', 'dev-graph-v0.json')
DEV_GRAPH_VERSION = 'dev-fixture-v0'


def _code(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except AnalysisError as e:
        return e.code
    raise AssertionError('预期抛出 AnalysisError，实际成功返回')


class TestRegistry(unittest.TestCase):

    def test_algorithms_registered(self):
        acfg = config.load_analysis()
        self.assertEqual(registry.algorithm_names('link_analysis', acfg),
                         ['pagerank', 'random_walk'])
        self.assertEqual(registry.tool_name('link_analysis', 'pagerank'),
                         'link_analysis_pagerank')
        self.assertEqual(registry.tool_name('link_analysis', 'random_walk'),
                         'link_analysis_random_walk')

    def test_module_file_resolves(self):
        for algo in ('pagerank', 'random_walk'):
            entry = registry.require('link_analysis', algo)
            path = registry.module_file(entry)
            self.assertTrue(os.path.isfile(path), path)

    def test_entry_has_timeout_and_source(self):
        entry = registry.require('link_analysis', 'pagerank')
        self.assertEqual(entry['entry'], 'run')
        self.assertGreater(entry['timeout_s'], 0)
        # 依据必须是论文页码，不能是“待核对”之类的占位
        self.assertIn('Brin & Page', entry['algorithm_source'])
        self.assertNotIn('待核对', entry['algorithm_source'])
        rw = registry.require('link_analysis', 'random_walk')
        self.assertIn('Tong', rw['algorithm_source'])


class TestRoute(unittest.TestCase):

    def test_default_runs_both_for_comparison(self):
        plan = router_v3.route('link-analysis', {'target_movie_id': 1, 'top_k': 3})
        self.assertEqual(plan['task_type'], 'link_analysis')
        self.assertEqual(plan['algorithms'], ['pagerank', 'random_walk'])
        # top_k 是公共参数：两个算法都要收到
        for a in plan['algorithms']:
            self.assertEqual(plan['parameters_by_algorithm'][a]['top_k'], 3)
        self.assertEqual(plan['target_movie_id'], 1)

    def test_pagerank_without_target_is_legal(self):
        plan = router_v3.route('link-analysis', {'algorithm': 'pagerank'})
        self.assertEqual(plan['algorithms'], ['pagerank'])
        self.assertIsNone(plan['target_movie_id'])

    def test_random_walk_requires_one_seed(self):
        self.assertEqual(_code(router_v3.route, 'link-analysis',
                               {'algorithm': 'random_walk'}),
                         'INVALID_REQUEST')

    def test_two_seeds_rejected(self):
        self.assertEqual(_code(router_v3.route, 'link-analysis',
                               {'algorithm': 'random_walk',
                                'target_movie_id': 1, 'topic': 'Action'}),
                         'INVALID_REQUEST')

    def test_unknown_algorithm(self):
        self.assertEqual(_code(router_v3.route, 'link-analysis',
                               {'algorithm': 'hits'}),
                         'MODEL_NOT_FOUND')

    def test_bad_param(self):
        self.assertEqual(_code(router_v3.route, 'link-analysis',
                               {'algorithm': 'pagerank',
                                'parameters': {'damping': 2.0}}),
                         'INVALID_PARAMETER')

    def test_bad_top_k(self):
        self.assertEqual(_code(router_v3.route, 'link-analysis',
                               {'algorithm': 'pagerank', 'top_k': 0}),
                         'INVALID_PARAMETER')

    def test_topic_must_be_string(self):
        self.assertEqual(_code(router_v3.route, 'link-analysis',
                               {'algorithm': 'random_walk', 'topic': 123}),
                         'INVALID_PARAMETER')

    def test_graph_version_mismatch_at_creation(self):
        self.assertEqual(_code(router_v3.route, 'link-analysis',
                               {'algorithm': 'pagerank',
                                'graph_version': 'graph-v999'}),
                         'VERSION_MISMATCH')

    def test_notes_kept(self):
        plan = router_v3.route('link-analysis', {'target_movie_id': 1})
        self.assertTrue(any('未指定算法' in n for n in plan['notes']))


class TestRunnerPayload(unittest.TestCase):

    def setUp(self):
        self.plan = router_v3.route('link-analysis',
                                    {'target_movie_id': 1, 'top_k': 4,
                                     'algorithm': 'random_walk'})

    def test_payload_shape(self):
        payload = analysis_runner.tool_payload('link_analysis', self.plan,
                                               'random_walk')
        self.assertEqual(payload['target_movie_id'], 1)
        self.assertEqual(payload['parameters']['top_k'], 4)
        self.assertEqual(payload['data_version'],
                         config.load_analysis()['input']['data_version'])
        # 不再要求迭代二的 user_ids / profile_version
        self.assertNotIn('user_ids', payload)

    def test_required_env_keys(self):
        keys = analysis_runner.required_env_keys('link_analysis')
        for k in ('ranking', 'score_semantics', 'graph_version',
                  'projection_version', 'resource_usage', 'metrics'):
            self.assertIn(k, keys)

    def test_subprocess_envelope_accepted(self):
        """真正走一遍 runner 的子进程调用（开发小图作为投影输入）。"""
        payload = analysis_runner.tool_payload('link_analysis', self.plan,
                                               'random_walk')
        payload['projection_path'] = FIXTURE
        payload['graph_version'] = DEV_GRAPH_VERSION
        entry = registry.require('link_analysis', 'random_walk')
        log_lines = []
        try:
            env = analysis_runner._run_tool_subprocess(
                entry, 'random_walk', 'T-test-link', payload, log_lines,
                category='link_analysis')
        finally:
            analysis_runner._active_procs.pop('T-test-link', None)
        self.assertEqual(env['algorithm'], 'random_walk')
        self.assertEqual(env['graph_version'], DEV_GRAPH_VERSION)
        self.assertTrue(env['ranking'])
        self.assertIn('不代表电影质量', env['score_semantics'])
        self.assertTrue(log_lines and '成功' in log_lines[-1])
        # runner 会附加执行信息，便于结果页显示耗时/方式
        self.assertEqual(env['_execution']['mode'], 'subprocess')

    def test_subprocess_semantic_error_propagates(self):
        payload = analysis_runner.tool_payload('link_analysis', self.plan,
                                               'random_walk')
        payload['projection_path'] = FIXTURE
        payload['graph_version'] = DEV_GRAPH_VERSION
        payload['target_movie_id'] = 999999
        entry = registry.require('link_analysis', 'random_walk')
        try:
            with self.assertRaises(AnalysisError) as cm:
                analysis_runner._run_tool_subprocess(
                    entry, 'random_walk', 'T-test-link2', payload, [],
                    category='link_analysis')
        finally:
            analysis_runner._active_procs.pop('T-test-link2', None)
        self.assertEqual(cm.exception.code, 'UNKNOWN_MOVIE')


class TestToolPayloadAcrossCategories(unittest.TestCase):
    """回归：2026-12-01 实测 graph_mining 任务在 COMMUNITY_DETECTION 阶段失败。

    原因：tool_payload 旧实现无条件读取 plan['user_ids'] /
    plan['profile_version']，而迭代三的 graph_mining 计划没有这两个键
    -> KeyError -> INTERNAL_ERROR。修复后只透传计划里真实存在的键。
    """

    def setUp(self):
        self.acfg = config.load_analysis()

    def test_graph_mining_payload_does_not_require_user_ids(self):
        plan = router_v3.plan_graph_mining(
            {'data_version': self.acfg['input']['data_version']},
            self.acfg, [])
        payload = analysis_runner.tool_payload('graph_mining', plan, 'louvain')
        self.assertNotIn('user_ids', payload)
        self.assertNotIn('profile_version', payload)
        self.assertIn('parameters', payload)
        self.assertEqual(payload['data_version'],
                         self.acfg['input']['data_version'])

    def test_blank_strings_are_treated_as_absent(self):
        """前端表单把未填字段提交成空串，不能被当成有效值。"""
        payload = {
            'query': '用 PageRank 找与电影 1 最相关的电影',
            'data_version': self.acfg['input']['data_version'],
            'profile_version': '',
            'user_ids': '',
            'parameters': {'top_k': 5},
            'graph_version': '',
            'target_movie_id': 1,
            'top_k': 5,
            'topic': '',
        }
        plan = router_v3.route('link-analysis', payload)
        self.assertEqual(plan['algorithms'], ['pagerank', 'random_walk'])
        # 空串被收敛为 None 后，graph_version 回落到登记值
        self.assertEqual(plan['graph_version'],
                         self.acfg['graph']['graph_version'])
        self.assertIsNone(plan['target_user_id'])
        self.assertIsNone(plan['topic'])

    def test_pending_category_is_not_dispatched(self):
        """未接入的类别要返回 _pending，供 API 层在建档前拒绝。"""
        acfg = self.acfg
        plan = router_v3.plan_not_implemented('recommendation', acfg, [])
        self.assertTrue(plan.get('_pending'))
        self.assertEqual(plan['algorithms'], ['kgat', 'wide_deep'])

    def test_link_analysis_payload_keeps_target_and_graph_version(self):
        plan = router_v3.plan_link_analysis(
            {'target_movie_id': 1, 'top_k': 5}, self.acfg, [])
        payload = analysis_runner.tool_payload('link_analysis', plan, 'pagerank')
        self.assertEqual(payload['target_movie_id'], 1)
        self.assertEqual(payload['parameters']['top_k'], 5)
        self.assertEqual(payload['graph_version'],
                         self.acfg['graph']['graph_version'])
        self.assertNotIn('user_ids', payload)


if __name__ == '__main__':
    unittest.main()
