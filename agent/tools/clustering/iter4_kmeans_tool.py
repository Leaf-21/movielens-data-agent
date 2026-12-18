#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
迭代四单类型 K-means 聚类评估工具（evaluate_kmeans_for_genre，成员B）

对接契约：
  · 自动发现入口：clustering.iter4_kmeans_tool:run_kmeans_genre_evaluation
  · 统一工具名：evaluate_kmeans_for_genre
  · 严格单类型：一次只处理十种受支持电影类型之一；拒绝 genres 多类型入参
  · 复用成员A的 18 维画像与全局划分清单（agent/tools/data_common/iter4_profile.py），
    不重新洗牌、不按类型重划、不做 PCA、不做逐维标准化
  · 不改动迭代二原有 kmeans_tool.py，避免影响旧回归测试

算法口径（《第四次迭代实验.pdf》第 5 页 & 冻结规范）：
  1. 在全局 fit / validation / test 中分别保留当前类型高分次数 >= 5 的用户
  2. 仅用拟合用户拟合 KMeans，用户按 UserID 升序输入，欧氏距离
  3. 候选 K = 2, 3, 4, 5, 6；固定参数：
       init='k-means++', random_state=42, n_init=20, max_iter=300,
       tol=1e-4, algorithm='lloyd'
  4. 验证用户按最近簇心分配，使用**全部验证用户**计算平均轮廓系数；
     取最高分有效候选，分数差 <= 1e-12 时取较小 K；无效 K 记录原因不参与比较
  5. 测试指标：全测试集平均轮廓系数、平均平方簇心距离、各簇人数和占比
  6. 群体偏好：拟合簇心权重最高的前三个类型及实际权重，权重并列按英文名升序
  7. 等距抽查最多 32 名测试用户；个人轮廓系数在**全部测试用户**范围计算；
     负值标记「需核查」，最低分者为最差抽查用户，并列取 UserID 较小者
  8. 完整报告（report.json）与明细（detail.json）持久化到 output_uri，返回统一信封
