#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
社区发现算法二：模块度约束标签传播（Modularity-constrained LPA）

算法类别：基于节点邻域共识的社区发现（Graph Mining 经典方法）
出处：Barber & Clark, "Detecting network communities by propagating labels
      under constraints", Phys. Rev. E 80, 026130, 2009；
      原始 LPA：Raghavan, Albert & Kumara, Phys. Rev. E 76, 2007；
      **课程 Graph Mining PPT 未登记该算法，页码：无**（按项目纪律，不声称"来自课程 PPT"）

为什么不是"教科书版"经典 LPA：
  经典 LPA 每个节点只按"邻居标签的权重和最大"投票，没有目标函数。
  在本项目的电影协评投影上（3,443 节点 / 188 万边，平均度 1,094，
  密度 0.318），这种局部多数投票会迅速把所有节点染成同一个标签：
  实测最终只剩 1 个社区（覆盖全部 3,123 个有边节点），模块度 Q=0，
  相当于没有做社区发现（见 reports/iteration3 实验记录）。
  因此本工具采用 Barber & Clark 的**模块度约束**版本：节点只移动到
  "使模块度 Q 严格增大"的邻居标签，既保留 LPA 的局部、近线性机理，
  又让结果有可检验的优化目标。该口径与 Louvain 的 Q 同式（resolution 可调），
  两种算法的结果因此可以横向比较。

