# -*- coding: utf-8 -*-
"""迭代三链接分析测试（成员C）：两种算法的正确性、边界、信封契约与 CLI。

不依赖真实清洗快照的部分全部可离线跑：
  · PageRank / RWR 的解析性质（对称性、质量守恒、悬挂节点、种子聚焦）；
  · 参数白名单、版本校验、四类异常状态；
  · 结果信封必需键、top_k / 排名连续性、确定性；
  · 调度器 CLI 的 --request/--output 契约（成功 0，语义失败 2）。

依赖成员A 图谱的部分不在本文件：真实图投影到位后由端到端用例覆盖。
"""

import contextlib
import json
import os
import shutil
import subprocess
import sys
import unittest
import uuid

import _paths  # noqa: F401

_LINK_DIR = os.path.join(_paths.AGENT_TOOLS, 'link_analysis')
if _LINK_DIR not in sys.path:
    sys.path.insert(0, _LINK_DIR)

import la_core as C                                        # noqa: E402
from la_core import AnalysisError                          # noqa: E402
import pagerank_tool                                       # noqa: E402
import random_walk_tool                                    # noqa: E402

FIXTURE = os.path.join(_paths.REPO_DIR, 'tests', 'fixtures',
                       'link_analysis_dev', 'dev-graph-v0.json')

# 临时文件必须落在仓库内（agent/runtime 已被 .gitignore 排除）：
# 受限环境/CI 的 %TEMP% 可能不可写。
_TMP_ROOT = os.path.join(_paths.REPO_DIR, 'agent', 'runtime', 'tmp-link-analysis')
os.makedirs(_TMP_ROOT, exist_ok=True)


def _mkdtemp():
    """在仓库内建一个临时目录。

    不用 tempfile.mkdtemp：它以 0700 建目录，在 Windows 低完整性令牌 + DSH
    沙箱 ACL 下连本进程都读不了（PermissionError），%TEMP% 也常被禁用。
    """
    d = os.path.join(_TMP_ROOT, 'case-' + uuid.uuid4().hex[:12])
    os.makedirs(d, exist_ok=True)
    return d


@contextlib.contextmanager
def _tmpdir():
    d = _mkdtemp()
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _write_graph(tmpdir, nodes, edges, weights=None, graph_version='graph-test',
                 projection_version='mp-test', genres=None, titles=None,
                 user_liked=None, dev=False):
    weights = weights or [1.0] * len(edges)
    data = {
        'dev': dev,
        'kind': 'movie-co-rating',
        'graph_version': graph_version,
        'projection_version': projection_version,
        'nodes': nodes,
        'edges': [list(e) for e in edges],
        'weights': list(weights),
        'titles': titles or {str(n): 'M%d' % n for n in nodes},
        'genres': genres or {str(n): ['Drama'] for n in nodes},
        'user_liked': user_liked or {},
        'spec': {'node_type': 'Movie'},
        'stats': {},
        'source_stats': {},
        'limitations': [],
    }
    path = os.path.join(tmpdir, 'g.json')
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f)
    return path


class TestParams(unittest.TestCase):

    def test_defaults(self):
        p = C.validate_params('pagerank', {})
        self.assertEqual(p['damping'], 0.85)
        self.assertEqual(p['top_k'], 10)

    def test_unknown_param_rejected(self):
        with self.assertRaises(AnalysisError) as cm:
            C.validate_params('pagerank', {'bogus': 1})
        self.assertEqual(cm.exception.code, 'INVALID_PARAMETER')
        self.assertIn('allowed', cm.exception.details)

    def test_range_and_type(self):
        for bad in ({'damping': 1.5}, {'max_iter': 0}, {'tol': -1},
                    {'max_iter': '100'}, {'stability_trials': True}):
            with self.assertRaises(AnalysisError):
                C.validate_params('pagerank', bad)

    def test_enum_param(self):
        with self.assertRaises(AnalysisError):
            C.validate_params('random_walk', {'seed_weighting': 'bogus'})

    def test_algorithm_whitelist_per_tool(self):
        # damping 只属于 pagerank，不属于 random_walk
        with self.assertRaises(AnalysisError):
            C.validate_params('random_walk', {'damping': 0.85})


