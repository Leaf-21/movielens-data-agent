# -*- coding: utf-8 -*-
"""Focused tests for iteration-three recommendation training and serving."""

import os
import sys
import tempfile
import unittest
from unittest import mock

import _paths  # noqa: F401

# 推荐工具依赖 PyTorch（成员A 的模型实现）。没有 torch 的机器上整类跳过，
# 避免把“环境缺依赖”记成“代码失败”。装 torch：
#   pip install torch --index-url https://download.pytorch.org/whl/cpu
try:
    import torch  # noqa: F401
    _TORCH_ERROR = None
except Exception as _exc:  # pragma: no cover - 依赖缺失时
    _TORCH_ERROR = _exc

if _TORCH_ERROR is None:
    from knowledge_graph.errors import (
        INSUFFICIENT_CANDIDATES,
        INSUFFICIENT_HISTORY,
        UNKNOWN_MOVIE,
        UNKNOWN_USER,
        VERSION_MISMATCH,
        GraphError,
    )
    from knowledge_graph.query import GraphView
    from recommendation import recommendation_common as rec
else:  # pragma: no cover
    INSUFFICIENT_CANDIDATES = INSUFFICIENT_HISTORY = None
    UNKNOWN_MOVIE = UNKNOWN_USER = VERSION_MISMATCH = None
    GraphError = GraphView = rec = None


class _Sidecar:
    def describe(self):
        return {'profile_version': 'profile-test',
                'cluster_version': 'cluster-test',
                'T1_epoch': 10}

    def user_group(self, user_id):
        return 'g0', 'kmeans_fallback(cluster-test)'


def _graph():
    graph_version = 'graph-test-v1'
    nodes = []
    for user_id in (1, 2):
        nodes.append({
            'node_id': 'User:%d' % user_id,
            'node_type': 'User',
            'key': user_id,
            'gender': 'F',
            'age': '25',
            'occupation': 4,
        })
    for movie_id in range(1, 14):
        nodes.append({
            'node_id': 'Movie:%d' % movie_id,
            'node_type': 'Movie',
            'key': movie_id,
            'title': 'Movie %d' % movie_id,
            'genres': ['Documentary' if movie_id == 13 else 'Drama'],
        })
    nodes.append({'node_id': 'Genre:Drama', 'node_type': 'Genre',
                  'key': 'Drama'})
    nodes.append({'node_id': 'Genre:Documentary', 'node_type': 'Genre',
                  'key': 'Documentary'})
    edges = []
    for user_id, movie_ids in ((1, range(1, 11)), (2, (1,))):
        for movie_id in movie_ids:
            edges.append({
                'edge_id': 'User:%d|RATED|Movie:%d' % (user_id, movie_id),
                'source_node': 'User:%d' % user_id,
                'relation': 'RATED',
                'target_node': 'Movie:%d' % movie_id,
                'source_record_id': 'ratings.dat:%d' % (len(edges) + 1),
                'attributes': {'rating': 5, 'timestamp': 10},
            })
    for movie_id in range(1, 14):
        genre = 'Documentary' if movie_id == 13 else 'Drama'
        edges.append({
            'edge_id': 'Movie:%d|HAS_GENRE|Genre:%s'
            % (movie_id, genre),
            'source_node': 'Movie:%d' % movie_id,
            'relation': 'HAS_GENRE',
            'target_node': 'Genre:%s' % genre,
            'source_record_id': 'movies.dat:%d' % movie_id,
            'attributes': {},
        })
    return {
        'graph_version': graph_version,
        'manifest': {'dataset_version': 'dataset-test-v1',
                     'T1_epoch': 10, 'T2_epoch': 20},
        'nodes': nodes,
        'edges': edges,
    }


