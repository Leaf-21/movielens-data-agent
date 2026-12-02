# -*- coding: utf-8 -*-
"""迭代三图挖掘测试（成员B）：投影、两种社区发现算法、结果信封。

不依赖真实知识图谱的部分（可离线跑）：投影定义与参数校验、算法正确性
（用合成小图）、信封契约、版本派生、图谱未就绪的错误映射。

依赖知识图谱的部分（@skipUnless）：真实投影、KG 来源字段与社区数量级。
"""

import json
import os
import sys
import unittest

import _paths  # noqa: F401

_GM = os.path.join(_paths.AGENT_TOOLS, 'graph_mining')
if _GM not in sys.path:
    sys.path.insert(0, _GM)

import config                                     # noqa: E402
import gm_common as G                             # noqa: E402
import projection as proj_mod                     # noqa: E402
import louvain_tool                               # noqa: E402
import lpa_tool                                   # noqa: E402
import result as R                                # noqa: E402
from common import AnalysisError                  # noqa: E402

_HAS_SNAPSHOT = os.path.exists(os.path.join(
    config.resolve_repo_path(config.load_analysis()['input']['clean_dir']),
    'ratings.dat'))

_GRAPH_CFG = config.load_analysis().get('graph') or {}
_KG_ROOT = os.path.join(
    config.resolve_repo_path(_GRAPH_CFG.get('graphs_dir') or 'data/graphs'),
    _GRAPH_CFG.get('graph_version') or '')
_HAS_KG = all(os.path.exists(os.path.join(_KG_ROOT, n))
              for n in ('manifest.json', 'nodes.jsonl', 'edges.jsonl'))


def _synthetic_proj():
    """两个明显分离的三角 + 一个桥边。用于验证算法能找出正确划分。"""
    # 三角 A: 1-2-3；三角 B: 4-5-6；桥: 3-4（弱权重）
    adj = {1: {2: 5.0, 3: 5.0},
           2: {1: 5.0, 3: 5.0},
           3: {1: 5.0, 2: 5.0, 4: 1.0},
           4: {5: 5.0, 6: 5.0, 3: 1.0},
           5: {4: 5.0, 6: 5.0},
           6: {4: 5.0, 5: 5.0}}
    nodes = sorted(adj)
    edges, weights = [], []
    for u in nodes:
        for v, w in adj[u].items():
            if u < v:
                edges.append((u, v)); weights.append(w)
    return {'adjacency': adj, 'nodes': nodes, 'edges': edges, 'weights': weights,
            'titles': {n: 'Movie %d' % n for n in nodes},
            'genres': {n: ['Drama'] for n in nodes},
            'spec': {'node_type': 'Movie'},
            'stats': G.graph_stats(nodes, edges, weights),
            'source_stats': {'input_fingerprint': 'synthetic',
                             'T1_epoch': 0},
            'graph_version': 'graph-test', 'projection_version': 'mp-test',
            'limitations': []}


class TestProjectionParams(unittest.TestCase):

    def test_default_params_valid(self):
        self.assertEqual(proj_mod.validate_params({}), {})

    def test_unknown_param_rejected(self):
        with self.assertRaises(AnalysisError) as cm:
            proj_mod.validate_params({'bogus': 1})
        self.assertEqual(cm.exception.code, 'INVALID_PARAMETER')
        self.assertIn('allowed', cm.exception.details)

    def test_out_of_range_rejected(self):
        with self.assertRaises(AnalysisError) as cm:
            proj_mod.validate_params({'min_shared_users': 999})
        self.assertEqual(cm.exception.code, 'INVALID_PARAMETER')

    def test_non_integer_rejected(self):
        with self.assertRaises(AnalysisError):
            proj_mod.validate_params({'min_rating': 'high'})

    def test_graph_not_ready_is_analysis_error(self):
        """图谱前置校验失败必须转成统一错误码，不能静默降级成空图。"""
        acfg = json.loads(json.dumps(config.load_analysis()))
        acfg['graph']['status_file'] = '.test-tmp/no-such-status.json'
        with self.assertRaises(AnalysisError) as cm:
            proj_mod.build_projection(acfg=acfg)
        self.assertEqual(cm.exception.code, 'GRAPH_NOT_READY')

    def test_projection_version_is_deterministic(self):
        spec = {'a': 1, 'b': 2}
        v1 = G.projection_version_of('k', 'graph-v1', spec)
        v2 = G.projection_version_of('k', 'graph-v1', spec)
        v3 = G.projection_version_of('k', 'graph-v1', {'a': 1, 'b': 3})
        self.assertEqual(v1, v2)
        self.assertNotEqual(v1, v3)       # 定义变了版本必变
        self.assertTrue(v1.startswith('mp-'))