class TestPowerIteration(unittest.TestCase):

    def setUp(self):
        self.tmp = _mkdtemp()
        # 路径图 1-2-3 + 孤立节点 4
        self.path = _write_graph(self.tmp, [1, 2, 3, 4],
                                 [(1, 2), (2, 3)])

    def test_symmetry_and_mass(self):
        res = pagerank_tool.run({'projection_path': self.path, 'top_k': 4,
                                 'parameters': {'damping': 0.85, 'tol': 1e-12}})
        scores = {r['node_id']: r['score'] for r in res['ranking']}
        self.assertAlmostEqual(scores[1], scores[3], places=9)
        self.assertGreater(scores[2], scores[1])
        # 质量守恒：总分为 1（含被 top_k 截断外的节点）
        self.assertAlmostEqual(sum(scores.values()), 1.0, places=6)

    def test_dangling_node_gets_teleport_mass(self):
        # 悬挂节点（无出边）的质量按均匀再分配，其中也包含它自己：
        #   s = α/n + (1-α)·(s/n)，α = 1-d  =>  s = (α/n) / (1 - (1-α)/n)
        d = 0.85
        res = pagerank_tool.run({'projection_path': self.path, 'top_k': 4,
                                 'parameters': {'damping': d, 'tol': 1e-12}})
        scores = {r['node_id']: r['score'] for r in res['ranking']}
        expected = (1 - d) / 4.0 / (1 - d / 4.0)
        self.assertAlmostEqual(scores[4], expected, places=9)
        self.assertAlmostEqual(scores[4], 0.047619047619, places=9)

    def test_deterministic(self):
        a = pagerank_tool.run({'projection_path': self.path, 'top_k': 3})
        b = pagerank_tool.run({'projection_path': self.path, 'top_k': 3})
        self.assertEqual([r['node_id'] for r in a['ranking']],
                         [r['node_id'] for r in b['ranking']])
        self.assertEqual([r['score'] for r in a['ranking']],
                         [r['score'] for r in b['ranking']])
        self.assertEqual(a['result_version'], b['result_version'])

    def test_top_k_and_rank_sequence(self):
        res = pagerank_tool.run({'projection_path': self.path, 'top_k': 2})
        self.assertEqual(len(res['ranking']), 2)
        self.assertEqual([r['rank'] for r in res['ranking']], [1, 2])
        scores = [r['score'] for r in res['ranking']]
        self.assertEqual(scores, sorted(scores, reverse=True))


class TestRandomWalk(unittest.TestCase):

    def setUp(self):
        self.tmp = _mkdtemp()
        # 两个簇：{1,2,3} 与 {4,5}，桥 3-4
        self.path = _write_graph(self.tmp, [1, 2, 3, 4, 5],
                                 [(1, 2), (2, 3), (1, 3), (4, 5), (3, 4)],
                                 weights=[9, 9, 9, 9, 1])

    def test_seed_excluded_and_neighbors_first(self):
        res = random_walk_tool.run({
            'projection_path': self.path, 'target_movie_id': 1, 'top_k': 4,
            'parameters': {'restart_prob': 0.2, 'tol': 1e-12}})
        ids = [r['node_id'] for r in res['ranking']]
        self.assertNotIn(1, ids)                 # 默认排除种子本身
        self.assertEqual(set(ids[:2]), {2, 3})   # 种子邻居优先
        self.assertTrue(res['ranking'][0]['evidence']['adjacent_to_seed'])

    def test_include_seed(self):
        res = random_walk_tool.run({
            'projection_path': self.path, 'target_movie_id': 1, 'top_k': 3,
            'parameters': {'restart_prob': 0.2, 'include_seed': True}})
        self.assertEqual(res['ranking'][0]['node_id'], 1)
        self.assertTrue(res['ranking'][0]['evidence']['is_seed'])

    def test_restart_prob_focuses(self):
        broad = random_walk_tool.run({'projection_path': self.path,
                                      'target_movie_id': 1, 'top_k': 2,
                                      'parameters': {'restart_prob': 0.05,
                                                     'include_seed': True}})
        sharp = random_walk_tool.run({'projection_path': self.path,
                                      'target_movie_id': 1, 'top_k': 2,
                                      'parameters': {'restart_prob': 0.8,
                                                     'include_seed': True}})
        # 重启动概率越高，质量越集中在种子附近
        self.assertGreater(sharp['metrics']['top_k_mass'],
                           broad['metrics']['top_k_mass'])

    def test_topic_seed(self):
        path = _write_graph(
            self.tmp, [1, 2, 3], [(1, 2), (2, 3)],
            genres={'1': ['Action'], '2': ['Action'], '3': ['Drama']})
        res = random_walk_tool.run({'projection_path': path, 'topic': 'action',
                                    'top_k': 3})
        self.assertEqual(res['target']['kind'], 'topic')
        self.assertEqual(set(res['target']['seed_ids']), {1, 2})
        # 种子默认不出现在结果里；主题的邻居 3 被带出来，且标记为相邻
        ids = [r['node_id'] for r in res['ranking']]
        self.assertNotIn(1, ids)
        self.assertNotIn(2, ids)
        self.assertEqual(ids[0], 3)
        self.assertTrue(res['ranking'][0]['evidence']['adjacent_to_seed'])

    def test_user_seed_from_fixture(self):
        res = random_walk_tool.run({'projection_path': FIXTURE,
                                    'target_user_id': 101, 'top_k': 5,
                                    'graph_version': 'dev-fixture-v0'})
        self.assertEqual(res['target']['kind'], 'target_user_id')
        self.assertEqual(len(res['target']['seed_ids']), 6)
        # 用户 101 的画像在 Action 簇（1–8），最近邻必须直接连到种子上
        self.assertTrue(res['ranking'][0]['evidence']['adjacent_to_seed'])
        self.assertTrue(all(r['score'] > 0 for r in res['ranking']))

    def test_stability_check(self):
        res = random_walk_tool.run({
            'projection_path': self.path, 'target_movie_id': 1, 'top_k': 3,
            'parameters': {'stability_trials': 3}})
        st = res['metrics']['stability']
        self.assertEqual(st['trials'], 3)
        self.assertGreaterEqual(st['mean_jaccard'], 0.0)
        self.assertLessEqual(st['mean_jaccard'], 1.0)

    def test_pagerank_stability_without_seeds(self):
        """PageRank 没有种子；稳定性检验不能因为 seeds=None 崩掉。"""
        res = pagerank_tool.run({
            'projection_path': self.path, 'top_k': 3,
            'parameters': {'stability_trials': 2}})
        st = res['metrics']['stability']
        self.assertEqual(st['trials'], 2)
        self.assertGreaterEqual(st['mean_jaccard'], 0.0)
        self.assertLessEqual(st['mean_jaccard'], 1.0)


