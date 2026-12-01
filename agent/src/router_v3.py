#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
迭代三意图路由与计划构建（成员B，任务书 §3.2 / 接口规范 §5§6）

与迭代二 router.py 的关系：
  · **不改动** router.py（迭代二三类任务的路由保持原样）；
  · 本模块只处理迭代三的四个类别：graph_build / recommendation /
    graph_mining / link_analysis。

意图识别策略（团队已决定：语言理解交大模型）：
  1. 有 LLM -> 调 llm.classify_v3_category()，由模型判定类别；
  2. 无 LLM 或模型判定失败 -> 按 URL 权威类别继续，**不做关键词猜测**
     （避免"看起来在工作"的假路由），notes 如实说明未做意图校验；
  3. URL 与模型判定冲突 -> 返回引导，让调用方改用正确路径。

四类意图的关键区分（供 Prompt 与文档共同使用）：
  · graph_build   构建知识图谱 / 查图谱状态（User-Movie-Genre 三元组）
  · recommendation 给某个用户推荐电影（输出排序 + 证据路径）
  · graph_mining   发现电影社区 / 群体结构（输出社区归属与摘要）
  · link_analysis  电影节点重要性排序 / 关联分析（输出分数与语义说明）
"""

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_TOOLS_DIR = os.path.join(os.path.dirname(_HERE), 'tools')
for _p in (_HERE, _TOOLS_DIR, os.path.join(_TOOLS_DIR, 'graph_mining')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import config                                               # noqa: E402
import llm                                                  # noqa: E402
import registry                                             # noqa: E402
from errors import (GRAPH_NOT_READY, INVALID_REQUEST,       # noqa: E402
                    VERSION_MISMATCH, INVALID_PARAMETER,
                    MODEL_NOT_FOUND)

#: URL 段 -> 内部类别名
URL_CATEGORY_V3 = {
    'graph-mining': 'graph_mining',
    'link-analysis': 'link_analysis',
    'recommendation': 'recommendation',
    'knowledge-graphs': 'graph_build',
}

#: 需要图谱前置检查的三类（graph_build 本身不检查）
ANALYSIS_CATEGORIES_V3 = ('recommendation', 'graph_mining', 'link_analysis')

#: 各类别允许的请求字段（其余字段一律忽略并在 notes 记录，不静默吞掉语义）
COMMON_FIELDS = ('query', 'prompt', 'graph_version', 'algorithm',
                 'parameters', 'data_version')
CATEGORY_FIELDS = {
    'graph_mining': COMMON_FIELDS + ('target_movie_id', 'target_community_id',
                                     'scope', 'projection_version',
                                     'projection_parameters'),
    'link_analysis': COMMON_FIELDS + ('target_movie_id', 'target_user_id',
                                      'topic', 'top_k', 'projection_version',
                                      'projection_parameters'),
    'recommendation': COMMON_FIELDS + ('user_id', 'top_k',
                                       'exclude_movie_ids'),
    'graph_build': COMMON_FIELDS + ('dataset_version',
                                    'iteration2_artifact_versions',
                                    'train_cutoff', 'rule_version'),
}


def _note(notes, text):
    notes.append(text)


def plan_graph_mining(payload, acfg, notes):
    """图挖掘计划：算法解析 + 参数按算法裁剪 + 目标校验。"""
    impl = registry.algorithm_names('graph_mining', acfg)
    if not impl:
        raise AnalysisError(MODEL_NOT_FOUND,
                            '图挖掘类别尚无已登记算法；已注册工具: %s'
                            % (registry.implemented_tools(acfg) or '无'))

    raw = payload.get('algorithm')
    if isinstance(raw, str) and raw.strip():
        algo = raw.strip().lower().replace('-', '').replace('_', '')
        by_norm = {a.replace('-', '').replace('_', ''): a for a in impl}
        if algo not in by_norm:
            raise AnalysisError(
                MODEL_NOT_FOUND,
                '算法 %r 在 graph_mining 下未登记；可用: %s' % (raw, impl),
                {'category': 'graph_mining', 'registered': impl})
        algorithms = [by_norm[algo]]
    else:
        algorithms = list(impl)          # 未指定 -> 全跑做对照（登记顺序）
        _note(notes, '未指定算法，按登记顺序执行 %s 做对照' % algorithms)

    # 参数按算法裁剪：属于某算法的参数只传给该算法
    params = payload.get('parameters') or {}
    if not isinstance(params, dict):
        raise AnalysisError(INVALID_PARAMETER, 'parameters 必须是对象')
    pba = {}
    for a in algorithms:
        pba[a] = dict(params)
    if len(algorithms) > 1 and params:
        # 双算法时按各自白名单过滤；不属于任何算法 -> 提示但不静默丢弃
        from clustering.schemas import validate_parameters as _vp
        kept_any = False
        for a in algorithms:
            try:
                pba[a] = _vp(a, params, acfg['allowed_parameters'])
                kept_any = True
            except Exception:
                pba[a] = {}
        if not kept_any:
            _note(notes, '提供的参数不属于任何已登记算法，已忽略: %s'
                  % sorted(params))
        else:
            _note(notes, '参数已按算法裁剪：%s'
                  % {a: sorted(pba[a]) for a in algorithms})

    # 目标校验：target_movie_id / target_community_id 只允许整数或 null
    for f in ('target_movie_id', 'target_community_id'):
        v = payload.get(f)
        if v is not None and not isinstance(v, int):
            try:
                int(v)
            except (TypeError, ValueError):
                raise AnalysisError(INVALID_PARAMETER,
                                    '%s 必须是整数或 null，收到 %r' % (f, v))

    # 图谱版本在**创建任务时**就校验（不等到执行），
    # 与迭代二"版本不符在创建时拒绝、不落僵尸任务"的口径一致。
    registered_gv = (acfg.get('graph') or {}).get('graph_version')
    req_gv = payload.get('graph_version')
    if req_gv is not None:
        if not isinstance(req_gv, str) or not req_gv.strip():
            raise AnalysisError(INVALID_PARAMETER,
                                'graph_version 必须是非空字符串，收到 %r' % (req_gv,))
        if registered_gv and req_gv.strip() != registered_gv:
            raise AnalysisError(
                VERSION_MISMATCH,
                '图谱版本 %r 与登记值 %r 不一致；图挖掘必须使用同一图谱版本'
                % (req_gv.strip(), registered_gv),
                {'requested': req_gv.strip(), 'registered': registered_gv})

    scope = payload.get('scope') or 'all_movies'
    if scope != 'all_movies':
        raise AnalysisError(INVALID_PARAMETER,
                            'scope 目前只支持 all_movies，收到 %r' % (scope,),
                            {'allowed': ['all_movies']})

    return {
        'task_type': 'graph_mining',
        'algorithms': algorithms,
        'parameters_by_algorithm': pba,
        'target_movie_id': payload.get('target_movie_id'),
        'target_community_id': payload.get('target_community_id'),
        'scope': scope,
        'graph_version': payload.get('graph_version') or registered_gv,
        'projection_version': payload.get('projection_version'),
        'projection_parameters': payload.get('projection_parameters') or {},
        'data_version': payload.get('data_version') or acfg['input']['data_version'],
    }


#: 链接分析的三种种子（三选一，且 random_walk 必须有且只有一个）
LINK_SEED_FIELDS = ('target_movie_id', 'target_user_id', 'topic')


def _int_field(payload, field):
    v = payload.get(field)
    if v is None:
        return None
    if isinstance(v, bool):
        raise AnalysisError(INVALID_PARAMETER, '%s 必须是整数' % field, {'field': field})
    try:
        return int(v)
    except (TypeError, ValueError):
        raise AnalysisError(INVALID_PARAMETER,
                            '%s 必须是整数，收到 %r' % (field, v), {'field': field})


def plan_link_analysis(payload, acfg, notes):
    """链接分析计划（成员C）：算法解析 + 目标校验 + 参数白名单。

    与图挖掘的差异：链接分析有"目标"（目标电影 / 目标用户 / 主题），
    random_walk 必须恰好一个种子；pagerank 是全局视图，允许没有目标。
    参数白名单以工具侧 `link_analysis.la_core` 为唯一真源（含枚举与布尔），
    与登记在 analysis.json 的数值区间保持一致。
    """
    impl = registry.algorithm_names('link_analysis', acfg)
    if not impl:
        raise AnalysisError(
            'ALGORITHM_NOT_READY',
            '类别 link_analysis 尚无已登记算法（负责人：成员C）；'
            '已注册工具: %s' % (registry.implemented_tools(acfg) or '无'))

    raw = payload.get('algorithm')
    if isinstance(raw, str) and raw.strip():
        algo = raw.strip().lower().replace('-', '').replace('_', '')
        by_norm = {a.replace('-', '').replace('_', ''): a for a in impl}
        if algo not in by_norm:
            raise AnalysisError(
                MODEL_NOT_FOUND,
                '算法 %r 在 link_analysis 下未登记；可用: %s' % (raw, impl),
                {'category': 'link_analysis', 'registered': impl})
        algorithms = [by_norm[algo]]
    else:
        algorithms = list(impl)
        _note(notes, '未指定算法，按登记顺序执行 %s 做对照' % algorithms)

    from link_analysis import la_core as _la      # 工具侧参数真源

    params = payload.get('parameters') or {}
    if not isinstance(params, dict):
        raise AnalysisError(INVALID_PARAMETER, 'parameters 必须是对象')

    top_k = payload.get('top_k')
    if top_k is not None:
        if isinstance(top_k, bool) or not isinstance(top_k, int) or not 1 <= top_k <= 100:
            raise AnalysisError(INVALID_PARAMETER,
                                'top_k 必须是 1..100 的整数，收到 %r' % (top_k,),
                                {'field': 'top_k'})
        params = dict(params, top_k=top_k)

    pba = {}
    if len(algorithms) == 1:
        pba[algorithms[0]] = _la.validate_params(algorithms[0], params)
    else:
        # 双算法对照：参数按各自白名单裁剪，两边都不认的参数如实记 note
        unknown = set(params)
        for a in algorithms:
            names = _la.allowed_param_names(a)
            sub = {k: v for k, v in params.items() if k in names}
            unknown -= set(sub)
            pba[a] = _la.validate_params(a, sub)
        if unknown:
            _note(notes, '以下参数不属于任何已登记链接分析算法，已忽略: %s'
                  % sorted(unknown))
        _note(notes, '参数已按算法裁剪：%s'
              % {a: sorted(pba[a]) for a in algorithms})

    # 目标：三选一
    seed_fields = [f for f in LINK_SEED_FIELDS if payload.get(f) is not None]
    if len(seed_fields) > 1:
        raise AnalysisError(
            INVALID_REQUEST,
            '一次请求只能指定一个目标（%s 中选一），收到 %s'
            % ('/'.join(LINK_SEED_FIELDS), seed_fields),
            {'fields': seed_fields})
    if 'random_walk' in algorithms and not seed_fields:
        raise AnalysisError(
            INVALID_REQUEST,
            'random_walk（含主题敏感形式）必须指定目标：target_movie_id / '
            'target_user_id / topic 三选一；只想看全局排名请用 pagerank',
            {'required': list(LINK_SEED_FIELDS)})

    targets = {
        'target_movie_id': _int_field(payload, 'target_movie_id'),
        'target_user_id': _int_field(payload, 'target_user_id'),
        'topic': None,
    }
    if payload.get('topic') is not None:
        topic = payload.get('topic')
        if not isinstance(topic, str) or not topic.strip():
            raise AnalysisError(INVALID_PARAMETER,
                                'topic 必须是非空字符串，例如 "Action"')
        targets['topic'] = topic.strip()

    # 版本：与图挖掘同口径，建任务时就拒绝不一致的图谱版本
    registered_gv = (acfg.get('graph') or {}).get('graph_version')
    req_gv = payload.get('graph_version')
    if req_gv is not None:
        if not isinstance(req_gv, str) or not req_gv.strip():
            raise AnalysisError(INVALID_PARAMETER,
                                'graph_version 必须是非空字符串，收到 %r' % (req_gv,))
        if registered_gv and req_gv.strip() != registered_gv:
            raise AnalysisError(
                VERSION_MISMATCH,
                '图谱版本 %r 与登记值 %r 不一致；链接分析必须使用同一图谱版本'
                % (req_gv.strip(), registered_gv),
                {'requested': req_gv.strip(), 'registered': registered_gv})

    return {
        'task_type': 'link_analysis',
        'algorithms': algorithms,
        'parameters_by_algorithm': pba,
        'target_movie_id': targets['target_movie_id'],
        'target_user_id': targets['target_user_id'],
        'topic': targets['topic'],
        # 目标摘要（任务级结果里原样带出，前端"链接分析"区直接显示
        # "目标：电影 1 / 主题 Action"，不用再回头解析请求体）
        'target': {k: v for k, v in targets.items() if v is not None} or None,
        # 未显式指定时写上登记版本：graph_state 与结果信封都按这个值核对，
        # 避免任务级结果出现 graph_version=null
        'graph_version': payload.get('graph_version') or registered_gv,
        'projection_version': payload.get('projection_version'),
        'projection_parameters': payload.get('projection_parameters') or {},
        'profile_version': acfg.get('profile_version'),
        'data_version': payload.get('data_version') or acfg['input']['data_version'],
    }


def plan_recommendation(payload, acfg, notes):
    """推荐计划（成员B）：算法解析 + 用户/数量校验（任务书 §3.3 前置检查）。

    与图挖掘/链接分析的差异：推荐一定作用于"某个用户"，user_id 是必填项；
    目标存在与否、历史是否充足要拿到图之后才能判断（交给工具），
    这里只做**协议级**校验，失败在创建任务时就暴露，不落僵尸任务。
    """
    impl = registry.algorithm_names('recommendation', acfg)
    if not impl:
        raise AnalysisError(MODEL_NOT_FOUND,
                            '推荐类别尚无已登记算法；已注册工具: %s'
                            % (registry.implemented_tools(acfg) or '无'))

    raw = payload.get('algorithm')
    if isinstance(raw, str) and raw.strip():
        # 登记名本身可能带下划线（wide_deep / kgat），所以先按原文精确匹配，
        # 再退化为"忽略大小写与 -/_ 差异"的宽松匹配。若只做归一化，
        # wide_deep 会变成 widedeep 反而匹配不上（2026-12-01 实测）。
        came = raw.strip().lower()
        algo = None
        if came in impl:
            algo = came
        else:
            squeezed = came.replace('-', '').replace('_', '')
            for name in impl:
                if name.replace('-', '').replace('_', '') == squeezed:
                    algo = name
                    break
        if algo is None:
            raise AnalysisError(
                MODEL_NOT_FOUND,
                '算法 %r 在 recommendation 下未登记；可用: %s' % (raw, impl),
                {'category': 'recommendation', 'registered': impl})
        algorithms = [algo]
    else:
        algorithms = list(impl)
        _note(notes, '未指定算法，按登记顺序执行 %s 做对照' % algorithms)

    # user_id：推荐必须指定目标用户
    raw_uid = payload.get('user_id')
    if isinstance(raw_uid, bool) or raw_uid is None:
        raise AnalysisError(INVALID_PARAMETER,
                            'recommendation 必须提供整数 user_id，收到 %r'
                            % (raw_uid,), {'field': 'user_id'})
    try:
        user_id = int(raw_uid)
    except (TypeError, ValueError):
        raise AnalysisError(INVALID_PARAMETER,
                            'user_id 必须是整数，收到 %r' % (raw_uid,),
                            {'field': 'user_id'})

    top_k = payload.get('top_k', 10)
    if isinstance(top_k, bool) or not isinstance(top_k, int):
        raise AnalysisError(INVALID_PARAMETER, 'top_k 必须是整数')
    if not 1 <= top_k <= 100:
        raise AnalysisError(INVALID_PARAMETER, 'top_k 必须在 [1, 100] 范围内')

    excludes = payload.get('exclude_movie_ids')
    if excludes is None:
        excludes = []
    if not isinstance(excludes, list) or any(
            isinstance(x, bool) or not isinstance(x, int) for x in excludes):
        raise AnalysisError(INVALID_PARAMETER,
                            'exclude_movie_ids 必须是整数数组')

    params = payload.get('parameters') or {}
    if not isinstance(params, dict):
        raise AnalysisError(INVALID_PARAMETER, 'parameters 必须是对象')
    pba = {a: dict(params) for a in algorithms}
    if len(algorithms) > 1 and params:
        from clustering.schemas import validate_parameters as _vp
        kept_any = False
        for a in algorithms:
            try:
                pba[a] = _vp(a, params, acfg['allowed_parameters'])
                kept_any = True
            except Exception:
                pba[a] = {}
        if kept_any:
            _note(notes, '参数已按算法裁剪：%s'
                  % {a: sorted(pba[a]) for a in algorithms})

    return {
        'task_type': 'recommendation',
        'algorithms': algorithms,
        'parameters_by_algorithm': pba,
        'user_id': user_id,
        'top_k': top_k,
        'exclude_movie_ids': excludes,
        # 未显式指定时写上登记版本：graph_state 与结果信封都按这个值核对，
        # 避免任务级结果出现 graph_version=null（与链接分析同口径）
        'graph_version': (payload.get('graph_version')
                          or (acfg.get('graph') or {}).get('graph_version')),
        'profile_version': acfg.get('profile_version'),
        'data_version': payload.get('data_version') or acfg['input']['data_version'],
    }


def plan_not_implemented(category, acfg, notes):
    """推荐 / 链接分析 / 图谱构建：工具尚未交付时的诚实响应。"""
    impl = registry.algorithm_names(category, acfg)
    if impl:
        _note(notes, '该类别已登记算法 %s，但执行器接入待完成' % impl)
        return {
            'task_type': category,
            'algorithms': impl,
            'graph_version': None,
            'data_version': acfg['input']['data_version'],
            '_pending': True,
        }
    raise AnalysisError(
        'ALGORITHM_NOT_READY',
        '类别 %s 的算法工具尚未交付（负责人：%s）。'
        '这不是系统故障，而是该模块尚未实现；已注册工具: %s'
        % (category,
           {'recommendation': '成员A',
            'link_analysis': '成员C',
            'graph_build': '成员A'}[category],
           registry.implemented_tools(acfg) or '无'),
        {'category': category, 'registered': registry.implemented_tools(acfg)})


def route(url_category, payload):
    """
    迭代三路由入口。返回 plan dict；协议级问题抛 AnalysisError。

    plan 通用字段：task_type / algorithms / parameters_by_algorithm /
                   graph_version / data_version / notes
    """
    if url_category not in URL_CATEGORY_V3:
        raise AnalysisError(INVALID_REQUEST,
                            '未知迭代三类别: %s（可选: %s）'
                            % (url_category, sorted(URL_CATEGORY_V3)))
    category = URL_CATEGORY_V3[url_category]
    if not isinstance(payload, dict):
        raise AnalysisError(INVALID_REQUEST, '请求体必须是 JSON 对象')

    # 前端表单把"未填写"提交成空字符串（graph_version=''、topic=''、
    # target_movie_id=''）：统一收敛为 None，避免空串被当成有效值。
    payload = {k: (None if isinstance(v, str) and not v.strip() else v)
               for k, v in payload.items()}

    acfg = config.load_analysis()
    rcfg = config.load_rules()
    notes = []

    text = payload.get('query') or payload.get('prompt') or ''
    if not isinstance(text, str) or len(text) > 2000:
        raise AnalysisError(INVALID_REQUEST,
                            'query 必须是不超过 2000 字符的字符串')

    # ---- 0) 意图一致性（大模型判定；不可用则按 URL 继续，不猜）----
    verdict = llm.classify_v3_category(text) if text.strip() else None
    if verdict is None:
        if text.strip() and llm.enabled():
            _note(notes, '大模型未能判定 query 归属的迭代三类别，'
                         '已按 URL 指定的 %s 执行，未做意图一致性校验。' % category)
    else:
        det = verdict.get('categories') or []
        if det and category not in det:
            target = det[0]
            slug = {v: k for k, v in URL_CATEGORY_V3.items()}[target]
            raise AnalysisError(
                INVALID_REQUEST,
                '查询内容属于 %s 类别，请在 /api/analysis/%s/tasks 提交'
                % (target, slug))
        if len(det) > 1:
            raise AnalysisError(
                INVALID_REQUEST,
                '查询同时涉及多个迭代三类别（%s），一次任务只做一个类别，'
                '请拆分提交' % '、'.join(det))

    # ---- 1) 数据版本校验（沿用迭代二口径）----
    dv = payload.get('data_version')
    if dv is None:
        dv = acfg['input']['data_version']
    elif dv != acfg['input']['data_version']:
        raise AnalysisError(
            VERSION_MISMATCH,
            '数据版本 %r 与登记值 %r 不一致' % (dv, acfg['input']['data_version']),
            {'registered': acfg['input']['data_version']})

    # ---- 1b) 图谱版本校验（迭代三三类任务统一生效）----
    # 这段原本在 plan_graph_mining / plan_link_analysis 里各写一份，
    # 推荐分支没有，导致推荐传入任意 graph_version 都能通过创建。
    # 迭代三的共同前提是"三类任务必须使用同一图谱版本"，
    # 因此校验放在分派之前，不在每个分支里重复。
    if category in ANALYSIS_CATEGORIES_V3:
        registered_gv = (acfg.get('graph') or {}).get('graph_version')
        req_gv = payload.get('graph_version')
        if req_gv is not None:
            if not isinstance(req_gv, str) or not req_gv.strip():
                raise AnalysisError(
                    INVALID_PARAMETER,
                    'graph_version 必须是非空字符串，收到 %r' % (req_gv,))
            if registered_gv and req_gv.strip() != registered_gv:
                raise AnalysisError(
                    VERSION_MISMATCH,
                    '图谱版本 %r 与登记值 %r 不一致；迭代三三类任务必须'
                    '使用同一图谱版本' % (req_gv.strip(), registered_gv),
                    {'requested': req_gv.strip(), 'registered': registered_gv})

    # ---- 2) 分派 ----
    if category == 'graph_mining':
        plan = plan_graph_mining(payload, acfg, notes)
    elif category == 'link_analysis':
        plan = plan_link_analysis(payload, acfg, notes)
    elif category == 'recommendation':
        plan = plan_recommendation(payload, acfg, notes)
    else:
        plan = plan_not_implemented(category, acfg, notes)

    plan['notes'] = notes
    plan.setdefault('data_version', dv)
    return plan


# AnalysisError 在 plan_graph_mining 中被引用，需在本模块可见
from common import AnalysisError                            # noqa: E402