实现要点（纯标准库）：
  1. 每节点以自身 id 为初始标签，维护各社区的总度 tot；
  2. 按固定顺序（id 升序，**确定性**）逐节点计算候选标签的模块度增量
       ΔQ = (k_i,c' - k_i,c)/m
            - γ[((tot_c'+k_i)^2 - tot_c'^2) + ((tot_c-k_i)^2 - tot_c^2)]/(4m^2)
     只在 ΔQ > 1e-15 的候选中取最大者；平手取标签值较小者；
  3. 一轮内没有任何移动即收敛；达 max_iter 亦停止并如实标注未收敛；
  4. resolution(γ)=1.0 为标准模块度；γ>1 偏向更多更小的社区，
     γ<1 偏向更少更大的社区（与 Louvain resolution 同义）。

注意：经典 LPA 通常异步随机顺序更新。本实现改为**确定性顺序**，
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
ALGORITHM_NAME = 'Modularity-constrained Label Propagation（模块度约束标签传播，确定性序）'
ALGORITHM_SOURCE = ('Barber & Clark 2009, Phys. Rev. E 80, 026130'
                    '（模块度约束的标签传播）；原始 LPA：Raghavan, Albert & '
                    'Kumara 2007, Phys. Rev. E 76；课程 PPT 页码：无')
VARIANT = 'modularity-constrained LPA (Barber & Clark 2009)'

DEFAULT_PARAMS = {
    'max_iter': 50,
    'min_community_size': 2,
    'resolution': 1.0,
}

ALLOWED_PARAMS = {
    'max_iter': [1, 500],
    'min_community_size': [1, 100],
    'resolution': [0.1, 10.0],
}

LIMITATIONS = [
    '模块度约束 LPA 仍是局部最优：每个节点只接受使 ΔQ 严格增大的移动，'
    '不保证找到全局最大模块度的划分；Q 与 Louvain 可比但不代表"最优"。',
    '结果依赖更新顺序；本实现固定 id 升序以换取可复现，'
    '因此不会出现经典随机 LPA 的「每次结果不同」现象。',
    '经典（无约束）LPA 在本数据上会退化为单个巨型社区（实测 1 个社区、Q=0），'
    '故采用 Barber & Clark 的模块度约束版本；这是有意的算法口径选择，'
    '不是把 LPA 偷换成 Louvain——移动仍是单节点局部更新，不做社区折叠。',
    'resolution>1 会得到更多、更小的社区，resolution<1 会得到更少、更大的社区；'
    '默认 1.0 与 Louvain 的 Q 口径一致。',
    'min_community_size 过滤出的「小社区」会被归入未归属名单，如实统计不隐藏。',
    '社区归属描述「该投影 + 该算法」下的结构分组，不代表电影的真实类别。',
]


def validate_params(params):
    """参数白名单校验：未登记参数或越界 -> INVALID_PARAMETER（不静默忽略）。"""
    out = {}
    for k, v in (params or {}).items():
        if k not in ALLOWED_PARAMS:
            raise AnalysisError(G.INVALID_PARAMETER,
                                'lpa 不支持参数 %r；允许: %s'
                                % (k, sorted(ALLOWED_PARAMS)),
                                {'allowed': sorted(ALLOWED_PARAMS)})
        lo, hi = ALLOWED_PARAMS[k]
        if k == 'resolution':
            if not isinstance(v, (int, float)) or isinstance(v, bool):
                raise AnalysisError(G.INVALID_PARAMETER,
                                    '参数 %s=%r 必须是 [%s, %s] 内的数值'
                                    % (k, v, lo, hi),
                                    {'allowed': ALLOWED_PARAMS})
            v = float(v)
        else:
            if not isinstance(v, int) or isinstance(v, bool):
                raise AnalysisError(G.INVALID_PARAMETER,
                                    '参数 %s=%r 必须是 [%s, %s] 内的整数'
                                    % (k, v, lo, hi),
                                    {'allowed': ALLOWED_PARAMS})
        if not (lo <= v <= hi):
            raise AnalysisError(G.INVALID_PARAMETER,
                                '参数 %s=%r 超出允许范围 [%s, %s]'
                                % (k, v, lo, hi),
                                {'allowed': ALLOWED_PARAMS})
        out[k] = v
    return out


def _modularity_of(adj, community):
    """
    在给定划分上计算加权无向图模块度（与 louvain_tool 同一公式）。

    本实现（resolution=1.0）正是用该式的增量做移动判据，因此这里既是
    横向对照口径，也是算法自身的目标函数；resolution != 1.0 时该值
    仍按标准 Q 计算，便于跨参数对比（此时它不是算法优化的精确目标）。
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
    在投影上运行模块度约束标签传播。

    返回 {'community': {movie: cid}, 'iterations': [...], 'n_communities': int,
          'converged': bool, 'params': {...}, 'modularity': float,
          'modularity_note': str, 'variant': str, 'resolution': float,
          'unassigned': [...], 'isolated_nodes': [...], ...}
    """
    p = dict(DEFAULT_PARAMS)
    p.update(validate_params(params))
    max_iter = int(p['max_iter'])
    min_size = int(p['min_community_size'])
    gamma = float(p['resolution'])

    adj = proj['adjacency']
    if not adj:
        raise AnalysisError(G.EMPTY_PROJECTION, '投影为空，无法进行社区发现')

    # 只让有边的节点参与（孤立节点不参与，如实记录）
    active = sorted(u for u, nb in adj.items() if nb)
    if not active:
        raise AnalysisError(G.EMPTY_PROJECTION,
                            '投影中所有节点均为孤立节点，无法进行社区发现',
                            {'isolated_count': len(adj)})

    deg = {u: float(sum(nb.values())) for u, nb in adj.items()}
    two_m = sum(deg.values())
    if two_m <= 0:
        raise AnalysisError(G.EMPTY_PROJECTION,
                            '投影总权重为 0，无法进行社区发现')
    m = two_m / 2.0

    label = {u: u for u in adj}
    tot = dict(deg)                          # 社区总度；初始每节点一社区
    order = list(active)
    iterations = []
    converged = False

    for it in range(1, max_iter + 1):
        moved = 0
        for u in order:
            cu = label[u]
            ku = deg[u]
            # 邻居标签权重和（候选社区）
            weight_by_label = {}
            for v, w in adj[u].items():
                lv = label[v]
                weight_by_label[lv] = weight_by_label.get(lv, 0.0) + w
            if not weight_by_label:
                continue
            k_cu = weight_by_label.get(cu, 0.0)
            best_lab, best_dq = cu, 0.0
            tot_cu = tot.get(cu, 0.0)
            # 升序遍历候选标签：严格更优才替换，平手保留较小标签，保证确定性
            for lab in sorted(weight_by_label):
                if lab == cu:
                    continue
                ku_c = weight_by_label[lab]
                tot_lab = tot.get(lab, 0.0)
                dq = ((ku_c - k_cu) / m
                      - gamma * (((tot_lab + ku) ** 2 - tot_lab ** 2)
                                 + ((tot_cu - ku) ** 2 - tot_cu ** 2))
                      / (4.0 * m * m))
                if dq > best_dq + 1e-15:
                    best_dq, best_lab = dq, lab
            if best_lab != cu:
                tot[cu] = tot_cu - ku
                tot[best_lab] = tot.get(best_lab, 0.0) + ku
                label[u] = best_lab
                moved += 1
        n_comm = len({label[u] for u in active})
        iterations.append({'iteration': it, 'changed': moved,
                           'n_communities': n_comm})
        if moved == 0:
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

    # 用同一公式在最终划分上算 Q（含未归属/孤立节点，避免缺 key）。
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
        'modularity_note': ('本实现以模块度增量为移动判据（resolution=%g），'
                            'modularity 即算法直接优化的量，可与 Louvain 的 Q '
                            '横向比较；该值为局部最优，不保证全局最大' % gamma),
        'variant': VARIANT,
        'objective': 'modularity delta, resolution=%g' % gamma,
        'resolution': gamma,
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
    if raw.get('isolated_nodes'):
        metrics['isolated_count'] = len(raw['isolated_nodes'])
        metrics['isolated_note'] = (
            '度为 0 的电影不参与标签传播，未归入任何社区；'
            '已在 projection_stats.isolated_sample 中列出')
    if raw.get('unassigned'):
        metrics['unassigned_count'] = len(raw['unassigned'])
        metrics['unassigned_reason'] = raw.get('unassigned_reason')
    if raw.get('variant'):
        metrics['variant'] = raw['variant']
        metrics['resolution'] = raw.get('resolution')
        metrics['objective'] = raw.get('objective')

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
    ap = argparse.ArgumentParser(description='模块度约束标签传播社区发现工具（独立运行 / 子进程协议）')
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
