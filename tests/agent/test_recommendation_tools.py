# -*- coding: utf-8 -*-
"""Focused tests for iteration-three recommendation training and serving."""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import _paths  # noqa: F401

# torch 是推荐模型训练/推理的硬依赖（requirements.txt）。未安装时本模块的
# 用例无法运行，但**不应让整个文件导入失败**——那会表现为一条
# "Failed to import test module" 的 ERROR，掩盖真实的功能状态。
# 这里按依赖缺失跳过，并在跳过原因里写明补装方式。
try:
    import torch
    _TORCH_IMPORT_ERROR = None
except ImportError as _e:                                   # pragma: no cover
    torch = None
    _TORCH_IMPORT_ERROR = str(_e)

from knowledge_graph.errors import (
    INSUFFICIENT_CANDIDATES,
    INSUFFICIENT_HISTORY,
    UNKNOWN_MOVIE,
    UNKNOWN_USER,
    VERSION_MISMATCH,
    GraphError,
)
from knowledge_graph.query import GraphView

# recommendation_common 顶层 import torch；torch 缺失时同样降级为"跳过"，
# 而不是让整个测试文件变成导入错误。
try:
    from recommendation import recommendation_common as rec
except ImportError as _e:                                   # pragma: no cover
    rec = None
    if _TORCH_IMPORT_ERROR is None:
        _TORCH_IMPORT_ERROR = str(_e)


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


@unittest.skipIf(_TORCH_IMPORT_ERROR is not None,
                 '依赖 torch 未安装（%s），推荐工具用例跳过；'
                 '补装：python3 -m pip install -r requirements.txt'
                 % (_TORCH_IMPORT_ERROR,))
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
        # 历史不足的 user 2 不进入 BPR 正样本（与 serving 的 INSUFFICIENT_HISTORY 同口径）
        self.assertEqual(metrics['n_positive'], 10)
        self.assertEqual(len(metrics['train_loss']), 1)
        self.assertTrue(torch.isfinite(torch.tensor(
            metrics['train_loss'])).all())

    def test_checkpoint_graph_version_must_match(self):
        mismatched = dict(self.graph, graph_version='graph-other-v1')
        with self.assertRaises(GraphError) as mismatch:
            self._invoke('kgat', {'user_id': 1, 'top_k': 1},
                         graph=mismatched)
        self.assertEqual(mismatch.exception.code, VERSION_MISMATCH)


class Iteration3ReportTests(unittest.TestCase):
    def test_report_uses_current_ablation_without_stale_epoch_claims(self):
        if _TORCH_IMPORT_ERROR is not None:
            self.skipTest('依赖 torch 未安装（%s）' % _TORCH_IMPORT_ERROR)
        from recommendation import train_recommenders as trainer

        def metrics(recall, ndcg, popularity, saturation):
            return {
                'recall_at_10': recall,
                'ndcg_at_10': ndcg,
                'serving_recall_at_10': recall,
                'serving_ndcg_at_10': ndcg,
                'serving_success_rate': 1.0,
                'evidence_candidate_coverage': 0.95,
                'evidence_relevant_item_coverage': 0.98,
                'mean_candidate_score_std': 2.0,
                'score_probability_saturation_rate': saturation,
                'evaluated_users': 100,
                'relevant_items': 500,
                'genre_catalog_coverage': 1.0,
                'mean_train_popularity_percentile_at_10': popularity,
            }

        graph_version = 'graph-report-v1'
        graph = {
            'graph_version': graph_version,
            'manifest': {
                'dataset_version': 'dataset-v1',
                'rule_version': 'rule-v1',
                'T1': '2000-01-01',
                'T2': '2000-02-01',
                'T1_epoch': 1,
                'T2_epoch': 2,
                'validation': {'passed': True, 'checks': []},
            },
        }
        base_metrics = metrics(0.020, 0.080, 0.900, 0.20)
        ablation_variants = [
            {
                'label': 'current_checkpoint',
                'parameters': {'epochs': 5},
                'validation_metrics': base_metrics,
            },
            {
                'label': 'epochs_5',
                'parameters': {'epochs': 5},
                'validation_metrics': dict(base_metrics),
            },
            {
                'label': 'history_64',
                'parameters': {'epochs': 5},
                'validation_metrics': metrics(0.019, 0.081, 0.910, 0.18),
            },
            {
                'label': 'refresh_negative_each_epoch',
                'parameters': {'epochs': 5},
                'validation_metrics': metrics(0.030, 0.090, 0.920, 0.22),
            },
        ]
        result = {
            'graph_version': graph_version,
            'dataset_version': 'dataset-v1',
            'rule_version': 'rule-v1',
            'T1': '2000-01-01',
            'T2': '2000-02-01',
            'T1_epoch': 1,
            'T2_epoch': 2,
            'algorithms': {
                'wide_deep': {
                    'artifact': 'wide_deep.pt',
                    'parameters': {'epochs': 1},
                    'training_metrics': {'train_loss': [1.0, 0.5]},
                    'validation_metrics': metrics(0.040, 0.160, 0.980, 0.0),
                    'runtime_seconds': 1.0,
                },
                'kgat': {
                    'artifact': 'kgat.pt',
                    'parameters': {'epochs': 5},
                    'training_metrics': {'train_loss': [1.0, 0.8]},
                    'validation_metrics': metrics(0.020, 0.080, 0.900, 0.20),
                    'runtime_seconds': 2.0,
                },
            },
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.object(trainer.config, 'REPO_DIR', temp_dir):
                report_dir = os.path.join(temp_dir, 'reports', 'iteration3')
                os.makedirs(report_dir)
                with open(os.path.join(report_dir, 'kgat-ablation.json'),
                          'w', encoding='utf-8') as output:
                    json.dump({'graph_version': graph_version,
                               'variants': ablation_variants}, output)
                trainer._write_iteration3_reports(graph, result)
                trainer._write_kgat_ablation_report(
                    graph_version, ablation_variants)

            with open(os.path.join(report_dir, 'recommendation-experiment.md'),
                      encoding='utf-8') as source:
                report = source.read()
            with open(os.path.join(report_dir, 'kgat-ablation.md'),
                      encoding='utf-8') as source:
                ablation_report = source.read()

        self.assertIn('仅作固定种子重复性检查', report)
        self.assertIn('`history_64` 呈混合变化', report)
        self.assertIn(
            '`refresh_negative_each_epoch` 同时提高两项服务指标', report)
        self.assertIn('不是 epoch 数消融', ablation_report)
        self.assertNotIn('2→5', report)
        self.assertNotIn('20261201_001', report)


if __name__ == '__main__':
    unittest.main()
