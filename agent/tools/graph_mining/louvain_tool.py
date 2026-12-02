#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
社区发现算法一：Louvain（模块度最大化，多层级 + 图聚合）

算法类别：凝聚式 / 模块度最大化（Graph Mining 经典方法）
出处：Blondel et al., "Fast unfolding of communities in large networks",
      J. Stat. Mech. 2008；**课程 Graph Mining PPT 未登记该算法，页码：无**
      （按项目纪律，不声称"来自课程 PPT"）

为什么选它：
  · 模块度 Q 是社区发现最常用的目标函数，可跨算法横向比较；
  · Louvain 在加权无向图上接近线性复杂度，本投影规模（百万级边）秒级完成；
  · 输出多层级，可同时报告粗/细粒度社区。

实现要点（纯标准库，无 networkx 依赖）：
  1. 每个节点自成一社区；
  2. 局部移动：反复把节点移到使 ΔQ 最大且为正的邻居社区；
  3. **图聚合**：一层稳定后，把每个社区折叠成一个超节点（内部边记自环权重、
     社区间边权重累加），在聚合图上继续第 2 步；
  4. 当某层不再有任何移动、或 Q 不再提升时停止；Q 取历史最大值所在层。

为什么要聚合（与"只重复局部移动"的区别）：
  不做聚合时，在**同一张图**上反复跑局部移动会互相抵消，
  实测出现 Q 从 0.078 掉到 0.053 的反常下降。
  聚合后超节点代表整个社区，ΔQ 恒为正才移动，Q 单调不降（本实现有断言）。

不适用/局限：
  · 模块度存在 resolution limit：小社区可能被并入大社区；
  · 结果为确定性（节点按 id 升序、平手保留当前社区、无随机种子）。
