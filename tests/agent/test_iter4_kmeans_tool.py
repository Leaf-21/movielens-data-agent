# -*- coding: utf-8 -*-
"""迭代四单类型 K-means 聚类工具单元测试与 Harness 真实通道联调验证（成员B，M2）。"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import joblib
import numpy as np

import _paths  # noqa: F401

import harness as H  # noqa: E402
from harness.common import tool_call_verification  # noqa: E402
from harness.real_tools import validate_tool_envelope  # noqa: E402
from data_common import iter4_profile as P  # noqa: E402
from clustering import iter4_kmeans_tool as T  # noqa: E402


def _make_synthetic_clean_dataset(clean_dir, n_users=160, t1=974862386, seed=7):
    """生成含 10 种受支持电影类型的确定性合成清洗数据集，供端到端与批量测试使用。"""
    rng = np.random.RandomState(seed)
    os.makedirs(clean_dir, exist_ok=True)
    users = list(range(1, n_users + 1))
    with open(os.path.join(clean_dir, 'users.dat'), 'w', encoding='latin-1') as f:
        for u in users:
            f.write('%d::M::25::1::10001\n' % u)

    movies = []
    mid = 1
    for g in P.FEATURE_ORDER:
        movies.append((mid, 'Single_%s (2000)' % g, [g]))
        mid += 1
    for i, g in enumerate(P.FEATURE_ORDER):
        g2 = P.FEATURE_ORDER[(i + 1) % len(P.FEATURE_ORDER)]
        movies.append((mid, 'Pair_%d (2000)' % i, [g, g2]))
        mid += 1
    with open(os.path.join(clean_dir, 'movies.dat'), 'w', encoding='latin-1') as f:
        for m_id, title, gs in movies:
            f.write('%d::%s::%s\n' % (m_id, title, '|'.join(gs)))

    batch_indices = [P.FEATURE_ORDER.index(g) for g in P.BATCH_GENRES]
    ratings_lines = []
    for u in users:
        z1 = float(rng.normal(0.0, 1.0))
        z2 = float(rng.normal(0.0, 1.0))
        ts_cursor = t1 - 100
        for j, b_idx in enumerate(batch_indices):
            extra = int(max(0, round(3 + 2.5 * z1 * ((j % 3) - 1)
                                     + 2.0 * z2 * ((j % 2) * 2 - 1))))
            cnt = 5 + extra
            m_single = b_idx + 1
            for _ in range(cnt):
                ratings_lines.append('%d::%d::5::%d\n' % (u, m_single, ts_cursor))
                ts_cursor -= 1
        for k in range(3):
            m_pair = 19 + ((u + k) % 18)
            ratings_lines.append('%d::%d::4::%d\n' % (u, m_pair, ts_cursor))
            ts_cursor -= 1
            ratings_lines.append('%d::%d::2::%d\n' % (u, 1 + ((u + k) % 18), ts_cursor))
            ts_cursor -= 1

    with open(os.path.join(clean_dir, 'ratings.dat'), 'w', encoding='latin-1') as f:
        f.writelines(ratings_lines)


def _three_cluster_arrays(test_per_cluster=10):
    rng = np.random.RandomState(2026)
    centers = np.zeros((3, 18), dtype=np.float64)
    centers[0, 0] = 6.0
    centers[1, 1] = 6.0
    centers[2, 2] = 6.0

    def make(n_per_cluster):
        blocks = []
        for c in centers:
            blocks.append(c + rng.normal(0.0, 0.05, size=(n_per_cluster, 18)))
        return np.vstack(blocks)

    X_fit = make(30)
    X_val = make(10)
    X_test = make(test_per_cluster)
    return (
        list(range(1, 91)), X_fit,
        list(range(101, 131)), X_val,
        list(range(201, 201 + 3 * test_per_cluster)), X_test,
    )


class TestIter4KMeansCoreAlgorithms(unittest.TestCase):

    def test_fixed_kmeans_parameters(self):
        model = T.make_kmeans_model(4)
        params = model.get_params()
        self.assertEqual(params['n_clusters'], 4)
        self.assertEqual(params['init'], 'k-means++')
        self.assertEqual(params['random_state'], 42)
        self.assertEqual(params['n_init'], 20)
        self.assertEqual(params['max_iter'], 300)
        self.assertEqual(params['tol'], 1e-4)
        self.assertEqual(params['algorithm'], 'lloyd')
        self.assertEqual(T.KMEANS_PARAMS['init'], 'k-means++')
        self.assertEqual(T.KMEANS_PARAMS['n_init'], 20)
        self.assertEqual(T.KMEANS_PARAMS['max_iter'], 300)
        self.assertEqual(T.KMEANS_PARAMS['tol'], 1e-4)
        self.assertEqual(T.KMEANS_PARAMS['algorithm'], 'lloyd')
        self.assertEqual(T.KMEANS_PARAMS['random_state'], 42)

    def test_select_best_k_tie_rule_within_1e12_takes_smaller_k(self):
        results = [
            {'k': 2, 'valid': True, 'validation_silhouette': 0.5},
            {'k': 3, 'valid': True, 'validation_silhouette': 0.5 + 5e-13},
            {'k': 4, 'valid': False, 'validation_silhouette': None},
            {'k': 5, 'valid': True, 'validation_silhouette': 0.4},
        ]
        selected, ties, best = T.select_best_k(results)
        self.assertEqual(selected, 2)
        self.assertEqual(ties, [2, 3])
        self.assertAlmostEqual(best, 0.5 + 5e-13)

        results[1]['validation_silhouette'] = 0.5 + 2e-12
        selected2, ties2, _ = T.select_best_k(results)
        self.assertEqual(selected2, 3)
        self.assertEqual(ties2, [3])

        self.assertEqual(T.select_best_k([
            {'k': 2, 'valid': False, 'validation_silhouette': None},
        ]), (None, [], None))

    def test_top_centroid_types_tie_break_by_genre_name_ascending(self):
        weights = [0.0] * len(P.FEATURE_ORDER)
        for name, value in (('Action', 0.5), ('Comedy', 0.5),
                            ('Drama', 0.5), ('Horror', 0.2)):
            weights[P.FEATURE_ORDER.index(name)] = value
        top = T.top_centroid_types(weights)
        self.assertEqual([x['genre'] for x in top], ['Action', 'Comedy', 'Drama'])
        self.assertEqual([x['weight'] for x in top], [0.5, 0.5, 0.5])

    def test_equidistant_audit_indices_boundaries(self):
        self.assertEqual(T.equidistant_audit_indices(0), [])
        self.assertEqual(T.equidistant_audit_indices(1), [0])
        self.assertEqual(T.equidistant_audit_indices(5), [0, 1, 2, 3, 4])
        self.assertEqual(T.equidistant_audit_indices(32), list(range(32)))

        idx_100 = T.equidistant_audit_indices(100)
        self.assertEqual(len(idx_100), 32)
        self.assertEqual(idx_100[0], 0)
        self.assertEqual(idx_100[-1], 99)
        self.assertEqual(idx_100, [(i * 99) // 31 for i in range(32)])
        self.assertTrue(all(a < b for a, b in zip(idx_100, idx_100[1:])))

    def test_three_cluster_evaluation_outputs_required_metrics(self):
        fit_uids, X_fit, val_uids, X_val, test_uids, X_test = _three_cluster_arrays()
        res = T.evaluate_kmeans_arrays(
            fit_uids, X_fit, val_uids, X_val, test_uids, X_test)
        self.assertFalse(res['degenerate'])
        self.assertEqual(res['selected_k'], 3)
        self.assertEqual([c['k'] for c in res['candidate_k_results']],
                         [2, 3, 4, 5, 6])
        self.assertTrue(all(c['valid'] for c in res['candidate_k_results']))
        self.assertGreater(res['validation_silhouette'], 0.9)
        self.assertGreater(res['test_silhouette'], 0.9)
        self.assertLess(res['test_mean_squared_centroid_distance'], 0.1)
        self.assertEqual(len(res['clusters']), 3)
        self.assertEqual(sum(c['test_user_count'] for c in res['clusters']), 30)
        self.assertAlmostEqual(
            sum(c['test_user_ratio'] for c in res['clusters']), 1.0)
        for cluster in res['clusters']:
            self.assertEqual(len(cluster['top_types']), 3)
        self.assertEqual(len(res['test_users']), 30)
        self.assertEqual(len(res['audit_users']), 30)
        self.assertEqual(res['audit_statistics']['audit_user_count'], 30)
        self.assertEqual(res['audit_statistics']['needs_review_count'], 0)
        expected_worst = min(
            res['audit_users'],
            key=lambda r: (r['silhouette'], r['user_id']))
        self.assertEqual(res['audit_statistics']['worst_audit_user_id'],
                         expected_worst['user_id'])
        self.assertEqual(
            res['audit_statistics']['worst_audit_user_silhouette'],
            expected_worst['silhouette'])

    def test_negative_silhouette_marked_and_worst_tie_takes_smaller_user_id(self):
        fit_uids, X_fit, val_uids, X_val, test_uids, X_test = _three_cluster_arrays()
        fake_samples = np.full(30, 0.25, dtype=np.float64)
        fake_samples[3] = -0.5
        fake_samples[7] = -0.5
        with mock.patch('sklearn.metrics.silhouette_score', return_value=0.3), \
             mock.patch('sklearn.metrics.silhouette_samples',
                        return_value=fake_samples):
            res = T.evaluate_kmeans_arrays(
                fit_uids, X_fit, val_uids, X_val, test_uids, X_test)
        stats = res['audit_statistics']
        self.assertEqual(stats['needs_review_count'], 2)
        self.assertEqual(stats['audit_needs_review_count'], 2)
        # 30 名测试用户全部在抽查范围内；两个并列最低分取 UserID 较小者
        self.assertEqual(stats['worst_audit_user_id'], test_uids[3])
        self.assertEqual(stats['worst_audit_user_silhouette'], -0.5)
        self.assertTrue(res['audit_users'][3]['needs_review'])
        self.assertEqual(sum(1 for u in res['audit_users']
                             if u['silhouette'] < 0), 2)

    def test_validation_one_cluster_and_fit_empty_cluster_reasons(self):
        one = np.zeros(18)
        X_fit = np.vstack([
            one,
            np.array([10.0] + [0.0] * 17),
            np.array([0.0, 10.0] + [0.0] * 16),
        ])
        X_val = np.vstack([
            one,
            np.array([0.1] + [0.0] * 17),
            np.array([10.0] + [0.0] * 17),
            np.array([10.1] + [0.0] * 17),
        ])
        res = T.evaluate_kmeans_arrays(
            [1, 2, 3], X_fit, [4, 5, 6, 7], X_val,
            [8, 9, 10, 11], X_val.copy())
        by_k = {c['k']: c for c in res['candidate_k_results']}
        self.assertFalse(by_k[2]['valid'])
        self.assertIn('验证集仅分配到 1 个簇', by_k[2]['invalid_reason'])
        self.assertTrue(by_k[3]['valid'])

        # 拟合点完全重复时 KMeans 无法形成 K 个非空簇，必须判无效而非带入比较
        X_fit_dup = np.zeros((4, 18))
        res2 = T.evaluate_kmeans_arrays(
            [1, 2, 3, 4], X_fit_dup, [5, 6, 7, 8], X_val,
            [9, 10, 11, 12], X_val.copy())
        self.assertTrue(res2['degenerate'])
        self.assertIn('非空簇',
                      res2['candidate_k_results'][0]['invalid_reason'])

    def test_only_fit_used_for_training_and_validation_for_selection(self):
        from sklearn.cluster import KMeans
        fit_uids, X_fit, val_uids, X_val, test_uids, X_test = _three_cluster_arrays()
        fit_inputs = []
        val_inputs = []
        test_inputs = []
        real_fit = KMeans.fit

        def spy_fit(self, X, y=None, sample_weight=None):
            fit_inputs.append(np.asarray(X).copy())
            return real_fit(self, X, y=y, sample_weight=sample_weight)

        def spy_score(X, labels, metric='euclidean'):
            val_inputs.append(np.asarray(X).copy())
            return 0.5

        def spy_samples(X, labels, metric='euclidean'):
            test_inputs.append(np.asarray(X).copy())
            return np.full(len(X), 0.5)

        with mock.patch.object(KMeans, 'fit', spy_fit), \
             mock.patch('sklearn.metrics.silhouette_score',
                        side_effect=spy_score), \
             mock.patch('sklearn.metrics.silhouette_samples',
                        side_effect=spy_samples):
            T.evaluate_kmeans_arrays(
                fit_uids, X_fit, val_uids, X_val, test_uids, X_test)

        self.assertTrue(fit_inputs)
        self.assertTrue(all(np.array_equal(a, X_fit) for a in fit_inputs))
        self.assertTrue(val_inputs)
        self.assertTrue(all(np.array_equal(a, X_val) for a in val_inputs))
        self.assertEqual(len(test_inputs), 1)
        self.assertTrue(np.array_equal(test_inputs[0], X_test))

    def test_test_split_does_not_affect_fit_or_selection(self):
        fit_uids, X_fit, val_uids, X_val, test_uids, X_test = _three_cluster_arrays()
        base = T.evaluate_kmeans_arrays(
            fit_uids, X_fit, val_uids, X_val, test_uids, X_test)
        changed = T.evaluate_kmeans_arrays(
            fit_uids, X_fit, val_uids, X_val, test_uids, X_test + 50.0)
        self.assertEqual(base['selected_k'], changed['selected_k'])
        self.assertEqual(base['validation_silhouette'],
                         changed['validation_silhouette'])
        self.assertEqual(base['cluster_centers'], changed['cluster_centers'])
        self.assertEqual(base['fit_cluster_sizes'], changed['fit_cluster_sizes'])
        self.assertNotEqual(base['test_silhouette'], changed['test_silhouette'])
        self.assertNotEqual(base['test_mean_squared_centroid_distance'],
                            changed['test_mean_squared_centroid_distance'])

    def test_user_input_order_invariance(self):
        fit_uids, X_fit, val_uids, X_val, test_uids, X_test = _three_cluster_arrays()
        base = T.evaluate_kmeans_arrays(
            fit_uids, X_fit, val_uids, X_val, test_uids, X_test)
        rng = np.random.RandomState(99)
        pf = rng.permutation(len(fit_uids))
        pv = rng.permutation(len(val_uids))
        pt = rng.permutation(len(test_uids))
        shuffled = T.evaluate_kmeans_arrays(
            [fit_uids[i] for i in pf], X_fit[pf],
            [val_uids[i] for i in pv], X_val[pv],
            [test_uids[i] for i in pt], X_test[pt])
        for key in ('selected_k', 'validation_silhouette', 'test_silhouette',
                    'test_mean_squared_centroid_distance', 'cluster_centers',
                    'fit_cluster_sizes', 'clusters', 'audit_statistics',
                    'test_users'):
            self.assertEqual(base[key], shuffled[key], key)

    def test_tie_selection_reports_selected_candidate_silhouette(self):
        fit_uids, X_fit, val_uids, X_val, test_uids, X_test = _three_cluster_arrays()
        scores = [0.7, 0.7 + 5e-13, 0.6, 0.5, 0.4]
        calls = {'i': 0}

        def fake_score(X, labels, metric='euclidean'):
            value = scores[calls['i']]
            calls['i'] += 1
            return value

        with mock.patch('sklearn.metrics.silhouette_score', side_effect=fake_score):
            res = T.evaluate_kmeans_arrays(
                fit_uids, X_fit, val_uids, X_val, test_uids, X_test)
        self.assertEqual(res['selected_k'], 2)
        self.assertEqual(res['validation_silhouette'], 0.7)
        self.assertAlmostEqual(res['best_validation_silhouette'], 0.7 + 5e-13)
        self.assertEqual(res['candidate_k_results'][0]['validation_silhouette'],
                         0.7)

    def test_negative_silhouette_outside_audit_counts_all_test_users(self):
        fit_uids, X_fit, val_uids, X_val, test_uids, X_test = (
            _three_cluster_arrays(test_per_cluster=20))
        self.assertEqual(len(test_uids), 60)
        fake_samples = np.full(60, 0.3, dtype=np.float64)
        fake_samples[2] = -0.9
        audit_indices = T.equidistant_audit_indices(60)
        self.assertNotIn(2, audit_indices)
        with mock.patch('sklearn.metrics.silhouette_score', return_value=0.3), \
             mock.patch('sklearn.metrics.silhouette_samples',
                        return_value=fake_samples):
            res = T.evaluate_kmeans_arrays(
                fit_uids, X_fit, val_uids, X_val, test_uids, X_test)
        stats = res['audit_statistics']
        self.assertEqual(stats['needs_review_count'], 1)
        self.assertEqual(stats['audit_needs_review_count'], 0)
        self.assertEqual(len(res['test_users']), 60)
        self.assertTrue(all(u['silhouette'] is not None
                            for u in res['test_users']))

    def test_invalid_candidates_record_reason_and_no_fabricated_selection(self):
        rng = np.random.RandomState(3)
        X_fit = rng.normal(size=(1, 18))
        X_val = rng.normal(size=(5, 18))
        X_test = rng.normal(size=(5, 18))
        res = T.evaluate_kmeans_arrays(
            [1], X_fit, [2, 3, 4, 5, 6], X_val, [7, 8, 9, 10, 11], X_test)
        self.assertTrue(res['degenerate'])
        self.assertIsNone(res.get('selected_k'))
        for entry in res['candidate_k_results']:
            self.assertFalse(entry['valid'])
            self.assertIn('超过拟合用户数', entry['invalid_reason'])

        # 拟合样本足够：K=2 有效，K=4..6 因 K > n_fit 记录原因并排除比较
        X_fit2 = np.zeros((3, 18))
        X_fit2[0, 0] = 0.0
        X_fit2[1, 0] = 10.0
        X_fit2[2, 1] = 10.0
        one = np.zeros(18)
        X_val2 = np.vstack([
            one, np.array([0.1] + [0.0] * 17),
            np.array([10.0] + [0.0] * 17),
            np.array([10.1] + [0.0] * 17),
        ])
        X_test2 = X_val2.copy()
        res2 = T.evaluate_kmeans_arrays(
            [1, 2, 3], X_fit2, [4, 5, 6, 7], X_val2,
            [8, 9, 10, 11], X_test2)
        self.assertFalse(res2['degenerate'])
        by_k = {c['k']: c for c in res2['candidate_k_results']}
        self.assertTrue(by_k[3]['valid'])
        self.assertEqual(res2['selected_k'], 3)
        self.assertFalse(by_k[4]['valid'])
        self.assertIn('超过拟合用户数', by_k[4]['invalid_reason'])


class TestIter4KMeansToolContractAndHarnessIntegration(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clean_dir = os.path.join(self.tmp.name, 'clean')
        self.art_dir = os.path.join(self.tmp.name, 'agent', 'artifacts', 'iter4')
        _make_synthetic_clean_dataset(self.clean_dir, n_users=160, t1=P.DEFAULT_T1)
        P.build_iter4_profile_and_split(
            clean_dir=self.clean_dir,
            artifact_dir=self.art_dir,
            data_version=P.DEFAULT_DATA_VERSION,
            profile_version=P.DEFAULT_PROFILE_VERSION,
            split_id=P.DEFAULT_SPLIT_ID,
            t1=P.DEFAULT_T1,
        )
        self.env_patch = {
            'ML_ITER4_REPO_ROOT': self.tmp.name,
            'ML_ITER4_ARTIFACT_DIR': self.art_dir,
            'ML_ITER4_OUTPUT_ROOT': self.tmp.name,
        }

    def _payload(self, genre='Action', run_id='test-run-1', **overrides):
        p = {
            'genre': genre,
            'data_version': P.DEFAULT_DATA_VERSION,
            'profile_version': P.DEFAULT_PROFILE_VERSION,
            'split_id': P.DEFAULT_SPLIT_ID,
            't1': P.DEFAULT_T1,
            'experiment_run_id': run_id,
            'output_uri': 'reports/iter4/%s/%s/%s' % (run_id, T.TOOL_NAME, genre),
        }
        p.update(overrides)
        return p

    def test_rejects_multi_genre_and_invalid_inputs(self):
        res_multi = T.run_kmeans_genre_evaluation(
            self._payload(genres=['Action', 'Comedy']))
        self.assertEqual(res_multi['status'], 'INVALID_INPUT')
        self.assertEqual(res_multi['error']['code'], 'INVALID_INPUT')

        res_bad_genre = T.run_kmeans_genre_evaluation(
            self._payload(genre='Documentary'))
        self.assertEqual(res_bad_genre['status'], 'INVALID_INPUT')

        res_bad_t1 = T.run_kmeans_genre_evaluation(
            self._payload(t1='2000-11-22'))
        self.assertEqual(res_bad_t1['status'], 'INVALID_INPUT')

        p_missing = self._payload()
        p_missing.pop('split_id')
        res_missing = T.run_kmeans_genre_evaluation(p_missing)
        self.assertEqual(res_missing['status'], 'INVALID_INPUT')

        res_unknown = T.run_kmeans_genre_evaluation(
            self._payload(unexpected='x'))
        self.assertEqual(res_unknown['status'], 'INVALID_INPUT')

    def test_missing_profile_returns_data_unavailable(self):
        env_patch = {
            'ML_ITER4_REPO_ROOT': self.tmp.name,
            'ML_ITER4_ARTIFACT_DIR': os.path.join(self.tmp.name, 'empty_art'),
            'ML_ITER4_OUTPUT_ROOT': self.tmp.name,
        }
        with mock.patch.dict(os.environ, env_patch):
            payload = self._payload()
            res = T.run_kmeans_genre_evaluation(payload)
        self.assertEqual(res['status'], 'DATA_UNAVAILABLE')
        validate_tool_envelope(res, tool_name=T.TOOL_NAME, payload=payload)

    def test_insufficient_samples_returns_insufficient_data_without_fabrication(self):
        small_clean = os.path.join(self.tmp.name, 'small_clean')
        small_art = os.path.join(self.tmp.name, 'small_art')
        _make_synthetic_clean_dataset(small_clean, n_users=8, t1=P.DEFAULT_T1)
        P.build_iter4_profile_and_split(
            clean_dir=small_clean, artifact_dir=small_art,
            data_version=P.DEFAULT_DATA_VERSION,
            profile_version='small-prof', split_id='small-split',
            t1=P.DEFAULT_T1,
        )
        env_patch = {
            'ML_ITER4_REPO_ROOT': self.tmp.name,
            'ML_ITER4_ARTIFACT_DIR': small_art,
            'ML_ITER4_OUTPUT_ROOT': self.tmp.name,
        }
        with mock.patch.dict(os.environ, env_patch):
            payload = self._payload(profile_version='small-prof',
                                    split_id='small-split', run_id='small-run')
            res = T.run_kmeans_genre_evaluation(payload)
        self.assertEqual(res['status'], 'INSUFFICIENT_DATA')
        self.assertIsNotNone(res['error'])
        self.assertIsNone(res['summary']['selected_k'])
        validate_tool_envelope(res, tool_name=T.TOOL_NAME, payload=payload)

    def test_success_report_detail_and_determinism(self):
        payload = self._payload(run_id='b-action-1')
        with mock.patch.dict(os.environ, self.env_patch):
            res = T.run_kmeans_genre_evaluation(payload)
        self.assertEqual(res['status'], 'SUCCESS', res)
        self.assertEqual(res['tool_name'], T.TOOL_NAME)
        self.assertEqual(res['tool_version'], T.TOOL_VERSION)
        validate_tool_envelope(res, tool_name=T.TOOL_NAME, payload=payload)

        summary = res['summary']
        for key in ('fit_user_count', 'validation_user_count', 'test_user_count',
                    'candidate_k_results', 'selected_k', 'validation_silhouette',
                    'test_silhouette', 'test_mean_squared_centroid_distance',
                    'clusters', 'needs_review_count', 'audit_user_count',
                    'worst_audit_user_id', 'worst_audit_user_silhouette'):
            self.assertIn(key, summary)
        self.assertEqual([c['k'] for c in summary['candidate_k_results']],
                         [2, 3, 4, 5, 6])
        self.assertEqual(len(summary['clusters']), summary['selected_k'])
        selected_candidate = next(
            c for c in summary['candidate_k_results']
            if c['k'] == summary['selected_k'])
        self.assertEqual(summary['validation_silhouette'],
                         selected_candidate['validation_silhouette'])
        self.assertEqual(summary['audit_user_count'],
                         min(T.MAX_AUDIT_USERS, summary['test_user_count']))

        rep_file = os.path.join(self.tmp.name, *res['report_uri'].split('/'))
        det_file = os.path.join(self.tmp.name, *res['detail_uri'].split('/'))
        self.assertTrue(os.path.isfile(rep_file))
        self.assertTrue(os.path.isfile(det_file))
        with open(rep_file, 'r', encoding='utf-8') as f:
            rep = json.load(f)
        with open(det_file, 'r', encoding='utf-8') as f:
            det = json.load(f)
        self.assertEqual(rep['summary'], summary)
        self.assertEqual(len(rep['candidate_k_results']), 5)
        self.assertEqual(len(det['audit_users']), summary['audit_user_count'])
        self.assertEqual(len(det['test_users']), summary['test_user_count'])
        self.assertEqual(len(det['split_user_ids']['fit']),
                         summary['fit_user_count'])
        self.assertEqual(len(det['split_user_ids']['validation']),
                         summary['validation_user_count'])
        self.assertEqual(len(det['split_user_ids']['test']),
                         summary['test_user_count'])
        self.assertEqual(len(det['cluster_centers']), summary['selected_k'])
        self.assertTrue(all(len(c) == 18 for c in det['cluster_centers']))
        self.assertIn('model_uri', rep)
        self.assertIn('model_spec_uri', rep)
        self.assertIn('environment', rep)
        self.assertIn('scikit_learn', rep['environment'])
        self.assertIn('numpy', rep['environment'])
        self.assertEqual(res['metrics']['model_uri'], rep['model_uri'])
        model_file = os.path.join(self.tmp.name, *rep['model_uri'].split('/'))
        self.assertTrue(os.path.isfile(model_file))
        loaded_model = joblib.load(model_file)
        self.assertEqual(loaded_model.n_clusters, summary['selected_k'])
        self.assertEqual(loaded_model.cluster_centers_.shape,
                         (summary['selected_k'], 18))
        spec_file = os.path.join(self.tmp.name,
                                 *rep['model_spec_uri'].split('/'))
        self.assertTrue(os.path.isfile(spec_file))
        with open(spec_file, 'r', encoding='utf-8') as f:
            model_spec = json.load(f)
        self.assertEqual(model_spec['selected_k'], summary['selected_k'])
        self.assertEqual(model_spec['feature_order'], list(P.FEATURE_ORDER))
        self.assertEqual(model_spec['kmeans_params'], T.KMEANS_PARAMS)
        self.assertEqual(len(model_spec['cluster_centers']),
                         summary['selected_k'])

        # 同类型再跑一次（不同 run_id），核心 summary 应逐字段一致
        with mock.patch.dict(os.environ, self.env_patch):
            res2 = T.run_kmeans_genre_evaluation(
                self._payload(run_id='b-action-2'))
        self.assertEqual(res['summary'], res2['summary'])

    def test_partial_when_test_silhouette_unavailable_and_empty_cluster_invalid(self):
        a = [0.0] * 18
        b = [10.0] + [0.0] * 17
        rows = {
            'fit': [
                {'user_id': i + 1, 'vector': a if i % 2 == 0 else b}
                for i in range(10)
            ],
            'validation': [
                {'user_id': 101 + i, 'vector': a if i % 2 == 0 else b}
                for i in range(6)
            ],
            # 测试用户全部落在同一个簇：测试轮廓系数不可计算 -> PARTIAL
            'test': [
                {'user_id': 201 + i, 'vector': list(a)}
                for i in range(6)
            ],
        }
        with mock.patch.object(T.P, 'select_genre_splits', return_value=rows):
            with mock.patch.dict(os.environ, self.env_patch):
                res = T.run_kmeans_genre_evaluation(
                    self._payload(run_id='partial-run'))
        self.assertEqual(res['status'], 'PARTIAL')
        self.assertIsNone(res['summary']['test_silhouette'])
        self.assertIsNone(res['summary']['needs_review_count'])
        self.assertIsNone(res['summary']['worst_audit_user_id'])
        self.assertEqual(res['error']['code'], 'PARTIAL_RESULT')
        by_k = {c['k']: c for c in res['summary']['candidate_k_results']}
        self.assertFalse(by_k[3]['valid'])
        self.assertIn('非空簇', by_k[3]['invalid_reason'])
        rep_file = os.path.join(self.tmp.name, *res['report_uri'].split('/'))
        with open(rep_file, 'r', encoding='utf-8') as f:
            rep = json.load(f)
        self.assertEqual(rep['status'], 'PARTIAL')
        self.assertIsNone(rep['full_test_metrics']['test_silhouette'])

    def test_cli_stdin_protocol(self):
        script = os.path.join(
            _paths.REPO_DIR, 'agent', 'tools', 'clustering',
            'iter4_kmeans_tool.py')
        env = dict(os.environ)
        env.update({
            'ML_ITER4_REPO_ROOT': self.tmp.name,
            'ML_ITER4_ARTIFACT_DIR': self.art_dir,
            'ML_ITER4_OUTPUT_ROOT': self.tmp.name,
        })
        payload = self._payload(genre='Drama', run_id='stdin-run')
        proc = subprocess.run(
            [sys.executable, script, '--stdin'],
            input=json.dumps(payload),
            capture_output=True, text=True, encoding='utf-8', env=env, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        res = json.loads(proc.stdout)
        self.assertEqual(res['status'], 'SUCCESS')
        validate_tool_envelope(res, tool_name=T.TOOL_NAME, payload=payload)

    def test_harness_auto_discovery_single_and_ten_genre_batch(self):
        repo_root = _paths.REPO_DIR
        status = H.describe_real_tool_status(repo_root_path=repo_root)
        self.assertTrue(status['evaluate_kmeans_for_genre']['available'], status)
        self.assertIn('iter4_kmeans_tool:run_kmeans_genre_evaluation',
                      status['evaluate_kmeans_for_genre']['source'])

        registry = H.build_real_registry(repo_root_path=repo_root, auto_discover=True)
        with mock.patch.dict(os.environ, self.env_patch):
            adapter_s = H.HarnessAdapter(registry, 'b-e5-real-action')
            r_act = adapter_s.invoke_tool('evaluate_kmeans_for_genre', {
                'genre': 'Action',
                'data_version': P.DEFAULT_DATA_VERSION,
                'profile_version': P.DEFAULT_PROFILE_VERSION,
                'split_id': P.DEFAULT_SPLIT_ID,
                't1': P.DEFAULT_T1,
            })
            self.assertEqual(r_act['status'], 'SUCCESS', r_act)
            self.assertEqual(r_act['tool_version'], T.TOOL_VERSION)
            rep_file = os.path.join(self.tmp.name, *r_act['report_uri'].split('/'))
            det_file = os.path.join(self.tmp.name, *r_act['detail_uri'].split('/'))
            self.assertTrue(os.path.isfile(rep_file))
            self.assertTrue(os.path.isfile(det_file))

            adapter_b = H.HarnessAdapter(registry, 'b-e7-real-batch')
            batch_results = []
            for genre in P.BATCH_GENRES:
                r = adapter_b.invoke_tool('evaluate_kmeans_for_genre', {
                    'genre': genre,
                    'data_version': P.DEFAULT_DATA_VERSION,
                    'profile_version': P.DEFAULT_PROFILE_VERSION,
                    'split_id': P.DEFAULT_SPLIT_ID,
                    't1': P.DEFAULT_T1,
                })
                self.assertEqual(r['status'], 'SUCCESS', r)
                batch_results.append(r)

            ver = tool_call_verification(
                adapter_b, 10,
                expected_tool_name='evaluate_kmeans_for_genre',
                expected_genres=list(P.BATCH_GENRES),
                require_genre_order=True,
            )
            self.assertTrue(ver['all_checks_passed'], ver)
            report_uris = {r['report_uri'] for r in batch_results}
            self.assertEqual(len(report_uris), 10)
            for r in batch_results:
                self.assertTrue(os.path.isfile(
                    os.path.join(self.tmp.name, *r['report_uri'].split('/'))))
                self.assertTrue(os.path.isfile(
                    os.path.join(self.tmp.name, *r['detail_uri'].split('/'))))

    @unittest.skipUnless(
        os.environ.get('ML_NODE') or shutil.which('node'),
        '未找到 node 可执行文件，跳过标准/PTC 真实工具等价性联调')
    def test_standard_vs_ptc_real_kmeans_equivalence_special_and_batch(self):
        """端到端双模式联调：使用真实 evaluate_kmeans_for_genre 验证 E5↔E6 与 E7↔E8。"""
        registry = H.build_real_registry(
            repo_root_path=_paths.REPO_DIR, auto_discover=True)

        def make_standard_model(genres):
            step = {'i': 0}

            def call(messages, tools):
                i = step['i']
                step['i'] += 1
                if i == 0:
                    return {
                        'id': 'std-req-1',
                        'model': 'fake-model',
                        'choices': [{
                            'index': 0,
                            'finish_reason': 'tool_calls',
                            'message': {
                                'role': 'assistant',
                                'content': '',
                                'tool_calls': [
                                    {
                                        'id': 'call_%d' % idx,
                                        'type': 'function',
                                        'function': {
                                            'name': T.TOOL_NAME,
                                            'arguments': json.dumps({
                                                'genre': g,
                                                'data_version': P.DEFAULT_DATA_VERSION,
                                                'profile_version': P.DEFAULT_PROFILE_VERSION,
                                                'split_id': P.DEFAULT_SPLIT_ID,
                                                't1': P.DEFAULT_T1,
                                            }),
                                        },
                                    }
                                    for idx, g in enumerate(genres)
                                ],
                            },
                        }],
                        'usage': {'prompt_tokens': 100, 'completion_tokens': 50,
                                  'total_tokens': 150},
                    }
                return {
                    'id': 'std-req-2',
                    'model': 'fake-model',
                    'choices': [{
                        'index': 0,
                        'finish_reason': 'stop',
                        'message': {'role': 'assistant', 'content': 'done'},
                    }],
                    'usage': {'prompt_tokens': 200, 'completion_tokens': 40,
                              'total_tokens': 240},
                }
            return call

        def make_ptc_model(genres):
            step = {'i': 0}
            ts_code = (
                'const genres: string[] = %s;\n'
                'const rows: Record<string, unknown>[] = [];\n'
                'for (const g of genres) {\n'
                '  const res = await invokeTool("evaluate_kmeans_for_genre", {\n'
                '    genre: g,\n'
                '    data_version: "%s",\n'
                '    profile_version: "%s",\n'
                '    split_id: "%s",\n'
                '    t1: %d,\n'
                '  });\n'
                '  rows.push({ genre: g, status: res.status, summary: res.summary });\n'
                '}\n'
                'export default { rows };\n'
            ) % (json.dumps(list(genres)), P.DEFAULT_DATA_VERSION,
                 P.DEFAULT_PROFILE_VERSION, P.DEFAULT_SPLIT_ID, P.DEFAULT_T1)

            def call(messages, tools):
                i = step['i']
                step['i'] += 1
                if i == 0:
                    return {
                        'id': 'ptc-req-1',
                        'model': 'fake-model',
                        'choices': [{
                            'index': 0,
                            'finish_reason': 'stop',
                            'message': {
                                'role': 'assistant',
                                'content': '```ts\n' + ts_code + '```',
                            },
                        }],
                        'usage': {'prompt_tokens': 110, 'completion_tokens': 80,
                                  'total_tokens': 190},
                    }
                return {
                    'id': 'ptc-req-2',
                    'model': 'fake-model',
                    'choices': [{
                        'index': 0,
                        'finish_reason': 'stop',
                        'message': {'role': 'assistant', 'content': 'ptc done'},
                    }],
                    'usage': {'prompt_tokens': 150, 'completion_tokens': 40,
                              'total_tokens': 190},
                }
            return call

        frozen = H.load_frozen_config(root=_paths.REPO_DIR)
        # 注意：Harness 渲染冻结 Prompt 需要从真实仓库根目录读取模板，
        # 因此这里不能把 ML_ITER4_REPO_ROOT 指到临时目录。
        harness_env = {k: v for k, v in self.env_patch.items()
                       if k != 'ML_ITER4_REPO_ROOT'}
        with mock.patch.dict(os.environ, harness_env):
            r_e5 = H.run_experiment(
                frozen, 'E5', 'equiv-e5', registry,
                make_standard_model(['Action']),
                artifact_dir=os.path.join(self.tmp.name, 'art-e5'),
                model_id='fake-model', root=_paths.REPO_DIR)
            r_e6 = H.run_experiment(
                frozen, 'E6', 'equiv-e6', registry,
                make_ptc_model(['Action']),
                artifact_dir=os.path.join(self.tmp.name, 'art-e6'),
                model_id='fake-model', root=_paths.REPO_DIR)
            self.assertEqual(r_e5['status'], 'SUCCESS', r_e5)
            self.assertEqual(r_e6['status'], 'SUCCESS', r_e6)
            self.assertTrue(r_e5['verification']['all_checks_passed'])
            self.assertTrue(r_e6['verification']['all_checks_passed'])

            with open(os.path.join(
                self.tmp.name, 'reports', 'iter4', 'equiv-e5',
                T.TOOL_NAME, 'Action', 'report.json'), 'r', encoding='utf-8') as f:
                rep_e5 = json.load(f)
            with open(os.path.join(
                self.tmp.name, 'reports', 'iter4', 'equiv-e6',
                T.TOOL_NAME, 'Action', 'report.json'), 'r', encoding='utf-8') as f:
                rep_e6 = json.load(f)
            self.assertEqual(rep_e5['summary'], rep_e6['summary'])

            r_e7 = H.run_experiment(
                frozen, 'E7', 'equiv-e7', registry,
                make_standard_model(P.BATCH_GENRES),
                artifact_dir=os.path.join(self.tmp.name, 'art-e7'),
                model_id='fake-model', root=_paths.REPO_DIR)
            r_e8 = H.run_experiment(
                frozen, 'E8', 'equiv-e8', registry,
                make_ptc_model(P.BATCH_GENRES),
                artifact_dir=os.path.join(self.tmp.name, 'art-e8'),
                model_id='fake-model', root=_paths.REPO_DIR)
            self.assertEqual(r_e7['status'], 'SUCCESS', r_e7)
            self.assertEqual(r_e8['status'], 'SUCCESS', r_e8)
            self.assertTrue(r_e7['verification']['all_checks_passed'])
            self.assertTrue(r_e8['verification']['all_checks_passed'])

            for genre in P.BATCH_GENRES:
                with open(os.path.join(
                    self.tmp.name, 'reports', 'iter4', 'equiv-e7',
                    T.TOOL_NAME, genre, 'report.json'), 'r', encoding='utf-8') as f:
                    rep7 = json.load(f)
                with open(os.path.join(
                    self.tmp.name, 'reports', 'iter4', 'equiv-e8',
                    T.TOOL_NAME, genre, 'report.json'), 'r', encoding='utf-8') as f:
                    rep8 = json.load(f)
                self.assertEqual(rep7['summary'], rep8['summary'],
                                 'E7 vs E8 summary 不一致: %s' % genre)
                self.assertTrue(os.path.isfile(os.path.join(
                    self.tmp.name, 'reports', 'iter4', 'equiv-e8',
                    T.TOOL_NAME, genre, 'detail.json')))


if __name__ == '__main__':
    unittest.main()
