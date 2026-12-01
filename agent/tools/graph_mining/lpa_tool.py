#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
社区发现算法二：标签传播 Label Propagation（LPA）

算法类别：基于节点相似度/邻域共识的社区发现（Graph Mining 经典方法）
出处：Raghavan, Albert & Kumara, "Near linear time algorithm to detect
      community structures in large-scale networks", Phys. Rev. E 76, 2007；
      **课程 PPT 章节/页码待团队核对后登记**（按项目纪律，未核对前不声称"来自课程 PPT"）

为什么选它（与 Louvain 形成互补）：
  · Louvain 直接优化模块度（全局目标）；LPA 只做局部多数投票，
    不依赖任何目标函数，两者机理不同，对照更有意义；
  · LPA 复杂度接近 O(m)，本投影百万级边秒级完成；
  · LPA 天然会把高密度区域吞成巨型社区——正好与 Louvain 的
    resolution limit 形成可对比的两种失效模式。

实现要点（纯标准库）：
  1. 每个节点以自身 id 为初始标签；
  2. 按固定顺序（id 升序，**确定性**）逐节点更新为「邻居标签中权重和最大者」；
  3. 平手时取标签值较小的，保证同图同参数结果确定；
  4. 一轮内无任何标签变化即收敛；达 max_iter 亦停止并如实标注未收敛。

注意：经典 LPA 通常异步随机顺序更新以保证收敛。本实现改为**确定性顺序**，
牺牲部分收敛速度以换取可复现（同一图同一参数必得同一结果），
该取舍记录于 limitations 与 selection_rule。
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

METHOD = 'lpa'
ALGORITHM_NAME = 'Label Propagation（标签传播，确定性序）'
ALGORITHM_SOURCE = ('Raghavan, Albert & Kumara 2007, Phys. Rev. E 76；'
                    '课程 PPT 章节/页码待团队核对后登记（不凭惯例声称）')

DEFAULT_PARAMS = {
    'max_iter': 50,
    'min_community_size': 2,
}

ALLOWED_PARAMS = {
    'max_iter': [1, 500],
    'min_community_size': [1, 100],
}

LIMITATIONS = [
    '标签传播没有目标函数，结果依赖更新顺序；本实现固定 id 升序以换取可复现，'
    '因此不会出现经典随机 LPA 的「每次结果不同」现象。',
    'LPA 倾向把高密度区域吞成巨型社区（本数据实测最大社区占绝大多数节点），'
    '这是算法固有行为，不是实现缺陷。',
    'min_community_size 过滤出的「小社区」会被归入未归属名单，如实统计不隐藏。',
    '社区归属描述「该投影 + 该算法」下的结构分组，不代表电影的真实类别。',
]


def validate_params(params):
    out = {}
    for k, v in (params or {}).items():
        if k not in ALLOWED_PARAMS:
            raise AnalysisError(G.INVALID_PARAMETER,
                                'lpa 不支持参数 %r；允许: %s'
                                % (k, sorted(ALLOWED_PARAMS)),
                                {'allowed': sorted(ALLOWED_PARAMS)})
        lo, hi = ALLOWED_PARAMS[k]
        if not isinstance(v, int) or isinstance(v, bool) or not (lo <= v <= hi):
            raise AnalysisError(G.INVALID_PARAMETER,
                                '参数 %s=%r 必须是 [%s, %s] 内的整数' % (k, v, lo, hi))
        out[k] = v
    return out


def _modularity_of(adj, community):
    """
    在给定划分上计算加权无向图模块度（与 louvain_tool 同一公式），
    仅用于跨算法横向对照；LPA 本身并不优化该指标。
    """
    m2 = sum(sum(nb.values()) for nb in adj.values())
    if m2 <= 0:
        return 0.0
    deg = {u: sum(nb.values()) for u, nb in adj.items()}
    tot = {}
    for u, c in community.items():
        tot[c] = tot.get(c, 0.0) + deg[u]
    inner = {}
    for u, nb in adj.items():
        cu = community[u]
        for v, w in nb.items():
            if u < v and community.get(v) == cu:
                inner[cu] = inner.get(cu, 0.0) + 2.0 * w
    q = 0.0
    for c, tot_k in tot.items():
        q += inner.get(c, 0.0) / m2 - (tot_k / m2) ** 2
    return q


