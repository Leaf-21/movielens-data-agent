#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
电影图投影（成员B，接口规范 §5 / 任务书 §2.1）

**投影定义（登记于本文件与 reports/iteration3，改动须改 projection_version）**

| 项 | 取值 |
|---|---|
| 节点 | Movie（**来自已校验知识图谱**的 Movie 节点，只保留训练期有高分记录者） |
| 边 | 无向，两电影被同一用户在训练期都评过且都评 >= 4 分 |
| 权重 | 共现用户数（整数，>= min_shared_users） |
| 方向 | 无向（u < v 只存一次，避免重复计数） |
| 过滤 | 只保留权重 >= min_shared_users 的边（默认 3）；丢弃权重更低边以抑噪 |
| 孤立节点 | 保留在节点表中，但**不参与**社区发现，如实统计 |
| 时间范围 | 关系 attributes.timestamp <= T1（训练期），绝不使用验证/测试期 |
| 来源 | data/graphs/<graph_version>/{nodes,edges}.jsonl 的 Movie 节点与 RATED 关系 |
| projection_version | 由 (kind, graph_version, spec) 的 sha256 前 12 位派生 |

为什么从知识图谱而不是清洗快照现算：
  任务书 §2.1 / §6 要求"图投影可从**一个已校验的 graph_version** 生成，并记录
  来源"。成员A 发布的图谱已经把 RATED 关系、Movie 节点、训练期截止与校验结果
  固化在 manifest 里；从图谱取数比再从 ratings.dat 现算更符合"派生结果不得
  脱离原始事实"的可追溯要求，且图谱里的 698,039 条 RATED 边已剔除迭代一的
  13 个孤儿用户（2,109 条评分），口径与图谱实体计数严格一致。

为什么用"共同高分"而不是"共同评分"：
  评分 >= 4 表示偏好成立；把 1-3 分也算进来会把"都不喜欢"的用户连在一起，
  这种边在图挖掘里没有语义价值。该选择记录在 reports/iteration3。

