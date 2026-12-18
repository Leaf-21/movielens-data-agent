#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
迭代四单类型 PCA 降维评估工具（evaluate_pca_for_genre，成员A）

对接契约：
  · 自动发现入口：dimensionality_reduction.iter4_pca_tool:run_pca_genre_evaluation
    （与 agent/src/harness/real_tools.py AUTO_CANDIDATES 首选完全一致）
  · 统一工具名：evaluate_pca_for_genre
  · 严格单类型：一次只处理十种受支持电影类型之一；拒绝 genres 多类型入参
  · 复用 M1 画像与全局划分清单（agent/tools/data_common/iter4_profile.py），
    不重新洗牌、不按类型重划、不做逐维标准化
  · 不改动迭代二原有 pca_tool.py，避免影响旧回归测试

算法口径（《第四次迭代实验.pdf》第 4 页 & 冻结规范）：
  1. 在全局 fit / validation / test 中分别保留当前类型高分次数 >= 5 的用户
  2. 仅用拟合用户训练 PCA（协方差矩阵 + np.linalg.eigh + 确定性符号规范化）并建立检索库
  3. 固定评估候选维数 2, 4, 6, 8, 10, 12：
       - 原始与降维空间按欧氏距离检索 Top-10 近邻，距离并列按 UserID 升序
       - 单查询保留率 = 两份 Top-10 交集数 / 10；验证保留率为所有验证查询用户均值
       - 重构 RMSE：元素级 RMSE sqrt(mean((X - X_hat)^2))，候选阶段在验证集计算
  4. 自动选维：累计解释方差比 >= 0.80 且验证近邻保留率 >= 0.80 的最小有效维数；
     无候选达标时回退保留 18 维（compression_ratio = 0.0）
  5. 测试与核查：
       - 计算全测试集近邻保留率（>= 0.80 记 PASS，否则 REVIEW）与重构 RMSE
       - 测试用户按 UserID 升序，等距抽查 m = min(32, n) 人：
         m > 1 取索引 floor(i*(n-1)/(m-1)), i=0..m-1；m = 1 取索引 0
       - 保留数 < 8 标为「回退候选」；最差用户按保留数最少、UserID 最小确定
       - 全测试集指标与抽查统计分开报告
  6. 完整报告（report.json）与明细（detail.json，含抽查用户原始/降维 Top-10 名单及
     PCA 变换器参数）持久化到 output_uri，返回统一信封
