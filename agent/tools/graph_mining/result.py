#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
图挖掘统一结果封装（成员B，接口规范 §5）

职责：把两种算法的原始输出组装成**同构信封**，供 Agent 透传、前端渲染。

信封必需键（与迭代二分析信封对齐 + 迭代三新增）：
  algorithm / algorithm_tool / algorithm_version / model_version /
  result_version / parameters / graph_version / projection_version /
  data_version / T1 / T2 / code_version / created_at / train_only /
  communities / metrics / algorithms / limitations

社区结构（communities[]）：
  community_id / size / movie_ids / summary / representative_movies /
  structure_stats / subgraph
"""

import hashlib
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import gm_common as G                                       # noqa: E402
import config                                               # noqa: E402

#: 每个社区最多保留多少代表电影
MAX_REP_MOVIES = 5
#: movie_ids 返回上限（超出的只给计数，避免信封过大）
MAX_MOVIE_IDS = 200


def _community_centroid_genres(members, genres):
    """社区的类型分布（用于摘要与代表电影选取）。"""
    cnt = {}
    for m in members:
        for gname in genres.get(m, []):
            cnt[gname] = cnt.get(gname, 0) + 1
    total = float(len(members)) or 1.0
    return sorted(((g, c / total) for g, c in cnt.items()),
                  key=lambda x: (-x[1], x[0]))


def _representative_movies(members, adj, titles, genres, top_n=MAX_REP_MOVIES):
    """
    代表电影 = 社区内**加权度最高**的成员（在社区内部连接最紧密者）。

    选择依据写入 summary_basis，避免"凭感觉挑代表"。
    """
    members_set = set(members)
    scored = []
    for m in members:
        w = sum(wt for v, wt in adj.get(m, {}).items() if v in members_set)
        scored.append((w, m))
    scored.sort(key=lambda x: (-x[0], x[1]))
    out = []
    for w, m in scored[:top_n]:
        out.append({
            'movie_id': m,
            'title': titles.get(m),
            'genres': genres.get(m, []),
            'internal_weighted_degree': round(w, 6),
        })
    return out


def _count_inner_edges(members, adj):
    """社区内部无向边数（每条只计一次）。"""
    ms = set(members)
    n = 0
    for u in members:
        for v in adj.get(u, {}):
            if v in ms and u < v:
                n += 1
    return n


def _structure_stats(members, adj):
    """社区内部结构统计。"""
    members_set = set(members)
    inner_edges = 0
    inner_w = 0.0
    for u in members:
        for v, w in adj.get(u, {}).items():
            if v in members_set and u < v:
                inner_edges += 1
                inner_w += w
    n = len(members)
    possible = n * (n - 1) / 2.0
    return {
        'n_members': n,
        'internal_edges': inner_edges,
        'internal_weight': round(inner_w, 6),
        'internal_density': round(inner_edges / possible, 8) if possible > 0 else 0.0,
        'definition': {
            'internal_edges': '社区内部无向边数（每条边只计一次）',
            'internal_density': 'internal_edges / (n(n-1)/2)；n<=1 记 0',
            'internal_weight': '社区内部共现用户数之和',
        },
    }


def build_communities(proj, assign, min_size_notes=None):
    """
    由 {movie: cid} 组装 communities[]。按 community_id 升序。
    """
    adj = proj['adjacency']
    titles = proj['titles']
    genres = proj['genres']

    groups = {}
    for m, c in assign.items():
        groups.setdefault(c, []).append(m)

    out = []
    for cid in sorted(groups):
        members = sorted(groups[cid])
        gdist = _community_centroid_genres(members, genres)
        reps = _representative_movies(members, adj, titles, genres)
        sub = G.induced_subgraph(members, adj)
        # 每部代表电影的 id 也放入 subgraph（便于前端对齐）
        n_mem = len(members)
        inner_edges = sub['edges_total_note'] and _count_inner_edges(members, adj)
        pos = n_mem * (n_mem - 1) / 2.0
        inner_density = (inner_edges / pos) if pos > 0 else 0.0
        top_genres = '、'.join('%s %.1f%%' % (g, p * 100) for g, p in gdist[:3])
        summary = ('%d 部电影；主要类型 Top3: %s；社区内边 %d 条（密度 %.4f）'
                   % (n_mem, top_genres or '无', inner_edges, inner_density))
        out.append({
            'community_id': cid,
            'size': len(members),
            'movie_ids': members[:MAX_MOVIE_IDS],
            'movie_ids_truncated': max(0, len(members) - MAX_MOVIE_IDS),
            'genre_distribution': [{'genre': g, 'share': round(p, 6)}
                                   for g, p in gdist[:8]],
            'representative_movies': reps,
            'summary': summary,
            'summary_basis': ('成员与统计为群内真实计算；代表电影 = 社区内'
                              '加权度最高的成员（内部连接最紧密），非主观挑选'),
            'structure_stats': _structure_stats(members, adj),
            'subgraph': sub,
        })
    return out


def community_metrics(communities, algorithm_metrics):
    """
    社区整体评价指标。

    注意：本项指标只描述**图划分的结构质量**，与电影质量无关。
    """
    sizes = [c['size'] for c in communities] or [0]
    total = float(sum(sizes)) or 1.0
    biggest = max(sizes)
    out = dict(algorithm_metrics or {})
    out.update({
        'n_communities': len(communities),
        'n_assigned_movies': int(sum(sizes)),
        'largest_community_size': biggest,
        'largest_community_share': round(biggest / total, 6),
        'median_community_size': sorted(sizes)[len(sizes) // 2],
        'size_distribution': {'min': min(sizes), 'max': biggest,
                              'mean': round(total / len(sizes), 3)},
        'definitions': {
            'modularity': '加权无向图模块度 Q = Σ_c [内部权重/m - γ(总度_c/2m)²]；'
                          '范围约 [-0.5,1]，越高说明划分越贴合图的社区结构',
            'largest_community_share': '最大社区成员数 / 已归属成员总数；'
                                       '接近 1 说明该划分退化为单社区，社区发现失去区分度',
            'note': '以上仅描述图划分的结构质量，不代表电影质量、流行度或用户偏好',
        },
    })
    return out


def envelope(method, algorithm_name, algorithm_source, params, versions,
             communities, metrics, proj, extra=None):
    """组装最终信封。"""
    rv = G.result_version_of(versions['model_version'], communities, metrics)
    env = {
        'algorithm': method,
        'algorithm_name': algorithm_name,
        'algorithm_tool': 'graph_mining_%s' % method,
        'algorithm_source': algorithm_source,
        'algorithm_version': versions['algorithm_version'],
        'model_version': versions['model_version'],
        'result_version': rv,
        'parameters': params,
        'graph_version': versions['graph_version'],
        'projection_version': versions['projection_version'],
        'data_version': versions['data_version'],
        'profile_version': None,
        'T1': versions['T1'], 'T2': versions['T2'],
        'T1_epoch': versions['T1_epoch'], 'T2_epoch': versions['T2_epoch'],
        'train_only': True,
        'code_version': _code_version(),
        'created_at': versions['created_at'],
        'projection_spec': proj['spec'],
        'projection_stats': proj['stats'],
        'projection_source': proj['source_stats'],
        'communities': communities,
        'metrics': metrics,
    }
    if extra:
        env.update(extra)
    # limitations 是信封必需键：任何组装路径都必须提供（哪怕为空数组），
    # 缺失会让调用方无法区分"没有局限"与"没算"。
    env.setdefault('limitations', [])
    return env


def _code_version():
    """当前代码 commit（读不到时返回 None，不编造）。"""
    try:
        import subprocess
        repo = os.path.dirname(os.path.dirname(os.path.dirname(_HERE)))
        out = subprocess.run(['git', '-C', repo, 'rev-parse', '--short', 'HEAD'],
                             capture_output=True, text=True, timeout=5)
        if out.returncode == 0:
            return out.stdout.strip() or None
    except Exception:
        pass
    return None
