#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
迭代三图挖掘公共层（成员B）

职责：
  · 读取迭代一清洗快照，只保留**训练期（Timestamp <= T1）**的原始事实；
  · 解析并校验图谱 / 投影版本，保证投影与图谱同源；
  · 统一的错误对象与信封组装；
  · 图结构统计与代表性子图生成（供两种社区发现算法共用）。

严格口径（数据图谱与实验规范 §2）：
  · 训练期关系才允许进入图投影；验证/测试期关系一律不得进入；
  · 派生结果（社区归属）必须带算法名、版本、参数与时间，且不得覆盖原始事实；
  · 投影必须能追溯回 graph_version 与实际关系来源，不允许只存邻接矩阵。
"""

import hashlib
import json
import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))                 # agent/tools/graph_mining
_TOOLS_DIR = os.path.dirname(_HERE)                                # agent/tools
_CLUSTERING_DIR = os.path.join(_TOOLS_DIR, 'clustering')
_SRC_DIR = os.path.join(os.path.dirname(_TOOLS_DIR), 'src')        # agent/src
# 顺序关键：agent/tools 下的 common 是成员A的数据包（无 AnalysisError），
# 必须先命中 clustering/common.py。
for _p in (_CLUSTERING_DIR, _SRC_DIR, _HERE):
    if _p in sys.path:
        sys.path.remove(_p)
    sys.path.insert(0, _p)

import config                                              # noqa: E402
from common import AnalysisError, now_utc                  # noqa: E402

CATEGORY = 'graph_mining'

# ---------------------------------------------------------------------------
# 错误码（接口规范 §8；仅登记本模块会用到的子集）
# ---------------------------------------------------------------------------
INVALID_REQUEST = 'INVALID_REQUEST'
VERSION_MISMATCH = 'VERSION_MISMATCH'
GRAPH_NOT_READY = 'GRAPH_NOT_READY'
EMPTY_PROJECTION = 'EMPTY_PROJECTION'
UNKNOWN_MOVIE = 'UNKNOWN_MOVIE'
INVALID_PARAMETER = 'INVALID_PARAMETER'
ALGORITHM_NOT_READY = 'ALGORITHM_NOT_READY'
ALGORITHM_FAILED = 'ALGORITHM_FAILED'
DATA_UNAVAILABLE = 'DATA_UNAVAILABLE'

# ---------------------------------------------------------------------------
# 时间边界（唯一来源：hadoop/config/rules.json，绝不写死日历值）
# ---------------------------------------------------------------------------

def time_bounds(rcfg=None):
    """返回 {'T1_epoch','T2_epoch','T1','T2','split_rule'}。"""
    rcfg = rcfg or config.load_rules()
    t = rcfg.get('time') or {}
    try:
        t1 = int(t['T1_epoch'])
        t2 = int(t['T2_epoch'])
    except (KeyError, TypeError, ValueError):
        raise AnalysisError(
            'UPSTREAM_ARTIFACT_MISSING',
            'T1/T2 未在 hadoop/config/rules.json 登记，无法确定训练期边界',
            {'path': 'hadoop/config/rules.json'})
    return {
        'T1_epoch': t1, 'T2_epoch': t2,
        'T1': config.epoch_to_date(t1), 'T2': config.epoch_to_date(t2),
        'split_rule': t.get('split_rule'),
    }


# ---------------------------------------------------------------------------
# 清洗快照读取（只读训练期）
# ---------------------------------------------------------------------------

def clean_dir(acfg=None):
    acfg = acfg or config.load_analysis()
    return config.resolve_repo_path(acfg['input']['clean_dir'])


def _require_file(path, name):
    if not os.path.isfile(path):
        raise AnalysisError(
            DATA_UNAVAILABLE,
            '缺少 %s：%s（请先完成迭代一清洗）' % (name, path),
            {'missing': path})
    return path


def load_movies(acfg=None):
    """返回 {movie_id: {'title': str, 'genres': [str]}}。ISO-8859-1 解码。"""
    path = _require_file(os.path.join(clean_dir(acfg), 'movies.dat'), 'movies.dat')
    out = {}
    with open(path, 'r', encoding='iso-8859-1') as f:
        for line in f:
            line = line.rstrip('\n').rstrip('\r')
            if not line:
                continue
            parts = line.split('::')
            if len(parts) < 3:
                continue
            try:
                mid = int(parts[0])
            except ValueError:
                continue
            genres = [g for g in parts[2].split('|') if g]
            out[mid] = {'title': parts[1], 'genres': genres}
    return out


def load_train_ratings(acfg=None, rcfg=None):
    """
    只保留 Timestamp <= T1 的评分（防泄漏硬约束）。

    返回 list of (user_id, movie_id, rating, timestamp)。
    """
    tb = time_bounds(rcfg)
    t1 = tb['T1_epoch']
    path = _require_file(os.path.join(clean_dir(acfg), 'ratings.dat'), 'ratings.dat')
    rows = []
    with open(path, 'r', encoding='iso-8859-1') as f:
        for line in f:
            line = line.rstrip('\n').rstrip('\r')
            if not line:
                continue
            parts = line.split('::')
            if len(parts) < 4:
                continue
            try:
                uid = int(parts[0]); mid = int(parts[1])
                rating = int(parts[2]); ts = int(parts[3])
            except ValueError:
                continue
            if ts <= t1:                 # 训练期才有资格进图
                rows.append((uid, mid, rating, ts))
    return rows


# ---------------------------------------------------------------------------
# 版本解析
# ---------------------------------------------------------------------------

def graph_version_from(payload, acfg=None):
    """从 payload 取 graph_version；缺失时用 analysis.json 的登记默认值。"""
    acfg = acfg or config.load_analysis()
    gv = payload.get('graph_version')
    default = ((acfg.get('graph') or {}).get('graph_version'))
    if gv is None:
        if not default:
            raise AnalysisError(
                INVALID_REQUEST,
                '请求缺少 graph_version，且 analysis.json 未登记默认图谱版本',
                {'field': 'graph_version'})
        return default
    if not isinstance(gv, str) or not gv.strip():
        raise AnalysisError(INVALID_REQUEST, 'graph_version 必须是非空字符串',
                            {'field': 'graph_version'})
    gv = gv.strip()
    if default and gv != default:
        raise AnalysisError(
            VERSION_MISMATCH,
            '图谱版本 %r 与当前登记版本 %r 不一致；图挖掘必须使用同一图谱版本'
            % (gv, default),
            {'requested': gv, 'registered': default})
    return gv


def projection_version_of(kind, graph_version, spec):
    """
    由 (投影种类, 图版本, 投影定义) 派生确定性的 projection_version。

    这样同一份定义必然得到同一版本号，可核验可复现。
    """
    core = json.dumps({'kind': kind, 'graph': graph_version, 'spec': spec},
                      sort_keys=True, ensure_ascii=False, default=str)
    return 'mp-%s' % hashlib.sha256(core.encode('utf-8')).hexdigest()[:12]


# ---------------------------------------------------------------------------
# 图结构统计
# ---------------------------------------------------------------------------

def graph_stats(nodes, edges, weights=None):
    """通用图统计。edges 为 (u, v) 列表；weights 与 edges 等长或 None。"""
    n = len(nodes)
    m = len(edges)
    deg = {u: 0 for u in nodes}
    wdeg = {u: 0.0 for u in nodes}
    for i, (u, v) in enumerate(edges):
        w = (weights[i] if weights else 1.0)
        deg[u] = deg.get(u, 0) + 1
        if v != u:
            deg[v] = deg.get(v, 0) + 1
        wdeg[u] = wdeg.get(u, 0.0) + w
        if v != u:
            wdeg[v] = wdeg.get(v, 0.0) + w
    isolated = [u for u in nodes if deg.get(u, 0) == 0]
    vals = [deg[u] for u in nodes] or [0]
    dense = (2.0 * m / (n * (n - 1))) if n > 1 else 0.0
    return {
        'n_nodes': n,
        'n_edges': m,
        'directed': any(u != v for u, v in edges) and False,
        'density': round(dense, 8),
        'avg_degree': round(sum(vals) / float(n), 6) if n else 0.0,
        'min_degree': min(vals),
        'max_degree': max(vals),
        'isolated_count': len(isolated),
        'isolated_sample': isolated[:20],
        'total_weight': round(sum(weights), 6) if weights else None,
        'max_weighted_degree': round(max(wdeg.values()), 6) if wdeg else None,
        'definition': {
            'density': '无向简单图 2m/(n(n-1))；n<=1 时记 0',
            'avg_degree': '度为每条相邻边计数一次（无向）',
            'isolated': '度为 0 的节点，不删除、如实统计',
        },
    }


def induced_subgraph(community_nodes, adj, max_edges=200):
    """
    取某社区的**代表性子图**：只含社区内部边，附来源说明。

    adj: {node: {neighbor: weight}}
    返回 {'nodes': [...], 'edges': [{source,target,weight}], 'truncated': bool}
    """
    members = set(community_nodes)
    edges = []
    truncated = False
    for u in sorted(members):
        for v, w in sorted(adj.get(u, {}).items()):
            if v in members and u < v:
                edges.append({'source': u, 'target': v, 'weight': round(w, 6)})
                if len(edges) >= max_edges:
                    truncated = True
                    break
        if truncated:
            break
    return {'nodes': sorted(members)[:50] if len(members) > 50 else sorted(members),
            'nodes_total': len(members),
            'edges': edges,
            'edges_total_note': '仅列社区内部边；超过上限时截断',
            'truncated': truncated}


# ---------------------------------------------------------------------------
# 信封与版本
# ---------------------------------------------------------------------------

def versions_block(method, acfg, tb, graph_version, projection_version,
                   params, input_fp):
    fp = '%s|%s|%s|%s' % (graph_version, projection_version, method,
                          json.dumps(params, sort_keys=True, default=str))
    src = '%s|%s' % (fp, input_fp)
    return {
        'graph_version': graph_version,
        'projection_version': projection_version,
        'algorithm': method,
        'algorithm_version': 'graph_mining-v1',
        'model_version': 'gm-%s' % hashlib.sha256(
            (src + '|' + str(tb['T1_epoch'])).encode('utf-8')).hexdigest()[:10],
        'data_version': acfg['input']['data_version'],
        'T1': tb['T1'], 'T2': tb['T2'],
        'T1_epoch': tb['T1_epoch'], 'T2_epoch': tb['T2_epoch'],
        'train_only': True,
        'created_at': now_utc(),
    }


def result_version_of(model_version, communities, metrics):
    core = json.dumps({'m': model_version,
                       'c': [[c['community_id'], c['size']] for c in communities],
                       'x': metrics}, sort_keys=True, default=str)
    return 'gmres-%s' % hashlib.sha256(core.encode('utf-8')).hexdigest()[:12]


def elapsed_ms(t0):
    return int((time.time() - t0) * 1000)