class TestTimeBoundary(unittest.TestCase):

    def test_reads_from_rules_not_hardcoded(self):
        tb = G.time_bounds()
        rcfg = config.load_rules()
        self.assertEqual(tb['T1_epoch'], int(rcfg['time']['T1_epoch']))
        self.assertEqual(tb['T2_epoch'], int(rcfg['time']['T2_epoch']))

    def test_train_only_filter(self):
        """load_train_ratings 只返回 Timestamp<=T1 的记录。"""
        if not _HAS_SNAPSHOT:
            self.skipTest('无清洗快照')
        tb = G.time_bounds()
        rows = G.load_train_ratings()
        self.assertTrue(rows)
        self.assertTrue(all(ts <= tb['T1_epoch'] for _u, _m, _r, ts in rows))


class TestGraphVersion(unittest.TestCase):

    def test_default_from_analysis_json(self):
        acfg = config.load_analysis()
        gv = G.graph_version_from({}, acfg)
        self.assertEqual(gv, acfg['graph']['graph_version'])

    def test_mismatch_raises(self):
        acfg = config.load_analysis()
        with self.assertRaises(AnalysisError) as cm:
            G.graph_version_from({'graph_version': 'graph-v999'}, acfg)
        self.assertEqual(cm.exception.code, 'VERSION_MISMATCH')

    def test_empty_string_rejected(self):
        acfg = config.load_analysis()
        with self.assertRaises(AnalysisError) as cm:
            G.graph_version_from({'graph_version': '   '}, acfg)
        self.assertEqual(cm.exception.code, 'INVALID_REQUEST')


class TestLouvainAlgorithm(unittest.TestCase):
    """用合成图验证 Louvain 能正确分出两个社区。"""

    def setUp(self):
        self.proj = _synthetic_proj()

    def test_finds_two_triangles(self):
        res = louvain_tool.detect(self.proj)
        self.assertEqual(res['n_communities'], 2)
        groups = {}
        for node, cid in res['community'].items():
            groups.setdefault(cid, set()).add(node)
        sets = sorted(groups.values(), key=min)
        self.assertEqual(sets, [{1, 2, 3}, {4, 5, 6}])

    def test_modularity_positive_and_monotone(self):
        res = louvain_tool.detect(self.proj)
        self.assertGreater(res['modularity'], 0.0)
        self.assertTrue(res['monotone'], '各层模块度不应下降')

    def test_deterministic(self):
        a = louvain_tool.detect(self.proj)
        b = louvain_tool.detect(self.proj)
        self.assertEqual(a['community'], b['community'])
        self.assertEqual(a['modularity'], b['modularity'])

    def test_param_validation(self):
        with self.assertRaises(AnalysisError) as cm:
            louvain_tool.detect(self.proj, {'resolution': 99})
        self.assertEqual(cm.exception.code, 'INVALID_PARAMETER')

    def test_empty_graph_rejected(self):
        with self.assertRaises(AnalysisError) as cm:
            louvain_tool.detect({'adjacency': {}})
        self.assertEqual(cm.exception.code, 'EMPTY_PROJECTION')


class TestLpaAlgorithm(unittest.TestCase):

    def setUp(self):
        self.proj = _synthetic_proj()

    def test_finds_two_triangles(self):
        res = lpa_tool.detect(self.proj)
        self.assertEqual(res['n_communities'], 2)
        groups = {}
        for node, cid in res['community'].items():
            groups.setdefault(cid, set()).add(node)
        self.assertEqual(sorted(groups.values(), key=min),
                         [{1, 2, 3}, {4, 5, 6}])

    def test_converges(self):
        res = lpa_tool.detect(self.proj)
        self.assertTrue(res['converged'])

    def test_deterministic(self):
        a = lpa_tool.detect(self.proj)
        b = lpa_tool.detect(self.proj)
        self.assertEqual(a['community'], b['community'])

    def test_modularity_is_optimization_target(self):
        res = lpa_tool.detect(self.proj)
        self.assertIsNotNone(res.get('modularity'))
        self.assertIn('局部最优', res.get('modularity_note') or '')
        self.assertEqual(res.get('variant'),
                         'modularity-constrained LPA (Barber & Clark 2009)')
        self.assertEqual(res.get('resolution'), 1.0)

    def test_resolution_validation(self):
        self.assertEqual(lpa_tool.validate_params({'resolution': 1.5}),
                         {'resolution': 1.5})
        for bad in (0.01, 'high', True):
            with self.assertRaises(AnalysisError) as cm:
                lpa_tool.detect(self.proj, {'resolution': bad})
            self.assertEqual(cm.exception.code, 'INVALID_PARAMETER')

    def test_resolution_controls_granularity(self):
        # γ=10 时任何合并都会让 Q 下降，节点保持单例（min_size=1 才会保留）
        fine = lpa_tool.detect(self.proj, {'resolution': 10.0,
                                           'min_community_size': 1})
        self.assertEqual(fine['n_communities'], 6)
        self.assertEqual(fine['resolution'], 10.0)

    def test_min_community_size_filters(self):
        res = lpa_tool.detect(self.proj, {'min_community_size': 5})
        # 两个三角各 3 节点 < 5 -> 全部被过滤，社区数为 0
        self.assertEqual(res['n_communities'], 0)
        self.assertEqual(len(res['unassigned']), 6)

    def test_param_validation(self):
        with self.assertRaises(AnalysisError) as cm:
            lpa_tool.detect(self.proj, {'max_iter': 9999})
        self.assertEqual(cm.exception.code, 'INVALID_PARAMETER')