class TestErrorStates(unittest.TestCase):

    def setUp(self):
        self.tmp = _mkdtemp()
        self.path = _write_graph(self.tmp, [1, 2, 3], [(1, 2), (2, 3)],
                                 graph_version='graph-test', dev=False,
                                 user_liked={'9': []})

    def _code(self, fn, payload):
        with self.assertRaises(AnalysisError) as cm:
            fn(payload)
        return cm.exception.code

    def test_unknown_movie(self):
        self.assertEqual(self._code(random_walk_tool.run,
                                    {'projection_path': self.path,
                                     'target_movie_id': 999}),
                         'UNKNOWN_MOVIE')

    def test_no_seed(self):
        self.assertEqual(self._code(random_walk_tool.run,
                                    {'projection_path': self.path}),
                         'INVALID_REQUEST')

    def test_two_seeds(self):
        self.assertEqual(self._code(random_walk_tool.run,
                                    {'projection_path': self.path,
                                     'target_movie_id': 1, 'topic': 'Drama'}),
                         'INVALID_REQUEST')

    def test_topic_not_found(self):
        self.assertEqual(self._code(random_walk_tool.run,
                                    {'projection_path': self.path,
                                     'topic': 'NoSuchGenre'}),
                         'INVALID_PARAMETER')

    def test_insufficient_history(self):
        self.assertEqual(self._code(random_walk_tool.run,
                                    {'projection_path': self.path,
                                     'target_user_id': 9}),
                         'INSUFFICIENT_HISTORY')

    def test_version_mismatch(self):
        self.assertEqual(self._code(pagerank_tool.run,
                                    {'projection_path': self.path,
                                     'graph_version': 'graph-v1'}),
                         'VERSION_MISMATCH')

    def test_empty_graph(self):
        p = _write_graph(self.tmp, [1, 2], [])
        self.assertEqual(self._code(pagerank_tool.run, {'projection_path': p}),
                         'EMPTY_PROJECTION')

    def test_missing_projection_file(self):
        self.assertEqual(self._code(pagerank_tool.run,
                                    {'projection_path': os.path.join(self.tmp, 'nope.json')}),
                         'DATA_UNAVAILABLE')