@unittest.skipUnless(_TORCH_ERROR is None, 'torch 未安装，跳过推荐工具测试')
class RecommendationToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.graph = _graph()
        cls.view = GraphView(cls.graph)
        cls.sidecar = _Sidecar()
        cls.feature_data = rec.make_feature_data(
            cls.view, {1: 'g0', 2: 'g0'})
        cls.parameters = {
            'embedding_dim': 4,
            'hidden_dims': [8],
            'dropout': 0.0,
            'learning_rate': 0.01,
            'weight_decay': 0.0,
            'batch_size': 8,
            'epochs': 1,
            'history_size': 3,
            'l2': 0.00001,
            'seed': 42,
            'min_train_ratings': 10,
            'max_evidence': 3,
        }
        cls.checkpoint_paths = {}
        cls.checkpoints = {}
        for algorithm in ('wide_deep', 'kgat'):
            checkpoint = rec.fit_payload(
                cls.graph, cls.view, cls.sidecar, cls.feature_data,
                algorithm, cls.parameters)
            path = os.path.join(cls.temp_dir.name, algorithm + '.pt')
            torch.save(checkpoint, path)
            cls.checkpoint_paths[algorithm] = path
            cls.checkpoints[algorithm] = checkpoint

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

    def _invoke(self, algorithm, payload, graph=None):
        graph = graph or self.graph
        entry = {
            'module': 'recommendation.%s_tool' % (
                'wide_deep' if algorithm == 'wide_deep' else 'kgat'),
            'artifact': 'checkpoint.pt',
            'algorithm_version': rec.ALGORITHM_VERSION,
            'parameters': self.parameters,
            'allowed_parameters': {
                'min_train_ratings': [1, 100],
                'max_evidence': [1, 10],
            },
        }
        acfg = {'algorithms': {'recommendation': {algorithm: entry}}}
        checkpoint_path = self.checkpoint_paths[algorithm]
        with mock.patch.object(rec.store, 'load_graph',
                               return_value=graph), \
                mock.patch.object(rec.config, 'load_versions_registry',
                                  return_value={}), \
                mock.patch.object(rec.config, 'resolve_repo_path',
                                  return_value=checkpoint_path), \
                mock.patch.object(rec.config, 'REPO_DIR', self.temp_dir.name), \
                mock.patch.object(rec.config, 'VERSIONS_PATH',
                                  os.path.join(self.temp_dir.name,
                                               'versions.json')), \
                mock.patch.object(rec, 'load_sidecar',
                                  return_value=self.sidecar):
            return rec.recommend(payload, algorithm, acfg=acfg, rcfg={})

    def test_both_algorithms_return_ranked_graph_evidence(self):
        for algorithm in ('wide_deep', 'kgat'):
            with self.subTest(algorithm=algorithm):
                result = self._invoke(
                    algorithm, {'user_id': '1', 'top_k': 1,
                                'exclude_movie_ids': [11]})
                self.assertEqual(result['status'], 'SUCCESS')
                self.assertEqual(result['algorithm'], algorithm)
                self.assertEqual(result['graph_version'], 'graph-test-v1')
                recommendation = result['result']['recommendations'][0]
                self.assertEqual(recommendation['movie_id'], '12')
                self.assertEqual(recommendation['rank'], 1)
                self.assertIsInstance(recommendation['score'], float)
                self.assertAlmostEqual(
                    recommendation['score_probability'],
                    rec._sigmoid(recommendation['score']))
                self.assertTrue(recommendation['evidence'])
                evidence = recommendation['evidence'][0]
                self.assertEqual(evidence['relation'], 'RATED')
                self.assertTrue(evidence['source_record'].startswith(
                    'ratings.dat:'))

    def test_unknown_user_and_short_history_are_explicit(self):
        with self.assertRaises(GraphError) as unknown:
            self._invoke('wide_deep', {'user_id': 999, 'top_k': 1})
        self.assertEqual(unknown.exception.code, UNKNOWN_USER)

        with self.assertRaises(GraphError) as short:
            self._invoke('wide_deep', {'user_id': 2, 'top_k': 1})
        self.assertEqual(short.exception.code, INSUFFICIENT_HISTORY)

    def test_candidates_and_exclusions_are_validated(self):
        with self.assertRaises(GraphError) as insufficient:
            self._invoke('wide_deep', {'user_id': 1, 'top_k': 3})
        self.assertEqual(insufficient.exception.code, INSUFFICIENT_CANDIDATES)

        with self.assertRaises(GraphError) as unknown_movie:
            self._invoke('kgat', {'user_id': 1, 'top_k': 1,
                                  'exclude_movie_ids': [999]})
        self.assertEqual(unknown_movie.exception.code, UNKNOWN_MOVIE)

    def test_saturated_probability_does_not_change_logit_ranking(self):
        for algorithm in ('wide_deep', 'kgat'):
            with self.subTest(algorithm=algorithm), \
                    mock.patch.object(rec, '_score_wide_deep',
                                      return_value=[40.0, 41.0, 42.0]), \
                    mock.patch.object(rec, '_score_kgat',
                                      return_value=[40.0, 41.0, 42.0]):
                result = self._invoke(
                    algorithm, {'user_id': '1', 'top_k': 1})
                recommendation = result['result']['recommendations'][0]
                self.assertEqual(recommendation['movie_id'], '12')
                self.assertEqual(recommendation['score'], 41.0)
                self.assertEqual(recommendation['score_probability'], 1.0)

    def test_validation_reports_full_and_evidence_pool_coverage(self):
        with mock.patch.object(rec, '_score_wide_deep',
                               return_value=[40.0, 41.0, 42.0]):
            metrics = rec.evaluate_model(
                'wide_deep', None, self.view, self.feature_data,
                {1: {11, 13}}, {'min_train_ratings': 1})
        self.assertEqual(metrics['evaluated_users'], 1)
        self.assertAlmostEqual(metrics['evidence_candidate_coverage'], 2 / 3)
        self.assertAlmostEqual(
            metrics['evidence_relevant_item_coverage'], 0.5)
        self.assertEqual(metrics['serving_evaluated_users'], 0)
        self.assertEqual(metrics['serving_success_rate'], 0.0)
        self.assertEqual(metrics['score_probability_saturation_rate'], 1.0)
        self.assertGreater(metrics['mean_candidate_score_std'], 0.0)

    def test_kgat_refreshes_multiple_bpr_negatives(self):
        parameters = dict(self.parameters)
        parameters.update({'negative_sampling': 'per_epoch',
                           'negative_ratio': 2})
        _model, _histories, metrics = rec.train_kgat(
            self.view, self.feature_data, parameters)
        self.assertEqual(metrics['n_positive'], 11)
        self.assertEqual(len(metrics['train_loss']), 1)
        self.assertTrue(torch.isfinite(torch.tensor(
            metrics['train_loss'])).all())

    def test_checkpoint_graph_version_must_match(self):
        mismatched = dict(self.graph, graph_version='graph-other-v1')
        with self.assertRaises(GraphError) as mismatch:
            self._invoke('kgat', {'user_id': 1, 'top_k': 1},
                         graph=mismatched)
        self.assertEqual(mismatch.exception.code, VERSION_MISMATCH)


if __name__ == '__main__':
    unittest.main()
