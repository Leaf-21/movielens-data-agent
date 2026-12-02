#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
链接分析公共层（成员C，迭代三）

职责：
  · 读取图投影（成员B 的 movie-co-rating 投影，或开发用小图 JSON）；
  · 两种链接分析算法的纯标准库实现：PageRank 与 Random Walk with Restart；
  · 统一的排序 / 指标 / 资源开销 / 分数语义 / 结果信封；
  · 版本一致性校验与明确的失败状态（绝不返回默认排名）。

算法选型（任务书 §1.2 要求从 随机游走 / PageRank / Topic-Sensitive PageRank /
GNN 链接分析 中任选两种）：
  1. PageRank —— 全局结构重要性，静止分布，与目标无关，用作"基线视图"；
  2. Random Walk with Restart（RWR）—— 个性化视图，重启分布由**种子**决定：
     目标电影 / 目标用户在训练期的高分电影 / 某类型下的电影集合。
     当种子是"某主题下的节点集合"时，RWR 即 Topic-Sensitive PageRank 的
     一般形式（重启向量 = 主题偏好向量），因此本实现对主题查询是精确的，
     不是近似替代。

不选 GNN 的原因：本仓库只允许标准库工具链（Python 3.10/3.13 环境，
无 torch / torch-geometric，且离线），GNN 需要训练数据与 GPU 预算，
无法满足"可复现 + 资源可登记"的要求；强行实现只会得到不可核验的分数。

分数语义（必须原样呈现给用户，不得改写为"电影质量"）：
  PageRank: 分数 = 加权随机游走在全图上停留于该电影的概率质量（静止分布）。
  RWR:      分数 = 从种子出发、每步以 alpha 概率回到种子的随机游走，
            长期停留在该电影的概率质量。
  两者都只描述**网络结构位置**，不代表电影质量、评分高低或用户偏好。