"""

import argparse
import json
import os
import sys
import time
import tracemalloc

_HERE = os.path.dirname(os.path.abspath(__file__))
_TOOLS_DIR = os.path.dirname(_HERE)
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

from data_common import iter4_profile as P  # noqa: E402

TOOL_NAME = 'evaluate_pca_for_genre'
TOOL_VERSION = 'pca-iter4-v1'

CANDIDATE_DIMENSIONS = (2, 4, 6, 8, 10, 12)
FULL_DIMENSION = len(P.FEATURE_ORDER)  # 18
TOP_K = 10
VARIANCE_THRESHOLD = 0.80
RETENTION_THRESHOLD = 0.80
MAX_AUDIT_USERS = 32
FALLBACK_NEIGHBOR_THRESHOLD = 8
MIN_GENRE_HIGH_RATINGS = P.MIN_GENRE_HIGH_RATINGS

REQUIRED_INPUT_FIELDS = (
    'genre', 'data_version', 'profile_version', 'split_id',
    't1', 'experiment_run_id', 'output_uri',
)

SIGN_CONVENTION = (
    '每个主成分向量中绝对值最大的载荷取正号（确定性符号规范化），'
    '保证同数据同实现下主成分与重构结果逐位可复现'
)
RMSE_DEFINITION = (
    '元素级重构均方根误差：sqrt(mean((X - X_hat)^2))，其中 X 为 (n, 18) 原始画像矩阵，'
    'X_hat 为经拟合集均值与前 d 个主成分投影重构后的 (n, 18) 矩阵；'
    '候选选维阶段在验证集计算，最终测试阶段在全测试集计算。'
)


def _numpy():
    try:
        import numpy as np
    except ImportError as e:  # pragma: no cover
        raise RuntimeError('PCA 工具需要 numpy 依赖: %s' % e)
    return np


def _as_nonempty_str(val):
    return val.strip() if isinstance(val, str) and val.strip() else None


def _resolve_output_dir(output_uri, root=None):
    out_root = os.environ.get('ML_ITER4_OUTPUT_ROOT')
    base_root = (
        os.path.abspath(out_root.strip())
        if out_root and out_root.strip()
        else (root or P.repo_root())
    )
    norm_uri = output_uri.strip().replace('\\', '/')
    if os.path.isabs(output_uri):
        fs_dir = os.path.abspath(output_uri)
    else:
        parts = [seg for seg in norm_uri.split('/') if seg]
        if any(seg == '..' for seg in parts):
            raise ValueError('output_uri 不能包含路径回溯段: %r' % (output_uri,))
        fs_dir = os.path.join(base_root, *parts)
    clean_uri = norm_uri.rstrip('/')
    return fs_dir, clean_uri + '/report.json', clean_uri + '/detail.json'


def _write_json(path, obj):
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write('\n')


def _envelope(status, payload, summary=None, report_uri=None, detail_uri=None,
              metrics=None, error=None, warnings=None):
    raw = payload if isinstance(payload, dict) else {}
    return {
        'status': status,
        'tool_name': TOOL_NAME,
        'genre': raw.get('genre') if isinstance(raw.get('genre'), str) else None,
        'experiment_run_id': _as_nonempty_str(raw.get('experiment_run_id')),
        'data_version': _as_nonempty_str(raw.get('data_version')),
        'profile_version': _as_nonempty_str(raw.get('profile_version')),
        'split_id': _as_nonempty_str(raw.get('split_id')),
        'tool_version': TOOL_VERSION,
        'summary': summary if isinstance(summary, dict) else {},
        'report_uri': report_uri,
        'detail_uri': detail_uri,
        'metrics': metrics if isinstance(metrics, dict) else {},
        'error': error,
        'warnings': list(warnings or ()),
    }


def validate_payload(payload):
    """校验单类型 PCA 工具入参；不合法时返回 (None, error_dict)。"""
    if not isinstance(payload, dict):
        return None, {
            'code': 'INVALID_INPUT',
            'message': '工具入参必须为 JSON 对象',
            'details': {'type': type(payload).__name__},
        }
    if 'genres' in payload:
        return None, {
            'code': 'INVALID_INPUT',
            'message': '不接受 genres 多类型入参；evaluate_pca_for_genre 一次只处理一种电影类型',
            'details': {'genres': payload.get('genres')},
        }
    missing = [k for k in REQUIRED_INPUT_FIELDS if k not in payload]
    if missing:
        return None, {
            'code': 'INVALID_INPUT',
            'message': '入参缺少必需字段: %s' % missing,
            'details': {'missing_fields': missing},
        }
    allowed_fields = set(REQUIRED_INPUT_FIELDS)
    unknown = sorted(k for k in payload if k not in allowed_fields)
    if unknown:
        return None, {
            'code': 'INVALID_INPUT',
            'message': '入参包含未定义字段: %s' % unknown,
            'details': {'unknown_fields': unknown},
        }
    genre = payload.get('genre')
    if not isinstance(genre, str) or genre not in P.BATCH_GENRE_SET:
        return None, {
            'code': 'INVALID_INPUT',
            'message': 'genre 必须是十种受支持电影类型之一: %r' % (genre,),
            'details': {'genre': genre, 'allowed_genres': list(P.BATCH_GENRES)},
        }

    normalized = {'genre': genre}
    for key in ('data_version', 'profile_version', 'split_id',
                'experiment_run_id', 'output_uri'):
        val = _as_nonempty_str(payload.get(key))
        if val is None:
            return None, {
                'code': 'INVALID_INPUT',
                'message': '%s 必须为非空字符串' % key,
                'details': {'field': key},
            }
        normalized[key] = val

    if not os.path.isabs(normalized['output_uri']):
        segs = normalized['output_uri'].replace('\\', '/').split('/')
        if any(seg == '..' for seg in segs):
            return None, {
                'code': 'INVALID_INPUT',
                'message': 'output_uri 不能包含路径回溯段',
                'details': {'output_uri': normalized['output_uri']},
            }

    t1 = payload.get('t1')
    if isinstance(t1, bool) or not isinstance(t1, int) or t1 <= 0:
        return None, {
            'code': 'INVALID_INPUT',
            'message': 't1 必须为 epoch 正整数',
            'details': {'t1': t1},
        }
    normalized['t1'] = t1
    return normalized, None


def fit_pca_model(fit_matrix):
    """仅使用拟合集矩阵 (n_fit, 18) 拟合 PCA（协方差矩阵 + 对称特征分解 + 符号规范化）。"""
    np = _numpy()
    X = np.asarray(fit_matrix, dtype=np.float64)
    if X.ndim != 2 or X.shape[1] != FULL_DIMENSION:
        raise ValueError('PCA 拟合矩阵形状必须为 (n, %d)，实际 %s'
                         % (FULL_DIMENSION, X.shape))
    n, p = X.shape
    if n < 2:
        raise ValueError('PCA 拟合样本不足（至少需要 2 个用户，实际 %d）' % n)

    mu = X.mean(axis=0)
    Xc = X - mu
    cov = (Xc.T @ Xc) / float(n - 1)
    vals, vecs = np.linalg.eigh(cov)
    order = np.argsort(vals)[::-1]
    vals = vals[order]
    vecs = vecs[:, order]

    vals_clipped = np.where(vals < 0.0, 0.0, vals)
    total_var = float(vals_clipped.sum())
    if total_var <= 0.0:
        return None

    explained = vals_clipped / total_var
    cumulative = np.cumsum(explained)

    # 确定性符号规范化：每个主成分内绝对值最大载荷取正号
    vecs_norm = vecs.copy()
    for j in range(p):
        col = vecs_norm[:, j]
        k = int(np.argmax(np.abs(col)))
        if col[k] < 0.0:
            vecs_norm[:, j] = -col

    return {
        'n_fit': n,
        'n_features': p,
        'max_valid_dimension': min(n - 1, p),
        'mean': mu,
        'components_full': vecs_norm,  # (18, 18)，列为主成分
        'eigenvalues': vals_clipped,
        'explained_variance_ratio': explained,
        'cumulative_explained_variance_ratio': cumulative,
        'total_variance': total_var,
    }


def retrieve_top_k_neighbors(fit_matrix, fit_uids, query_matrix, k=TOP_K,
                             batch_size=256):
    """在拟合检索库中按欧氏距离检索每个查询用户的前 k 位近邻。

    距离并列时严格按 UserID 升序（fit_uids 必须预先按 UserID 升序排列，配合 mergesort 稳定排序）。
    返回 shape = (n_query, k) 的 UserID 整数列表的列表。
    """
    np = _numpy()
    F = np.asarray(fit_matrix, dtype=np.float64)
    Q = np.asarray(query_matrix, dtype=np.float64)
    uids = np.asarray(fit_uids, dtype=np.int64)
    if F.shape[0] < k:
        raise ValueError('拟合检索库人数 %d 少于 k=%d' % (F.shape[0], k))
    if uids.shape[0] != F.shape[0]:
        raise ValueError('fit_uids 长度与 fit_matrix 行数不一致')
    if F.shape[0] > 1 and not bool(np.all(uids[:-1] < uids[1:])):
        # 若调用方未预排序，先按 UserID 升序重排保证并列规则严格成立
        sort_idx = np.argsort(uids, kind='mergesort')
        uids = uids[sort_idx]
        F = F[sort_idx]

    n_q = Q.shape[0]
    neighbors = []
    for start in range(0, n_q, batch_size):
        end = min(start + batch_size, n_q)
        q_batch = Q[start:end]
        # 直接差平方求和，避免 ||a||^2 + ||b||^2 - 2 a·b 的灾难性抵消误差
        diff = F[None, :, :] - q_batch[:, None, :]
        sq_dists = np.sum(diff * diff, axis=2)
        order = np.argsort(sq_dists, axis=1, kind='mergesort')[:, :k]
        top_uids = uids[order]
        neighbors.extend(top_uids.tolist())
    return neighbors


def neighbor_retention_counts(orig_neighbors, reduced_neighbors):
    """逐查询用户计算原始与降维 Top-K 名单交集人数。"""
    if len(orig_neighbors) != len(reduced_neighbors):
        raise ValueError('原始与降维近邻名单长度不一致')
    return [
        len(set(o_list).intersection(r_list))
        for o_list, r_list in zip(orig_neighbors, reduced_neighbors)
    ]


def reconstruction_rmse(original_matrix, reconstructed_matrix):
    """元素级重构 RMSE：sqrt(mean((X - X_hat)^2))。"""
    np = _numpy()
    diff = np.asarray(original_matrix, dtype=np.float64) - np.asarray(
        reconstructed_matrix, dtype=np.float64)
    return float(np.sqrt(np.mean(diff * diff)))


def equidistant_audit_indices(n_test, max_audit=MAX_AUDIT_USERS):
    """等距抽查索引规则（PDF 第 4 页）：
      m = min(max_audit, n_test)
      m == 1 -> [0]
      m > 1  -> [floor(i * (n_test - 1) / (m - 1)) for i in 0..m-1]
    """
    if n_test <= 0:
        return []
    m = min(int(max_audit), int(n_test))
    if m == 1:
        return [0]
    return [(i * (n_test - 1)) // (m - 1) for i in range(m)]


def evaluate_pca_arrays(fit_uids, fit_matrix, val_uids, val_matrix,
                        test_uids, test_matrix,
                        candidate_dimensions=CANDIDATE_DIMENSIONS):
    """纯计算核心（便于边界单测直接覆盖所有算法细节）。"""
    np = _numpy()
    fit_uids_arr = np.asarray(fit_uids, dtype=np.int64)
    val_uids_arr = np.asarray(val_uids, dtype=np.int64)
    test_uids_arr = np.asarray(test_uids, dtype=np.int64)

    X_fit = np.asarray(fit_matrix, dtype=np.float64)
    X_val = np.asarray(val_matrix, dtype=np.float64)
    X_test = np.asarray(test_matrix, dtype=np.float64)

    # 保证三个集合内部均按 UserID 升序排列
    for arr_name, uids_arr, mat in (
        ('fit', fit_uids_arr, X_fit),
        ('val', val_uids_arr, X_val),
        ('test', test_uids_arr, X_test),
    ):
        if uids_arr.shape[0] > 1 and not bool(np.all(uids_arr[:-1] < uids_arr[1:])):
            idx = np.argsort(uids_arr, kind='mergesort')
            if arr_name == 'fit':
                fit_uids_arr, X_fit = uids_arr[idx], mat[idx]
            elif arr_name == 'val':
                val_uids_arr, X_val = uids_arr[idx], mat[idx]
            else:
                test_uids_arr, X_test = uids_arr[idx], mat[idx]

    pca = fit_pca_model(X_fit)
    if pca is None:
        return {'degenerate': True, 'reason': '拟合集总方差为 0，无法执行 PCA'}

    mu = pca['mean']
    W_full = pca['components_full']
    X_fit_c = X_fit - mu
    X_val_c = X_val - mu
    X_test_c = X_test - mu

    # 原始 18 维空间 Top-10 近邻基准（验证集 & 测试集）
    orig_val_neighbors = retrieve_top_k_neighbors(X_fit, fit_uids_arr, X_val, k=TOP_K)
    orig_test_neighbors = retrieve_top_k_neighbors(X_fit, fit_uids_arr, X_test, k=TOP_K)

    candidate_results = []
    selected_dim = None
    max_valid_dim = pca['max_valid_dimension']

    for d in candidate_dimensions:
        d_int = int(d)
        if d_int < 1 or d_int > max_valid_dim:
            candidate_results.append({
                'dimension': d_int,
                'valid': False,
                'cumulative_explained_variance_ratio': None,
                'validation_neighbor_retention': None,
                'validation_reconstruction_rmse': None,
                'meets_thresholds': False,
                'invalid_reason': (
                    '候选维数 d=%d 超过拟合集最大有效维数 min(n_fit-1, 18)=%d'
                    % (d_int, max_valid_dim)
                ),
            })
            continue

        W_d = W_full[:, :d_int]
        Z_fit = X_fit_c @ W_d
        Z_val = X_val_c @ W_d
        X_val_hat = Z_val @ W_d.T + mu

        red_val_neighbors = retrieve_top_k_neighbors(
            Z_fit, fit_uids_arr, Z_val, k=TOP_K)
        val_counts = neighbor_retention_counts(orig_val_neighbors, red_val_neighbors)
        val_retention = float(sum(val_counts)) / float(len(val_counts) * TOP_K)
        val_rmse = reconstruction_rmse(X_val, X_val_hat)
        cum_var = float(pca['cumulative_explained_variance_ratio'][d_int - 1])
        meets = bool(cum_var >= VARIANCE_THRESHOLD and val_retention >= RETENTION_THRESHOLD)

        candidate_results.append({
            'dimension': d_int,
            'valid': True,
            'cumulative_explained_variance_ratio': cum_var,
            'validation_neighbor_retention': val_retention,
            'validation_reconstruction_rmse': val_rmse,
            'meets_thresholds': meets,
            'invalid_reason': None,
        })
        if meets and selected_dim is None:
            selected_dim = d_int

    fallback_to_full = selected_dim is None
    if fallback_to_full:
        selected_dim = FULL_DIMENSION
        compression_ratio = 0.0
        red_test_neighbors = [list(nb) for nb in orig_test_neighbors]
        test_counts = [TOP_K] * len(orig_test_neighbors)
        test_retention = 1.0
        test_rmse = 0.0
        selected_components = np.eye(FULL_DIMENSION, dtype=np.float64)
    else:
        compression_ratio = 1.0 - float(selected_dim) / float(FULL_DIMENSION)
        W_sel = W_full[:, :selected_dim]
        Z_fit_sel = X_fit_c @ W_sel
        Z_test_sel = X_test_c @ W_sel
        X_test_hat = Z_test_sel @ W_sel.T + mu

        red_test_neighbors = retrieve_top_k_neighbors(
            Z_fit_sel, fit_uids_arr, Z_test_sel, k=TOP_K)
        test_counts = neighbor_retention_counts(orig_test_neighbors, red_test_neighbors)
        test_retention = float(sum(test_counts)) / float(len(test_counts) * TOP_K)
        test_rmse = reconstruction_rmse(X_test, X_test_hat)
        selected_components = W_sel

    acceptance_status = 'PASS' if test_retention >= RETENTION_THRESHOLD else 'REVIEW'

    # 等距抽查最多 32 名测试用户
    n_test = int(test_uids_arr.shape[0])
    audit_indices = equidistant_audit_indices(n_test, max_audit=MAX_AUDIT_USERS)
    audit_users = []
    for idx in audit_indices:
        uid = int(test_uids_arr[idx])
        ret_cnt = int(test_counts[idx])
        audit_users.append({
            'user_id': uid,
            'test_index': int(idx),
            'retained_count': ret_cnt,
            'retention_rate': float(ret_cnt) / float(TOP_K),
            'is_fallback_candidate': bool(ret_cnt < FALLBACK_NEIGHBOR_THRESHOLD),
            'original_top10': [int(u) for u in orig_test_neighbors[idx]],
            'reduced_top10': [int(u) for u in red_test_neighbors[idx]],
        })

    fallback_candidates = [u for u in audit_users if u['is_fallback_candidate']]
    worst = min(audit_users, key=lambda r: (r['retained_count'], r['user_id']))
    audit_mean_retention = (
        float(sum(u['retained_count'] for u in audit_users))
        / float(len(audit_users) * TOP_K)
    )

    return {
        'degenerate': False,
        'pca': pca,
        'candidate_results': candidate_results,
        'selected_dimension': int(selected_dim),
        'fallback_to_full_dimension': bool(fallback_to_full),
        'compression_ratio': float(compression_ratio),
        'full_test_metrics': {
            'test_user_count': n_test,
            'test_neighbor_retention': float(test_retention),
            'test_reconstruction_rmse': float(test_rmse),
            'acceptance_status': acceptance_status,
            'acceptance_threshold': RETENTION_THRESHOLD,
        },
        'audit_statistics': {
            'audit_user_count': len(audit_users),
            'audit_mean_neighbor_retention': float(audit_mean_retention),
            'fallback_candidate_threshold': FALLBACK_NEIGHBOR_THRESHOLD,
            'fallback_candidate_count': len(fallback_candidates),
            'worst_user_id': int(worst['user_id']),
            'worst_user_retained_count': int(worst['retained_count']),
        },
        'audit_users': audit_users,
        'fallback_candidates': fallback_candidates,
        'selected_components': selected_components,
    }


def _run_pca_genre_evaluation_impl(payload, artifact_dir=None):
    """单类型 PCA 降维评估内部实现。"""
    t0 = time.perf_counter()
    tracemalloc.start()
    try:
        normalized, err = validate_payload(payload)
        if err is not None:
            return _envelope('INVALID_INPUT', payload, error=err)

        genre = normalized['genre']
        data_version = normalized['data_version']
        profile_version = normalized['profile_version']
        split_id = normalized['split_id']
        t1 = normalized['t1']
        run_id = normalized['experiment_run_id']
        output_uri = normalized['output_uri']

        root = P.repo_root()
        # 若调用方未显式传 artifact_dir，按默认路径/环境变量加载持久化画像与全局划分
        try:
            bundle = P.load_iter4_profile_and_split(
                profile_version=profile_version,
                split_id=split_id,
                data_version=data_version,
                t1=t1,
                artifact_dir=artifact_dir,
                root=root,
            )
        except P.Iter4DataUnavailableError as e:
            return _envelope(
                'DATA_UNAVAILABLE', normalized,
                error={'code': e.code, 'message': e.message, 'details': e.details},
            )

        selected = P.select_genre_splits(
            bundle, genre, min_high_ratings=MIN_GENRE_HIGH_RATINGS)
        fit_rows = selected['fit']
        val_rows = selected['validation']
        test_rows = selected['test']
        n_fit = len(fit_rows)
        n_val = len(val_rows)
        n_test = len(test_rows)

        fs_dir, report_uri, detail_uri = _resolve_output_dir(output_uri, root=root)
        report_path = os.path.join(fs_dir, 'report.json')
        detail_path = os.path.join(fs_dir, 'detail.json')

        # 样本量充足性校验（不修改规则补足人数）
        insufficient_reasons = []
        if n_fit < TOP_K:
            insufficient_reasons.append(
                '拟合集高分次数>=%d的用户数为 %d，少于 Top-%d 近邻检索最低要求'
                % (MIN_GENRE_HIGH_RATINGS, n_fit, TOP_K))
        if n_val < 1:
            insufficient_reasons.append(
                '验证集高分次数>=%d的用户数为 %d，无法计算验证近邻保留率'
                % (MIN_GENRE_HIGH_RATINGS, n_val))
        if n_test < 1:
            insufficient_reasons.append(
                '测试集高分次数>=%d的用户数为 %d，无法计算测试集指标与抽查'
                % (MIN_GENRE_HIGH_RATINGS, n_test))

        if insufficient_reasons:
            reason_msg = '；'.join(insufficient_reasons)
            summary = {
                'fit_user_count': n_fit,
                'validation_user_count': n_val,
                'test_user_count': n_test,
                'candidate_results': [],
                'selected_dimension': None,
                'fallback_to_full_dimension': None,
                'compression_ratio': None,
                'test_neighbor_retention': None,
                'test_reconstruction_rmse': None,
                'acceptance_status': None,
                'fallback_candidate_count': None,
                'audit_user_count': 0,
                'worst_user_id': None,
                'worst_user_retained_count': None,
            }
            err_obj = {
                'code': 'INSUFFICIENT_DATA',
                'message': reason_msg,
                'details': {
                    'genre': genre,
                    'fit_user_count': n_fit,
                    'validation_user_count': n_val,
                    'test_user_count': n_test,
                },
            }
            _write_json(report_path, {
                'status': 'INSUFFICIENT_DATA',
                'tool_name': TOOL_NAME,
                'tool_version': TOOL_VERSION,
                'genre': genre,
                'experiment_run_id': run_id,
                'data_version': data_version,
                'profile_version': profile_version,
                'split_id': split_id,
                't1': t1,
                'summary': summary,
                'error': err_obj,
                'generated_at': P.now_utc(),
            })
            _write_json(detail_path, {
                'status': 'INSUFFICIENT_DATA',
                'genre': genre,
                'experiment_run_id': run_id,
                'audit_users': [],
                'fallback_candidates': [],
                'error': err_obj,
            })
            elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
            _, peak_bytes = tracemalloc.get_traced_memory()
            return _envelope(
                'INSUFFICIENT_DATA', normalized,
                summary=summary,
                report_uri=report_uri,
                detail_uri=detail_uri,
                metrics={'elapsed_ms': elapsed_ms, 'peak_alloc_bytes': int(peak_bytes)},
                error=err_obj,
            )

        fit_uids = [r['user_id'] for r in fit_rows]
        val_uids = [r['user_id'] for r in val_rows]
        test_uids = [r['user_id'] for r in test_rows]
        fit_mat = [r['vector'] for r in fit_rows]
        val_mat = [r['vector'] for r in val_rows]
        test_mat = [r['vector'] for r in test_rows]

        eval_res = evaluate_pca_arrays(
            fit_uids, fit_mat, val_uids, val_mat, test_uids, test_mat,
            candidate_dimensions=CANDIDATE_DIMENSIONS,
        )

        if eval_res.get('degenerate'):
            err_obj = {
                'code': 'INSUFFICIENT_DATA',
                'message': eval_res['reason'],
                'details': {'genre': genre, 'fit_user_count': n_fit},
            }
            summary = {
                'fit_user_count': n_fit,
                'validation_user_count': n_val,
                'test_user_count': n_test,
                'candidate_results': [],
                'selected_dimension': None,
                'fallback_to_full_dimension': None,
                'compression_ratio': None,
                'test_neighbor_retention': None,
                'test_reconstruction_rmse': None,
                'acceptance_status': None,
                'fallback_candidate_count': None,
                'audit_user_count': 0,
                'worst_user_id': None,
                'worst_user_retained_count': None,
            }
            _write_json(report_path, {
                'status': 'INSUFFICIENT_DATA',
                'tool_name': TOOL_NAME,
                'tool_version': TOOL_VERSION,
                'genre': genre,
                'experiment_run_id': run_id,
                'summary': summary,
                'error': err_obj,
                'generated_at': P.now_utc(),
            })
            _write_json(detail_path, {
                'status': 'INSUFFICIENT_DATA',
                'genre': genre,
                'audit_users': [],
                'fallback_candidates': [],
                'error': err_obj,
            })
            elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
            _, peak_bytes = tracemalloc.get_traced_memory()
            return _envelope(
                'INSUFFICIENT_DATA', normalized,
                summary=summary,
                report_uri=report_uri,
                detail_uri=detail_uri,
                metrics={'elapsed_ms': elapsed_ms, 'peak_alloc_bytes': int(peak_bytes)},
                error=err_obj,
            )

        full_test = eval_res['full_test_metrics']
        audit_stats = eval_res['audit_statistics']
        pca = eval_res['pca']

        warnings = []
        if eval_res['fallback_to_full_dimension']:
            warnings.append(
                '所有候选维数（2/4/6/8/10/12）均未同时达到 80% 累计解释方差比与 80% 验证近邻保留率，'
                '按规范回退保留 18 维（compression_ratio=0.0）。'
            )

        summary = {
            'fit_user_count': n_fit,
            'validation_user_count': n_val,
            'test_user_count': n_test,
            'candidate_results': eval_res['candidate_results'],
            'selected_dimension': eval_res['selected_dimension'],
            'fallback_to_full_dimension': eval_res['fallback_to_full_dimension'],
            'compression_ratio': eval_res['compression_ratio'],
            'test_neighbor_retention': full_test['test_neighbor_retention'],
            'test_reconstruction_rmse': full_test['test_reconstruction_rmse'],
            'acceptance_status': full_test['acceptance_status'],
            'fallback_candidate_count': audit_stats['fallback_candidate_count'],
            'audit_user_count': audit_stats['audit_user_count'],
            'worst_user_id': audit_stats['worst_user_id'],
            'worst_user_retained_count': audit_stats['worst_user_retained_count'],
        }

        elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
        _, peak_bytes = tracemalloc.get_traced_memory()
        metrics = {
            'elapsed_ms': elapsed_ms,
            'peak_alloc_bytes': int(peak_bytes),
            'original_dimension': FULL_DIMENSION,
            'candidate_count': len(CANDIDATE_DIMENSIONS),
            'valid_candidate_count': sum(
                1 for c in eval_res['candidate_results'] if c['valid']),
            'global_split_counts': bundle['split']['counts'],
            'genre_filtered_counts': {
                'fit': n_fit,
                'validation': n_val,
                'test': n_test,
                'total': n_fit + n_val + n_test,
            },
            'audit_mean_neighbor_retention': audit_stats['audit_mean_neighbor_retention'],
        }

        generated_at = P.now_utc()
        commit = P.code_commit(root)

        report_obj = {
            'status': 'SUCCESS',
            'tool_name': TOOL_NAME,
            'tool_version': TOOL_VERSION,
            'genre': genre,
            'experiment_run_id': run_id,
            'data_version': data_version,
            'profile_version': profile_version,
            'split_id': split_id,
            't1': t1,
            'generated_at': generated_at,
            'code_commit': commit,
            'report_uri': report_uri,
            'detail_uri': detail_uri,
            'provenance': {
                'profile_generated_at': bundle['meta'].get('generated_at'),
                'profile_code_commit': bundle['meta'].get('code_commit'),
                'input_sha256': bundle['meta'].get('input_sha256'),
                'data_quality': bundle['meta'].get('data_quality'),
                'profile_formula': bundle['meta'].get('formula'),
                'standardization': bundle['meta'].get('standardization'),
                'split_rule': bundle['split'].get('cut_rule'),
                'shuffle_implementation': bundle['split'].get('shuffle_implementation'),
            },
            'definitions': {
                'candidate_dimensions': list(CANDIDATE_DIMENSIONS),
                'top_k': TOP_K,
                'distance_metric': 'euclidean',
                'tie_break': 'UserID ascending',
                'variance_threshold': VARIANCE_THRESHOLD,
                'retention_threshold': RETENTION_THRESHOLD,
                'fallback_dimension': FULL_DIMENSION,
                'fallback_neighbor_threshold': FALLBACK_NEIGHBOR_THRESHOLD,
                'max_audit_users': MAX_AUDIT_USERS,
                'sign_convention': SIGN_CONVENTION,
                'reconstruction_rmse': RMSE_DEFINITION,
                'min_genre_high_ratings': MIN_GENRE_HIGH_RATINGS,
            },
            'full_test_metrics': full_test,
            'audit_statistics': audit_stats,
            'summary': summary,
            'pca_spectrum': {
                'feature_order': list(P.FEATURE_ORDER),
                'eigenvalues': [float(v) for v in pca['eigenvalues'].tolist()],
                'explained_variance_ratio': [
                    float(v) for v in pca['explained_variance_ratio'].tolist()
                ],
                'cumulative_explained_variance_ratio': [
                    float(v) for v in pca['cumulative_explained_variance_ratio'].tolist()
                ],
                'total_variance': float(pca['total_variance']),
            },
            'metrics': metrics,
            'warnings': warnings,
            'error': None,
        }
        _write_json(report_path, report_obj)

        detail_obj = {
            'status': 'SUCCESS',
            'tool_name': TOOL_NAME,
            'tool_version': TOOL_VERSION,
            'genre': genre,
            'experiment_run_id': run_id,
            'data_version': data_version,
            'profile_version': profile_version,
            'split_id': split_id,
            't1': t1,
            'generated_at': generated_at,
            'selected_dimension': eval_res['selected_dimension'],
            'fallback_to_full_dimension': eval_res['fallback_to_full_dimension'],
            'feature_order': list(P.FEATURE_ORDER),
            'split_user_counts': {
                'fit': n_fit,
                'validation': n_val,
                'test': n_test,
            },
            'pca_transformer': {
                'n_fit': int(pca['n_fit']),
                'selected_dimension': int(eval_res['selected_dimension']),
                'sign_convention': SIGN_CONVENTION,
                'mean': [float(v) for v in pca['mean'].tolist()],
                # shape: (selected_dimension, 18)，每行对应一个主成分载荷向量
                'components': [
                    [float(x) for x in row]
                    for row in eval_res['selected_components'].T.tolist()
                ],
                'eigenvalues': [float(v) for v in pca['eigenvalues'].tolist()],
                'explained_variance_ratio': [
                    float(v) for v in pca['explained_variance_ratio'].tolist()
                ],
                'cumulative_explained_variance_ratio': [
                    float(v) for v in pca['cumulative_explained_variance_ratio'].tolist()
                ],
            },
            'full_test_metrics': full_test,
            'audit_statistics': audit_stats,
            'audit_users': eval_res['audit_users'],
            'fallback_candidates': eval_res['fallback_candidates'],
        }
        _write_json(detail_path, detail_obj)

        return _envelope(
            'SUCCESS', normalized,
            summary=summary,
            report_uri=report_uri,
            detail_uri=detail_uri,
            metrics=metrics,
            error=None,
            warnings=warnings,
        )
    except Exception as e:
        return _envelope(
            'FAILED', payload,
            error={
                'code': 'PCA_EXECUTION_ERROR',
                'message': 'PCA 评估执行异常: %s: %s' % (type(e).__name__, e),
                'details': {'tool_name': TOOL_NAME},
            },
        )
    finally:
        tracemalloc.stop()


def run_pca_genre_evaluation(payload):
    """迭代四单类型 PCA 降维评估主入口（单参数签名，供 Harness 自动发现与适配器直接调用）。"""
    return _run_pca_genre_evaluation_impl(payload)


# 与规范/自动发现别名保持一致
evaluate_pca_for_genre = run_pca_genre_evaluation
run_for_genre = run_pca_genre_evaluation


def main(argv=None):
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    if hasattr(sys.stdin, 'reconfigure'):
        sys.stdin.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser(
        description='迭代四单类型 PCA 降维评估工具（每次仅处理一种电影类型）')
    ap.add_argument('--stdin', action='store_true',
                    help='从 stdin 读取 payload JSON，stdout 输出统一信封 JSON（外部命令通道协议）')
    ap.add_argument('--genre', default=None, help='单个电影类型（十种受支持类型之一）')
    ap.add_argument('--data-version', default=P.DEFAULT_DATA_VERSION)
    ap.add_argument('--profile-version', default=P.DEFAULT_PROFILE_VERSION)
    ap.add_argument('--split-id', default=P.DEFAULT_SPLIT_ID)
    ap.add_argument('--t1', type=int, default=P.DEFAULT_T1)
    ap.add_argument('--experiment-run-id', default='local-cli-run')
    ap.add_argument('--output-uri', default=None)
    ap.add_argument('--artifact-dir', default=None,
                    help='画像与全局划分产物目录（可选，默认 agent/artifacts/iter4）')
    args = ap.parse_args(argv)

    if args.stdin:
        payload = json.load(sys.stdin)
    else:
        if not args.genre:
            ap.error('非 --stdin 模式必须提供 --genre（单类型）')
        output_uri = args.output_uri or (
            'reports/iter4/%s/%s/%s' % (args.experiment_run_id, TOOL_NAME, args.genre)
        )
        payload = {
            'genre': args.genre,
            'data_version': args.data_version,
            'profile_version': args.profile_version,
            'split_id': args.split_id,
            't1': args.t1,
            'experiment_run_id': args.experiment_run_id,
            'output_uri': output_uri,
        }
        res = _run_pca_genre_evaluation_impl(payload, artifact_dir=args.artifact_dir)
    if args.stdin:
        res = run_pca_genre_evaluation(payload)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get('status') in ('SUCCESS', 'PARTIAL') else 2


if __name__ == '__main__':
    sys.exit(main())