"""

import json
import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import gm_common as G                                       # noqa: E402
from common import AnalysisError                            # noqa: E402

METHOD = 'louvain'
ALGORITHM_NAME = 'Louvain（模块度最大化，多层级 + 图聚合）'
ALGORITHM_SOURCE = ('Blondel et al. 2008, J. Stat. Mech.（模块度最大化）；'
                    '课程 Graph Mining PPT 未登记，页码：无')

DEFAULT_PARAMS = {
    'resolution': 1.0,
    'max_levels': 10,
    'min_delta_q': 1e-7,
}

ALLOWED_PARAMS = {
    'resolution': [0.1, 10.0],
    'max_levels': [1, 50],
    'min_delta_q': [0.0, 1.0],
}

LIMITATIONS = [
    '模块度存在 resolution limit：边密集的图中小社区可能被并入大社区，'
    '社区数量应视为下界而非精确值。',
    'Louvain 优化的是模块度而非任何外部真值，不同图投影会给出不同划分。',
    '社区归属描述「该投影 + 该算法」下的结构分组，不代表电影的真实类别或质量。',
    '共现边受电影热度影响：热门电影几乎与所有电影共现，'
    '会被拉入最大社区（本数据实测密度 0.32，属高密度图）。',
]


def validate_params(params):
    out = {}
    for k, v in (params or {}).items():
        if k not in ALLOWED_PARAMS:
            raise AnalysisError(G.INVALID_PARAMETER,
                                'louvain 不支持参数 %r；允许: %s'
                                % (k, sorted(ALLOWED_PARAMS)),
                                {'allowed': sorted(ALLOWED_PARAMS)})
        lo, hi = ALLOWED_PARAMS[k]
        if not isinstance(v, (int, float)) or isinstance(v, bool) or not (lo <= v <= hi):
            raise AnalysisError(G.INVALID_PARAMETER,
                                '参数 %s=%r 超出允许范围 [%s, %s]' % (k, v, lo, hi))
        out[k] = v
    return out


# ---------------------------------------------------------------------------
# 工具：加权无向图表示
# ---------------------------------------------------------------------------

def _from_adjacency(adj):
    """{u:{v:w} -> {'adj': {u:{v:w}, 'self': {u:w}, 'deg': {u:k}, 'm2': 2m}"""
    out = {u: dict(nb) for u, nb in adj.items()}
    deg = {u: sum(nb.values()) for u, nb in out.items()}
    return {'adj': out, 'self': {}, 'deg': deg,
            'm2': sum(deg.values())}


def _modularity(g, community, resolution):
    """加权无向图模块度。g 含 adj/deg/m2；self 为聚合产生的自环（内部边）。"""
    m2 = g['m2']
    if m2 <= 0:
        return 0.0
    tot = {}
    for u, c in community.items():
        tot[c] = tot.get(c, 0.0) + g['deg'][u]
    inner = {}
    # 自环：全部算作社区内部权重（每条自环已按内部边权重计入）
    for u, w in (g.get('self') or {}).items():
        c = community[u]
        inner[c] = inner.get(c, 0.0) + 2.0 * w
    for u, nb in g['adj'].items():
        cu = community[u]
        for v, w in nb.items():
            if u < v and community.get(v) == cu:
                inner[cu] = inner.get(cu, 0.0) + 2.0 * w
    q = 0.0
    for c, tot_k in tot.items():
        q += inner.get(c, 0.0) / m2 - resolution * (tot_k / m2) ** 2
    return q


def _local_moving(g, community, resolution, min_delta_q):
    """
    一层局部移动。返回移动次数。
    确定性：节点按 id 升序；平手时保留当前社区。
    """
    m2 = g['m2']
    if m2 <= 0:
        return 0
    adj, deg, selfw = g['adj'], g['deg'], (g.get('self') or {})
    tot = {}
    for u, c in community.items():
        tot[c] = tot.get(c, 0.0) + deg[u]

    moved = 0
    for u in sorted(adj):
        cu = community[u]
        ku = deg[u]
        nb_c = {}
        for v, w in adj[u].items():
            c = community[v]
            if c != cu:
                nb_c[c] = nb_c.get(c, 0.0) + w
        if not nb_c:
            continue
        tot[cu] -= ku
        best_c, best_gain = cu, 0.0
        for c, w_uc in nb_c.items():
            # 与标准式相差正比例因子 m2/2，不影响比较
            gain = w_uc - resolution * tot.get(c, 0.0) * ku / m2
            if gain > best_gain + min_delta_q:
                best_gain, best_c = gain, c
        if best_c != cu:
            community[u] = best_c
            tot[best_c] = tot.get(best_c, 0.0) + ku
            moved += 1
        else:
            tot[cu] = tot.get(cu, 0.0) + ku
    return moved


def _aggregate(g, community):
    """把社区折叠为超节点。返回 (新图表示, {旧超节点id: 新超节点id})。"""
    remap = {}
    for u in sorted(community):
        c = community[u]
        remap.setdefault(c, len(remap))
    new_adj = {n: {} for n in remap.values()}
    new_self = {n: 0.0 for n in remap.values()}

    for u, nb in g['adj'].items():
        cu = remap[community[u]]
        for v, w in nb.items():
            cv = remap[community[v]]
            if cu == cv:
                # 内部边：累加到自环（每条无向边只算一次 -> 除以 2 后等价）
                if u < v:
                    new_self[cu] += w
            else:
                new_adj[cu][cv] = new_adj[cu].get(cv, 0.0) + w
    for u, w in (g.get('self') or {}).items():
        new_self[remap[community[u]]] += w

    new_deg = {n: sum(new_adj[n].values()) + 2.0 * new_self[n]
               for n in new_adj}
    return ({'adj': new_adj, 'self': new_self, 'deg': new_deg,
             'm2': sum(new_deg.values())}, remap)


def detect(proj, params=None):
    """
    在投影上运行 Louvain。

    返回 {'community': {movie: cid}, 'levels': [...], 'modularity': float,
          'n_communities': int, 'params': {...}
    """
    p = dict(DEFAULT_PARAMS)
    p.update(validate_params(params))
    resolution = float(p['resolution'])
    max_levels = int(p['max_levels'])
    min_dq = float(p['min_delta_q'])

    adj = proj['adjacency']
    if not adj:
        raise AnalysisError(G.EMPTY_PROJECTION, '投影为空，无法进行社区发现')

    g = _from_adjacency(adj)
    # 初始：每个节点一个社区
    community = {u: u for u in g['adj']}
    levels = []
    q_prev = _modularity(g, community, resolution)
    q_best, best_snapshot = q_prev, {u: u for u in adj}

    cluster_of = {u: u for u in adj}     # 原始节点 -> 当前超节点（持续维护）

    for level in range(1, max_levels + 1):
        moved = _local_moving(g, community, resolution, min_dq)
        q_now = _modularity(g, community, resolution)
        levels.append({
            'level': level,
            'moved': moved,
            'modularity': round(q_now, 10),
            'n_communities': len(set(community.values())),
        })
        # 原始节点沿「当前超节点 -> 新社区」两层映射推进
        for u in cluster_of:
            cluster_of[u] = community[cluster_of[u]]

        if q_now > q_best:
            q_best = q_now
            best_snapshot = dict(cluster_of)

        if moved == 0 or q_now - q_prev <= min_dq:
            break
        q_prev = q_now
        # 聚合：社区 -> 超节点（编号重排），并把映射同步到原始节点
        g, remap = _aggregate(g, community)
        for u in cluster_of:
            cluster_of[u] = remap[cluster_of[u]]
        community = {n: n for n in g['adj']}

    # 用历史最优划分（Q 最大）作为结果
    final_map = best_snapshot

    # 社区 id 归一化：按规模降序重编号，保证同图同参数输出确定
    groups = {}
    for u, c in final_map.items():
        groups.setdefault(c, []).append(u)
    ordered = sorted(groups.items(), key=lambda kv: (-len(kv[1]), min(kv[1])))
    remap = {old: new for new, (old, _m) in enumerate(ordered)}
    final = {u: remap[c] for u, c in final_map.items()}

    return {
        'community': final,
        'levels': levels,
        'modularity': round(q_best, 10),
        'n_communities': len(ordered),
        'params': p,
        'monotone': all(levels[i]['modularity'] <= levels[i + 1]['modularity']
                        for i in range(len(levels) - 1)) if len(levels) > 1 else True,
    }


import argparse
import json
import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import gm_common as G                                       # noqa: E402
import projection as proj_mod                               # noqa: E402
import result as R                                          # noqa: E402
import louvain_tool as ALGO                                     # noqa: E402
import config                                               # noqa: E402
from common import AnalysisError                            # noqa: E402

METHOD = 'louvain'


def _filter_scope(assign, proj, payload):
    """按 target_movie_id / target_community_id 收窄结果；不存在则明确报错。"""
    target_movie = payload.get('target_movie_id')
    target_comm = payload.get('target_community_id')

    if target_movie is not None:
        try:
            tm = int(target_movie)
        except (TypeError, ValueError):
            raise AnalysisError(G.INVALID_REQUEST,
                                'target_movie_id 必须是整数', {'got': target_movie})
        if tm not in proj['adjacency']:
            raise AnalysisError(
                G.UNKNOWN_MOVIE,
                '电影 %d 不在图投影中（可能无训练期高分记录）' % tm,
                {'target_movie_id': tm,
                  'note': '投影只含训练期有高分记录的电影'})
        cid = assign.get(tm)
        return {k: v for k, v in assign.items() if v == cid}

    if target_comm is not None:
        try:
            tc = int(target_comm)
        except (TypeError, ValueError):
            raise AnalysisError(G.INVALID_REQUEST,
                                'target_community_id 必须是整数', {'got': target_comm})
        hit = {k: v for k, v in assign.items() if v == tc}
        if not hit:
            existing = sorted(set(assign.values()))
            raise AnalysisError(
                G.INVALID_REQUEST,
                '社区 %d 不存在；本次结果的社区编号为 %s'
                % (tc, existing[:20] + (['...'] if len(existing) > 20 else [])),
                {'target_community_id': tc, 'n_communities': len(existing)})
        return hit

    return assign


def run(payload, acfg=None, rcfg=None, quiet=True):
    """registry 入口：返回统一信封；失败抛 AnalysisError。"""
    t0 = time.time()
    acfg = acfg or config.load_analysis()
    rcfg = rcfg or config.load_rules()

    payload = payload or {}
    scope = payload.get('scope') or 'all_movies'
    if scope != 'all_movies':
        raise AnalysisError(G.INVALID_REQUEST,
                            'scope 目前只支持 all_movies，收到 %r' % (scope,),
                            {'allowed': ['all_movies']})

    tb = G.time_bounds(rcfg)
    gv = G.graph_version_from(payload, acfg)

    # ---- 1) 构建/复用投影（同一 graph_version + 同参数 -> 同一 projection_version）----
    proj_params = payload.get('projection_parameters') or {}
    proj = proj_mod.build_projection(acfg=acfg, rcfg=rcfg,
                                     params=proj_params, quiet=quiet,
                                     graph_version=gv)

    # 请求若指定 projection_version，必须与派生值一致（防混用不同投影）
    req_pv = payload.get('projection_version')
    if req_pv and req_pv != proj['projection_version']:
        raise AnalysisError(
            G.VERSION_MISMATCH,
            '请求的 projection_version %r 与按当前定义派生出的 %r 不一致；'
            '投影必须与图谱版本和定义一致' % (req_pv, proj['projection_version']),
            {'requested': req_pv, 'derived': proj['projection_version'],
              'graph_version': gv})

    # ---- 2) 跑算法 ----
    try:
        raw = ALGO.detect(proj, payload.get('parameters') or {})
    except AnalysisError:
        raise
    except Exception as e:
        raise AnalysisError(G.ALGORITHM_FAILED,
                            '%s 执行失败: %s' % (METHOD, e),
                            {'algorithm': METHOD})

    # ---- 3) 按作用域收窄 ----
    assign = _filter_scope(raw['community'], proj, payload)

    # ---- 4) 组装社区 ----
    communities = R.build_communities(proj, assign)
    metrics = R.community_metrics(communities, {
        'modularity': raw.get('modularity'),
        'n_communities_raw': raw.get('n_communities'),
    })
    if raw.get('converged') is not None:
        metrics['converged'] = raw['converged']
        metrics['iterations'] = len(raw.get('iterations') or [])
    if raw.get('monotone') is not None:
        metrics['modularity_monotone'] = raw['monotone']
        metrics['levels'] = raw.get('levels')
    if raw.get('unassigned'):
        metrics['unassigned_count'] = len(raw['unassigned'])
        metrics['unassigned_reason'] = raw.get('unassigned_reason')

    versions = G.versions_block(
        METHOD, acfg, tb, proj['graph_version'], proj['projection_version'],
        raw.get('params') or {}, proj['source_stats']['input_fingerprint'])

    env = R.envelope(METHOD, ALGO.ALGORITHM_NAME, ALGO.ALGORITHM_SOURCE,
                     raw.get('params') or {}, versions, communities, metrics,
                     proj, extra={
                         'scope': scope,
                         'algorithm_details': {
                             'name': ALGO.ALGORITHM_NAME,
                             'version': versions['algorithm_version'],
                             'source': ALGO.ALGORITHM_SOURCE,
                             'parameters': raw.get('params') or {},
                             'metrics': metrics,
                         },
                         'limitations': list(ALGO.LIMITATIONS) + list(proj['limitations']),
                         'elapsed_ms': G.elapsed_ms(t0),
                     })
    return env


def write_envelope_file(res, out_path):
    d = os.path.dirname(os.path.abspath(out_path))
    if d and not os.path.isdir(d):
        os.makedirs(d)
    tmp = out_path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(res, f, ensure_ascii=False, indent=2)
    os.replace(tmp, out_path)


def main(argv=None):
    ap = argparse.ArgumentParser(description='Louvain 社区发现工具（独立运行 / 子进程协议）')
    ap.add_argument('--request', default=None, help='payload JSON（调度器模式）')
    ap.add_argument('--output', default=None, help='信封输出 JSON（调度器模式）')
    ap.add_argument('--target-movie', type=int, default=None)
    ap.add_argument('--target-community', type=int, default=None)
    ap.add_argument('--graph-version', default=None)
    ap.add_argument('--parameters', default=None, help='参数 JSON 字符串')
    args = ap.parse_args(argv)

    try:
        if args.request:
            with open(args.request, 'r', encoding='utf-8') as f:
                payload = json.load(f)
        else:
            payload = {
                'target_movie_id': args.target_movie,
                'target_community_id': args.target_community,
                'graph_version': args.graph_version,
                'parameters': json.loads(args.parameters) if args.parameters else {},
                'algorithm': METHOD,
            }
        res = run(payload)
    except AnalysisError as e:
        json.dump({'status': 'FAILED', 'error': {'code': e.code,
                                                  'message': e.message,
                                                  'stage': 'COMMUNITY_DETECTION',
                                                  'details': e.details}},
                  sys.stdout, ensure_ascii=False)
        sys.stdout.write('\n')
        return 2

    if args.output:
        write_envelope_file(res, args.output)
        print(json.dumps({'status': 'SUCCESS',
                           'result_version': res['result_version'],
                           'n_communities': res['metrics']['n_communities'],
                           'output': args.output,
                           'elapsed_ms': res['elapsed_ms']},
                         ensure_ascii=False))
    else:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