训练期约束：图只允许包含 Timestamp <= T1 的关系（由投影保证）；本模块
不读取任何验证/测试期评分。
"""

import argparse
import hashlib
import importlib.util
import json
import math
import os
import random
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))            # agent/tools/link_analysis
_TOOLS_DIR = os.path.dirname(_HERE)                           # agent/tools
_SRC_DIR = os.path.join(os.path.dirname(_TOOLS_DIR), 'src')   # agent/src
_CLUSTERING_DIR = os.path.join(_TOOLS_DIR, 'clustering')      # 只为了复用 AnalysisError
_GRAPH_MINING_DIR = os.path.join(_TOOLS_DIR, 'graph_mining')  # 复用 B 的投影定义


def _prepend(path):
    if path in sys.path:
        sys.path.remove(path)
    sys.path.insert(0, path)


# 顺序关键：agent/tools/common 是成员A 的数据包（没有 AnalysisError），
# 必须让 clustering 目录先命中 `common`。
for _p in (_CLUSTERING_DIR, _SRC_DIR, _HERE):
    _prepend(_p)

import config                                                 # noqa: E402


try:                                                          # noqa: E402
    # 与 registry / analysis_runner 拿到同一个模块对象，`except AnalysisError`
    # 才接得住工具抛的语义错误（早前按文件路径另加载，得到两个不同的类，
    # 参数/目标错误会被 API 当成 500）。
    from common import AnalysisError, code_version, now_utc
except ImportError:                                           # pragma: no cover
    _spec = importlib.util.spec_from_file_location(
        'link_analysis_common', os.path.join(_CLUSTERING_DIR, 'common.py'))
    _mod = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    AnalysisError, code_version, now_utc = (
        _mod.AnalysisError, _mod.code_version, _mod.now_utc)

CATEGORY = 'link_analysis'
ALGORITHM_VERSION = 'link-analysis-v1'

#: 接口规范 §8 错误码（只登记本模块会用到的子集）
INVALID_REQUEST = 'INVALID_REQUEST'
INVALID_PARAMETER = 'INVALID_PARAMETER'
VERSION_MISMATCH = 'VERSION_MISMATCH'
EMPTY_PROJECTION = 'EMPTY_PROJECTION'
UNKNOWN_MOVIE = 'UNKNOWN_MOVIE'
UNKNOWN_USER = 'UNKNOWN_USER'
INSUFFICIENT_HISTORY = 'INSUFFICIENT_HISTORY'
NO_VALID_CONNECTION = 'NO_VALID_CONNECTION'
GRAPH_NOT_READY = 'GRAPH_NOT_READY'
DATA_UNAVAILABLE = 'DATA_UNAVAILABLE'
ALGORITHM_FAILED = 'ALGORITHM_FAILED'
INTERNAL_ERROR = 'INTERNAL_ERROR'

KIND = 'movie-co-rating'

# ---------------------------------------------------------------------------
# 参数登记（白名单，越界不静默忽略）
# ---------------------------------------------------------------------------

DEFAULT_PARAMS = {
    'pagerank': {
        'damping': 0.85,          # 阻尼系数 d：以 (1-d) 概率跳回均匀分布
        'max_iter': 100,
        'tol': 1e-8,              # L1 残差阈值
        'top_k': 10,
        'stability_trials': 0,    # >0 时做边权扰动稳定性检验（成本高）
    },
    'random_walk': {
        'restart_prob': 0.15,     # alpha：每步回到种子的概率
        'max_iter': 100,
        'tol': 1e-8,
        'top_k': 10,
        'seed_weighting': 'uniform',   # uniform | rating
        'include_seed': False,         # 默认不把种子本身排进结果
        'stability_trials': 0,
    },
}

#: 参数白名单：{key: (type, lo, hi)}；枚举型单独处理
_ALLOWED = {
    'pagerank': {
        'damping': ('float', 0.5, 0.99),
        'max_iter': ('int', 5, 1000),
        'tol': ('float', 1e-12, 1e-3),
        'top_k': ('int', 1, 500),
        'stability_trials': ('int', 0, 20),
    },
    'random_walk': {
        'restart_prob': ('float', 0.01, 0.9),
        'max_iter': ('int', 5, 1000),
        'tol': ('float', 1e-12, 1e-3),
        'top_k': ('int', 1, 500),
        'seed_weighting': ('enum', ('uniform', 'rating'), None),
        'include_seed': ('bool', None, None),
        'stability_trials': ('int', 0, 20),
    },
}

ALGORITHM_NAMES = {
    'pagerank': 'PageRank',
    'random_walk': 'Random Walk with Restart',
}

SCORE_SEMANTICS = {
    'pagerank': (
        '分数 = 加权随机游走在全图上停留于该电影的概率质量（PageRank 静止分布）。'
        '它反映该电影在"共同高分共现"网络中的全局结构重要性，'
        '不代表电影质量、评分高低或任何用户的偏好。'),
    'random_walk': (
        '分数 = 从种子（目标电影 / 目标用户的高分电影 / 类型主题）出发、'
        '每步以 restart_prob 概率回到种子的随机游走，长期停留在该电影的概率质量。'
        '它反映该电影与种子的网络邻近程度（关联强度），'
        '不代表电影质量、流行度或用户偏好。'),
}

#: 算法出处一律引用公开论文的章节号（课程讲义目录中没有链接分析专章，
#: 因此不再登记讲义页码，避免用占位页码充当依据）。
ALGORITHM_SOURCE = {
    'pagerank': {
        'source': 'Brin & Page (1998), "The Anatomy of a Large-Scale '
                  'Hypertextual Web Search Engine", Computer Networks 30(1-7)，§2.2 与 §4',
        'status': '已核对（文献）',
        'note': 'PageRank 的随机游走与阻尼定义取自 §2.2，'
                '迭代求解与收敛讨论取自 §4。',
    },
    'random_walk': {
        'source': 'Tong, Faloutsos & Pan (2006), "Fast Random Walk with Restart '
                  'and Its Applications", ICDM，§2–§3；主题种子形式见 '
                  'Haveliwala (2002), "Topic-Sensitive PageRank", WWW，§3',
        'status': '已核对（文献）',
        'note': 'RWR 的重启项与幂迭代解法取自 Tong 等 §2–§3；'
                '把种子分布换成主题分布即 Topic-Sensitive PageRank（§3）。',
    },
}


def allowed_param_names(algorithm):
    """该算法允许的参数名（供 Agent 层按算法裁剪，不暴露内部结构）。"""
    if algorithm not in _ALLOWED:
        raise AnalysisError(INVALID_PARAMETER,
                            '未登记的链接分析算法 %r' % (algorithm,),
                            {'allowed': sorted(_ALLOWED)})
    return sorted(_ALLOWED[algorithm])


def validate_params(algorithm, params):
    """参数白名单校验：未登记参数或越界 -> INVALID_PARAMETER。"""
    if algorithm not in _ALLOWED:
        raise AnalysisError(INVALID_PARAMETER,
                            '未登记的链接分析算法 %r' % (algorithm,),
                            {'allowed': sorted(_ALLOWED)})
    out = dict(DEFAULT_PARAMS[algorithm])
    for k, v in (params or {}).items():
        if k not in _ALLOWED[algorithm]:
            raise AnalysisError(
                INVALID_PARAMETER,
                '算法 %s 不支持参数 %r；允许: %s' % (algorithm, k, sorted(_ALLOWED[algorithm])),
                {'allowed': sorted(_ALLOWED[algorithm])})
        kind, lo, hi = _ALLOWED[algorithm][k]
        if kind == 'bool':
            if not isinstance(v, bool):
                raise AnalysisError(INVALID_PARAMETER, '参数 %s 必须是布尔值' % k,
                                    {'field': k})
        elif kind == 'enum':
            if v not in lo:
                raise AnalysisError(INVALID_PARAMETER,
                                    '参数 %s 必须是 %s 之一' % (k, list(lo)),
                                    {'field': k, 'allowed': list(lo)})
        elif kind == 'int':
            if isinstance(v, bool) or not isinstance(v, int):
                raise AnalysisError(INVALID_PARAMETER, '参数 %s 必须是整数' % k,
                                    {'field': k})
            if not (lo <= v <= hi):
                raise AnalysisError(INVALID_PARAMETER,
                                    '参数 %s=%r 必须在 [%s, %s] 内' % (k, v, lo, hi),
                                    {'field': k, 'range': [lo, hi]})
        else:  # float
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise AnalysisError(INVALID_PARAMETER, '参数 %s 必须是数值' % k,
                                    {'field': k})
            if not (lo <= float(v) <= hi):
                raise AnalysisError(INVALID_PARAMETER,
                                    '参数 %s=%r 必须在 [%s, %s] 内' % (k, v, lo, hi),
                                    {'field': k, 'range': [lo, hi]})
            out[k] = float(v)
            continue
        out[k] = v
    return out


# ---------------------------------------------------------------------------
# 图对象
# ---------------------------------------------------------------------------

class Graph(object):
    """无向加权图。adj: {node: {neighbor: weight}}；节点 id 为 int（MovieID）。"""

    def __init__(self, nodes, adj, graph_version, projection_version,
                 titles=None, genres=None, spec=None, stats=None,
                 source_stats=None, limitations=None, kind=KIND,
                 dev=False, user_liked=None, graph_source=None):
        self.nodes = sorted(int(n) for n in nodes)
        self.adj = adj
        self.graph_version = graph_version
        self.projection_version = projection_version
        self.titles = titles or {}
        self.genres = genres or {}
        self.spec = spec or {}
        self.stats = stats or {}
        self.source_stats = source_stats or {}
        self.limitations = list(limitations or [])
        self.kind = kind
        self.dev = bool(dev)
        #: 开发小图可以直接带用户喜好；生产图从清洗快照读取
        self.user_liked = user_liked or {}
        self.graph_source = graph_source or {}
        self.strength = {u: float(sum(self.adj.get(u, {}).values()))
                         for u in self.nodes}
        self.m = sum(len(self.adj.get(u, {})) for u in self.nodes) // 2

    def n(self):
        return len(self.nodes)

    def degree(self, u):
        return len(self.adj.get(u, {}))

    def weighted_degree(self, u):
        return self.strength.get(u, 0.0)

    def genre_nodes(self, topic):
        """按类型名或标题关键字匹配主题对应的电影集合。"""
        t = str(topic).strip().lower()
        if not t:
            return []
        exact = [m for m in self.nodes
                 if any(str(g).lower() == t for g in self.genres.get(m, []))]
        if exact:
            return sorted(exact)
        partial = [m for m in self.nodes
                   if any(t in str(g).lower() or str(g).lower() in t
                          for g in self.genres.get(m, []))]
        if partial:
            return sorted(partial)
        by_title = [m for m in self.nodes
                    if t in str(self.titles.get(m, '')).lower()]
        return sorted(by_title)

    def available_genres(self):
        out = set()
        for m in self.nodes:
            out.update(str(g) for g in self.genres.get(m, []))
        return sorted(out)


def _int_key_dict(d):
    return {int(k): v for k, v in (d or {}).items()}


def graph_from_projection_json(path):
    """读取投影 JSON（开发小图或导出工件）。"""
    if not os.path.isfile(path):
        raise AnalysisError(DATA_UNAVAILABLE,
                            '图投影文件不存在: %s' % path,
                            {'missing': path})
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except (IOError, OSError, ValueError) as e:
        raise AnalysisError(DATA_UNAVAILABLE,
                            '图投影文件无法解析: %s (%s)' % (path, e),
                            {'path': path})

    nodes = data.get('nodes') or []
    if not nodes:
        raise AnalysisError(EMPTY_PROJECTION, '图投影没有任何节点', {'path': path})

    raw_edges = data.get('edges') or []
    weights = data.get('weights') or []
    pairs = []
    for i, e in enumerate(raw_edges):
        if isinstance(e, dict):
            pairs.append((int(e['source']), int(e['target']),
                          float(e.get('weight', 1.0))))
        else:
            w = float(weights[i]) if i < len(weights) else 1.0
            pairs.append((int(e[0]), int(e[1]), w))

    adj = {int(m): {} for m in nodes}
    for u, v, w in pairs:
        if u == v:
            continue
        if u not in adj or v not in adj:
            raise AnalysisError(DATA_UNAVAILABLE,
                                '投影边引用了节点表之外的电影: %d-%d' % (u, v),
                                {'path': path})
        prev = adj[u].get(v)
        adj[u][v] = w if prev is None else max(prev, w)
        adj[v][u] = adj[u][v]

    stats = data.get('stats') or {}
    if not stats:
        n = len(nodes)
        m = sum(len(a) for a in adj.values()) // 2
        stats = {'n_nodes': n, 'n_edges': m,
                 'density': round(2.0 * m / (n * (n - 1)), 8) if n > 1 else 0.0}
    return Graph(
        nodes=nodes, adj=adj,
        graph_version=data.get('graph_version'),
        projection_version=data.get('projection_version'),
        titles=_int_key_dict(data.get('titles')),
        genres={int(k): list(v) for k, v in (data.get('genres') or {}).items()},
        spec=data.get('spec') or {},
        stats=stats,
        source_stats=data.get('source_stats') or {},
        limitations=data.get('limitations') or [],
        kind=data.get('kind') or KIND,
        dev=bool(data.get('dev')),
        user_liked={int(k): [int(x) for x in v]
                    for k, v in (data.get('user_liked') or {}).items()},
        graph_source={'type': 'projection_json', 'path': path},
    )


def _iter_jsonl(path):
    """逐行读取 JSONL。图谱 edges.jsonl 有 70 万行，必须流式，不能整体读入。"""
    with open(path, 'r', encoding='utf-8') as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except ValueError as e:
                raise AnalysisError(DATA_UNAVAILABLE,
                                    '图谱 JSONL 行无法解析: %s (%s)' % (path, e),
                                    {'path': path})


def _read_kg_manifest(kg_dir):
    """读图谱 manifest（解析失败即 DATA_UNAVAILABLE，不用默认值兜底）。"""
    path = os.path.join(kg_dir, 'manifest.json')
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            return json.load(fh)
    except (IOError, OSError, ValueError) as e:
        raise AnalysisError(DATA_UNAVAILABLE, '图谱 manifest 无法解析: %s' % e,
                            {'path': path})


def _projection_spec(manifest, min_rating, min_shared_users, weighting,
                     kind=KIND):
    """投影口径。参与 projection_version 哈希，现算与缓存必须完全一致。"""
    return {
        'kind': kind, 'node_type': 'Movie', 'directed': False,
        'min_rating': int(min_rating),
        'min_shared_users': int(min_shared_users),
        'weighting': weighting,
        'weight': ('shared users count' if weighting == 'count'
                   else 'cosine similarity over shared users'),
        'edge_semantics': 'two movies co-rated >=%d by the same user in the '
                          'train window' % int(min_rating),
        'time_window': 'timestamp <= T1 (%s)'
                       % ((manifest or {}).get('T1') or ''),
        'self_loops': False,
        'edges_from': 'knowledge_graph.RATED',
    }


def projection_version_of(graph_version, spec):
    """投影版本 = 'kp-' + sha256(图谱版本 + 口径)[:12]（kp = KG projection）。"""
    return 'kp-' + hashlib.sha256(
        json.dumps({'graph_version': graph_version, 'spec': spec},
                   ensure_ascii=False, sort_keys=True)
        .encode('utf-8')).hexdigest()[:12]


def graph_from_kg(kg_dir, min_rating=4, min_shared_users=3, kind=KIND,
                  weighting='count'):
    """
    从成员A 的知识图谱目录**现算**电影-电影协评投影。

    kg_dir 需含 `nodes.jsonl` / `edges.jsonl` / `manifest.json`（图谱发布产物）。
    投影口径（写进 spec，构成投影版本的一部分）：
      · 只取关系 `RATED`，且 `attributes.rating >= min_rating`；
      · 只取 `attributes.timestamp <= manifest.T1_epoch`（训练期，绝不读验证/测试期）；
      · 同一用户的高分电影两两建边，权重 = 共同用户数；
      · 权重 < min_shared_users 的边丢弃（与成员B 的投影默认参数一致）。

    版本号：`graph_version` 取 manifest，保证与推荐/图挖掘同源；
    `projection_version = 'kp-' + sha256(口径 + graph_version)[:12]`，
    `kp` = knowledge-graph projection，与成员B 的 `mp-` 投影明确区分。

    失败一律显式报错，不返回空图：
      · 目录/文件缺失、manifest 无法解析 → DATA_UNAVAILABLE
      · status 不是 PUBLISHED/SUCCESS、validation.passed 不为真 → GRAPH_NOT_READY
      · 没有任何 Movie 节点 → EMPTY_PROJECTION
    """
    if not os.path.isdir(kg_dir):
        raise AnalysisError(DATA_UNAVAILABLE, '知识图谱目录不存在: %s' % kg_dir,
                            {'kg_dir': kg_dir})
    manifest_path = os.path.join(kg_dir, 'manifest.json')
    nodes_path = os.path.join(kg_dir, 'nodes.jsonl')
    edges_path = os.path.join(kg_dir, 'edges.jsonl')
    for p in (manifest_path, nodes_path, edges_path):
        if not os.path.isfile(p):
            raise AnalysisError(DATA_UNAVAILABLE, '知识图谱缺少文件: %s' % p,
                                {'missing': p, 'kg_dir': kg_dir})
    try:
        min_rating = int(min_rating)
        min_shared_users = int(min_shared_users)
    except (TypeError, ValueError):
        raise AnalysisError(INVALID_PARAMETER, 'min_rating/min_shared_users 必须是整数',
                            {'min_rating': min_rating,
                             'min_shared_users': min_shared_users})
    if min_rating < 1 or min_rating > 5:
        raise AnalysisError(INVALID_PARAMETER, 'min_rating 必须落在 1..5',
                            {'min_rating': min_rating})
    if min_shared_users < 1:
        raise AnalysisError(INVALID_PARAMETER, 'min_shared_users 必须 >= 1',
                            {'min_shared_users': min_shared_users})
    if weighting not in ('count', 'cosine'):
        raise AnalysisError(INVALID_PARAMETER,
                            "weighting 只能是 'count' 或 'cosine'",
                            {'weighting': weighting})

    try:
        with open(manifest_path, 'r', encoding='utf-8') as fh:
            manifest = json.load(fh)
    except (IOError, OSError, ValueError) as e:
        raise AnalysisError(DATA_UNAVAILABLE, '图谱 manifest 无法解析: %s' % e,
                            {'path': manifest_path})

    status = str(manifest.get('status') or '').upper()
    if status not in ('PUBLISHED', 'SUCCESS'):
        raise AnalysisError(GRAPH_NOT_READY,
                            '知识图谱未发布（status=%s）'
                            % (manifest.get('status') or '缺失'),
                            {'kg_dir': kg_dir,
                             'status': manifest.get('status')})
    validation = manifest.get('validation') or {}
    if not validation.get('passed'):
        raise AnalysisError(GRAPH_NOT_READY, '知识图谱校验未通过，禁止在其上做分析',
                            {'kg_dir': kg_dir,
                             'validation_passed': validation.get('passed')})
    try:
        t1_epoch = int(manifest.get('T1_epoch'))
    except (TypeError, ValueError):
        raise AnalysisError(DATA_UNAVAILABLE,
                            '图谱 manifest 缺少 T1_epoch，无法保证训练期边界',
                            {'path': manifest_path})

    titles, genres = {}, {}
    for rec in _iter_jsonl(nodes_path):
        if rec.get('node_type') != 'Movie':
            continue
        try:
            mid = int(rec.get('key'))
        except (TypeError, ValueError):
            continue
        titles[mid] = str(rec.get('title') or '')
        genres[mid] = [str(g) for g in (rec.get('genres') or [])]
    if not titles:
        raise AnalysisError(EMPTY_PROJECTION, '知识图谱里没有任何 Movie 节点',
                            {'kg_dir': kg_dir})

    order = sorted(titles)
    dense = {mid: i for i, mid in enumerate(order)}
    width = len(order)
    liked_idx = {}
    n_rated_used = 0
    for rec in _iter_jsonl(edges_path):
        if rec.get('relation') != 'RATED':
            continue
        attrs = rec.get('attributes') or {}
        try:
            rating = int(attrs.get('rating'))
            ts = int(attrs.get('timestamp'))
        except (TypeError, ValueError):
            continue
        if rating < min_rating or ts > t1_epoch:
            continue
        try:
            mid = int(str(rec.get('target_node')).split(':', 1)[1])
        except (IndexError, ValueError):
            continue
        idx = dense.get(mid)
        if idx is None:
            continue
        liked_idx.setdefault(str(rec.get('source_node')), []).append(idx)
        n_rated_used += 1

    counts = {}
    deg_bin = {}
    for mids in liked_idx.values():
        k = len(mids)
        for i in range(k):
            a = mids[i]
            deg_bin[a] = deg_bin.get(a, 0) + 1
            base = a * width
            for j in range(i + 1, k):
                b = mids[j]
                if a < b:
                    key = base + b
                else:
                    key = b * width + a
                counts[key] = counts.get(key, 0) + 1

    adj = {mid: {} for mid in order}
    for key, w in counts.items():
        if w < min_shared_users:
            continue
        a, b = divmod(key, width)
        ma, mb = order[a], order[b]
        if weighting == 'cosine':
            denom = (deg_bin.get(a, 0) * deg_bin.get(b, 0)) ** 0.5
            weight = round(w / denom, 6) if denom else 0.0
        else:
            weight = float(w)
        adj[ma][mb] = weight
        adj[mb][ma] = weight
    del counts

    n = len(adj)
    m = sum(len(v) for v in adj.values()) // 2
    isolated = sum(1 for v in adj.values() if not v)
    stats = {'n_nodes': n, 'n_edges': m,
             'density': round(2.0 * m / (n * (n - 1)), 8) if n > 1 else 0.0,
             'isolated_count': isolated,
             'n_rated_edges_used': n_rated_used}
    spec = _projection_spec(manifest, min_rating, min_shared_users, weighting,
                            kind)
    projection_version = projection_version_of(manifest.get('graph_version'),
                                               spec)
    user_liked = {}
    for user_node, idxs in liked_idx.items():
        try:
            uid = int(str(user_node).split(':', 1)[1])
        except (IndexError, ValueError):
            continue
        user_liked[uid] = [order[i] for i in idxs]

    limitations = [
        '协评投影由知识图谱的 RATED 边现算：只统计训练期、评分 >= %d 的共同用户，'
        '权重是共同高分人数，不代表用户口味相似度或电影质量。' % min_rating,
        '共同用户数 < %d 的电影对不建边，图是“强关联骨架”，不是全量共现图。'
        % min_shared_users,
        '投影里有 %d 部电影没有任何符合条件的边（训练期无高分评分的电影、'
        '或只出现在弱关联对上），它们的分数为 0，不会进入排名。' % isolated,
        '图谱的 RATED 边已剔除训练期不在 users.dat 的 13 名孤儿用户，'
        '因此这里的共现口径与图谱本身一致，但与原始 ratings.dat 会略有差异。',
    ]
    return Graph(
        nodes=order, adj=adj,
        graph_version=manifest.get('graph_version'),
        projection_version=projection_version,
        titles=titles, genres=genres,
        spec=spec, stats=stats,
        source_stats={'entity_counts': manifest.get('entity_counts') or {},
                      'relationship_counts': manifest.get('relationship_counts') or {},
                      'coverage': manifest.get('coverage') or {},
                      'n_rated_edges_used': n_rated_used,
                      'T1': manifest.get('T1'),
                      'T1_epoch': t1_epoch},
        limitations=limitations,
        kind=kind, dev=False,
        user_liked=user_liked,
        graph_source={'type': 'knowledge_graph', 'path': kg_dir,
                      'graph_version': manifest.get('graph_version'),
                      'projection': 'computed_from_RATED'},
    )


def _load_kg_cached(kg_dir, min_rating, min_shared_users, weighting,
                    acfg=None):
    """从知识图谱取图：命中投影工件缓存则直接读，否则现算并落盘。

    缓存键就是 projection_version（图谱版本 + 完整口径哈希），因此任何一个
    投影参数变化都会自动 miss，不会把不同口径的图混用。
    落盘失败不影响本次分析：缓存是加速手段，不是正确性前提。
    """
    proj_cfg = ((acfg or {}).get('graph') or {}).get('projection') or {}
    cache_dir = proj_cfg.get('artifacts_dir')
    manifest = None
    if os.path.isfile(os.path.join(kg_dir, 'manifest.json')):
        try:
            manifest = _read_kg_manifest(kg_dir)
        except AnalysisError:
            manifest = None          # 交给 graph_from_kg 报出准确错误
    if cache_dir and manifest:
        spec = _projection_spec(manifest, min_rating, min_shared_users,
                                weighting)
        pv = projection_version_of(manifest.get('graph_version'), spec)
        art = config.resolve_repo_path('%s/projection-%s.json'
                                       % (cache_dir, pv))
        if os.path.isfile(art):
            graph = graph_from_projection_json(art)
            # 数据来源仍是知识图谱，只是投影从缓存工件读：type 保持
            # knowledge_graph，另记 cache 与工件路径，前端据此显示真实来源。
            graph.graph_source = {
                'type': 'knowledge_graph',
                'path': kg_dir,
                'graph_version': manifest.get('graph_version'),
                'projection': 'computed_from_RATED',
                'cache': 'hit',
                'artifact': art,
            }
            return graph
    graph = graph_from_kg(kg_dir, min_rating=min_rating,
                          min_shared_users=min_shared_users,
                          weighting=weighting)
    if cache_dir and manifest:
        try:
            export_projection(graph, config.resolve_repo_path(cache_dir),
                              note='任务执行时自动缓存，键为 projection_version')
            graph.graph_source = dict(graph.graph_source or {}, cache='miss')
        except (AnalysisError, OSError):
            pass
    return graph


def graph_from_build(acfg=None, rcfg=None, params=None, graph_version=None):
    """
    调用成员B 的投影构建器（唯一真源，保证 projection_version 与图挖掘一致）。

    投影由成员B 从已校验知识图谱 data/graphs/<graph_version> 构建：
    图谱未就绪时抛 GRAPH_NOT_READY，图谱文件缺失时抛 DATA_UNAVAILABLE。
    """
    acfg = acfg or config.load_analysis()
    rcfg = rcfg or config.load_rules()
    _prepend(_GRAPH_MINING_DIR)
    path = os.path.join(_GRAPH_MINING_DIR, 'projection.py')
    try:
        spec = importlib.util.spec_from_file_location('iter3_gm_projection', path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    except Exception as e:      # 投影模块不可用：明确报错，不降级
        raise AnalysisError(DATA_UNAVAILABLE,
                            '无法加载成员B 的图投影模块: %s' % e,
                            {'path': path})
    proj = mod.build_projection(acfg=acfg, rcfg=rcfg, params=params or {},
                                quiet=True, graph_version=graph_version)
    adj = {int(u): {int(v): float(w) for v, w in nbrs.items()}
           for u, nbrs in proj['adjacency'].items()}
    return Graph(
        nodes=proj['nodes'], adj=adj,
        graph_version=proj['graph_version'],
        projection_version=proj['projection_version'],
        titles=_int_key_dict(proj.get('titles')),
        genres={int(k): list(v) for k, v in (proj.get('genres') or {}).items()},
        spec=proj.get('spec') or {},
        stats=proj.get('stats') or {},
        source_stats=proj.get('source_stats') or {},
        limitations=proj.get('limitations') or [],
        kind=proj.get('kind') or KIND,
        dev=False,
        graph_source={'type': 'built_from_knowledge_graph',
                      'kg_dir': (proj.get('source_stats') or {}).get('kg_dir'),
                      'graph_version': proj['graph_version']},
    )


def load_graph(payload, acfg=None, rcfg=None):
    """
    图来源优先级：
      1) payload.projection_path / graph_path（开发小图、导出的投影工件）；
      2) payload.kg_dir / graph_dir，或 analysis.json 的 graph.kg_dir
         （知识图谱目录，现算协评投影）；
      2b) 由 graph_version 直接定位 data/graphs/<版本>（成员A 的发布目录）；
      3) analysis.json 里登记的投影工件 projection.artifact_path
         （已导出并校验过的图，直接复用，不重复构建）；
      4) 成员B 的投影构建器（生产路径，从已校验知识图谱现建）。

    顺序的意义：有工件就复用同一份图（保证 graph_version /
    projection_version 与图谱校验一致），没有才现建；两者都不失败才报
    DATA_UNAVAILABLE，绝不返回空图或默认排名。
    """
    acfg = acfg or config.load_analysis()
    path = payload.get('projection_path') or payload.get('graph_path')
    if path:
        if not os.path.isabs(path):
            path = config.resolve_repo_path(path)
        return graph_from_projection_json(path)

    graph_cfg = acfg.get('graph') or {}
    proj_cfg = graph_cfg.get('projection') or {}
    proj_params = proj_cfg.get('default_params') or {}
    override = payload.get('projection_parameters') or {}
    min_rating = override.get('min_rating', proj_params.get('min_rating', 4))
    min_shared = override.get('min_shared_users',
                              proj_params.get('min_shared_users', 3))
    weighting = override.get('weighting', 'count')

    kg_dir = payload.get('kg_dir') or payload.get('graph_dir')
    if kg_dir:
        if not os.path.isabs(kg_dir):
            kg_dir = config.resolve_repo_path(kg_dir)
        return _load_kg_cached(kg_dir, min_rating, min_shared, weighting, acfg)

    registered_kg = graph_cfg.get('kg_dir')
    if registered_kg:
        registered_kg = config.resolve_repo_path(registered_kg)
        if os.path.isdir(registered_kg):
            return _load_kg_cached(registered_kg, min_rating, min_shared,
                                   weighting, acfg)

    # 2b) 由 graph_version 直接定位成员A 的发布目录 data/graphs/<版本>：
    #     图谱版本是唯一真源，不必再在 analysis.json 里重复登记 kg_dir。
    want_gv = payload.get('graph_version') or graph_cfg.get('graph_version')
    if want_gv:
        graphs_root = graph_cfg.get('graphs_dir') or 'data/graphs'
        cand = config.resolve_repo_path('%s/%s' % (graphs_root, want_gv))
        if os.path.isfile(os.path.join(cand, 'manifest.json')):
            return _load_kg_cached(cand, min_rating, min_shared, weighting,
                                   acfg)

    artifact = proj_cfg.get('artifact_path')
    if artifact:
        artifact = config.resolve_repo_path(artifact)
        if os.path.isfile(artifact):
            return graph_from_projection_json(artifact)
    return graph_from_build(acfg=acfg, rcfg=rcfg, params=proj_params,
                            graph_version=want_gv)


def export_projection(graph, out_dir, note=None):
    """把当前图导出为可复用的投影工件（projection-<pv>.json + .meta.json）。

    导出文件与原图等价：graph_version / projection_version / 边权 / spec 全部
    保留，`--projection <工件>` 复用时得到的 ranking 与现算一致。导出的意义是
    把"从知识图谱现算 3,700 万对计数"的一次性成本落盘，后续任务只读文件。
    """
    if not out_dir:
        raise AnalysisError(INVALID_REQUEST, '导出目录不能为空')
    out_dir = (out_dir if os.path.isabs(out_dir)
               else config.resolve_repo_path(out_dir))
    if not os.path.isdir(out_dir):
        os.makedirs(out_dir, exist_ok=True)

    pv = graph.projection_version
    if not pv:
        pv = 'kp-' + hashlib.sha256(
            json.dumps({'graph_version': graph.graph_version,
                        'spec': graph.spec}, ensure_ascii=False,
                       sort_keys=True).encode('utf-8')).hexdigest()[:12]

    edges, weights = [], []
    for u in graph.nodes:
        for v, w in sorted(graph.adj.get(u, {}).items()):
            if u < v:                       # 无向图只存一份
                edges.append([int(u), int(v)])
                weights.append(round(float(w), 6))

    path = os.path.join(out_dir, 'projection-%s.json' % pv)
    data = {
        'graph_version': graph.graph_version,
        'projection_version': pv,
        'kind': graph.kind,
        'dev': graph.dev,
        'nodes': list(graph.nodes),
        'edges': edges,
        'weights': weights,
        'titles': {str(k): v for k, v in graph.titles.items()},
        'genres': {str(k): list(v) for k, v in graph.genres.items()},
        'spec': graph.spec,
        'stats': graph.stats,
        'source_stats': graph.source_stats,
        'limitations': list(graph.limitations),
        'user_liked': {str(k): list(v)
                       for k, v in (graph.user_liked or {}).items()},
        'exported_at': now_utc(),
        'exported_by': 'agent/tools/link_analysis(成员C)',
    }
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, sort_keys=True)
    os.replace(tmp, path)
    size = os.path.getsize(path)

    meta = {
        'projection_version': pv,
        'graph_version': graph.graph_version,
        'kind': graph.kind,
        'spec': graph.spec,
        'stats': graph.stats,
        'source_stats': graph.source_stats,
        'dev_fixture': graph.dev,
        'n_nodes': len(graph.nodes),
        'n_edges': len(edges),
        'artifact': os.path.basename(path),
        'size_bytes': size,
        'exported_at': data['exported_at'],
        'exported_by': data['exported_by'],
        'note': note or ('由知识图谱 RATED 边现算后落盘；复用时 graph_version / '
                         'projection_version 与现算一致'),
    }
    meta_path = os.path.join(out_dir, 'projection-%s.meta.json' % pv)
    tmp = meta_path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(meta, f, ensure_ascii=False, sort_keys=True, indent=2)
    os.replace(tmp, meta_path)

    return {'path': path, 'meta_path': meta_path,
            'projection_version': pv, 'graph_version': graph.graph_version,
            'n_nodes': len(graph.nodes), 'n_edges': len(edges),
            'size_bytes': size}


# ---------------------------------------------------------------------------
# 版本校验
# ---------------------------------------------------------------------------

def check_versions(payload, graph, acfg):
    """请求版本与图版本必须一致；开发小图允许省略但会显式标记。"""
    want_gv = payload.get('graph_version')
    want_pv = payload.get('projection_version')

    if want_gv:
        if str(want_gv) != str(graph.graph_version):
            raise AnalysisError(
                VERSION_MISMATCH,
                '图谱版本不匹配：请求 %r，图实际 %r；链接分析必须使用同一图谱版本'
                % (want_gv, graph.graph_version),
                {'requested': want_gv, 'actual': graph.graph_version})
    # 未显式指定时不拿「登记版本」硬卡图文件：Agent 侧 graph_state.check()
    # 已对登记版本做过校验，工具只对「请求的版本」负责，否则同一份历史投影/
    # 测试小图会被误判。实际版本一律写进结果信封，供前端与报告追溯。

    if want_pv and str(want_pv) != str(graph.projection_version):
        raise AnalysisError(
            VERSION_MISMATCH,
            '投影版本不匹配：请求 %r，实际 %r' % (want_pv, graph.projection_version),
            {'requested': want_pv, 'actual': graph.projection_version})


# ---------------------------------------------------------------------------
# 种子
# ---------------------------------------------------------------------------

def _load_user_liked(user_id, graph, acfg, rcfg, min_rating=4):
    """从清洗快照读取该用户训练期高分电影（只训练期，绝不越界）。"""
    clean = config.resolve_repo_path(acfg['input']['clean_dir'])
    path = os.path.join(clean, 'ratings.dat')
    if not os.path.isfile(path):
        raise AnalysisError(DATA_UNAVAILABLE,
                            '缺少 %s（请先完成迭代一清洗）' % path,
                            {'missing': path})
    t1 = int(rcfg['time']['T1_epoch'])
    liked, seen = [], False
    with open(path, 'r', encoding='iso-8859-1') as f:
        for line in f:
            parts = line.rstrip('\r\n').split('::')
            if len(parts) < 4:
                continue
            try:
                uid, mid, rating, ts = (int(parts[0]), int(parts[1]),
                                        int(parts[2]), int(parts[3]))
            except ValueError:
                continue
            if uid != user_id:
                continue
            seen = True
            if ts <= t1 and rating >= min_rating and mid in graph.adj:
                liked.append(mid)
    if not seen:
        raise AnalysisError(UNKNOWN_USER, '训练期内不存在用户 %r 的评分记录' % user_id,
                            {'user_id': user_id})
    return sorted(set(liked))


def resolve_seeds(payload, graph, params, acfg=None, rcfg=None):
    """
    返回 {'kind','seed_ids','weights','description'}。

    kind: movie | user | topic；三者必须恰好给一个（RWR 需要种子）。
    """
    provided = [(k, payload.get(k)) for k in
                ('target_movie_id', 'target_user_id', 'topic')
                if payload.get(k) not in (None, '', [])]
    if not provided:
        raise AnalysisError(
            INVALID_REQUEST,
            'Random Walk with Restart 需要 target_movie_id / target_user_id / topic 之一',
            {'fields': ['target_movie_id', 'target_user_id', 'topic']})
    if len(provided) > 1:
        raise AnalysisError(
            INVALID_REQUEST,
            '一次只能指定一种种子（目标电影 / 目标用户 / 主题），收到: %s'
            % [k for k, _ in provided],
            {'fields': [k for k, _ in provided]})

    kind, value = provided[0]
    weights = {}

    if kind == 'target_movie_id':
        try:
            mid = int(value)
        except (TypeError, ValueError):
            raise AnalysisError(INVALID_REQUEST,
                                'target_movie_id 必须是整数，收到 %r' % (value,),
                                {'field': 'target_movie_id'})
        if mid not in graph.adj:
            raise AnalysisError(
                UNKNOWN_MOVIE,
                '电影 %d 不在当前图投影中（训练期无高分记录或已被过滤）' % mid,
                {'movie_id': mid, 'n_nodes': graph.n()})
        if graph.degree(mid) == 0:
            raise AnalysisError(
                NO_VALID_CONNECTION,
                '目标电影 %d 在投影中是孤立节点，没有任何可游走的连接' % mid,
                {'movie_id': mid})
        weights = {mid: 1.0}
        desc = '目标电影 %d《%s》' % (mid, graph.titles.get(mid, ''))

    elif kind == 'target_user_id':
        try:
            uid = int(value)
        except (TypeError, ValueError):
            raise AnalysisError(INVALID_REQUEST,
                                'target_user_id 必须是整数，收到 %r' % (value,),
                                {'field': 'target_user_id'})
        if uid in graph.user_liked:
            liked = [m for m in graph.user_liked[uid] if m in graph.adj]
        else:
            # 图里没带用户画像时回落到清洗快照（不存在则 UNKNOWN_USER）
            liked = _load_user_liked(uid, graph, acfg or config.load_analysis(),
                                     rcfg or config.load_rules())
        if not liked:
            raise AnalysisError(
                INSUFFICIENT_HISTORY,
                '用户 %d 在训练期没有 >=4 分且出现在投影中的电影，无法构造种子' % uid,
                {'user_id': uid})
        if params.get('seed_weighting') == 'rating':
            weights = _rating_weighted_seeds(uid, liked, graph, acfg, rcfg)
        else:
            weights = {m: 1.0 for m in liked}
        desc = '目标用户 %d 的训练期高分电影' % (uid,)

    else:  # topic
        ids = graph.genre_nodes(value)
        if not ids:
            raise AnalysisError(
                INVALID_PARAMETER,
                '主题 %r 在图投影中匹配不到任何电影；可用类型: %s'
                % (value, graph.available_genres()[:30]),
                {'topic': value, 'available_genres': graph.available_genres()[:50]})
        weights = {m: 1.0 for m in ids if graph.degree(m) > 0}
        if not weights:
            raise AnalysisError(
                NO_VALID_CONNECTION,
                '主题 %r 匹配到的电影在投影中全部是孤立节点' % (value,),
                {'topic': value, 'matched': len(ids)})
        desc = '主题 %r 匹配的电影集合（按类型/标题匹配）' % (value,)

    # 去掉孤立种子（度=0 无法贡献任何转移概率）
    active = {m: w for m, w in weights.items() if graph.degree(m) > 0}
    if not active:
        raise AnalysisError(NO_VALID_CONNECTION,
                            '种子节点在投影中全部为孤立节点，无法进行链接分析',
                            {'n_seeds': len(weights)})
    total = float(sum(active.values()))
    active = {m: w / total for m, w in active.items()}
    dropped = len(weights) - len(active)
    if kind == 'target_user_id':
        desc += '（%d 部%s）' % (len(active),
                                 '，另有 %d 部不在投影中' % dropped if dropped else '')
    elif kind == 'topic':
        desc += '（%d 部%s）' % (len(active),
                                 '，另有 %d 部是孤立节点' % dropped if dropped else '')
    return {'kind': kind, 'seed_ids': sorted(active), 'weights': active,
            'description': desc, 'n_dropped_isolated': dropped}


def _rating_weighted_seeds(uid, liked, graph, acfg, rcfg):
    """按评分强度加权（rating-3.5，>=4 分才有正权重）。"""
    clean = config.resolve_repo_path(acfg['input']['clean_dir'])
    path = os.path.join(clean, 'ratings.dat')
    t1 = int(rcfg['time']['T1_epoch'])
    weights = {}
    if not os.path.isfile(path):
        raise AnalysisError(DATA_UNAVAILABLE, '缺少 %s' % path, {'missing': path})
    wanted = set(liked)
    with open(path, 'r', encoding='iso-8859-1') as f:
        for line in f:
            parts = line.rstrip('\r\n').split('::')
            if len(parts) < 4:
                continue
            try:
                u, m, r, ts = (int(parts[0]), int(parts[1]),
                               int(parts[2]), int(parts[3]))
            except ValueError:
                continue
            if u == uid and ts <= t1 and m in wanted:
                weights[m] = float(r) - 3.5
    return weights or {m: 1.0 for m in liked}


# ---------------------------------------------------------------------------
# 幂迭代内核（两种算法共用）
# ---------------------------------------------------------------------------

def _process_peak_rss_kb():
    """进程峰值常驻内存（KB）。

    刻意不用 tracemalloc：它在百万级边迭代时会把运行时间放大 20 倍以上
    （实测同一请求 3.0s -> 74.3s），而这里只需要一个粗粒度的资源开销数字。
    """
    try:
        if os.name == 'nt':
            import ctypes
            from ctypes import wintypes

            class _PMC(ctypes.Structure):
                _fields_ = [
                    ('cb', wintypes.DWORD),
                    ('PageFaultCount', wintypes.DWORD),
                    ('PeakWorkingSetSize', ctypes.c_size_t),
                    ('WorkingSetSize', ctypes.c_size_t),
                    ('QuotaPeakPagedPoolUsage', ctypes.c_size_t),
                    ('QuotaPagedPoolUsage', ctypes.c_size_t),
                    ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t),
                    ('QuotaNonPagedPoolUsage', ctypes.c_size_t),
                    ('PagefileUsage', ctypes.c_size_t),
                    ('PeakPagefileUsage', ctypes.c_size_t),
                ]

            pmc = _PMC()
            pmc.cb = ctypes.sizeof(_PMC)
            k32 = ctypes.WinDLL('kernel32', use_last_error=True)
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            psapi = ctypes.WinDLL('psapi', use_last_error=True)
            psapi.GetProcessMemoryInfo.argtypes = [
                ctypes.c_void_p, ctypes.POINTER(_PMC), wintypes.DWORD]
            psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
            ok = psapi.GetProcessMemoryInfo(
                k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb)
            if ok:
                return pmc.PeakWorkingSetSize / 1024.0
            return None
        import resource
        value = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        return value / 1024.0 if sys.platform == 'darwin' else value
    except Exception:
        return None


def power_iteration(graph, restart, walk_prob, tol, max_iter, x0=None):
    """
    x <- walk_prob * P^T x + (1 - walk_prob) * restart

    P 的行是出边概率（无向加权图：P(u->v) = w_uv / strength(u)）；
    悬挂节点（strength=0）的质量按均匀分布再分配，保证总质量守恒。
    返回 (x, iterations, l1_residual, converged)。
    """
    nodes = graph.nodes
    n = len(nodes)
    if n == 0:
        raise AnalysisError(EMPTY_PROJECTION, '图为空，无法迭代', {})

    x = dict(restart) if x0 is None else dict(x0)
    for v in nodes:
        x.setdefault(v, 0.0)

    alpha = 1.0 - walk_prob
    residual = float('inf')
    it = 0
    for it in range(1, int(max_iter) + 1):
        new = dict.fromkeys(nodes, 0.0)
        dangling = 0.0
        adj = graph.adj
        strength = graph.strength
        for u in nodes:
            xu = x[u]
            if xu <= 0.0:
                continue
            s = strength.get(u, 0.0)
            if s <= 0.0:
                dangling += xu
                continue
            share = walk_prob * xu / s
            for v, w in adj[u].items():
                new[v] += share * w
        if dangling > 0.0:
            add = walk_prob * dangling / n
            for v in nodes:
                new[v] += add
        for v, r in restart.items():
            if r:
                new[v] += alpha * r

        residual = 0.0
        for v in nodes:
            residual += abs(new[v] - x[v])
        x = new
        if residual < tol:
            break
    return x, it, residual, bool(residual < tol)


# ---------------------------------------------------------------------------
# 指标
# ---------------------------------------------------------------------------

def _pearson(a, b):
    n = len(a)
    if n < 2:
        return None
    ma = sum(a) / float(n)
    mb = sum(b) / float(n)
    num = sum((x - ma) * (y - mb) for x, y in zip(a, b))
    da = math.sqrt(sum((x - ma) ** 2 for x in a))
    db = math.sqrt(sum((y - mb) ** 2 for y in b))
    if da == 0.0 or db == 0.0:
        return None
    return num / (da * db)


def _rankdata(values):
    """平均秩（并列取平均），用于秩相关。"""
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


def spearman_vs_degree(graph, scores, nodes=None):
    """分数与加权度的 Spearman 秩相关（并列用平均秩，Pearson on ranks）。"""
    nodes = nodes or graph.nodes
    s = [scores.get(v, 0.0) for v in nodes]
    d = [graph.weighted_degree(v) for v in nodes]
    return _pearson(_rankdata(s), _rankdata(d))


def entropy_of(scores, nodes):
    total = sum(scores.get(v, 0.0) for v in nodes)
    if total <= 0:
        return 0.0
    h = 0.0
    for v in nodes:
        p = scores.get(v, 0.0) / total
        if p > 0:
            h -= p * math.log(p, 2)
    return h / math.log(len(nodes), 2) if len(nodes) > 1 else 0.0


def stability_check(graph, params, algorithm, seeds, top_n=20, trials=5):
    """
    边权 ±5% 扰动下的 top-N 集合 Jaccard 均值。

    说明：只扰动权重（不增删边），衡量排序对权重噪声的敏感度；
    成本是 trials 次完整迭代，生产图（190 万边）上请谨慎使用。
    """
    base_rank = _run_scores(graph, algorithm, params, seeds)[0]
    base_top = _top_ids(base_rank, graph, seeds, params, top_n)
    js = []
    for t in range(int(trials)):
        rng = random.Random(20261021 + t)
        perturbed = _perturbed_graph(graph, rng)
        scores = _run_scores(perturbed, algorithm, params, seeds)[0]
        cur = _top_ids(scores, perturbed, seeds, params, top_n)
        inter = len(set(base_top) & set(cur))
        union = len(set(base_top) | set(cur))
        js.append(inter / float(union) if union else 1.0)
    return {'trials': int(trials), 'perturbation': '±5% 边权均匀扰动',
            'top_n': top_n, 'mean_jaccard': round(sum(js) / len(js), 6),
            'min_jaccard': round(min(js), 6), 'max_jaccard': round(max(js), 6)}


def _perturbed_graph(graph, rng):
    adj = {}
    for u in graph.nodes:
        adj[u] = {v: w * (0.95 + 0.10 * rng.random())
                  for v, w in graph.adj[u].items()}
    return Graph(nodes=graph.nodes, adj=adj, graph_version=graph.graph_version,
                 projection_version=graph.projection_version,
                 titles=graph.titles, genres=graph.genres, spec=graph.spec,
                 stats=graph.stats, source_stats=graph.source_stats,
                 limitations=graph.limitations, kind=graph.kind, dev=graph.dev,
                 user_liked=graph.user_liked, graph_source=graph.graph_source)


def _run_scores(graph, algorithm, params, seeds):
    if algorithm == 'pagerank':
        d = params['damping']
        n = graph.n()
        restart = {v: 1.0 / n for v in graph.nodes}
        return power_iteration(graph, restart, d, params['tol'], params['max_iter'])
    alpha = params['restart_prob']
    return power_iteration(graph, seeds['weights'], 1.0 - alpha,
                           params['tol'], params['max_iter'])


def _top_ids(scores, graph, seeds, params, k):
    """按分数取前 k 个节点；随机游走默认排除种子（PageRank 没有种子）。"""
    seed_set = set(seeds['weights']) if seeds else set()
    ids = [v for v in graph.nodes
           if params.get('include_seed') or v not in seed_set]
    ids.sort(key=lambda v: (-scores.get(v, 0.0), v))
    return ids[:k]


# ---------------------------------------------------------------------------
# 证据（可回查的连接）
# ---------------------------------------------------------------------------

def evidence_for(node, graph, seed_set, top=3):
    """给出该节点的最强共现连接，便于前端"证据链"展示与回查。

    注意：判断"是否与种子相邻"必须看**完整邻接表**，不能用截断后的
    top-3 关系去反推 —— 否则一部与种子相连、但自身最强的三条边恰好
    都不是种子的电影，会被错误标成 adjacent_to_seed=False。
    """
    adj_node = graph.adj.get(node, {})
    nbrs_all = sorted(adj_node.items(), key=lambda kv: (-kv[1], kv[0]))
    seed_links = [v for v, _w in nbrs_all if v in seed_set]
    # 展示顺序：与种子的连接优先（解释"为什么排在这里"），再用最强连接补足
    chosen = [v for v in seed_links[:top]]
    for v, _w in nbrs_all:
        if len(chosen) >= top + 3:
            break
        if v not in chosen:
            chosen.append(v)
    rels = [{'source': node, 'target': v, 'relation': 'co_rated_ge4',
             'weight': round(adj_node.get(v, 0.0), 6),
             'shared_users': int(round(adj_node.get(v, 0.0)))}
            for v in chosen]
    return {
        'node_id': node,
        'is_seed': node in seed_set,
        'adjacent_to_seed': bool(seed_links),
        'seed_neighbors': seed_links,
        'relations': rels,
        'definition': '边权重 = 训练期共同给出 >=4 分的用户数；'
                      '该证据可回查 ratings.dat（Timestamp<=T1）',
    }


# ---------------------------------------------------------------------------
# 排序 / 指标 / 信封
# ---------------------------------------------------------------------------

def build_ranking(graph, scores, params, seeds, top_k):
    ranked_nodes = [v for v in graph.nodes]
    seed_set = set(seeds['weights']) if seeds else set()
    if not params.get('include_seed', False):
        ranked_nodes = [v for v in ranked_nodes if v not in seed_set]
    ranked_nodes.sort(key=lambda v: (-scores.get(v, 0.0), v))
    ranked_nodes = ranked_nodes[:top_k]
    out = []
    for i, v in enumerate(ranked_nodes):
        out.append({
            'rank': i + 1,
            'node_id': v,
            'node_type': 'Movie',
            'title': graph.titles.get(v),
            'genres': graph.genres.get(v, []),
            'score': round(scores.get(v, 0.0), 10),
            'evidence': evidence_for(v, graph, seed_set),
        })
    return out


def build_metrics(graph, scores, ranking, params, algorithm, iterations,
                  residual, converged):
    nodes = graph.nodes
    nonzero = [v for v in nodes if scores.get(v, 0.0) > 0.0]
    top_mass = sum(r['score'] for r in ranking)
    rho = spearman_vs_degree(graph, scores)
    out = {
        'n_nodes': graph.n(),
        'n_edges': graph.m,
        'n_nonzero_scores': len(nonzero),
        'coverage': round(len(nonzero) / float(graph.n()), 6) if graph.n() else 0.0,
        'iterations': iterations,
        'converged': converged,
        'l1_residual': float('%.3e' % residual),
        'top_k': params.get('top_k'),
        'top_k_mass': round(top_mass, 10),
        'score_entropy_normalized': round(entropy_of(scores, nodes), 6),
        'spearman_vs_weighted_degree': None if rho is None else round(rho, 6),
        'definitions': {
            'coverage': '得分 > 0 的节点数 / 图节点总数；PageRank 的悬挂/孤立'
                        '节点只保留跳转质量 (1-d)/n，RWR 下为 0',
            'iterations': '幂迭代到满足 tol 或达到 max_iter 的实际次数',
            'converged': 'L1 残差是否低于 tol；false 表示结果未完全收敛，仅供参考',
            'top_k_mass': '前 k 名分数之和，反映质量集中度',
            'score_entropy_normalized': '分数分布的归一化熵，1 表示完全均匀',
            'spearman_vs_weighted_degree':
                '分数与加权度的秩相关；高值说明结果接近"度中心性"，'
                '并不表示算法更好或更差',
            'note': '以上都是图结构指标，与电影质量、评分高低、用户偏好无关',
        },
    }
    return out


def _versions_block(algorithm, params, graph, acfg, tb):
    fp = '%s|%s|%s|%s' % (graph.graph_version, graph.projection_version,
                          algorithm, json.dumps(params, sort_keys=True, default=str))
    return {
        'graph_version': graph.graph_version,
        'projection_version': graph.projection_version,
        'algorithm': algorithm,
        'algorithm_version': ALGORITHM_VERSION,
        'model_version': 'la-%s' % hashlib.sha256(
            (fp + '|' + str(tb['T1_epoch'])).encode('utf-8')).hexdigest()[:10],
        'data_version': acfg['input']['data_version'],
        'profile_version': acfg.get('profile_version'),
        'T1': tb['T1'], 'T2': tb['T2'],
        'T1_epoch': tb['T1_epoch'], 'T2_epoch': tb['T2_epoch'],
        'train_only': True,
        'created_at': now_utc(),
    }


def result_version_of(model_version, ranking, metrics):
    core = json.dumps({'m': model_version,
                       'r': [[r['node_id'], r['score']] for r in ranking],
                       'x': metrics}, sort_keys=True, default=str)
    return 'lares-%s' % hashlib.sha256(core.encode('utf-8')).hexdigest()[:12]


def _time_bounds(rcfg):
    try:
        t1 = int(rcfg['time']['T1_epoch'])
        t2 = int(rcfg['time']['T2_epoch'])
    except (KeyError, TypeError, ValueError):
        raise AnalysisError('TIME_BOUNDARY_INVALID',
                            'T1/T2 未在 hadoop/config/rules.json 登记',
                            {'path': 'hadoop/config/rules.json'})
    return {'T1_epoch': t1, 'T2_epoch': t2,
            'T1': config.epoch_to_date(t1), 'T2': config.epoch_to_date(t2)}


def execute(algorithm, payload, acfg=None, rcfg=None):
    """
    执行一次链接分析，返回统一信封（接口规范 §6 + 迭代二信封必需键）。

    payload 关键字段：target_movie_id / target_user_id / topic / top_k /
    parameters / graph_version / projection_version / projection_path(开发用)
    """
    acfg = acfg or config.load_analysis()
    rcfg = rcfg or config.load_rules()
    tb = _time_bounds(rcfg)

    graph = load_graph(payload, acfg=acfg, rcfg=rcfg)
    if graph.n() == 0:
        raise AnalysisError(EMPTY_PROJECTION, '图投影没有任何电影节点', {})
    if graph.m == 0:
        raise AnalysisError(EMPTY_PROJECTION,
                            '图投影没有任何边（全部电影都是孤立节点）',
                            {'n_nodes': graph.n()})
    check_versions(payload, graph, acfg)

    params = validate_params(algorithm, payload.get('parameters') or {})
    top_k = payload.get('top_k')
    if top_k is not None:
        if isinstance(top_k, bool) or not isinstance(top_k, int) or not (1 <= top_k <= 500):
            raise AnalysisError(INVALID_PARAMETER,
                                'top_k 必须是 [1, 500] 内的整数，收到 %r' % (top_k,),
                                {'field': 'top_k'})
        params['top_k'] = top_k

    seeds = resolve_seeds(payload, graph, params, acfg, rcfg) \
        if algorithm == 'random_walk' else None

    t0 = time.time()
    scores, iterations, residual, converged = _run_scores(graph, algorithm, params, seeds)
    elapsed = int((time.time() - t0) * 1000)

    ranking = build_ranking(graph, scores, params, seeds, params['top_k'])
    if not ranking:
        raise AnalysisError(NO_VALID_CONNECTION,
                            '在排除种子与孤立节点后没有任何可排序的电影',
                            {'n_nodes': graph.n()})

    metrics = build_metrics(graph, scores, ranking, params, algorithm,
                            iterations, residual, converged)
    if params.get('stability_trials'):
        try:
            metrics['stability'] = stability_check(
                graph, params, algorithm, seeds,
                top_n=min(20, params['top_k'] or 20),
                trials=params['stability_trials'])
        except AnalysisError:
            raise
        except Exception as e:                       # 稳定性检查失败不掩盖主结果
            metrics['stability'] = {'error': 'stability_check_failed: %s' % e}

    versions = _versions_block(algorithm, params, graph, acfg, tb)
    rv = result_version_of(versions['model_version'], ranking, metrics)

    env = {
        'algorithm': algorithm,
        'algorithm_name': ALGORITHM_NAMES[algorithm],
        'algorithm_tool': '%s_%s' % (CATEGORY, algorithm),
        'algorithm_source': ALGORITHM_SOURCE[algorithm],
        'algorithm_version': ALGORITHM_VERSION,
        'model_version': versions['model_version'],
        'result_version': rv,
        'parameters': params,
        'graph_version': versions['graph_version'],
        'projection_version': versions['projection_version'],
        'data_version': versions['data_version'],
        'profile_version': versions['profile_version'],
        'T1': versions['T1'], 'T2': versions['T2'],
        'T1_epoch': versions['T1_epoch'], 'T2_epoch': versions['T2_epoch'],
        'train_only': True,
        'code_version': code_version(),
        'created_at': versions['created_at'],
        'dev_fixture': graph.dev,
        'graph_source': graph.graph_source,
        'projection_spec': graph.spec,
        'projection_stats': graph.stats,
        'target': (None if seeds is None else {
            'kind': seeds['kind'],
            'seed_ids': seeds['seed_ids'],
            'n_seeds': len(seeds['weights']),
            'description': seeds['description'],
            'n_dropped_isolated': seeds.get('n_dropped_isolated', 0),
        }),
        'ranking': ranking,
        'score_semantics': SCORE_SEMANTICS[algorithm],
        'metrics': metrics,
        'resource_usage': {
            'elapsed_ms': elapsed,
            'peak_memory_kb': round(_process_peak_rss_kb() or 0.0, 1),
            'measurement': '进程峰值常驻内存（Windows: PeakWorkingSetSize）；含图加载与解释器基线，不含系统文件缓存',
        },
        'limitations': [
            '分数是图结构量，不是电影质量、评分或用户偏好。',
            '边只表示"被同一批用户共同高分（>=4）评价"，不代表内容相似或因果关联。',
            '共现计数受热度影响：热门电影与大量电影相连，排名会体现这一偏差。',
            '仅使用训练期（Timestamp<=T1）关系；验证/测试期关系未进入图。',
        ] + list(graph.limitations),
    }
    if graph.dev:
        env['limitations'].insert(
            0, '【开发用小图】本结果来自 dev 测试图，不得用于最终展示、报告或答辩。')
    return env


# ---------------------------------------------------------------------------
# CLI / 文件写出
# ---------------------------------------------------------------------------

def write_envelope_file(res, out_path):
    """原子写入（tmp + os.replace），避免半成品文件被读取。"""
    d = os.path.dirname(os.path.abspath(out_path))
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    tmp = out_path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(res, f, ensure_ascii=False, sort_keys=True, indent=2)
    os.replace(tmp, out_path)


def main(algorithm, argv=None):
    """工具 CLI：--request req.json --output out.json（调度器约定）。"""
    ap = argparse.ArgumentParser(description='%s 链接分析工具' % ALGORITHM_NAMES[algorithm])
    ap.add_argument('--request', default=None, help='请求 JSON 文件')
    ap.add_argument('--output', default=None, help='结果信封输出路径')
    ap.add_argument('--projection', default=None, help='投影 JSON（开发/离线）')
    ap.add_argument('--kg-dir', default=None,
                    help='知识图谱目录（含 nodes.jsonl/edges.jsonl/manifest.json）')
    ap.add_argument('--projection-parameters', default=None,
                    help='投影参数 JSON，如 {"min_shared_users": 10}')
    ap.add_argument('--graph-version', default=None)
    ap.add_argument('--projection-version', default=None)
    ap.add_argument('--top-k', type=int, default=None)
    ap.add_argument('--target-movie', type=int, default=None)
    ap.add_argument('--target-user', type=int, default=None)
    ap.add_argument('--topic', default=None)
    ap.add_argument('--parameters', default=None, help='参数 JSON 字符串')
    ap.add_argument('--export-projection', default=None,
                    help='把加载到的图导出到该目录（projection-<pv>.json）后退出')
    args = ap.parse_args(argv)

    payload = {}
    if args.request:
        with open(args.request, 'r', encoding='utf-8') as f:
            payload = json.load(f)
    if args.parameters:
        payload['parameters'] = json.loads(args.parameters)
    if args.projection_parameters:
        payload['projection_parameters'] = json.loads(
            args.projection_parameters)
    for key, val in (('projection_path', args.projection),
                     ('kg_dir', args.kg_dir),
                     ('graph_version', args.graph_version),
                     ('projection_version', args.projection_version),
                     ('top_k', args.top_k),
                     ('target_movie_id', args.target_movie),
                     ('target_user_id', args.target_user),
                     ('topic', args.topic)):
        if val is not None:
            payload[key] = val

    t0 = time.time()
    try:
        if args.export_projection:
            graph = load_graph(payload)
            info = export_projection(graph, args.export_projection)
            print(json.dumps(dict({'status': 'SUCCESS',
                                   'action': 'export_projection',
                                   'elapsed_ms': int((time.time() - t0) * 1000)},
                                  **info), ensure_ascii=False))
            return 0
        res = execute(algorithm, payload)
        if args.output:
            write_envelope_file(res, args.output)
        print(json.dumps({'status': 'SUCCESS',
                          'result_version': res['result_version'],
                          'output': args.output,
                          'elapsed_ms': int((time.time() - t0) * 1000)},
                         ensure_ascii=False))
        return 0
    except AnalysisError as e:
        print(json.dumps({'status': 'FAILED', 'error': e.to_error_dict()},
                         ensure_ascii=False))
        return 2
    except Exception as e:                            # noqa: BLE001
        err = {'code': INTERNAL_ERROR, 'message': str(e),
               'details': {'type': type(e).__name__}}
        print(json.dumps({'status': 'FAILED', 'error': err}, ensure_ascii=False))
        return 2