class TestEnvelope(unittest.TestCase):

    def test_required_keys(self):
        res = pagerank_tool.run({'projection_path': FIXTURE, 'top_k': 5,
                                 'graph_version': 'dev-fixture-v0'})
        # 调度器 COMMON_ENV_KEYS 必需的键（缺一个就拒收）
        for k in ('algorithm', 'algorithm_tool', 'model_version',
                  'result_version', 'parameters', 'data_version',
                  'profile_version', 'T1', 'T2', 'code_version',
                  'created_at', 'limitations'):
            self.assertIn(k, res)
        # 链接分析必需的键（接口规范 §6）
        for k in ('ranking', 'score_semantics', 'metrics', 'resource_usage',
                  'graph_version', 'projection_version'):
            self.assertIn(k, res)
        self.assertIn('不代表电影质量', res['score_semantics'])
        self.assertTrue(res['dev_fixture'])       # 开发图必须显式标记
        self.assertTrue(res['limitations'][0].startswith('【开发用小图】'))

    def test_algorithm_source_is_citation_not_placeholder(self):
        """算法依据必须是论文页码，不能留“待核对/讲义页码”占位。"""
        cases = ((pagerank_tool, {}), (random_walk_tool, {'target_movie_id': 1}))
        for tool, extra in cases:
            payload = {'projection_path': FIXTURE, 'top_k': 3,
                       'graph_version': 'dev-fixture-v0'}
            payload.update(extra)
            src = tool.run(payload)['algorithm_source']
            self.assertIn('source', src)
            self.assertIn('已核对', src['status'])
            self.assertNotIn('ppt_page', src)
            self.assertNotIn('待核对', json.dumps(src, ensure_ascii=False))

    def test_seed_description_matches_seed_count(self):
        """description 里的部数必须等于真实种子数（去掉孤立后）。"""
        res = random_walk_tool.run({'projection_path': FIXTURE,
                                    'target_user_id': 101, 'top_k': 3,
                                    'graph_version': 'dev-fixture-v0'})
        n = res['target']['n_seeds']
        self.assertIn('（%d 部' % n, res['target']['description'])

    def test_metrics_schema(self):
        res = pagerank_tool.run({'projection_path': FIXTURE, 'top_k': 5,
                                 'graph_version': 'dev-fixture-v0'})
        m = res['metrics']
        for k in ('n_nodes', 'n_edges', 'iterations', 'converged',
                  'l1_residual', 'coverage', 'top_k_mass',
                  'spearman_vs_weighted_degree', 'definitions'):
            self.assertIn(k, m)
        self.assertTrue(m['converged'])
        self.assertLess(m['l1_residual'], 1e-6)

    def test_pagerank_matches_degree_order(self):
        res = pagerank_tool.run({'projection_path': FIXTURE, 'top_k': 10,
                                 'graph_version': 'dev-fixture-v0'})
        self.assertGreater(res['metrics']['spearman_vs_weighted_degree'], 0.5)


class TestCLI(unittest.TestCase):

    def _run(self, tool, args):
        cmd = [sys.executable, os.path.join(_LINK_DIR, tool)] + args
        env = dict(os.environ)
        env['PYTHONIOENCODING'] = 'utf-8'
        return subprocess.run(cmd, capture_output=True, text=True,
                              encoding='utf-8', errors='replace',
                              env=env, timeout=120)

    def test_success_writes_envelope(self):
        with _tmpdir() as td:
            out = os.path.join(td, 'out.json')
            p = self._run('pagerank_tool.py',
                          ['--projection', FIXTURE, '--top-k', '3',
                           '--graph-version', 'dev-fixture-v0', '--output', out])
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            msg = json.loads(p.stdout)
            self.assertEqual(msg['status'], 'SUCCESS')
            with open(out, 'r', encoding='utf-8') as f:
                env = json.load(f)
            self.assertEqual(len(env['ranking']), 3)

    def test_request_file_contract(self):
        with _tmpdir() as td:
            req = os.path.join(td, 'req.json')
            out = os.path.join(td, 'out.json')
            with open(req, 'w', encoding='utf-8') as f:
                json.dump({'projection_path': FIXTURE, 'target_movie_id': 1,
                           'top_k': 2, 'graph_version': 'dev-fixture-v0'}, f)
            p = self._run('random_walk_tool.py',
                          ['--request', req, '--output', out])
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            with open(out, 'r', encoding='utf-8') as f:
                env = json.load(f)
            self.assertEqual(env['target']['seed_ids'], [1])

    def test_semantic_failure_exit_2(self):
        with _tmpdir() as td:
            out = os.path.join(td, 'out.json')
            p = self._run('random_walk_tool.py',
                          ['--projection', FIXTURE, '--target-movie', '9999',
                           '--output', out])
            self.assertEqual(p.returncode, 2)
            err = json.loads(p.stdout)['error']
            self.assertEqual(err['code'], 'UNKNOWN_MOVIE')
            self.assertFalse(os.path.exists(out))   # 失败不写半成品结果


