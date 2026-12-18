# -*- coding: utf-8 -*-
"""迭代四单类型 PCA 降维工具单元测试与 Harness 真实通道联调验证（成员A，M2）。"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

import _paths  # noqa: F401

import harness as H  # noqa: E402
from harness.common import tool_call_verification  # noqa: E402
from harness.real_tools import validate_tool_envelope  # noqa: E402
from data_common import iter4_profile as P  # noqa: E402
from dimensionality_reduction import iter4_pca_tool as T  # noqa: E402


def _make_synthetic_clean_dataset(clean_dir, n_users=160, t1=974862386, seed=7):
    """生成含 10 种受支持电影类型的确定性合成清洗数据集，供端到端与批量测试使用。"""
    rng = np.random.RandomState(seed)
    os.makedirs(clean_dir, exist_ok=True)
    users = list(range(1, n_users + 1))
    with open(os.path.join(clean_dir, 'users.dat'), 'w', encoding='latin-1') as f:
        for u in users:
            f.write('%d::M::25::1::10001\n' % u)

    # 36 部电影：前 18 部单类型，后 18 部双类型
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

    # 构造带低维潜在结构的用户评分（每用户对全部 10 个批量类型均有 >=5 条高分）
    batch_indices = [P.FEATURE_ORDER.index(g) for g in P.BATCH_GENRES]
    ratings_lines = []
    for u in users:
        # 2 维潜在偏好因子驱动各类型高分数量，让 PCA 有清晰可压缩结构
        z1 = float(rng.normal(0.0, 1.0))
        z2 = float(rng.normal(0.0, 1.0))
        ts_cursor = t1 - 100
        for j, b_idx in enumerate(batch_indices):
            extra = int(max(0, round(3 + 2.5 * z1 * ((j % 3) - 1) + 2.0 * z2 * ((j % 2) * 2 - 1))))
            cnt = 5 + extra
            m_single = b_idx + 1
            for _ in range(cnt):
                ratings_lines.append('%d::%d::5::%d\n' % (u, m_single, ts_cursor))
                ts_cursor -= 1
        # 补充几条非高分或双类型评分
        for k in range(3):
            m_pair = 19 + ((u + k) % 18)
            ratings_lines.append('%d::%d::4::%d\n' % (u, m_pair, ts_cursor))
            ts_cursor -= 1
            ratings_lines.append('%d::%d::2::%d\n' % (u, 1 + ((u + k) % 18), ts_cursor))
            ts_cursor -= 1

    with open(os.path.join(clean_dir, 'ratings.dat'), 'w', encoding='latin-1') as f:
        f.writelines(ratings_lines)


class TestIter4PCACoreAlgorithms(unittest.TestCase):

    def test_top_k_euclidean_tie_break_by_user_id_ascending(self):
        # 12 个拟合用户，其中 uid 20, 5, 12, 30 到查询点原点距离完全相同（都是 1.0）
        # 故意以乱序 fit_uids 传入，验证内部排序仍严格按 UserID 升序破平局
        fit_uids = [100, 20, 5, 12, 30, 1, 2, 3, 4, 6, 7, 8]
        fit_mat = np.zeros((12, 18), dtype=np.float64)
        # 6 个距离 0.5 的近邻（uid 1,2,3,4,6,7）
        for row_idx in (5, 6, 7, 8, 9, 10):
            fit_mat[row_idx, 0] = 0.5
        # 4 个并列距离 1.0 的近邻（uid 20, 5, 12, 30）
        fit_mat[1, 1] = 1.0  # uid 20
        fit_mat[2, 2] = 1.0  # uid 5
        fit_mat[3, 3] = 1.0  # uid 12
        fit_mat[4, 4] = 1.0  # uid 30
        # 2 个距离 2.0 的远点（uid 100, 8）
        fit_mat[0, 5] = 2.0
        fit_mat[11, 6] = 2.0

        query = np.zeros((1, 18), dtype=np.float64)
        top10 = T.retrieve_top_k_neighbors(fit_mat, fit_uids, query, k=10)[0]
        self.assertEqual(top10, [1, 2, 3, 4, 6, 7, 5, 12, 20, 30])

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
        # 严格递增且无重复
        self.assertTrue(all(a < b for a, b in zip(idx_100, idx_100[1:])))

    def test_low_rank_data_selects_dimension_2(self):
        # 构造严格 2 维子空间数据：d=2 应达到 100% 方差解释与 100% 近邻保留，RMSE≈0
        rng = np.random.RandomState(123)
        basis = np.zeros((2, 18), dtype=np.float64)
        basis[0, :9] = np.linspace(1.0, 2.0, 9)
        basis[1, 9:] = np.linspace(2.0, 1.0, 9)

        X_fit = rng.normal(0.0, 1.0, size=(60, 2)) @ basis
        X_val = rng.normal(0.0, 1.0, size=(20, 2)) @ basis
        X_test = rng.normal(0.0, 1.0, size=(40, 2)) @ basis

        res = T.evaluate_pca_arrays(
            fit_uids=list(range(1, 61)), fit_matrix=X_fit,
            val_uids=list(range(101, 121)), val_matrix=X_val,
            test_uids=list(range(201, 241)), test_matrix=X_test,
        )
        self.assertFalse(res['degenerate'])
        self.assertEqual([c['dimension'] for c in res['candidate_results']],
                         [2, 4, 6, 8, 10, 12])
        self.assertEqual(res['selected_dimension'], 2)
        self.assertFalse(res['fallback_to_full_dimension'])
        self.assertAlmostEqual(res['compression_ratio'], 1.0 - 2.0 / 18.0)
        self.assertAlmostEqual(res['full_test_metrics']['test_neighbor_retention'], 1.0)
        self.assertLess(res['full_test_metrics']['test_reconstruction_rmse'], 1e-12)
        self.assertEqual(res['full_test_metrics']['acceptance_status'], 'PASS')
        self.assertEqual(res['audit_statistics']['audit_user_count'], 32)
        self.assertEqual(res['audit_statistics']['fallback_candidate_count'], 0)
        # 所有抽查用户保留数均为 10，并列时最差用户取 UserID 最小者（201）
        self.assertEqual(res['audit_statistics']['worst_user_id'], 201)
        self.assertEqual(res['audit_statistics']['worst_user_retained_count'], 10)

    def test_no_candidate_meets_threshold_falls_back_to_18d(self):
        # 构造 18 维各向同性高斯噪声（18 个方向方差近似相等）：
        # 前 12 维累计解释方差比 < 0.80，因此六个候选都不达标，应回退保留 18 维
        rng = np.random.RandomState(99)
        # 构造正交等方差拟合矩阵（360x18），精确满足每个主成分方差相等 = 1/18
        # 12/18 = 0.6667 < 0.80，确保所有候选 2..12 都达不到 80% 累计解释方差比
        q, _ = np.linalg.qr(rng.normal(size=(360, 18)))
        X_fit = q * np.sqrt(359.0)
        X_val = rng.normal(0.0, 1.0, size=(40, 18))
        X_test = rng.normal(0.0, 1.0, size=(15, 18))

        res = T.evaluate_pca_arrays(
            fit_uids=list(range(1, 361)), fit_matrix=X_fit,
            val_uids=list(range(401, 441)), val_matrix=X_val,
            test_uids=list(range(501, 516)), test_matrix=X_test,
        )
        self.assertTrue(res['fallback_to_full_dimension'])
        self.assertEqual(res['selected_dimension'], 18)
        self.assertEqual(res['compression_ratio'], 0.0)
        self.assertAlmostEqual(res['full_test_metrics']['test_neighbor_retention'], 1.0)
        self.assertAlmostEqual(res['full_test_metrics']['test_reconstruction_rmse'], 0.0)
        self.assertEqual(res['full_test_metrics']['acceptance_status'], 'PASS')
        self.assertEqual(res['audit_statistics']['audit_user_count'], 15)

    def test_review_status_fallback_candidates_and_worst_user_tie_break(self):
        # 拟合集与验证集集中在 2 维子空间（因此选维 d=2），
        # 测试集在其余 16 维加明显扰动，验证 test_neighbor_retention < 0.80 -> REVIEW，
        # 且回退候选（<8）与最差用户并列规则准确。
        rng = np.random.RandomState(2026)
        X_fit = np.zeros((40, 18), dtype=np.float64)
        X_fit[:, :2] = rng.normal(0.0, 5.0, size=(40, 2))
        X_fit[:, 2:] = rng.normal(0.0, 0.4, size=(40, 16))

        X_val = np.zeros((20, 18), dtype=np.float64)
        X_val[:, :2] = rng.normal(0.0, 5.0, size=(20, 2))
        X_val[:, 2:] = rng.normal(0.0, 0.05, size=(20, 16))

        # 测试集在丢弃的 16 维上有大幅偏移，导致原空间与 2 维空间近邻差异大
        X_test = np.zeros((10, 18), dtype=np.float64)
        X_test[:, :2] = rng.normal(0.0, 1.0, size=(10, 2))
        X_test[:, 2:] = rng.normal(0.0, 4.0, size=(10, 16))
        # 使最后两个测试用户向量完全一致，测试最差用户并列（如命中则取较小 UserID）
        X_test[9] = X_test[8]

        res = T.evaluate_pca_arrays(
            fit_uids=list(range(1, 41)), fit_matrix=X_fit,
            val_uids=list(range(101, 121)), val_matrix=X_val,
            test_uids=list(range(301, 311)), test_matrix=X_test,
        )
        self.assertEqual(res['selected_dimension'], 2)
        self.assertEqual(res['full_test_metrics']['acceptance_status'], 'REVIEW')
        self.assertLess(res['full_test_metrics']['test_neighbor_retention'], 0.80)
        self.assertGreater(res['audit_statistics']['fallback_candidate_count'], 0)
        # 核对最差用户严格等于 min(retained_count, user_id)
        expected_worst = min(
            res['audit_users'], key=lambda r: (r['retained_count'], r['user_id']))
        self.assertEqual(res['audit_statistics']['worst_user_id'],
                         expected_worst['user_id'])
        self.assertEqual(res['audit_statistics']['worst_user_retained_count'],
                         expected_worst['retained_count'])
        for u in res['audit_users']:
            self.assertEqual(u['is_fallback_candidate'], u['retained_count'] < 8)
            self.assertEqual(len(u['original_top10']), 10)
            self.assertEqual(len(u['reduced_top10']), 10)


class TestIter4PCAToolContractAndHarnessIntegration(unittest.TestCase):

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
        res_multi = T.run_pca_genre_evaluation(
            self._payload(genres=['Action', 'Comedy']))
        self.assertEqual(res_multi['status'], 'INVALID_INPUT')
        self.assertEqual(res_multi['error']['code'], 'INVALID_INPUT')

        res_bad_genre = T.run_pca_genre_evaluation(self._payload(genre='Documentary'))
        self.assertEqual(res_bad_genre['status'], 'INVALID_INPUT')

        res_bad_t1 = T.run_pca_genre_evaluation(self._payload(t1='2000-11-22'))
        self.assertEqual(res_bad_t1['status'], 'INVALID_INPUT')

        p_missing = self._payload()
        p_missing.pop('split_id')
        res_missing = T.run_pca_genre_evaluation(p_missing)
        self.assertEqual(res_missing['status'], 'INVALID_INPUT')

    def test_missing_profile_returns_data_unavailable(self):
        env_patch = {
            'ML_ITER4_REPO_ROOT': self.tmp.name,
            'ML_ITER4_ARTIFACT_DIR': os.path.join(self.tmp.name, 'empty_art'),
        }
        with mock.patch.dict(os.environ, env_patch):
            payload = self._payload()
            res = T.run_pca_genre_evaluation(payload)
        self.assertEqual(res['status'], 'DATA_UNAVAILABLE')
        validate_tool_envelope(res, tool_name=T.TOOL_NAME, payload=payload)

    def test_insufficient_samples_returns_insufficient_data_without_fabrication(self):
        # 构造只有 12 个基础用户的微型数据，其中 Action fit < 10
        small_clean = os.path.join(self.tmp.name, 'small_clean')
        small_art = os.path.join(self.tmp.name, 'small_art')
        _make_synthetic_clean_dataset(small_clean, n_users=12, t1=P.DEFAULT_T1)
        P.build_iter4_profile_and_split(
            clean_dir=small_clean, artifact_dir=small_art,
            data_version=P.DEFAULT_DATA_VERSION,
            profile_version='small-prof', split_id='small-split',
            t1=P.DEFAULT_T1,
        )
        env_patch = {
            'ML_ITER4_REPO_ROOT': self.tmp.name,
            'ML_ITER4_ARTIFACT_DIR': small_art,
        }
        with mock.patch.dict(os.environ, env_patch):
            payload = self._payload(profile_version='small-prof',
                                    split_id='small-split', run_id='small-run')
            res = T.run_pca_genre_evaluation(payload)
        self.assertEqual(res['status'], 'INSUFFICIENT_DATA')
        self.assertIsNotNone(res['error'])
        self.assertIsNone(res['summary']['selected_dimension'])
        validate_tool_envelope(res, tool_name=T.TOOL_NAME, payload=payload)

    def test_harness_auto_discovery_single_and_ten_genre_batch(self):
        # 验证成员 C 的 real_tools.build_real_registry 自动发现真实 PCA 工具并跑通 1 次与 10 次调用
        repo_root = _paths.REPO_DIR
        status = H.describe_real_tool_status(repo_root_path=repo_root)
        self.assertTrue(status['evaluate_pca_for_genre']['available'], status)
        self.assertIn('iter4_pca_tool:run_pca_genre_evaluation',
                      status['evaluate_pca_for_genre']['source'])

        registry = H.build_real_registry(repo_root_path=repo_root, auto_discover=True)
        env_patch = {
            'ML_ITER4_OUTPUT_ROOT': self.tmp.name,
            'ML_ITER4_ARTIFACT_DIR': self.art_dir,
        }
        with mock.patch.dict(os.environ, env_patch):
            # 1) 专项 Action 单次调用
            adapter_s = H.HarnessAdapter(registry, 'e1-real-action')
            r_act = adapter_s.invoke_tool('evaluate_pca_for_genre', {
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
            with open(rep_file, 'r', encoding='utf-8') as f:
                rep = json.load(f)
            with open(det_file, 'r', encoding='utf-8') as f:
                det = json.load(f)
            self.assertIn('full_test_metrics', rep)
            self.assertIn('audit_statistics', rep)
            self.assertIn('pca_transformer', det)
            self.assertEqual(len(det['audit_users']),
                             r_act['summary']['audit_user_count'])

            # 2) 十类型按固定顺序独立调用十次，产物独立落盘
            adapter_b = H.HarnessAdapter(registry, 'e3-real-batch')
            batch_results = []
            for genre in P.BATCH_GENRES:
                r = adapter_b.invoke_tool('evaluate_pca_for_genre', {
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
                expected_tool_name='evaluate_pca_for_genre',
                expected_genres=list(P.BATCH_GENRES),
                require_genre_order=True,
            )
            self.assertTrue(ver['all_checks_passed'], ver)
            # 确认十份报告路径互不相同且全部落盘
            report_uris = {r['report_uri'] for r in batch_results}
            self.assertEqual(len(report_uris), 10)
            for r in batch_results:
                self.assertTrue(os.path.isfile(
                    os.path.join(self.tmp.name, *r['report_uri'].split('/'))))
                self.assertTrue(os.path.isfile(
                    os.path.join(self.tmp.name, *r['detail_uri'].split('/'))))

            # 3) 确定性复现检查：同类型再跑一次（不同 run_id）核心 summary 逐字段一致
            adapter_s2 = H.HarnessAdapter(registry, 'e2-real-action')
            r_act2 = adapter_s2.invoke_tool('evaluate_pca_for_genre', {
                'genre': 'Action',
                'data_version': P.DEFAULT_DATA_VERSION,
                'profile_version': P.DEFAULT_PROFILE_VERSION,
                'split_id': P.DEFAULT_SPLIT_ID,
                't1': P.DEFAULT_T1,
            })
            self.assertEqual(r_act['summary'], r_act2['summary'])

    def test_cli_stdin_protocol(self):
        script = os.path.join(
            _paths.REPO_DIR, 'agent', 'tools', 'dimensionality_reduction',
            'iter4_pca_tool.py')
        env = dict(os.environ)
        env['ML_ITER4_REPO_ROOT'] = self.tmp.name
        env['ML_ITER4_ARTIFACT_DIR'] = self.art_dir
        payload = self._payload(genre='Drama', run_id='stdin-run')
        proc = subprocess.run(
            [sys.executable, script, '--stdin'],
            input=json.dumps(payload),
            capture_output=True, text=True, encoding='utf-8', env=env, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        res = json.loads(proc.stdout)
        self.assertEqual(res['status'], 'SUCCESS')
        validate_tool_envelope(res, tool_name=T.TOOL_NAME, payload=payload)

    def test_standard_vs_ptc_real_pca_equivalence_special_and_batch(self):
        """端到端双模式联调：使用真实 evaluate_pca_for_genre 验证 E1↔E2 与 E3↔E4 结果逐字段一致。"""
        registry = H.build_real_registry(
            repo_root_path=_paths.REPO_DIR, auto_discover=True)
        env_patch = {
            'ML_ITER4_OUTPUT_ROOT': self.tmp.name,
            'ML_ITER4_ARTIFACT_DIR': self.art_dir,
        }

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
                '  const res = await invokeTool("evaluate_pca_for_genre", {\n'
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
        with mock.patch.dict(os.environ, env_patch):
            # E1 vs E2 (Action 专项)
            r_e1 = H.run_experiment(
                frozen, 'E1', 'equiv-e1', registry, make_standard_model(['Action']),
                artifact_dir=os.path.join(self.tmp.name, 'art-e1'),
                model_id='fake-model', root=_paths.REPO_DIR)
            r_e2 = H.run_experiment(
                frozen, 'E2', 'equiv-e2', registry, make_ptc_model(['Action']),
                artifact_dir=os.path.join(self.tmp.name, 'art-e2'),
                model_id='fake-model', root=_paths.REPO_DIR)
            self.assertEqual(r_e1['status'], 'SUCCESS', r_e1)
            self.assertEqual(r_e2['status'], 'SUCCESS', r_e2)
            self.assertTrue(r_e1['verification']['all_checks_passed'])
            self.assertTrue(r_e2['verification']['all_checks_passed'])

            with open(os.path.join(
                self.tmp.name, 'reports', 'iter4', 'equiv-e1',
                T.TOOL_NAME, 'Action', 'report.json'), 'r', encoding='utf-8') as f:
                rep_e1 = json.load(f)
            with open(os.path.join(
                self.tmp.name, 'reports', 'iter4', 'equiv-e2',
                T.TOOL_NAME, 'Action', 'report.json'), 'r', encoding='utf-8') as f:
                rep_e2 = json.load(f)
            self.assertEqual(rep_e1['summary'], rep_e2['summary'])

            # E3 vs E4 (十类型批量)
            r_e3 = H.run_experiment(
                frozen, 'E3', 'equiv-e3', registry,
                make_standard_model(P.BATCH_GENRES),
                artifact_dir=os.path.join(self.tmp.name, 'art-e3'),
                model_id='fake-model', root=_paths.REPO_DIR)
            r_e4 = H.run_experiment(
                frozen, 'E4', 'equiv-e4', registry,
                make_ptc_model(P.BATCH_GENRES),
                artifact_dir=os.path.join(self.tmp.name, 'art-e4'),
                model_id='fake-model', root=_paths.REPO_DIR)
            self.assertEqual(r_e3['status'], 'SUCCESS', r_e3)
            self.assertEqual(r_e4['status'], 'SUCCESS', r_e4)
            self.assertTrue(r_e3['verification']['all_checks_passed'])
            self.assertTrue(r_e4['verification']['all_checks_passed'])

            for genre in P.BATCH_GENRES:
                with open(os.path.join(
                    self.tmp.name, 'reports', 'iter4', 'equiv-e3',
                    T.TOOL_NAME, genre, 'report.json'), 'r', encoding='utf-8') as f:
                    rep3 = json.load(f)
                with open(os.path.join(
                    self.tmp.name, 'reports', 'iter4', 'equiv-e4',
                    T.TOOL_NAME, genre, 'report.json'), 'r', encoding='utf-8') as f:
                    rep4 = json.load(f)
                self.assertEqual(rep3['summary'], rep4['summary'],
                                 'E3 vs E4 summary 不一致: %s' % genre)
                self.assertTrue(os.path.isfile(os.path.join(
                    self.tmp.name, 'reports', 'iter4', 'equiv-e4',
                    T.TOOL_NAME, genre, 'detail.json')))


if __name__ == '__main__':
    unittest.main()