性能：edges.jsonl 约 277 MB / 70 万行，流式逐行解析约 3 秒；首次构建还需
对 331 万候选共现对计数，实测冷构建约 20-30 秒。构建结果按
projection_version + 图谱 manifest 指纹缓存（可关闭），命中时直接反序列化
（约 0.6 秒），避免每次分析重复扫描图谱。
"""

import hashlib
import json
import os
import pickle
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import gm_common as G                                       # noqa: E402
import config                                               # noqa: E402
import graph_state                                          # noqa: E402  图谱前置检查
from common import AnalysisError                            # noqa: E402

KIND = 'movie-co-rating'

#: 投影定义（参与 projection_version 派生，改动即版本变化）
SPEC = {
    'node_type': 'Movie',
    'edge_semantics': 'two movies co-rated >=4 by the same user in train window',
    'edges_from': 'knowledge_graph.RATED',
    'node_attrs_from': 'knowledge_graph.Movie',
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

CACHE_FORMAT = 'gm-projection-cache-v1'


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


# ---------------------------------------------------------------------------
# 知识图谱读取（成员A 的发布产物；此处只读，不重建图谱）
# ---------------------------------------------------------------------------

def _rel(path):
    """仓库内相对路径（用于 source_stats，避免把绝对路径写进结果）。"""
    try:
        root = getattr(config, 'REPO_DIR', None)
        if root:
            return os.path.relpath(path, root).replace('\\', '/')
    except (ValueError, OSError):
        pass
    return path


def _require_kg(graph_version, acfg):
    """图谱前置检查（status.json 或 data/graphs/<v>/manifest.json）并定位目录。"""
    try:
        st = graph_state.check(requested_version=graph_version, acfg=acfg)
    except graph_state.GraphNotReady as e:
        # 统一成分析错误对象：CLI / 子进程协议也能把 GRAPH_NOT_READY 落进信封
        raise AnalysisError(e.code, e.message, dict(e.details or {}))
    kg_dir = st.get('artifact_dir') or os.path.join(
        graph_state.graphs_dir(acfg), graph_version)
    if not os.path.isdir(kg_dir):
        raise AnalysisError(
            G.DATA_UNAVAILABLE,
            '图谱目录不存在：%s' % kg_dir,
            {'kg_dir': _rel(kg_dir), 'graph_version': graph_version})
    return kg_dir, st


def _read_manifest(kg_dir, st):
    """manifest 优先取状态检查时已读入的那份，其次现读。"""
    manifest = st.get('__manifest__')
    if isinstance(manifest, dict) and manifest:
        return manifest
    path = os.path.join(kg_dir, 'manifest.json')
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (IOError, OSError, ValueError) as e:
        raise AnalysisError(G.DATA_UNAVAILABLE,
                            '图谱 manifest 无法解析: %s' % e,
                            {'path': _rel(path)})


def _manifest_fingerprint(manifest, graph_version):
    """图谱内容指纹：graph_version + T1_epoch + 输入文件 sha256。

    用于投影缓存失效判断：同一 graph_version 若被重建（输入快照变化），
    指纹随之变化，缓存不得复用。
    """
    parts = ['%s' % graph_version, '%s' % manifest.get('T1_epoch')]
    for name, meta in sorted((manifest.get('input_files') or {}).items()):
        if isinstance(meta, dict):
            parts.append('%s:%s:%s' % (name, meta.get('lines'), meta.get('sha256')))
        else:
            parts.append('%s:%s' % (name, meta))
    return hashlib.sha256('|'.join(parts).encode('utf-8')).hexdigest()[:16]


def _int_node_id(raw, prefix):
    """'Movie:1035' -> 1035；不合法返回 None。"""
    if not isinstance(raw, str) or not raw.startswith(prefix):
        return None
    try:
        return int(raw[len(prefix):])
    except (TypeError, ValueError):
        return None


def _load_kg(kg_dir, t1_epoch, graph_version, min_rating):
    """流式读取图谱，返回 (movies, rows, counters)。

    movies: {movie_id: {'title': str, 'genres': [str]}}（Movie 节点）
    rows:   [(user_id, movie_id, rating, timestamp)]，仅训练期 RATED 边
    """
    nodes_path = os.path.join(kg_dir, 'nodes.jsonl')
    edges_path = os.path.join(kg_dir, 'edges.jsonl')
    for path, name in ((nodes_path, 'nodes.jsonl'), (edges_path, 'edges.jsonl')):
        if not os.path.isfile(path):
            raise AnalysisError(
                G.DATA_UNAVAILABLE,
                '知识图谱缺少 %s：%s（全量图不入库，请先由 graph_build.py 重建）'
                % (name, path),
                {'path': _rel(path), 'graph_version': graph_version})

    movies = {}
    try:
        with open(nodes_path, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError as e:
                    raise AnalysisError(G.DATA_UNAVAILABLE,
                                        '图谱节点行无法解析: %s' % e,
                                        {'path': _rel(nodes_path)})
                if rec.get('node_type') != 'Movie':
                    continue
                try:
                    mid = int(rec.get('key'))
                except (TypeError, ValueError):
                    continue
                movies[mid] = {
                    'title': str(rec.get('title') or ('Movie %d' % mid)),
                    'genres': [str(g) for g in (rec.get('genres') or [])],
                }
    except (IOError, OSError) as e:
        raise AnalysisError(G.DATA_UNAVAILABLE,
                            '图谱节点文件读取失败: %s' % e,
                            {'path': _rel(nodes_path)})
    if not movies:
        raise AnalysisError(G.EMPTY_PROJECTION,
                            '知识图谱中没有任何 Movie 节点，无法构建投影',
                            {'kg_dir': _rel(kg_dir)})

    counters = {
        'rated_edges_scanned': 0,
        'rated_edges_after_t1': 0,
        'rated_edges_low_rating': 0,
        'rated_edges_high_rating': 0,
        'rated_edges_malformed': 0,
        'rated_edges_cutoff_mismatch': 0,
        'rated_edges_unknown_movie': 0,
    }
    rows = []
    try:
        with open(edges_path, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError as e:
                    raise AnalysisError(G.DATA_UNAVAILABLE,
                                        '图谱关系行无法解析: %s' % e,
                                        {'path': _rel(edges_path)})
                if rec.get('relation') != 'RATED':
                    continue
                counters['rated_edges_scanned'] += 1

                # 训练期硬约束：时间戳、图谱登记的训练截止双重核对
                try:
                    if int(rec.get('train_cutoff')) != t1_epoch:
                        counters['rated_edges_cutoff_mismatch'] += 1
                        continue
                except (TypeError, ValueError):
                    counters['rated_edges_cutoff_mismatch'] += 1
                    continue

                attrs = rec.get('attributes') or {}
                try:
                    ts = int(attrs.get('timestamp'))
                    rating = int(attrs.get('rating'))
                except (TypeError, ValueError):
                    counters['rated_edges_malformed'] += 1
                    continue
                if ts > t1_epoch:
                    counters['rated_edges_after_t1'] += 1
                    continue

                uid = _int_node_id(rec.get('source_node'), 'User:')
                mid = _int_node_id(rec.get('target_node'), 'Movie:')
                if uid is None or mid is None:
                    counters['rated_edges_malformed'] += 1
                    continue
                if mid not in movies:
                    counters['rated_edges_unknown_movie'] += 1
                    continue
                if rating < min_rating:
                    counters['rated_edges_low_rating'] += 1
                else:
                    counters['rated_edges_high_rating'] += 1
                rows.append((uid, mid, rating, ts))
    except (IOError, OSError) as e:
        raise AnalysisError(G.DATA_UNAVAILABLE,
                            '图谱关系文件读取失败: %s' % e,
                            {'path': _rel(edges_path)})

    if counters['rated_edges_cutoff_mismatch']:
        raise AnalysisError(
            G.VERSION_MISMATCH,
            '图谱中存在 %d 条 train_cutoff != T1_epoch(%d) 的 RATED 边，'
            '可能混入了验证/测试期关系，拒绝构建投影'
            % (counters['rated_edges_cutoff_mismatch'], t1_epoch),
            dict(counters, T1_epoch=t1_epoch))
    if counters['rated_edges_malformed']:
        raise AnalysisError(
            G.DATA_UNAVAILABLE,
            '图谱中存在 %d 条字段不完整的 RATED 边，拒绝静默丢弃'
            % counters['rated_edges_malformed'], dict(counters))
    if counters['rated_edges_after_t1']:
        raise AnalysisError(
            G.VERSION_MISMATCH,
            '图谱中存在 %d 条 Timestamp > T1 的 RATED 边，训练期边界被破坏'
            % counters['rated_edges_after_t1'],
            dict(counters, T1_epoch=t1_epoch))
    return movies, rows, counters


# ---------------------------------------------------------------------------
# 投影缓存（可选；键 = projection_version，内容指纹 = 图谱 manifest 指纹）
# ---------------------------------------------------------------------------

def _projection_cfg(acfg):
    return (acfg.get('graph') or {}).get('projection') or {}


def _cache_path(acfg, pv):
    cfg = _projection_cfg(acfg)
    if not cfg.get('cache_enabled', True):
        return None
    rel = cfg.get('cache_dir')
    if not rel:
        base = ((acfg.get('artifacts') or {}).get('graph_mining_dir')
                or 'agent/artifacts/graph_mining')
        rel = os.path.join(base, 'projections')
    return os.path.join(config.resolve_repo_path(rel),
                        'projection-%s.pkl' % pv)


def _cache_load(path, pv, kg_fp):
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, 'rb') as f:
            obj = pickle.load(f)
    except (IOError, OSError, EOFError, pickle.PickleError, ValueError,
            AttributeError, ImportError):
        return None
    if not isinstance(obj, dict):
        return None
    if obj.get('cache_format') != CACHE_FORMAT:
        return None
    if obj.get('projection_version') != pv:
        return None
    if (obj.get('source_stats') or {}).get('kg_input_fingerprint') != kg_fp:
        return None
    return obj


def _cache_save(path, proj):
    if not path:
        return None
    try:
        d = os.path.dirname(path)
        if d and not os.path.isdir(d):
            os.makedirs(d)
        tmp = path + '.tmp'
        with open(tmp, 'wb') as f:
            pickle.dump(proj, f, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(tmp, path)
        return path
    except (IOError, OSError, pickle.PickleError):
        return None


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------

def build_projection(acfg=None, rcfg=None, params=None, quiet=True,
                     graph_version=None):
    """
    从已校验的知识图谱构建电影共现投影。

    返回 dict：nodes / edges / adjacency / weights / stats / spec /
    projection_version / graph_version / titles / genres / source_stats
    / limitations。

    失败不降级：图谱未就绪 -> GRAPH_NOT_READY；版本不一致 -> VERSION_MISMATCH；
    训练期无高分记录 / 无边 -> EMPTY_PROJECTION；图谱文件缺失 -> DATA_UNAVAILABLE。
    """
    acfg = acfg or config.load_analysis()
    rcfg = rcfg or config.load_rules()
    merged = dict(DEFAULT_PARAMS)
    merged.update(validate_params(params))

    min_shared = int(merged['min_shared_users'])
    min_rating = int(merged['min_rating'])

    tb = G.time_bounds(rcfg)

    if graph_version is None:
        graph_version = G.graph_version_from({}, acfg)
    elif not isinstance(graph_version, str) or not graph_version.strip():
        raise AnalysisError(G.INVALID_REQUEST, 'graph_version 必须是非空字符串',
                            {'field': 'graph_version'})
    else:
        graph_version = graph_version.strip()
        G.graph_version_from({'graph_version': graph_version}, acfg)

    # ---- 1) 图谱前置检查 + 来源指纹 ----
    kg_dir, st = _require_kg(graph_version, acfg)
    manifest = _read_manifest(kg_dir, st)

    try:
        kg_t1 = int(manifest.get('T1_epoch'))
    except (TypeError, ValueError):
        kg_t1 = None
    if kg_t1 is None:
        raise AnalysisError(G.DATA_UNAVAILABLE,
                            '图谱 manifest 缺少 T1_epoch，无法保证训练期边界',
                            {'kg_dir': _rel(kg_dir)})
    if kg_t1 != tb['T1_epoch']:
        raise AnalysisError(
            G.VERSION_MISMATCH,
            '图谱训练截止 T1_epoch=%d 与项目登记 T1_epoch=%d 不一致，'
            '投影拒绝跨期构建' % (kg_t1, tb['T1_epoch']),
            {'graph_T1_epoch': kg_t1, 'project_T1_epoch': tb['T1_epoch']})

    spec = dict(SPEC, min_shared_users=min_shared, min_rating=min_rating)
    pv = G.projection_version_of(KIND, graph_version, spec)
    kg_fp = _manifest_fingerprint(manifest, graph_version)

    # ---- 2) 缓存命中直接复用（键含 projection_version + 图谱指纹）----
    cache_path = _cache_path(acfg, pv)
    cached = _cache_load(cache_path, pv, kg_fp)
    if cached is not None:
        out = dict(cached)
        out.pop('cache_format', None)
        src = dict(out.get('source_stats') or {})
        src['cache'] = 'hit'
        src['cache_artifact'] = _rel(cache_path)
        out['source_stats'] = src
        if not quiet:
            print('投影 %s 命中缓存：%d 电影 / %d 边'
                  % (pv, len(out['nodes']), len(out['edges'])))
        return out

    # ---- 3) 读图谱（只读训练期）----
    movies, rows, counters = _load_kg(kg_dir, tb['T1_epoch'], graph_version,
                                      min_rating)

    # 每部电影的高分用户集合 + 按用户聚合（一次遍历）
    likers = {}
    by_user = {}
    for uid, mid, rating, _ts in rows:
        if rating >= min_rating:
            likers.setdefault(mid, set()).add(uid)
            by_user.setdefault(uid, []).append(mid)

    # 节点：训练期有高分记录的电影（Movie 节点已在 _load_kg 校验存在）
    node_ids = sorted(likers)
    if not node_ids:
        raise AnalysisError(G.EMPTY_PROJECTION,
                            '训练期没有任何满足条件的高分记录，图投影为空',
                            {'min_rating': min_rating,
                             'T1_epoch': tb['T1_epoch'],
                             'graph_version': graph_version})

    # ---- 4) 共现计数（无向，u<v 只计一次）----
    pair_count = {}
    get_pair = pair_count.get
    for uid, mids in by_user.items():
        mids = sorted(set(mids))
        n = len(mids)
        if n < 2:
            continue
        for i in range(n):
            a = mids[i]
            for j in range(i + 1, n):
                key = (a, mids[j])
                pair_count[key] = get_pair(key, 0) + 1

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

    # ---- 5) 邻接表 / 元数据 ----
    adj = {m: {} for m in node_ids}
    for i, (u, v) in enumerate(edges):
        w = weights[i]
        adj[u][v] = w
        adj[v][u] = w

    source_fp = hashlib.sha256(
        ('%s|%s|%d|%d|%d|%d|%d' % (graph_version, kg_fp, tb['T1_epoch'],
                                   len(rows), len(node_ids), min_rating,
                                   min_shared)).encode('utf-8')).hexdigest()[:16]

    stats = G.graph_stats(node_ids, edges, weights)
    stats['directed'] = False
    stats['note'] = '孤立节点保留在节点表但不参与社区发现；density 按无向简单图计算'

    source_stats = {
        'source': ('knowledge_graph RATED edges + Movie nodes, train-only '
                   '(data/graphs/%s)' % graph_version),
        'graph_version': graph_version,
        'kg_dir': _rel(kg_dir),
        'kg_status': st.get('status'),
        'kg_schema_version': st.get('schema_version'),
        'kg_validation_passed': bool((st.get('validation') or {}).get('passed')),
        'kg_manifest_sha256': hashlib.sha256(
            json.dumps(manifest, sort_keys=True, ensure_ascii=False)
            .encode('utf-8')).hexdigest(),
        'kg_input_fingerprint': kg_fp,
        'rated_edges_scanned': counters['rated_edges_scanned'],
        'rated_edges_after_t1': counters['rated_edges_after_t1'],
        'rated_edges_low_rating': counters['rated_edges_low_rating'],
        'rated_edges_high_rating': counters['rated_edges_high_rating'],
        'rated_edges_used': counters['rated_edges_high_rating'],
        'rated_edges_in_train': len(rows),
        'train_rows': len(rows),          # 兼容旧字段名：训练期评分数
        'movies_with_high_rating': len(likers),
        'nodes_used': len(node_ids),
        'candidate_pairs': len(pair_count),
        'kept_edges': len(edges),
        'T1_epoch': tb['T1_epoch'],
        'T1': tb['T1'],
        'min_rating': min_rating,
        'min_shared_users': min_shared,
        'input_fingerprint': source_fp,
        'cache': 'miss',
        'cache_artifact': _rel(cache_path) if cache_path else None,
    }

    proj = {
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
        'source_stats': source_stats,
        'limitations': [
            '边只表示「被同一批用户共同高分评价」，不代表电影内容相似或存在因果关联。',
            '共现计数受电影热度影响：热门电影与几乎所有电影都有边，'
            '这会在密集区域形成大社区（呼应 DBSCAN 的 chaining 现象）。',
            '孤立节点（度=0）保留在节点表中但不参与社区发现，如实统计于 stats。',
            '仅使用训练期（Timestamp<=T1）评分，验证/测试期关系未进入投影。',
            '节点与关系来自已校验的知识图谱（data/graphs/<graph_version>），'
            '不含迭代一剔除的 13 个孤儿用户的 2,109 条评分，'
            '故与直接从 ratings.dat 现算的旧投影存在约 0.3% 的口径差。',
        ],
    }

    if cache_path:
        proj['cache_format'] = CACHE_FORMAT
        saved = _cache_save(cache_path, proj)
        proj.pop('cache_format', None)
        if saved:
            source_stats['cache_artifact'] = _rel(saved)
        proj['source_stats'] = source_stats

    if not quiet:
        print('投影 %s 构建完成：%d 电影 / %d 边（图谱 %s）'
              % (pv, len(node_ids), len(edges), graph_version))
    return proj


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
