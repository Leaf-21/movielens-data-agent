#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
电影图投影（成员B，接口规范 §5 / 任务书 §2.1）

**投影定义（登记于本文件与 reports/iteration3，改动须改 projection_version）**

| 项 | 取值 |
|---|---|
| 节点 | Movie（仅出现在训练期评分里的电影） |
| 边 | 无向，两电影被同一用户在训练期都评过且都评 >= 4 分 |
| 权重 | 共现用户数（整数，>= min_shared_users） |
| 方向 | 无向（u < v 只存一次，避免重复计数） |
| 过滤 | 只保留权重 >= min_shared_users 的边（默认 3）；丢弃权重更低边以抑噪 |
| 孤立节点 | 保留在节点表中，但**不参与**社区发现，如实统计 |
| 时间范围 | Timestamp <= T1（训练期），绝不使用验证/测试期 |
| projection_version | 由 (kind, graph_version, spec) 的 sha256 前 12 位派生 |

为什么用"共同高分"而不是"共同评分"：
  评分 >= 4 表示偏好成立；把 1-3 分也算进来会把"都不喜欢"的用户连在一起，
  这种边在图挖掘里没有语义价值。该选择记录在 reports/iteration3。

不得只保存邻接矩阵而无来源：本模块同时输出 edges 的来源统计
（共现用户数、参与用户数），并可回查训练期评分记录。
"""

import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import gm_common as G                                       # noqa: E402
import config                                               # noqa: E402
from common import AnalysisError                            # noqa: E402

KIND = 'movie-co-rating'

#: 投影定义（参与 projection_version 派生，改动即版本变化）
SPEC = {
    'node_type': 'Movie',
    'edge_semantics': 'two movies co-rated >=4 by the same user in train window',
    'directed': False,
    'weight': 'number of shared users',
    'min_shared_users': 3,
    'min_rating': 4,
    'time_window': 'timestamp <= T1',
    'self_loops': False,
}

DEFAULT_PARAMS = {
    'min_shared_users': 3,
    'min_rating': 4,
}

ALLOWED_PARAMS = {
    'min_shared_users': [1, 50],
    'min_rating': [1, 5],
}


def validate_params(params):
    """参数白名单校验：未登记参数或越界 -> INVALID_PARAMETER（不静默忽略）。"""
    out = {}
    for k, v in (params or {}).items():
        if k not in ALLOWED_PARAMS:
            raise AnalysisError(G.INVALID_PARAMETER,
                                '图投影不支持参数 %r；允许: %s'
                                % (k, sorted(ALLOWED_PARAMS)),
                                {'allowed': sorted(ALLOWED_PARAMS)})
        lo, hi = ALLOWED_PARAMS[k]
        if not isinstance(v, int) or isinstance(v, bool) or not (lo <= v <= hi):
            raise AnalysisError(G.INVALID_PARAMETER,
                                '参数 %s=%r 必须是 [%s, %s] 内的整数' % (k, v, lo, hi),
                                {'allowed': ALLOWED_PARAMS})
        out[k] = v
    return out


def build_projection(acfg=None, rcfg=None, params=None, quiet=True):
    """
    构建电影共现投影。返回 dict：
      nodes / edges / adjacency / weights / stats / spec / projection_version
      / graph_version / source_stats
    """
    acfg = acfg or config.load_analysis()
    rcfg = rcfg or config.load_rules()
    merged = dict(DEFAULT_PARAMS)
    merged.update(validate_params(params))

    min_shared = int(merged['min_shared_users'])
    min_rating = int(merged['min_rating'])

    tb = G.time_bounds(rcfg)
    movies = G.load_movies(acfg)
    rows = G.load_train_ratings(acfg, rcfg)

    # ---- 1) 每部电影的高分用户集合（只用训练期）----
    likers = {}
    for uid, mid, rating, _ts in rows:
        if rating >= min_rating:
            likers.setdefault(mid, set()).add(uid)

    # 节点：训练期有高分记录的、且存在于 movies.dat 的电影
    node_ids = sorted(m for m in likers if m in movies)
    if not node_ids:
        raise AnalysisError(G.EMPTY_PROJECTION,
                            '训练期没有任何满足条件的高分记录，图投影为空',
                            {'min_rating': min_rating,
                             'T1_epoch': tb['T1_epoch']})

    # ---- 2) 共现计数（无向，u<v 只计一次）----
    pair_count = {}
    # 按用户聚合，避免 O(movies^2) 全量两两比对
    by_user = {}
    for mid in node_ids:
        for uid in likers[mid]:
            by_user.setdefault(uid, []).append(mid)
    for uid, mids in by_user.items():
        mids = sorted(set(mids))
        n = len(mids)
        if n < 2:
            continue
        for i in range(n):
            a = mids[i]
            for j in range(i + 1, n):
                key = (a, mids[j])
                pair_count[key] = pair_count.get(key, 0) + 1

    edges, weights = [], []
    for (u, v), w in sorted(pair_count.items()):
        if w >= min_shared:
            edges.append((u, v))
            weights.append(float(w))

    if not edges:
        raise AnalysisError(
            G.EMPTY_PROJECTION,
            '投影无任何边（min_shared_users=%d 过高，或训练期共现不足）' % min_shared,
            {'min_shared_users': min_shared,
             'candidate_pairs': len(pair_count),
             'max_pair_weight': max(pair_count.values()) if pair_count else 0})

    # ---- 3) 邻接表 ----
    adj = {m: {} for m in node_ids}
    for i, (u, v) in enumerate(edges):
        w = weights[i]
        adj[u][v] = w
        adj[v][u] = w

    spec = dict(SPEC, min_shared_users=min_shared, min_rating=min_rating)
    graph_version = G.graph_version_from({}, acfg)
    pv = G.projection_version_of(KIND, graph_version, spec)

    stats = G.graph_stats(node_ids, edges, weights)
    stats['directed'] = False
    stats['note'] = '孤立节点保留在节点表但不参与社区发现；density 按无向简单图计算'

    source_fp = '%s|%s|%s' % (tb['T1_epoch'], len(rows), len(node_ids))

    return {
        'kind': KIND,
        'graph_version': graph_version,
        'projection_version': pv,
        'spec': spec,
        'nodes': node_ids,
        'edges': edges,
        'weights': weights,
        'adjacency': adj,
        'stats': stats,
        'titles': {m: movies[m]['title'] for m in node_ids},
        'genres': {m: movies[m]['genres'] for m in node_ids},
        'source_stats': {
            'train_rows': len(rows),
            'movies_with_high_rating': len(likers),
            'nodes_used': len(node_ids),
            'candidate_pairs': len(pair_count),
            'kept_edges': len(edges),
            'T1_epoch': tb['T1_epoch'],
            'min_rating': min_rating,
            'min_shared_users': min_shared,
            'source': 'hadoop/output/clean/ratings.dat + movies.dat, train-only',
            'input_fingerprint': source_fp,
        },
        'limitations': [
            '边只表示「被同一批用户共同高分评价」，不代表电影内容相似或存在因果关联。',
            '共现计数受电影热度影响：热门电影与几乎所有电影都有边，'
            '这会在密集区域形成大社区（呼应 DBSCAN 的 chaining 现象）。',
            '孤立节点（度=0）保留在节点表中但不参与社区发现，如实统计于 stats。',
            '仅使用训练期（Timestamp<=T1）评分，验证/测试期关系未进入投影。',
        ],
    }


def projection_meta(proj):
    """只返回可入库的元数据（不含邻接表与全量节点），供工件登记。"""
    return {
        'kind': proj['kind'],
        'graph_version': proj['graph_version'],
        'projection_version': proj['projection_version'],
        'spec': proj['spec'],
        'stats': proj['stats'],
        'source_stats': proj['source_stats'],
        'limitations': proj['limitations'],
    }