"""

import argparse
import json
import os
import platform
import sys
import time
import tracemalloc
import warnings

_HERE = os.path.dirname(os.path.abspath(__file__))
_TOOLS_DIR = os.path.dirname(_HERE)
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

from data_common import iter4_profile as P  # noqa: E402

TOOL_NAME = 'evaluate_kmeans_for_genre'
TOOL_VERSION = 'kmeans-iter4-v1'

CANDIDATE_K = (2, 3, 4, 5, 6)
KMEANS_PARAMS = {
    'init': 'k-means++',
    'random_state': 42,
    'n_init': 20,
    'max_iter': 300,
    'tol': 1e-4,
    'algorithm': 'lloyd',
}
KMEANS_PARAMS_BY_K = dict(KMEANS_PARAMS)  # 供测试/说明读取，不随候选 K 改变
TIE_TOLERANCE = 1e-12
MAX_AUDIT_USERS = 32
MIN_GENRE_HIGH_RATINGS = P.MIN_GENRE_HIGH_RATINGS

REQUIRED_INPUT_FIELDS = (
    'genre', 'data_version', 'profile_version', 'split_id',
    't1', 'experiment_run_id', 'output_uri',
)

MSD_DEFINITION = (
    '平均平方簇心距离 = mean_i ||x_i - c_{label_i}||_2^2，'
    '其中 c 为拟合集得到的簇心，label_i 为测试用户按最近簇心分配到的簇；'
    '在全部测试用户上计算。'
)
SILHOUETTE_DEFINITION = (
    '平均轮廓系数使用 sklearn.metrics.silhouette_score(metric="euclidean")；'
    '候选阶段在全部验证用户上计算；测试阶段在全部测试用户上计算，'
    '个人轮廓系数使用 sklearn.metrics.silhouette_samples 在同一测试集范围内计算。'
)


def _ml_deps():
    try:
        import numpy as np
        from sklearn.cluster import KMeans
        from sklearn.metrics import silhouette_samples, silhouette_score
    except ImportError as e:  # pragma: no cover
        raise RuntimeError('K-means 工具需要 numpy/scikit-learn 依赖: %s' % e)
    return np, KMeans, silhouette_score, silhouette_samples


def _as_nonempty_str(val):
    return val.strip() if isinstance(val, str) and val.strip() else None


def environment_info():
    """记录实际运行环境版本，便于结果溯源（成员 C 报告/复现需登记）。"""
    np, _, _, _ = _ml_deps()
    try:
        import sklearn
        sklearn_version = sklearn.__version__
    except Exception:
        sklearn_version = None
    try:
        import joblib
        joblib_version = joblib.__version__
    except Exception:
        joblib_version = None
    return {
        'python': platform.python_version(),
        'platform': platform.platform(),
        'numpy': np.__version__,
        'scikit_learn': sklearn_version,
        'joblib': joblib_version,
    }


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
    return (
        fs_dir,
        clean_uri + '/report.json',
        clean_uri + '/detail.json',
        clean_uri + '/model.joblib',
        clean_uri + '/model.json',
    )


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
    """校验单类型 K-means 工具入参；不合法时返回 (None, error_dict)。"""
    if not isinstance(payload, dict):
        return None, {
            'code': 'INVALID_INPUT',
            'message': '工具入参必须为 JSON 对象',
            'details': {'type': type(payload).__name__},
        }
    if 'genres' in payload:
        return None, {
            'code': 'INVALID_INPUT',
            'message': '不接受 genres 多类型入参；evaluate_kmeans_for_genre 一次只处理一种电影类型',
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


def make_kmeans_model(k):
    """按冻结参数构造 sklearn KMeans（不改变参数，便于单测直接核验）。"""
    _, KMeans, _, _ = _ml_deps()
    return KMeans(
        n_clusters=int(k),
        init=KMEANS_PARAMS['init'],
        random_state=KMEANS_PARAMS['random_state'],
        n_init=KMEANS_PARAMS['n_init'],
        max_iter=KMEANS_PARAMS['max_iter'],
        tol=KMEANS_PARAMS['tol'],
        algorithm=KMEANS_PARAMS['algorithm'],
    )


def select_best_k(candidate_results, tie_tolerance=TIE_TOLERANCE):
    """冻结选 K 规则：最高分有效候选；与最高分相差 <= 1e-12 时取较小 K。

    返回 (selected_k, tie_candidate_ks, best_validation_silhouette)。
    """
    valid = [
        c for c in candidate_results
        if c.get('valid') and c.get('validation_silhouette') is not None
    ]
    if not valid:
        return None, [], None
    np, _, _, _ = _ml_deps()
    scores = np.array([float(c['validation_silhouette']) for c in valid],
                      dtype=np.float64)
    best_score = float(scores.max())
    eligible = [
        c for c in valid
        if best_score - float(c['validation_silhouette']) <= float(tie_tolerance)
    ]
    selected = min(eligible, key=lambda c: int(c['k']))
    return int(selected['k']), sorted(int(c['k']) for c in eligible), best_score


def top_centroid_types(weights, feature_order=P.FEATURE_ORDER, top_n=3):
    """簇心权重最高的前 top_n 个类型；权重并列按类型英文名升序。"""
    pairs = [(name, float(weights[i])) for i, name in enumerate(feature_order)]
    pairs.sort(key=lambda item: (-item[1], item[0]))
    return [{'genre': name, 'weight': weight} for name, weight in pairs[:top_n]]


def equidistant_audit_indices(n_test, max_audit=MAX_AUDIT_USERS):
    """等距抽查索引规则（与任务 2.2/3.1 一致）：
      m = min(32, n)
      m == 1 -> [0]
      m > 1  -> [floor(i*(n-1)/(m-1)) for i in 0..m-1]
    """
    if n_test <= 0:
        return []
    m = min(int(max_audit), int(n_test))
    if m == 1:
        return [0]
    return [(i * (n_test - 1)) // (m - 1) for i in range(m)]


def _sorted_by_uid(uids, matrix):
    """保证集合内部按 UserID 升序（与冻结 split 口径一致，稳定排序）。"""
    np, _, _, _ = _ml_deps()
    uid_arr = np.asarray(uids, dtype=np.int64)
    mat = np.asarray(matrix, dtype=np.float64)
    if mat.ndim != 2 or mat.shape[0] != uid_arr.shape[0]:
        raise ValueError('用户数与画像矩阵行数不一致')
    if uid_arr.shape[0] > 1 and not bool(np.all(uid_arr[:-1] < uid_arr[1:])):
        idx = np.argsort(uid_arr, kind='mergesort')
        uid_arr = uid_arr[idx]
        mat = mat[idx]
    return uid_arr, mat


def evaluate_kmeans_arrays(fit_uids, fit_matrix, val_uids, val_matrix,
                           test_uids, test_matrix,
                           candidate_k=CANDIDATE_K):
    """纯计算核心（便于边界单测直接覆盖算法与核查规则）。"""
    np, _, silhouette_score, silhouette_samples = _ml_deps()

    fit_uids, X_fit = _sorted_by_uid(fit_uids, fit_matrix)
    val_uids, X_val = _sorted_by_uid(val_uids, val_matrix)
    test_uids, X_test = _sorted_by_uid(test_uids, test_matrix)

    n_fit = int(X_fit.shape[0])
    n_val = int(X_val.shape[0])
    n_test = int(X_test.shape[0])
    feature_dim = X_fit.shape[1] if X_fit.ndim == 2 else -1
    for name, mat in (('fit', X_fit), ('validation', X_val), ('test', X_test)):
        if mat.ndim != 2 or mat.shape[1] != feature_dim:
            raise ValueError('三个集合的画像维度不一致: %s' % name)

    candidate_results = []
    fitted_models = {}
    for k in candidate_k:
        k_int = int(k)
        entry = {
            'k': k_int,
            'valid': False,
            'validation_silhouette': None,
            'invalid_reason': None,
        }
        if k_int < 2:
            entry['invalid_reason'] = '候选 K 必须 >= 2'
            candidate_results.append(entry)
            continue
        if k_int > n_fit:
            entry['invalid_reason'] = (
                '候选 K=%d 超过拟合用户数 %d' % (k_int, n_fit))
            candidate_results.append(entry)
            continue
        if n_val < 2:
            entry['invalid_reason'] = (
                '验证用户数 %d < 2，无法计算轮廓系数' % n_val)
            candidate_results.append(entry)
            continue

        try:
            model = make_kmeans_model(k_int)
            with warnings.catch_warnings():
                warnings.simplefilter('ignore')
                model.fit(X_fit)

            fit_unique_labels = sorted({int(x) for x in model.labels_})
            if len(fit_unique_labels) < k_int:
                entry['invalid_reason'] = (
                    '拟合集仅形成 %d 个非空簇（K=%d），模型退化'
                    % (len(fit_unique_labels), k_int))
                candidate_results.append(entry)
                continue

            val_labels = model.predict(X_val)
            unique_val_labels = sorted({int(x) for x in val_labels})
            if len(unique_val_labels) < 2:
                entry['invalid_reason'] = (
                    '验证集仅分配到 %d 个簇，轮廓系数无定义'
                    % len(unique_val_labels))
                candidate_results.append(entry)
                continue
            if len(unique_val_labels) >= n_val:
                entry['invalid_reason'] = (
                    '验证集 %d 个样本各成一簇，轮廓系数无定义' % n_val)
                candidate_results.append(entry)
                continue
            score = float(silhouette_score(
                X_val, val_labels, metric='euclidean'))
            entry['valid'] = True
            entry['validation_silhouette'] = score
            fitted_models[k_int] = model
        except Exception as e:
            entry['invalid_reason'] = (
                'K=%d 拟合/验证失败: %s: %s' % (k_int, type(e).__name__, e))

        candidate_results.append(entry)

    selected_k, tie_candidate_ks, best_score = select_best_k(candidate_results)
    if selected_k is None:
        return {
            'degenerate': True,
            'reason': '候选 K=%s 均无效，无法选出有效聚类模型：%s' % (
                list(candidate_k),
                '; '.join(
                    '%s: %s' % (c['k'], c['invalid_reason'])
                    for c in candidate_results if c.get('invalid_reason')),
            ),
            'candidate_k_results': candidate_results,
            'fit_user_count': n_fit,
            'validation_user_count': n_val,
            'test_user_count': n_test,
        }

    selected_entry = next(
        c for c in candidate_results if int(c['k']) == int(selected_k))
    selected_validation_silhouette = float(
        selected_entry['validation_silhouette'])

    model = fitted_models[selected_k]
    centers = np.asarray(model.cluster_centers_, dtype=np.float64)

    # 测试用户按最近拟合簇心分配
    test_labels = model.predict(X_test)
    test_labels_list = [int(x) for x in test_labels]
    diffs = X_test - centers[test_labels]
    test_centroid_distances = np.sqrt(np.sum(diffs * diffs, axis=1))
    mean_squared_centroid_distance = float(np.mean(np.sum(diffs * diffs, axis=1)))

    # 个人轮廓系数在全部测试用户范围计算（负值仅提示边界风险）
    test_warnings = []
    per_test_silhouette = None
    test_silhouette = None
    unique_test_labels = sorted(set(test_labels_list))
    try:
        if n_test < 2:
            raise ValueError('测试用户数 %d < 2，无法计算轮廓系数' % n_test)
        if len(unique_test_labels) < 2:
            raise ValueError('测试集仅分配到 %d 个簇' % len(unique_test_labels))
        if len(unique_test_labels) >= n_test:
            raise ValueError('测试集 %d 个样本各成一簇' % n_test)
        sil_samples = silhouette_samples(X_test, test_labels, metric='euclidean')
        per_test_silhouette = [float(x) for x in sil_samples]
        test_silhouette = float(np.mean(sil_samples))
    except Exception as e:
        test_warnings.append(
            '测试集平均/个人轮廓系数不可计算: %s: %s' % (type(e).__name__, e))
        per_test_silhouette = None
        test_silhouette = None

    # 每簇测试人数和占比（含人数为 0 的簇）
    test_counts = [0] * selected_k
    for lab in test_labels_list:
        test_counts[lab] += 1
    cluster_preferences = []
    for cid in range(selected_k):
        cluster_preferences.append({
            'cluster_id': cid,
            'test_user_count': int(test_counts[cid]),
            'test_user_ratio': float(test_counts[cid]) / float(n_test) if n_test else None,
            'top_types': top_centroid_types(centers[cid]),
        })

    audit_indices = equidistant_audit_indices(n_test)
    audit_users = []
    for idx in audit_indices:
        uid = int(test_uids[idx])
        record = {
            'user_id': uid,
            'test_index': int(idx),
            'cluster_id': int(test_labels_list[idx]),
            'centroid_distance': float(test_centroid_distances[idx]),
            'silhouette': (
                float(per_test_silhouette[idx])
                if per_test_silhouette is not None else None
            ),
        }
        if per_test_silhouette is not None:
            record['needs_review'] = bool(per_test_silhouette[idx] < 0.0)
        else:
            record['needs_review'] = None
        audit_users.append(record)

    if per_test_silhouette is not None:
        needs_review_count = sum(
            1 for s in per_test_silhouette if s < 0.0)
        audit_needs_review_count = sum(
            1 for u in audit_users if u['needs_review'])
        worst = min(
            audit_users,
            key=lambda r: (float(r['silhouette']), int(r['user_id'])))
        worst_id = int(worst['user_id'])
        worst_silhouette = float(worst['silhouette'])
        worst_cluster = int(worst['cluster_id'])
    else:
        needs_review_count = None
        audit_needs_review_count = None
        worst_id = None
        worst_silhouette = None
        worst_cluster = None

    return {
        'degenerate': False,
        'candidate_k_results': candidate_results,
        'selected_k': int(selected_k),
        'tie_candidate_ks': tie_candidate_ks,
        'best_validation_silhouette': best_score,
        'validation_silhouette': selected_validation_silhouette,
        'fitted_model': model,
        'test_silhouette': test_silhouette,
        'test_mean_squared_centroid_distance': mean_squared_centroid_distance,
        'cluster_centers': [[float(x) for x in row] for row in centers.tolist()],
        'fit_cluster_sizes': [
            int(x) for x in np.bincount(
                model.labels_.astype(int), minlength=selected_k)
        ],
        'clusters': cluster_preferences,
        'test_users': [
            {
                'user_id': int(test_uids[i]),
                'cluster_id': int(test_labels_list[i]),
                'centroid_distance': float(test_centroid_distances[i]),
                'silhouette': (
                    float(per_test_silhouette[i])
                    if per_test_silhouette is not None else None
                ),
                'needs_review': (
                    bool(per_test_silhouette[i] < 0.0)
                    if per_test_silhouette is not None else None
                ),
            }
            for i in range(n_test)
        ],
        'audit_users': audit_users,
        'audit_statistics': {
            'audit_user_count': len(audit_users),
            'needs_review_count': needs_review_count,
            'audit_needs_review_count': audit_needs_review_count,
            'needs_review_count_basis': '全部测试用户个人轮廓系数 < 0 的人数',
            'worst_audit_user_id': worst_id,
            'worst_audit_user_silhouette': worst_silhouette,
            'worst_audit_user_cluster_id': worst_cluster,
        },
        'fit_user_ids': [int(x) for x in fit_uids.tolist()],
        'validation_user_ids': [int(x) for x in val_uids.tolist()],
        'test_user_ids': [int(x) for x in test_uids.tolist()],
        'test_warnings': test_warnings,
    }


def _base_summary(n_fit, n_val, n_test):
    return {
        'fit_user_count': n_fit,
        'validation_user_count': n_val,
        'test_user_count': n_test,
        'candidate_k_results': [],
        'selected_k': None,
        'validation_silhouette': None,
        'test_silhouette': None,
        'test_mean_squared_centroid_distance': None,
        'clusters': [],
        'needs_review_count': None,
        'audit_user_count': 0,
        'worst_audit_user_id': None,
        'worst_audit_user_silhouette': None,
    }


def _write_insufficient(genre, run_id, data_version, profile_version, split_id,
                        t1, summary, error_obj, fs_dir, report_uri, detail_uri):
    generated_at = P.now_utc()
    _write_json(os.path.join(fs_dir, 'report.json'), {
        'status': 'INSUFFICIENT_DATA',
        'tool_name': TOOL_NAME,
        'tool_version': TOOL_VERSION,
        'genre': genre,
        'experiment_run_id': run_id,
        'data_version': data_version,
        'profile_version': profile_version,
        'split_id': split_id,
        't1': t1,
        'generated_at': generated_at,
        'report_uri': report_uri,
        'detail_uri': detail_uri,
        'summary': summary,
        'error': error_obj,
    })
    _write_json(os.path.join(fs_dir, 'detail.json'), {
        'status': 'INSUFFICIENT_DATA',
        'tool_name': TOOL_NAME,
        'tool_version': TOOL_VERSION,
        'genre': genre,
        'experiment_run_id': run_id,
        'generated_at': generated_at,
        'summary': summary,
        'error': error_obj,
    })


def _run_kmeans_genre_evaluation_impl(payload, artifact_dir=None):
    """单类型 K-means 聚类评估内部实现。"""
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

        fs_dir, report_uri, detail_uri, model_uri, model_spec_uri = (
            _resolve_output_dir(output_uri, root=root))

        insufficient_reasons = []
        if n_fit < 2:
            insufficient_reasons.append(
                '拟合集高分次数>=%d的用户数为 %d，少于 K-means 拟合最低要求 2'
                % (MIN_GENRE_HIGH_RATINGS, n_fit))
        if n_val < 2:
            insufficient_reasons.append(
                '验证集高分次数>=%d的用户数为 %d，少于计算轮廓系数所需的最少 2 人'
                % (MIN_GENRE_HIGH_RATINGS, n_val))
        if n_test < 2:
            insufficient_reasons.append(
                '测试集高分次数>=%d的用户数为 %d，少于计算测试轮廓系数所需的最少 2 人'
                % (MIN_GENRE_HIGH_RATINGS, n_test))

        if insufficient_reasons:
            reason_msg = '；'.join(insufficient_reasons)
            summary = _base_summary(n_fit, n_val, n_test)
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
            _write_insufficient(
                genre, run_id, data_version, profile_version, split_id, t1,
                summary, err_obj, fs_dir, report_uri, detail_uri)
            elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
            _, peak_bytes = tracemalloc.get_traced_memory()
            return _envelope(
                'INSUFFICIENT_DATA', normalized,
                summary=summary,
                report_uri=report_uri,
                detail_uri=detail_uri,
                metrics={'elapsed_ms': elapsed_ms,
                         'peak_alloc_bytes': int(peak_bytes)},
                error=err_obj,
            )

        fit_uids = [r['user_id'] for r in fit_rows]
        val_uids = [r['user_id'] for r in val_rows]
        test_uids = [r['user_id'] for r in test_rows]
        fit_mat = [r['vector'] for r in fit_rows]
        val_mat = [r['vector'] for r in val_rows]
        test_mat = [r['vector'] for r in test_rows]

        eval_res = evaluate_kmeans_arrays(
            fit_uids, fit_mat, val_uids, val_mat, test_uids, test_mat,
            candidate_k=CANDIDATE_K,
        )

        if eval_res.get('degenerate'):
            err_obj = {
                'code': 'INSUFFICIENT_DATA',
                'message': eval_res['reason'],
                'details': {
                    'genre': genre,
                    'fit_user_count': n_fit,
                    'validation_user_count': n_val,
                    'test_user_count': n_test,
                    'candidate_k_results': eval_res['candidate_k_results'],
                },
            }
            summary = _base_summary(n_fit, n_val, n_test)
            summary['candidate_k_results'] = eval_res['candidate_k_results']
            _write_insufficient(
                genre, run_id, data_version, profile_version, split_id, t1,
                summary, err_obj, fs_dir, report_uri, detail_uri)
            elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
            _, peak_bytes = tracemalloc.get_traced_memory()
            return _envelope(
                'INSUFFICIENT_DATA', normalized,
                summary=summary,
                report_uri=report_uri,
                detail_uri=detail_uri,
                metrics={'elapsed_ms': elapsed_ms,
                         'peak_alloc_bytes': int(peak_bytes)},
                error=err_obj,
            )

        audit_stats = eval_res['audit_statistics']
        summary = {
            'fit_user_count': n_fit,
            'validation_user_count': n_val,
            'test_user_count': n_test,
            'candidate_k_results': eval_res['candidate_k_results'],
            'selected_k': eval_res['selected_k'],
            'validation_silhouette': eval_res['validation_silhouette'],
            'test_silhouette': eval_res['test_silhouette'],
            'test_mean_squared_centroid_distance':
                eval_res['test_mean_squared_centroid_distance'],
            'clusters': eval_res['clusters'],
            'needs_review_count': audit_stats['needs_review_count'],
            'audit_user_count': audit_stats['audit_user_count'],
            'worst_audit_user_id': audit_stats['worst_audit_user_id'],
            'worst_audit_user_silhouette':
                audit_stats['worst_audit_user_silhouette'],
        }

        warnings_list = list(eval_res.get('test_warnings') or ())
        status = 'PARTIAL' if warnings_list else 'SUCCESS'
        error_obj = None
        if warnings_list:
            error_obj = {
                'code': 'PARTIAL_RESULT',
                'message': '；'.join(warnings_list),
                'details': {
                    'genre': genre,
                    'test_silhouette_available': eval_res['test_silhouette'] is not None,
                },
            }

        elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
        _, peak_bytes = tracemalloc.get_traced_memory()
        metrics = {
            'elapsed_ms': elapsed_ms,
            'peak_alloc_bytes': int(peak_bytes),
            'candidate_count': len(CANDIDATE_K),
            'valid_candidate_count': sum(
                1 for c in eval_res['candidate_k_results'] if c['valid']),
            'global_split_counts': bundle['split']['counts'],
            'genre_filtered_counts': {
                'fit': n_fit,
                'validation': n_val,
                'test': n_test,
                'total': n_fit + n_val + n_test,
            },
            'audit_needs_review_count': audit_stats['audit_needs_review_count'],
            'tie_candidate_ks': eval_res['tie_candidate_ks'],
            'model_uri': model_uri,
            'model_spec_uri': model_spec_uri,
        }

        generated_at = P.now_utc()
        commit = P.code_commit(root)
        environment = environment_info()

        # 保存实际拟合模型（可加载的 sklearn 模型）与可读模型规格（簇心/参数/特征顺序）
        import joblib
        os.makedirs(fs_dir, exist_ok=True)
        joblib.dump(eval_res['fitted_model'], os.path.join(fs_dir, 'model.joblib'))
        _write_json(os.path.join(fs_dir, 'model.json'), {
            'model_type': 'sklearn.cluster.KMeans',
            'tool_name': TOOL_NAME,
            'tool_version': TOOL_VERSION,
            'genre': genre,
            'selected_k': eval_res['selected_k'],
            'kmeans_params': dict(KMEANS_PARAMS),
            'feature_order': list(P.FEATURE_ORDER),
            'cluster_centers': eval_res['cluster_centers'],
            'n_features': len(P.FEATURE_ORDER),
            'trained_on': (
                'fit split only; current genre high-rating count >= %d'
                % MIN_GENRE_HIGH_RATINGS
            ),
            'data_version': data_version,
            'profile_version': profile_version,
            'split_id': split_id,
            't1': t1,
            'experiment_run_id': run_id,
            'code_commit': commit,
            'environment': environment,
            'generated_at': generated_at,
        })

        report_obj = {
            'status': status,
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
            'model_uri': model_uri,
            'model_spec_uri': model_spec_uri,
            'environment': environment,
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
                'candidate_k': list(CANDIDATE_K),
                'kmeans_params': dict(KMEANS_PARAMS),
                'distance_metric': 'euclidean',
                'user_input_order': 'UserID ascending',
                'validation_assignment': 'nearest fitted centroid',
                'selection_rule': (
                    'highest validation mean silhouette among valid candidates; '
                    'if within 1e-12 of the best, choose the smaller K'
                ),
                'tie_tolerance': TIE_TOLERANCE,
                'min_genre_high_ratings': MIN_GENRE_HIGH_RATINGS,
                'max_audit_users': MAX_AUDIT_USERS,
                'silhouette': SILHOUETTE_DEFINITION,
                'mean_squared_centroid_distance': MSD_DEFINITION,
                'preference_types': 'top 3 fitted centroid weights; ties by genre name ascending',
                'needs_review': (
                    '全部测试用户中个人轮廓系数 < 0 的用户标为需核查；'
                    '负值仅提示边界风险，不代表分群错误'
                ),
                'audit_sampling': (
                    'test users sorted by UserID; m=min(32,n); '
                    'm>1 index=floor(i*(n-1)/(m-1)); m=1 index=0'
                ),
            },
            'candidate_k_results': eval_res['candidate_k_results'],
            'selected_k': eval_res['selected_k'],
            'validation_silhouette': eval_res['validation_silhouette'],
            'full_test_metrics': {
                'test_user_count': n_test,
                'test_silhouette': eval_res['test_silhouette'],
                'test_mean_squared_centroid_distance':
                    eval_res['test_mean_squared_centroid_distance'],
            },
            'cluster_statistics': eval_res['clusters'],
            'audit_statistics': audit_stats,
            'summary': summary,
            'metrics': metrics,
            'warnings': warnings_list,
            'error': error_obj,
        }
        _write_json(os.path.join(fs_dir, 'report.json'), report_obj)

        detail_obj = {
            'status': status,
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
            'environment': environment,
            'model_uri': model_uri,
            'model_spec_uri': model_spec_uri,
            'feature_order': list(P.FEATURE_ORDER),
            'definitions': report_obj['definitions'],
            'split_user_counts': {
                'fit': n_fit,
                'validation': n_val,
                'test': n_test,
            },
            'split_user_ids': {
                'fit': eval_res['fit_user_ids'],
                'validation': eval_res['validation_user_ids'],
                'test': eval_res['test_user_ids'],
            },
            'candidate_k_results': eval_res['candidate_k_results'],
            'selected_k': eval_res['selected_k'],
            'validation_silhouette': eval_res['validation_silhouette'],
            'fit_cluster_sizes': eval_res['fit_cluster_sizes'],
            'cluster_centers': eval_res['cluster_centers'],
            'clusters': eval_res['clusters'],
            'test_silhouette': eval_res['test_silhouette'],
            'test_mean_squared_centroid_distance':
                eval_res['test_mean_squared_centroid_distance'],
            'test_users': eval_res['test_users'],
            'audit_statistics': audit_stats,
            'audit_users': eval_res['audit_users'],
        }
        _write_json(os.path.join(fs_dir, 'detail.json'), detail_obj)

        return _envelope(
            status, normalized,
            summary=summary,
            report_uri=report_uri,
            detail_uri=detail_uri,
            metrics=metrics,
            error=error_obj,
            warnings=warnings_list,
        )
    except Exception as e:
        return _envelope(
            'FAILED', payload,
            error={
                'code': 'KMEANS_EXECUTION_ERROR',
                'message': 'K-means 评估执行异常: %s: %s' % (type(e).__name__, e),
                'details': {'tool_name': TOOL_NAME},
            },
        )
    finally:
        tracemalloc.stop()


def run_kmeans_genre_evaluation(payload):
    """迭代四单类型 K-means 聚类评估主入口（单参数签名，供 Harness 自动发现与适配器调用）。"""
    return _run_kmeans_genre_evaluation_impl(payload)


# 与规范/自动发现别名保持一致
evaluate_kmeans_for_genre = run_kmeans_genre_evaluation
run_for_genre = run_kmeans_genre_evaluation


def main(argv=None):
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    if hasattr(sys.stdin, 'reconfigure'):
        sys.stdin.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser(
        description='迭代四单类型 K-means 聚类评估工具（每次仅处理一种电影类型）')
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
        res = run_kmeans_genre_evaluation(payload)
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
        res = _run_kmeans_genre_evaluation_impl(payload, artifact_dir=args.artifact_dir)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get('status') in ('SUCCESS', 'PARTIAL') else 2


if __name__ == '__main__':
    sys.exit(main())