KG_MINI = os.path.join(_paths.REPO_DIR, 'tests', 'fixtures',
                       'link_analysis_dev', 'kgmini')


class TestGraphFromKG(unittest.TestCase):
    """C-01：从成员A 的知识图谱现算电影-电影协评投影。

    夹具 kgmini：6 部电影、3 个用户、9 条 RATED 边 + 1 条 HAS_GENRE。
    其中 u10→m4 评分为 3（低于阈值）、u11→m5 时间戳超过 T1，两条都必须被剔除。
    """

    def test_projection_weights_from_rated_edges(self):
        g = C.graph_from_kg(KG_MINI, min_shared_users=1)
        self.assertEqual(g.n(), 6)
        self.assertEqual(g.graph_version, 'kgmini-001')
        self.assertTrue(g.projection_version.startswith('kp-'))
        # (1,2) 被三个用户共同高分评价，(1,3)/(2,3) 各只有一个用户
        self.assertEqual(g.adj[1][2], 3.0)
        self.assertEqual(g.adj[1][3], 1.0)
        self.assertEqual(g.adj[2][3], 1.0)
        self.assertEqual(g.stats['n_edges'], 3)
        self.assertEqual(g.stats['n_rated_edges_used'], 7)

    def test_min_shared_users_filters_weak_edges(self):
        g = C.graph_from_kg(KG_MINI, min_shared_users=3)
        self.assertEqual(g.stats['n_edges'], 1)
        self.assertEqual(g.adj[1][2], 3.0)
        self.assertEqual(g.stats['isolated_count'], 4)

    def test_low_rating_and_future_timestamp_are_excluded(self):
        g = C.graph_from_kg(KG_MINI, min_shared_users=1)
        # 评分 < min_rating 的 m4、时间戳 > T1 的 m5 都不能进入投影
        self.assertNotIn(4, g.adj[1])
        self.assertNotIn(5, g.adj[1])
        self.assertEqual(sum(len(v) for v in g.adj.values()), 6)

    def test_user_liked_comes_from_kg_not_clean_snapshot(self):
        g = C.graph_from_kg(KG_MINI)
        self.assertEqual(sorted(g.user_liked[10]), [1, 2, 3])
        self.assertEqual(sorted(g.user_liked[11]), [1, 2])
        self.assertNotIn(5, g.user_liked[11])

    def test_unvalidated_manifest_raises_graph_not_ready(self):
        with _tmpdir() as td:
            for name in ('nodes.jsonl', 'edges.jsonl', 'manifest.json'):
                shutil.copy2(os.path.join(KG_MINI, name),
                             os.path.join(td, name))
            mpath = os.path.join(td, 'manifest.json')
            with open(mpath, 'r', encoding='utf-8') as f:
                manifest = json.load(f)
            manifest['validation']['passed'] = False
            with open(mpath, 'w', encoding='utf-8') as f:
                json.dump(manifest, f, ensure_ascii=False)
            with self.assertRaises(AnalysisError) as ctx:
                C.graph_from_kg(td)
            self.assertEqual(ctx.exception.code, C.GRAPH_NOT_READY)

    def test_missing_directory_raises_data_unavailable(self):
        with self.assertRaises(AnalysisError) as ctx:
            C.graph_from_kg(os.path.join(_paths.REPO_DIR, 'no-such-kg-dir'))
        self.assertEqual(ctx.exception.code, C.DATA_UNAVAILABLE)

    def test_execute_envelope_from_kg(self):
        env = C.execute('pagerank', {'kg_dir': KG_MINI, 'top_k': 3})
        self.assertFalse(env['dev_fixture'])
        self.assertEqual(env['graph_version'], 'kgmini-001')
        self.assertEqual(env['graph_source']['type'], 'knowledge_graph')
        self.assertEqual(env['projection_spec']['edges_from'],
                         'knowledge_graph.RATED')
        self.assertEqual(len(env['ranking']), 3)
        self.assertEqual(env['metrics']['n_nodes'], 6)


if __name__ == '__main__':
    unittest.main()