def detect(proj, params=None):
    """
    在投影上运行标签传播。

    返回 {'community': {movie: cid}, 'iterations': [...], 'n_communities': int,
          'converged': bool, 'params': {...}, 'dropped_small': [...]}
    """
    p = dict(DEFAULT_PARAMS)
    p.update(validate_params(params))
    max_iter = int(p['max_iter'])
    min_size = int(p['min_community_size'])

    adj = proj['adjacency']
    if not adj:
        raise AnalysisError(G.EMPTY_PROJECTION, '投影为空，无法进行社区发现')

    # 只让有边的节点参与（孤立节点不参与，如实记录）
    active = sorted(u for u, nb in adj.items() if nb)
    if not active:
        raise AnalysisError(G.EMPTY_PROJECTION,
                            '投影中所有节点均为孤立节点，无法进行社区发现',
                            {'isolated_count': len(adj)})

    label = {u: u for u in adj}
    order = list(active)                     # 固定升序，确定性
    iterations = []
    converged = False

    for it in range(1, max_iter + 1):
        changed = 0
        for u in order:
            # 统计邻居标签的权重和
            score = {}
            for v, w in adj[u].items():
                lv = label[v]
                score[lv] = score.get(lv, 0.0) + w
            if not score:
                continue
            # 权重最大者胜；平手取标签值较小（确定性）
            best_lab, best_w = None, -1.0
            for lab, w in score.items():
                if w > best_w or (w == best_w and (best_lab is None or lab < best_lab)):
                    best_lab, best_w = lab, w
            if best_lab != label[u]:
                label[u] = best_lab
                changed += 1
        n_comm = len({label[u] for u in active})
        iterations.append({'iteration': it, 'changed': changed,
                           'n_communities': n_comm})
        if changed == 0:
            converged = True
            break

    # 隔离节点保持自身标签但不参与社区（如实统计）
    isolated = [u for u in adj if not adj[u]]

    # 按最小规模过滤
    groups = {}
    for u in active:
        groups.setdefault(label[u], []).append(u)
    kept = {lab: mem for lab, mem in groups.items() if len(mem) >= min_size}
    dropped = {lab: mem for lab, mem in groups.items() if len(mem) < min_size}

    # 社区 id 归一化：按规模降序重编号
    ordered = sorted(kept.items(), key=lambda kv: (-len(kv[1]), min(kv[1])))
    remap = {lab: idx for idx, (lab, _m) in enumerate(ordered)}
    final = {u: remap[lab] for u in active if (lab := label[u]) in remap}

    dropped_nodes = [u for mem in dropped.values() for u in mem]

    # 模块度不是 LPA 的优化目标，但为了与 Louvain 横向对照，
    # 用同一公式在最终划分上计算一次 Q，并明确标注其含义。
    # 注意：final 只含达到 min_community_size 的社区；未归属节点与孤立节点
    # 需各自单列，否则 _modularity_of 会因缺 key 而失败。
    full_partition = dict(final)
    offset = (max(final.values()) + 1) if final else 0
    for i, u in enumerate(sorted(dropped_nodes)):
        full_partition[u] = offset + i
    for i, u in enumerate(isolated):
        full_partition[u] = offset + len(dropped_nodes) + i
    q = _modularity_of(adj, full_partition)

    return {
        'community': final,
        'modularity': round(q, 10),
        'modularity_note': ('模块度不是 LPA 的优化目标，此值仅为与其它算法'
                            '横向对照而在最终划分上事后再算'),
        'iterations': iterations,
        'n_communities': len(ordered),
        'converged': converged,
        'params': p,
        'unassigned': sorted(dropped_nodes),
        'unassigned_reason': ('社区规模 < min_community_size(%d)，'
                              '不并入任何社区、如实列出' % min_size),
        'isolated_nodes': isolated,
        'n_isolated': len(isolated),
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
import lpa_tool as ALGO                                     # noqa: E402
import config                                               # noqa: E402
from common import AnalysisError                            # noqa: E402

METHOD = 'lpa'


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
                                     params=proj_params, quiet=quiet)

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
    ap = argparse.ArgumentParser(description='标签传播社区发现工具（独立运行 / 子进程协议）')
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
