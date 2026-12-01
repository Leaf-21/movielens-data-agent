# -*- coding: utf-8 -*-
"""知识图谱构建 / 校验 / 版本 / 查询测试（成员A，迭代三）。

全部使用**合成夹具**（临时目录里的三个 .dat + 精简 rules.json），
不读取真实大图，因此秒级运行且与真实数据版本解耦。

覆盖：
  · schema 常量的唯一真源（节点/关系类型、两端约束）；
  · builder 的防泄漏红线（验证期/测试期评分绝不入图）、孤儿用户隔离、
    重复主键阻断、mini 采样确定性；
  · validate 的 7 项检查能对坏数据如实判失败（不"全绿放行"）；
  · store 的发布语义（无 _SUCCESS 即不可查询）与版本登记；
  · GraphView 的未知用户/电影、邻居、证据可回查；
  · 工具层 `python -I` 子进程的失败协议（退出码 2 + FAILED 信封）。
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import _paths  # noqa: F401

from knowledge_graph import builder, schema, store, validate
from knowledge_graph.errors import (GraphError, GRAPH_NOT_READY,
                                    UNKNOWN_MOVIE, UNKNOWN_USER,
                                    VERSION_MISMATCH)
from knowledge_graph.query import GraphView, assert_enough_history

T1_EPOCH = 1000
T2_EPOCH = 2000


def _rules():
    return {
        'input_version': 'flow-test-raw',
        'output_version': 'flow-test-clean-v1',
        'rule_version': 'rule-test',
        'weights': {'_comment': 'not used here', 'completeness': 1.0},
        'time': {'T1': '1970-01-01', 'T2': '1970-01-01',
                 'T1_epoch': T1_EPOCH, 'T2_epoch': T2_EPOCH,
                 'split_rule': 'test'},
        'ratings': {'rating_min': 1, 'rating_max': 5,
                    'timestamp_min': 0, 'timestamp_max': 100000},
        'users': {'valid_gender': ['F', 'M'],
                  'valid_age': ['1', '18', '25', '35', '45', '50', '56'],
                  'occupation_min': 0, 'occupation_max': 20},
        'movies': {'title_year_min': 1900, 'title_year_max': 2003},
        'genres': {'valid': ['Action', 'Drama', "Children's"]},
        'id_domains': {'users': {'max': 3}},
    }


def _write_snapshot(clean_dir, ratings, users=None, movies=None):
    """ratings: list[(uid, mid, rating, ts)]；users/movies 用默认三行。"""
    os.makedirs(clean_dir, exist_ok=True)
    if users is None:
        users = [(1, 'F', '25', 4, '11111'),
                 (2, 'M', '35', 7, '22222'),
                 (3, 'F', '45', 1, '33333')]
    if movies is None:
        movies = [(10, 'Alpha (1999)', 'Action|Drama'),
                  (11, 'Beta (2000)', 'Drama'),
                  (12, 'Gamma (2001)', 'Action')]
    with open(os.path.join(clean_dir, 'users.dat'), 'w', encoding='latin-1') as f:
        for row in users:
            f.write('::'.join(str(x) for x in row) + '\n')
    with open(os.path.join(clean_dir, 'movies.dat'), 'w', encoding='latin-1') as f:
        for row in movies:
            f.write('::'.join(str(x) for x in row) + '\n')
    with open(os.path.join(clean_dir, 'ratings.dat'), 'w', encoding='latin-1') as f:
        for row in ratings:
            f.write('::'.join(str(x) for x in row) + '\n')


def _versions(profile_version='profile-test'):
    return {
        'profile_versions': {
            profile_version: {'counts': {'users': 3}},
        },
        'analysis_result_versions': {},
        'graph_versions': {},
    }


# ---------------------------------------------------------------------------
# schema
# ---------------------------------------------------------------------------
class SchemaTests(unittest.TestCase):
    def test_relation_endpoints_match_task_book(self):
        self.assertEqual(schema.NODE_TYPES, ('User', 'Movie', 'Genre'))
        self.assertEqual(schema.RELATION_TYPES, ('RATED', 'HAS_GENRE'))
        self.assertEqual(schema.RELATION_ENDPOINTS['RATED'], ('User', 'Movie'))
        self.assertEqual(schema.RELATION_ENDPOINTS['HAS_GENRE'],
                         ('Movie', 'Genre'))

    def test_genres_come_from_rules_not_hardcoded(self):
        self.assertEqual(schema.valid_genres(_rules()),
                         ['Action', 'Drama', "Children's"])
        with self.assertRaises(ValueError):
            schema.valid_genres({})

    def test_user_attribute_caveat_is_retained(self):
        # 任务书 §3.1：人口学字段必须保留"未经核验"的限制说明
        self.assertIn('未经独立核验', schema.USER_ATTR_CAVEAT)
        self.assertTrue(any('未经独立核验' in n for n in schema.SCHEMA_NOTES))

    def test_node_and_edge_id_helpers(self):
        self.assertEqual(schema.user_node_id(7), 'User:7')
        self.assertEqual(schema.movie_node_id(88), 'Movie:88')
        self.assertEqual(schema.genre_node_id("Children's"), "Genre:Children's")
        self.assertEqual(schema.edge_id('User:1', 'RATED', 'Movie:2'),
                         'User:1|RATED|Movie:2')


# ---------------------------------------------------------------------------
# builder + validate
# ---------------------------------------------------------------------------
class BuilderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.clean = os.path.join(self.tmp, 'clean')
        self.rules = _rules()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _build(self, ratings, publish=False, graph_version='g-test', **kw):
        _write_snapshot(self.clean, ratings, **kw)
        return builder.build_graph(
            repo_dir=self.tmp, clean_dir=self.clean, rules_cfg=self.rules,
            versions_cfg=_versions(), profile_version='profile-test',
            profile_meta=None, graph_version=graph_version, publish=publish,
            versions_path=os.path.join(self.tmp, 'versions.json') if publish else None)

    def test_future_ratings_never_enter_graph(self):
        # (1,10) 与 (2,11) 在训练期；(1,11) 在验证期；(2,12) 在测试期
        manifest = self._build([
            (1, 10, 5, T1_EPOCH - 10),
            (2, 11, 4, T1_EPOCH),
            (1, 11, 5, T1_EPOCH + 10),   # 验证期
            (2, 12, 5, T2_EPOCH + 10),   # 测试期
        ])
        self.assertEqual(manifest['relationship_counts']['rated'], 2)
        self.assertTrue(manifest['validation']['passed'])

    def test_orphan_users_are_isolated_and_counted(self):
        manifest = self._build([
            (1, 10, 5, 10), (2, 11, 4, 10),
            (99, 10, 5, 10), (99, 11, 5, 10),   # 99 不在 users.dat
        ])
        anomalies = manifest['anomalies']
        self.assertEqual(anomalies['orphan_users']['count'], 1)
        self.assertEqual(anomalies['ratings_of_orphan_users']['count'], 2)
        self.assertEqual(manifest['relationship_counts']['rated'], 2)
        # 孤儿用户不建节点：图谱因此比训练期原始评分少 2 条
        self.assertEqual(manifest['entity_counts']['user'], 3)

    def test_entities_and_relations_are_complete(self):
        manifest = self._build([(1, 10, 5, 10)])
        self.assertEqual(manifest['entity_counts'],
                         {'user': 3, 'movie': 3, 'genre': 3})
        # 3 部电影的 HAS_GENRE：10 -> Action,Drama；11 -> Drama；12 -> Action
        self.assertEqual(manifest['relationship_counts']['has_genre'], 4)

    def test_movies_without_train_rating_kept_with_zero_degree(self):
        manifest = self._build([(1, 10, 5, 10)])
        self.assertEqual(
            manifest['anomalies']['movies_without_train_ratings']['count'], 2)
        self.assertEqual(manifest['coverage']['n_movies_without_train_rating'], 2)

    def test_duplicate_pairs_block_full_build(self):
        with self.assertRaises(GraphError) as ctx:
            self._build([(1, 10, 5, 10), (1, 10, 4, 11)])
        self.assertIn('重复', ctx.exception.message)

    def test_mini_sample_is_deterministic(self):
        ratings = [(1, 10, 5, 10), (2, 11, 4, 10), (3, 12, 5, 10)]
        _write_snapshot(self.clean, ratings)
        kwargs = dict(repo_dir=self.tmp, clean_dir=self.clean,
                      rules_cfg=self.rules, versions_cfg=_versions(),
                      profile_version='profile-test', user_sample=2,
                      sample_seed=42, publish=False)
        first = builder.build_graph(**kwargs)
        second = builder.build_graph(**kwargs)
        self.assertEqual(first['relationship_counts'], second['relationship_counts'])
        self.assertEqual(first['kind'], 'mini')

    def test_publish_writes_success_marker_and_registers_version(self):
        versions_path = os.path.join(self.tmp, 'versions.json')
        with open(versions_path, 'w', encoding='utf-8') as f:
            json.dump(_versions(), f)
        _write_snapshot(self.clean, [(1, 10, 5, 10)])
        builder.build_graph(
            repo_dir=self.tmp, clean_dir=self.clean, rules_cfg=self.rules,
            versions_cfg=_versions(), profile_version='profile-test',
            graph_version='g-001', publish=True, versions_path=versions_path)
        files = store.version_files(self.tmp, 'g-001')
        self.assertTrue(os.path.exists(files['success']))
        with open(versions_path, 'r', encoding='utf-8') as f:
            reg = json.load(f)
        self.assertEqual(reg['graph_versions']['_latest'], 'g-001')
        self.assertTrue(reg['graph_versions']['g-001']['validation_passed'])


# ---------------------------------------------------------------------------
# validate：坏数据必须被判失败
# ---------------------------------------------------------------------------
class ValidateTests(unittest.TestCase):
    def _node(self, **kw):
        node = {'node_id': 'User:1', 'node_type': 'User', 'key': 1,
                'artifact_version': 'g1',
                'source_dataset_version': 'd1', 'source_rule_version': 'r1',
                'source_record_id': 'users.dat:1', 'train_cutoff': T1_EPOCH,
                'created_by': 'source_data', 'gender': 'F', 'age': '25',
                'occupation': 4}
        node.update(kw)
        return node

    def _edge(self, **kw):
        edge = {'edge_id': 'User:1|RATED|Movie:10', 'source_node': 'User:1',
                'relation': 'RATED', 'target_node': 'Movie:10',
                'source_dataset_version': 'd1', 'source_rule_version': 'r1',
                'source_record_id': 'ratings.dat:1',
                'train_cutoff': T1_EPOCH, 'created_by': 'source_data',
                'artifact_version': 'g1',
                'attributes': {'rating': 5, 'timestamp': 10}}
        edge.update(kw)
        return edge

    def test_duplicate_node_id_fails(self):
        check = validate.check_pk_uniqueness(
            [self._node(), self._node()], [])
        self.assertFalse(check['passed'])
        self.assertEqual(check['details']['duplicate_node_ids'], ['User:1'])

    def test_dangling_rated_edge_fails(self):
        check = validate.check_rated_endpoints(
            [self._node()], [self._edge()], ratable_ratings=1)
        self.assertFalse(check['passed'])
        self.assertEqual(check['details']['counts']['missing_movie'], 1)

    def test_rated_edge_count_must_match_ratable_ratings(self):
        movie = {'node_id': 'Movie:10', 'node_type': 'Movie', 'key': 10,
                 'artifact_version': 'g1', 'source_dataset_version': 'd1',
                 'source_rule_version': 'r1', 'source_record_id': 'movies.dat:1',
                 'train_cutoff': T1_EPOCH, 'created_by': 'source_data',
                 'title': 'Alpha (1999)', 'year': 1999, 'genres': ['Drama']}
        check = validate.check_rated_endpoints(
            [self._node(), movie], [self._edge()], ratable_ratings=2)
        self.assertFalse(check['passed'])

    def test_field_domain_flags_bad_rating_and_future_timestamp(self):
        edges = [self._edge(attributes={'rating': 9, 'timestamp': T1_EPOCH + 1}),
                 self._edge(edge_id='x', source_node='User:1',
                            target_node='Movie:11')]
        check = validate.check_field_domain(
            [self._node(), self._node(node_id='User:2', key=2)],
            edges, _rules())
        self.assertFalse(check['passed'])
        problems = check['details']['problems']
        self.assertEqual(problems.get('rating_out_of_range'), 1)
        # T1+1 同时越界与晚于截止；该条 attributes 复用同一个 timestamp
        self.assertGreaterEqual(problems.get('timestamp_after_cutoff', 0), 1)

    def test_provenance_mismatch_fails(self):
        check = validate.check_provenance(
            [self._node(source_dataset_version='other')], [],
            {'dataset_version': 'd1', 'rule_version': 'r1',
             'train_cutoff': T1_EPOCH, 'artifact_version': 'g1'})
        self.assertFalse(check['passed'])
        self.assertEqual(
            check['details']['problems'].get('node_dataset_version_mismatch'), 1)

    def test_derived_elements_require_algorithm_provenance(self):
        bad = validate.check_derived_provenance(
            [self._node(created_by='algorithm')], [])
        self.assertFalse(bad['passed'])
        good = validate.check_derived_provenance(
            [self._node(created_by='algorithm', algo_name='x',
                        algo_version='v1', algo_params={})], [])
        self.assertTrue(good['passed'])

    def test_isolation_report_requires_all_categories(self):
        check = validate.check_isolation_report({'orphan_users': {'count': 0}})
        self.assertFalse(check['passed'])
        self.assertEqual(len(check['details']['missing']), 5)


# ---------------------------------------------------------------------------
# store：发布语义
# ---------------------------------------------------------------------------
class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.versions_path = os.path.join(self.tmp, 'versions.json')
        with open(self.versions_path, 'w', encoding='utf-8') as f:
            json.dump(_versions(), f)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_unpublished_version_is_not_loadable(self):
        os.makedirs(store.version_dir(self.tmp, 'g-x'))
        with self.assertRaises(GraphError) as ctx:
            store.load_graph(self.tmp, 'g-x')
        self.assertEqual(ctx.exception.code, GRAPH_NOT_READY)

    def test_no_registered_latest_raises_graph_not_ready(self):
        with self.assertRaises(GraphError) as ctx:
            store.load_graph(self.tmp, None, versions_path=self.versions_path)
        self.assertEqual(ctx.exception.code, GRAPH_NOT_READY)

    def test_published_version_roundtrip(self):
        store.publish(self.tmp, 'g-1', [{'node_id': 'User:1', 'node_type': 'User',
                                         'key': 1}], [], {'dataset_version': 'd1'})
        graph = store.load_graph(self.tmp, 'g-1')
        self.assertEqual(graph['graph_version'], 'g-1')
        self.assertEqual(len(graph['nodes']), 1)

    def test_republish_is_rejected(self):
        store.publish(self.tmp, 'g-1', [], [], {})
        with self.assertRaises(GraphError) as ctx:
            store.publish(self.tmp, 'g-1', [], [], {})
        self.assertEqual(ctx.exception.code, VERSION_MISMATCH)


# ---------------------------------------------------------------------------
# GraphView + 证据
# ---------------------------------------------------------------------------
class GraphViewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        nodes = [
            {'node_id': 'User:1', 'node_type': 'User', 'key': 1},
            {'node_id': 'User:2', 'node_type': 'User', 'key': 2},
            {'node_id': 'Movie:10', 'node_type': 'Movie', 'key': 10,
             'title': 'Alpha', 'genres': ['Drama']},
            {'node_id': 'Movie:11', 'node_type': 'Movie', 'key': 11,
             'title': 'Beta', 'genres': ['Action']},
            {'node_id': 'Genre:Drama', 'node_type': 'Genre', 'key': 'Drama'},
            {'node_id': 'Genre:Action', 'node_type': 'Genre', 'key': 'Action'},
        ]
        edges = [
            {'edge_id': 'User:1|RATED|Movie:10', 'source_node': 'User:1',
             'relation': 'RATED', 'target_node': 'Movie:10',
             'source_record_id': 'ratings.dat:1',
             'attributes': {'rating': 5, 'timestamp': 10}},
            {'edge_id': 'Movie:10|HAS_GENRE|Genre:Drama',
             'source_node': 'Movie:10', 'relation': 'HAS_GENRE',
             'target_node': 'Genre:Drama', 'source_record_id': 'movies.dat:1',
             'attributes': {}},
            {'edge_id': 'Movie:11|HAS_GENRE|Genre:Action',
             'source_node': 'Movie:11', 'relation': 'HAS_GENRE',
             'target_node': 'Genre:Action', 'source_record_id': 'movies.dat:2',
             'attributes': {}},
        ]
        cls.view = GraphView({'graph_version': 'g-test',
                              'manifest': {'entity_counts': {},
                                           'relationship_counts': {}},
                              'nodes': nodes, 'edges': edges})

    def test_unknown_user_and_movie_raise(self):
        with self.assertRaises(GraphError) as u:
            self.view.user(999)
        self.assertEqual(u.exception.code, UNKNOWN_USER)
        with self.assertRaises(GraphError) as m:
            self.view.movie(999)
        self.assertEqual(m.exception.code, UNKNOWN_MOVIE)

    def test_neighbours_and_genres(self):
        self.assertEqual(self.view.genres_of(10), ['Drama'])
        self.assertEqual(self.view.movies_of_genre('Action'), [11])
        self.assertEqual(len(self.view.neighbours_of_movie(10, via='rated')), 1)
        with self.assertRaises(GraphError):
            self.view.neighbours_of_movie(10, via='bogus')

    def test_rated_evidence_is_traceable(self):
        ev = self.view.rated_evidence(1, 10)
        self.assertEqual(ev['source_record'], 'ratings.dat:1')
        self.assertIsNone(self.view.rated_evidence(1, 11))

    def test_insufficient_history_helper(self):
        assert_enough_history(self.view, 1, min_train_ratings=1)
        with self.assertRaises(GraphError) as ctx:
            assert_enough_history(self.view, 2, min_train_ratings=1)
        self.assertEqual(ctx.exception.code, 'INSUFFICIENT_HISTORY')


# ---------------------------------------------------------------------------
# 工具层失败协议（`python -I` 隔离模式）
# ---------------------------------------------------------------------------
class ToolProtocolTests(unittest.TestCase):
    TOOL = os.path.join(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))),
        'agent', 'tools', 'knowledge_graph', 'graph_query.py')

    def _run(self, request, *extra):
        work = tempfile.mkdtemp()
        try:
            req = os.path.join(work, 'req.json')
            with open(req, 'w', encoding='utf-8') as f:
                json.dump(request, f)
            # 工具信封含中文消息：子进程输出必须显式按 UTF-8 解码，
            # Windows 默认 locale 编码（GBK）会在解码时直接抛 UnicodeDecodeError。
            env = dict(os.environ, PYTHONIOENCODING='utf-8')
            proc = subprocess.run(
                [sys.executable, '-I', self.TOOL, '--request', req] + list(extra),
                capture_output=True, text=True, encoding='utf-8',
                errors='replace', env=env, timeout=120)
            # 工具用 indent=2 输出**多行** JSON 信封，逐行解析永远拿不到结果；
            # 必须先整体解析，再退化到"取最后一个非空行"兼容 ndjson。
            text = (proc.stdout or '').strip()
            try:
                return proc.returncode, json.loads(text) if text else None
            except ValueError:
                for line in reversed(text.splitlines()):
                    try:
                        return proc.returncode, json.loads(line)
                    except ValueError:
                        continue
                return proc.returncode, None
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def test_status_action_succeeds(self):
        code, payload = self._run({'action': 'status'})
        self.assertEqual(code, 0)
        self.assertEqual(payload['status'], 'SUCCESS')

    def test_bad_action_returns_failed_envelope_exit_2(self):
        code, payload = self._run({'action': 'nonsense'})
        self.assertEqual(code, 2)
        self.assertEqual(payload['status'], 'FAILED')
        self.assertEqual(payload['error']['code'], 'INVALID_PARAMETER')

    def test_missing_graph_version_returns_graph_not_ready(self):
        code, payload = self._run({'action': 'describe'},
                                  '--graph-version', 'no-such-version')
        self.assertEqual(code, 2)
        self.assertEqual(payload['error']['code'], 'GRAPH_NOT_READY')


if __name__ == '__main__':
    unittest.main()