class TestResultEnvelope(unittest.TestCase):

    def setUp(self):
        self.proj = _synthetic_proj()

    def _env(self):
        res = louvain_tool.detect(self.proj)
        communities = R.build_communities(self.proj, res['community'])
        metrics = R.community_metrics(communities,
                                     {'modularity': res['modularity']})
        versions = {
            'graph_version': 'graph-test',
            'projection_version': 'mp-test',
            'algorithm_version': 'graph_mining-v1',
            'model_version': 'gm-test',
            'data_version': 'd', 'T1': '2000-11-22', 'T2': '2000-12-10',
            'T1_epoch': 1, 'T2_epoch': 2, 'created_at': 'now',
        }
        return R.envelope('louvain', 'L', 'S', {}, versions, communities,
                          metrics, self.proj)

    def test_required_keys(self):
        env = self._env()
        for k in ('algorithm', 'algorithm_tool', 'algorithm_version',
                  'model_version', 'result_version', 'parameters',
                  'graph_version', 'projection_version', 'data_version',
                  'T1', 'T2', 'created_at', 'compile_note' if False else 'communities',
                  'metrics', 'limitations', 'train_only'):
            self.assertIn(k, env, '缺少必需键 %s' % k)

    def test_train_only_flag(self):
        self.assertTrue(self._env()['train_only'])

    def test_community_has_required_fields(self):
        env = self._env()
        c = env['communities'][0]
        for k in ('community_id', 'size', 'movie_ids', 'summary',
                  'representative_movies', 'structure_stats', 'subgraph'):
            self.assertIn(k, c, '社区缺少字段 %s' % k)

    def test_summary_basis_is_explicit(self):
        env = self._env()
        for c in env['communities']:
            self.assertIn('代表电影', c['summary_basis'])

    def test_metrics_have_definitions(self):
        env = self._env()
        self.assertIn('definitions', env['metrics'])
        self.assertIn('note', env['metrics']['definitions'])

    def test_result_version_changes_with_communities(self):
        v1 = G.result_version_of('m1', [{'community_id': 0, 'size': 3}], {'x': 1})
        v2 = G.result_version_of('m1', [{'community_id': 0, 'size': 4}], {'x': 1})
        self.assertNotEqual(v1, v2)

    def test_subgraph_has_source_note(self):
        env = self._env()
        sub = env['communities'][0]['subgraph']
        self.assertIn('edges', sub)
        self.assertIn('edges_total_note', sub)


@unittest.skipUnless(_HAS_KG, '知识图谱不可用')
class TestRealProjection(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.proj = proj_mod.build_projection()

    def test_projection_not_empty(self):
        self.assertGreater(self.proj['stats']['n_nodes'], 100)
        self.assertGreater(self.proj['stats']['n_edges'], 1000)

    def test_projection_version_registered(self):
        self.assertTrue(self.proj['projection_version'].startswith('mp-'))

    def test_only_train_window(self):
        tb = G.time_bounds()
        src = self.proj['source_stats']
        self.assertEqual(src['T1_epoch'], tb['T1_epoch'])
        self.assertEqual(src['rated_edges_after_t1'], 0)
        self.assertLessEqual(src['train_rows'], 700148)
        self.assertLessEqual(src['rated_edges_high_rating'], src['train_rows'])

    def test_projection_records_kg_source(self):
        src = self.proj['source_stats']
        self.assertIn('knowledge_graph', src['source'])
        self.assertEqual(self.proj['graph_version'],
                         config.load_analysis()['graph']['graph_version'])
        self.assertEqual(src['kg_status'], 'PUBLISHED')
        self.assertTrue(src['kg_validation_passed'])
        self.assertTrue(src['kg_input_fingerprint'])
        self.assertIn(src['cache'], ('hit', 'miss'))

    def test_louvain_on_real_graph(self):
        res = louvain_tool.detect(self.proj)
        self.assertGreater(res['n_communities'], 1)
        self.assertGreater(res['modularity'], 0.0)
        self.assertTrue(res['monotone'])

    def test_lpa_on_real_graph(self):
        env = lpa_tool.run({'graph_version':
                            config.load_analysis()['graph']['graph_version']})
        m = env['metrics']
        self.assertGreaterEqual(m['n_communities'], 2)
        self.assertGreater(m['modularity'], 0.0)
        self.assertTrue(m['converged'])
        self.assertEqual(m['variant'],
                         'modularity-constrained LPA (Barber & Clark 2009)')
        self.assertEqual(m['n_assigned_movies'] + m['isolated_count'],
                         env['projection_stats']['n_nodes'])


if __name__ == '__main__':
    unittest.main()
