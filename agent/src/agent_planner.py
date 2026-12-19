#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
大模型工具调用规划器（Agent 识别用户输入 → 发起 tool_calls）

流程：
  1. 读取 URL 类别对应的已登记工具（agent/config/analysis.json 单一真源）；
  2. 调 llm.chat_with_tools()，把用户自然语言 + 请求结构化字段交给模型；
  3. 校验模型返回的 tool_calls（白名单、参数 JSON Schema、必填字段）；
  4. 把每个 tool_call 转成 router/router_v3 的确定性请求，复用其版本、
     用户、参数、图谱版本校验；多个 tool_calls 合并为一个任务计划；
  5. 结果仍交给现有 scheduler / analysis_runner 子进程执行，数值不被改写。

未配置大模型或模型调用失败时直接返回 LLM_UNAVAILABLE，不自动回退确定性路由。
"""

import json
import os
import sys

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)
_TOOLS_DIR = os.path.join(os.path.dirname(_SRC_DIR), 'tools')
for _p in (_TOOLS_DIR, os.path.join(_TOOLS_DIR, 'clustering')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import config                       # noqa: E402
import llm                          # noqa: E402
import registry                     # noqa: E402
import router                       # noqa: E402
import router_v3                    # noqa: E402
import tool_catalog                 # noqa: E402
from common import (AnalysisError, MODEL_NOT_FOUND,    # noqa: E402
                    LLM_UNAVAILABLE, INVALID_REQUEST,
                    INVALID_TOOL_CALL, VERSION_MISMATCH,
                    INVALID_PARAMETER)

PROMPT_DIR = os.path.join(os.path.dirname(_SRC_DIR), 'config', 'prompts')

V2_SLUGS = ('clustering', 'classification', 'dimensionality-reduction')
V3_SLUGS = ('graph-mining', 'link-analysis', 'recommendation')
ALL_SLUGS = V2_SLUGS + V3_SLUGS

CATEGORY_POLICY = {
    'clustering': (
        '必须提供 user_ids（从用户输入/结构化字段提取，不得编造）。'
        '用户明确指定 kmeans / k-means / k均值 时只调用 clustering_kmeans；'
        '明确指定 dbscan / 密度聚类 时只调用 clustering_dbscan；'
        '未指定算法或要求算法对照时，同时调用 clustering_kmeans 与 clustering_dbscan，'
        '传相同 user_ids 与相同 data_version/profile_version。'),
    'classification': (
        '必须提供 user_id 与 movie_id（从用户输入/结构化字段提取，不得编造）。'
        '用户指定 gnb / 朴素贝叶斯 时只调用 classification_gnb；'
        '指定 cart / 决策树 时只调用 classification_cart；'
        '未指定算法或要求对照时，同时调用 classification_gnb 与 classification_cart。'),
    'dimensionality_reduction': (
        'user_ids 可选：用户给了具体用户就传 user_ids，否则省略以使用全部拟合画像用户。'
        '用户指定 pca / 主成分 时只调用 dimensionality_reduction_pca；'
        '指定 tsne / t-sne 时只调用 dimensionality_reduction_tsne；'
        '未指定算法或要求对照时，同时调用 dimensionality_reduction_pca 与 '
        'dimensionality_reduction_tsne。'),
    'graph_mining': (
        'scope 只能为 all_movies（或不传）。'
        '用户指定 louvain 时只调用 graph_mining_louvain；'
        '指定 lpa / 标签传播 时只调用 graph_mining_lpa；'
        '未指定算法或要求对照时，同时调用 graph_mining_louvain 与 graph_mining_lpa。'
        'graph_version 未在请求中给出时省略，让系统使用登记版本。'),
    'link_analysis': (
        'target_movie_id / target_user_id / topic 三选一，不得同时传多个，也不得编造。'
        'random_walk 必须且只能有一个种子，无法确定种子时不要调用 random_walk。'
        '用户写了具体算法时只调用对应工具：pagerank → link_analysis_pagerank，'
        'random_walk → link_analysis_random_walk；'
        '未指定算法且提供了种子时，可同时调用 pagerank 与 random_walk；'
        '未指定算法且没有种子时，只有用户明确要求 PageRank/全局排名时才调用 '
        'link_analysis_pagerank，否则不要调用工具并说明需要目标电影/用户/主题或指定 pagerank。'
        'top_k 可按用户请求传入。'),
    'recommendation': (
        '必须提供 user_id（从用户输入/结构化字段提取，不得编造）。'
        '用户指定 wide_deep / wide & deep 时只调用 recommendation_wide_deep；'
        '指定 kgat 时只调用 recommendation_kgat；'
        '未指定算法或要求对照时，同时调用 recommendation_wide_deep 与 '
        'recommendation_kgat。top_k 与 exclude_movie_ids 按用户请求传入（可选）。'),
}


def _load_prompt(category):
    with open(os.path.join(PROMPT_DIR, 'system_tool_plan.txt'),
              'r', encoding='utf-8') as f:
        text = f.read()
    return (text
            .replace('{{CATEGORY}}', category)
            .replace('{{CATEGORY_LABEL}}',
                     tool_catalog.CATEGORY_LABELS.get(category, category))
            .replace('{{CATEGORY_POLICY}}',
                     CATEGORY_POLICY.get(category, '')))


def _request_context(req):
    """去掉长文本/对话历史，只保留请求结构化字段给模型。"""
    out = {}
    for k, v in (req or {}).items():
        if k in ('query', 'prompt', 'history'):
            continue
        out[k] = v
    return out


def _build_messages(category, req):
    text = ''
    if isinstance(req, dict):
        text = req.get('query') or req.get('prompt') or ''
    if not isinstance(text, str):
        text = ''
    context = _request_context(req)
    user_text = (
        '【用户输入】\n%s\n\n'
        '【请求结构化字段（JSON；与用户表述冲突时以此为准）】\n%s'
        % (text.strip() or '（未提供自然语言，只有结构化字段）',
           json.dumps(context, ensure_ascii=False, indent=2, default=str)))
    return [
        {'role': 'system', 'content': _load_prompt(category)},
        {'role': 'user', 'content': user_text},
    ]


def _planner_error(code, message, details=None):
    raise AnalysisError(code, message, details or {})


def _parse_tool_calls(category, response, acfg):
    """校验并返回 [(tool_name, algorithm, args, raw_tool_call)]。"""
    tool_calls = response.get('tool_calls') or []
    if not tool_calls:
        content = (response.get('content') or '').strip()
        msg = '大模型未选择任何分析工具'
        if content:
            msg += '：' + content[:500]
        _planner_error(INVALID_REQUEST, msg,
                       {'model_content': content or None})
    allowed_tools = []
    for t in tool_catalog.openai_tools(category, acfg):
        allowed_tools.append(t['function']['name'])
    out = []
    seen = set()
    for idx, tc in enumerate(tool_calls):
        if not isinstance(tc, dict):
            _planner_error(INVALID_TOOL_CALL,
                           '模型返回的第 %d 个 tool_call 不是对象' % idx)
        if tc.get('parse_error'):
            _planner_error(INVALID_TOOL_CALL,
                           '模型返回的 tool_call 参数不是合法 JSON: %s'
                           % tc['parse_error'])
        name = tc.get('name')
        if not name:
            _planner_error(INVALID_TOOL_CALL,
                           '模型返回的第 %d 个 tool_call 缺少工具名' % idx)
        algo = tool_catalog.resolve_tool(category, name, acfg)
        if algo is None:
            _planner_error(INVALID_TOOL_CALL,
                           '模型调用了未注册或不属于类别 %s 的工具 %r；可用工具: %s'
                           % (category, name, allowed_tools),
                           {'tool': name, 'allowed': allowed_tools})
        if name in seen:
            _planner_error(INVALID_TOOL_CALL,
                           '模型重复调用同一工具 %r' % name,
                           {'tool': name})
        seen.add(name)
        args = tool_catalog.validate_tool_arguments(
            category, algo, tc.get('arguments'), acfg)
        out.append((name, algo, args, tc))
    return out


def _single_plan(slug, category, algo, args):
    payload = dict(args)
    # 工具名已经确定算法，这里显式写入让 router 精确走单算法链路
    payload['algorithm'] = algo
    if slug in V2_SLUGS:
        return router.build_plan(slug, payload, notes=[])
    return router_v3.build_plan(slug, payload, notes=[])


def _merge_plans(plans, tool_calls, category, response):
    if not plans:
        _planner_error(INVALID_REQUEST, '没有可执行的工具计划')
    first = plans[0]
    merged = dict(first)
    merged['algorithms'] = []
    merged['parameters_by_algorithm'] = {}
    skip = {'algorithms', 'parameters_by_algorithm', 'notes'}
    for p in plans:
        for k, v in p.items():
            if k in skip:
                continue
            if k not in merged:
                merged[k] = v
            elif merged[k] != v:
                _planner_error(
                    INVALID_TOOL_CALL,
                    '模型调用的多个工具在字段 %s 上不一致（%r vs %r），'
                    '一次任务只能针对同一目标/版本' % (k, merged[k], v),
                    {'field': k, 'values': [merged[k], v]})
        merged['algorithms'].extend(p.get('algorithms') or [])
        merged['parameters_by_algorithm'].update(
            p.get('parameters_by_algorithm') or {})

    planner_notes = [
        '大模型识别输入并调用工具：%s'
        % '、'.join(tc['name'] for tc in tool_calls),
    ]
    if len(merged['algorithms']) > 1:
        planner_notes.append('多算法对照执行：%s' % '、'.join(merged['algorithms']))
    content = (response.get('content') or '').strip()
    if content:
        planner_notes.append('模型说明：%s' % content[:300])

    if category in router.URL_CATEGORY.values():
        plan_notes = []
        for p in plans:
            n = p.get('notes')
            if isinstance(n, list):
                plan_notes.extend(str(x) for x in n if x)
            elif n:
                plan_notes.append(str(n))
        merged['notes'] = '；'.join(planner_notes + plan_notes)
    else:
        plan_notes = []
        for p in plans:
            n = p.get('notes')
            if isinstance(n, list):
                plan_notes.extend(str(x) for x in n if x)
            elif n:
                plan_notes.append(str(n))
        merged['notes'] = planner_notes + plan_notes

    merged['agent_trace'] = {
        'source': 'llm_tool_calls',
        'provider': response.get('provider'),
        'model': response.get('model'),
        'finish_reason': response.get('finish_reason'),
        'usage': response.get('usage'),
        'model_content': response.get('content'),
        'tool_calls': [
            {'id': tc.get('id'), 'name': tc['name'],
             'algorithm': tc['algorithm'], 'arguments': tc['arguments']}
            for tc in tool_calls
        ],
    }
    return merged


def plan_analysis(url_category, req):
    """
    把现有分析接口请求交给大模型：模型识别输入并通过 tool_calls 选择/调用工具。
    返回与 router.build_plan / router_v3.build_plan 同构的 plan dict。
    """
    if url_category not in ALL_SLUGS:
        _planner_error(INVALID_REQUEST,
                       '未知分析类别: %s（可选: %s）'
                       % (url_category, sorted(ALL_SLUGS)))
    if not isinstance(req, dict):
        _planner_error(INVALID_REQUEST, '请求体必须是 JSON 对象')
    text = req.get('query') or req.get('prompt') or ''
    if not isinstance(text, str) or len(text) > 2000:
        _planner_error(INVALID_REQUEST,
                       'query 必须是不超过 2000 字符的字符串')

    category = tool_catalog.URL_CATEGORY_ALL[url_category]
    acfg = config.load_analysis()
    tools = tool_catalog.openai_tools(category, acfg)
    if not tools:
        if url_category in V2_SLUGS:
            _planner_error(
                MODEL_NOT_FOUND,
                '类别 %s 尚无已登记算法；已注册工具: %s'
                % (category, registry.implemented_tools(acfg) or '无'),
                {'category': category})
        _planner_error(
            'ALGORITHM_NOT_READY',
            '类别 %s 尚无已登记算法；已注册工具: %s'
            % (category, registry.implemented_tools(acfg) or '无'),
            {'category': category})

    if not llm.enabled():
        diag = llm.diagnose()
        reason = diag.get('reason') if isinstance(diag, dict) else None
        _planner_error(
            LLM_UNAVAILABLE,
            '大模型未接入，无法识别输入并调用工具%s；请配置 ML_LLM_* 后重试'
            % (('（%s）' % reason) if reason else ''),
            {'reason': reason})

    messages = _build_messages(category, req)
    response = llm.chat_with_tools(messages, tools, max_tokens=2048)
    if not response:
        _planner_error(
            LLM_UNAVAILABLE,
            '大模型调用失败，无法识别输入并调用工具（详见 Agent 日志 [agent.llm]）',
            {'provider': (llm.display_name() or {}).get('provider')})

    parsed = _parse_tool_calls(category, response, acfg)
    plans = []
    tool_meta = []
    for name, algo, args, tc in parsed:
        plan = _single_plan(url_category, category, algo, args)
        plans.append(plan)
        tool_meta.append({
            'id': tc.get('id'),
            'name': name,
            'algorithm': algo,
            'arguments': args,
        })
    merged = _merge_plans(plans, tool_meta, category, response)
    merged['routing_source'] = 'llm_tool_calls'
    return merged


# ---------------------------------------------------------------------------
# 统一自然语言入口：模型先识别任务类别，再调用对应工具
# ---------------------------------------------------------------------------

CLEANING_POLICY = (
    'data_cleaning（工具名 cleaning_pipeline）：数据质量评估与 Hadoop 清洗流水线。'
    'do_clean=true 表示需要完整流程（评估+清洗+清洗后评估对比）；'
    '用户只要求评估/检查质量、明确表示不清洗时 do_clean=false。'
    '用户提到的关注维度放入 focus_dimensions；未提及则省略；数据版本/规则版本未明确写出时省略。'
)


def _unified_prompt():
    with open(os.path.join(PROMPT_DIR, 'system_unified_plan.txt'),
              'r', encoding='utf-8') as f:
        text = f.read()
    policies = ['【cleaning / 数据清洗与质量评估】\n' + CLEANING_POLICY]
    for cat, policy in CATEGORY_POLICY.items():
        label = tool_catalog.CATEGORY_LABELS.get(cat, cat)
        policies.append('【%s / %s】\n%s' % (cat, label, policy))
    policies.append(
        '【迭代四 Harness 单类型工具（PCA / K-means）】\n'
        '工具 evaluate_pca_for_genre / evaluate_kmeans_for_genre 用于迭代四 '
        'PCA 专项/十类型批量、K-means 专项/十类型批量实验（按电影 genre 单类型评估，'
        '固定 profile-iter4-v1 / split-iter4-v1 / t1=974862386）。'
        '当用户输入明确要求使用这些工具，或描述 Action/十类型单类型 PCA/K-means 实验时，'
        '选择对应 evaluate_*_for_genre 工具（可一次或多次调用表达批量），不要选旧版 '
        'dimensionality_reduction_pca / clustering_kmeans 工具。'
        '只选迭代四工具时由后端按标准/PTC 执行模式进入 Harness 流程。')
    return text.replace('{{TOOL_POLICIES}}', '\n\n'.join(policies))


def _unified_messages(req):
    text = req.get('query') or req.get('prompt') or ''
    context = _request_context(req)
    user_text = (
        '【用户输入】\n%s\n\n'
        '【请求结构化字段（JSON；与用户表述冲突时以此为准）】\n%s'
        % (text.strip(), json.dumps(context, ensure_ascii=False,
                                    indent=2, default=str)))
    return [
        {'role': 'system', 'content': _unified_prompt()},
        {'role': 'user', 'content': user_text},
    ]


def _unified_unavailable():
    if not llm.enabled():
        diag = llm.diagnose()
        reason = diag.get('reason') if isinstance(diag, dict) else None
        _planner_error(
            LLM_UNAVAILABLE,
            '大模型未接入，无法识别输入并调用工具%s；请配置 ML_LLM_* 后重试'
            % (('（%s）' % reason) if reason else ''),
            {'reason': reason})


def _cleaning_plan(req, args, response, tc):
    rcfg = config.load_rules()
    dv_raw = args.get('data_version') or req.get('data_version') \
        or rcfg.get('input_version')
    dv, err = config.validate_data_version(dv_raw, rcfg)
    if err:
        _planner_error(VERSION_MISMATCH,
                       '%s（默认数据版本 %s）'
                       % (err['message'], rcfg.get('input_version')))
    rv_raw = args.get('rule_version') or req.get('rule_version')
    rv, err = config.validate_rule_version(rv_raw, rcfg)
    if err:
        _planner_error(VERSION_MISMATCH, err['message'])

    sc = req.get('score_config')
    if sc is not None:
        if not isinstance(sc, dict) or any(
                k not in tool_catalog.DIM_ORDER or not isinstance(v, bool)
                for k, v in sc.items()):
            _planner_error(INVALID_PARAMETER,
                           'score_config 必须是 null 或 {维度名: bool} 对象')

    do_clean = bool(args['do_clean'])
    focus = [d for d in tool_catalog.DIM_ORDER
             if d in (args.get('focus_dimensions') or [])]
    notes = ['大模型识别输入并调用工具：%s（%s）。'
             % (tool_catalog.CLEANING_TOOL_NAME,
                '完整流程：评估+清洗+前后对比' if do_clean
                else '仅评估：不修改数据')]
    if focus:
        notes.append('用户关注维度：%s（评分仍按五维全量执行，解释将侧重这些维度）。'
                     % '、'.join(focus))
    content = (response.get('content') or '').strip()
    if content:
        notes.append('模型说明：%s' % content[:300])
    trace = {
        'source': 'llm_tool_calls',
        'provider': response.get('provider'),
        'model': response.get('model'),
        'finish_reason': response.get('finish_reason'),
        'usage': response.get('usage'),
        'model_content': response.get('content'),
        'tool_calls': [{
            'id': tc.get('id'),
            'name': tool_catalog.CLEANING_TOOL_NAME,
            'algorithm': None,
            'arguments': args,
        }],
    }
    return {
        'task_type': 'cleaning',
        'do_clean': do_clean,
        'clean_intent_source': 'llm_tool_calls',
        'focus_dimensions': focus,
        'data_version': dv,
        'rule_version': rv,
        'score_config': sc,
        'notes': notes,
        'llm_used': True,
        'routing_source': 'llm_tool_calls',
        'agent_trace': trace,
    }


def plan_unified(req):
    """
    统一自然语言入口（POST /api/agent/tasks）：
      · 模型在全部工具（清洗 + 12 个分析工具）中识别任务类别并返回 tool_calls；
      · 清洗类工具生成 cleaning 计划；分析类工具按类别复用 router/router_v3；
      · 一次任务只能处理一个类别（同类别多算法对照允许）。
    """
    if not isinstance(req, dict):
        _planner_error(INVALID_REQUEST, '请求体必须是 JSON 对象')
    text = req.get('query') or req.get('prompt') or ''
    if not isinstance(text, str) or not text.strip():
        _planner_error(INVALID_REQUEST,
                       '缺少必填字段 query/prompt（一句话描述需求）')
    if len(text) > 8000:
        _planner_error(INVALID_REQUEST,
                       'query 必须是不超过 8000 字符的字符串')

    acfg = config.load_analysis()
    hint = req.get('task_type_hint')
    if isinstance(hint, str):
        hint = hint.strip()
    if not hint or hint == 'auto':
        tools = tool_catalog.unified_tools(acfg)
    elif hint == 'cleaning':
        tools = [tool_catalog.cleaning_tool(acfg)]
    else:
        hint_category = ('dimensionality_reduction'
                         if hint in ('dimensionality-reduction',
                                     'dimensionality_reduction')
                         else hint)
        if hint_category not in tool_catalog.URL_CATEGORY_ALL.values():
            _planner_error(
                INVALID_REQUEST,
                '未登记的任务类型提示: %r（可选: auto / cleaning / clustering / '
                'classification / dimensionality_reduction / graph_mining / '
                'link_analysis / recommendation）' % hint,
                {'task_type_hint': hint})
        tools = tool_catalog.openai_tools(hint_category, acfg)
        if not tools:
            _planner_error(
                MODEL_NOT_FOUND,
                '类别 %s 尚无已登记算法；已注册工具: %s'
                % (hint_category, registry.implemented_tools(acfg) or '无'),
                {'category': hint_category})
    _unified_unavailable()

    response = llm.chat_with_tools(_unified_messages(req), tools,
                                   max_tokens=2048)
    if not response:
        _planner_error(
            LLM_UNAVAILABLE,
            '大模型调用失败，无法识别输入并调用工具（详见 Agent 日志 [agent.llm]）',
            {'provider': (llm.display_name() or {}).get('provider')})

    tool_calls = response.get('tool_calls') or []
    if not tool_calls:
        content = (response.get('content') or '').strip()
        reply = content or (
            '我可以帮你完成 MovieLens 数据清洗与质量评估、聚类、分类、降维、'
            '图挖掘、链接分析和推荐等任务，请描述具体需求。')
        return {
            'task_type': 'chat',
            'reply': reply,
            'notes': ['当前输入未触发可执行的分析/清洗工具，已作为普通对话回复。'],
            'routing_source': 'llm_tool_calls',
            'algorithms': [],
            'agent_trace': {
                'source': 'llm_tool_calls',
                'provider': response.get('provider'),
                'model': response.get('model'),
                'finish_reason': response.get('finish_reason'),
                'usage': response.get('usage'),
                'model_content': content or reply,
                'tool_calls': [],
            },
        }

    available = [t['function']['name'] for t in tools]
    cleaning_name = tool_catalog.CLEANING_TOOL_NAME
    names = []
    for tc in tool_calls:
        if not isinstance(tc, dict):
            _planner_error(INVALID_TOOL_CALL, '模型返回的 tool_call 不是对象')
        if tc.get('parse_error'):
            _planner_error(INVALID_TOOL_CALL,
                           '模型返回的 tool_call 参数不是合法 JSON: %s'
                           % tc['parse_error'])
        if not tc.get('name'):
            _planner_error(INVALID_TOOL_CALL, '模型返回的 tool_call 缺少工具名')
        names.append(tc['name'])

    if cleaning_name in names:
        if len(tool_calls) != 1:
            _planner_error(INVALID_TOOL_CALL,
                           '数据清洗任务不能与其他工具混合调用；请拆分提交',
                           {'tools': names})
        args = tool_catalog.validate_cleaning_arguments(
            tool_calls[0].get('arguments'))
        return _cleaning_plan(req, args, response, tool_calls[0])

    # 迭代四：自动路由识别到 Harness 单类型工具（PCA/K-means 按 genre）。
    # 这里只决定方向与执行工具；具体标准/PTC 执行与工具调用由 harness_runner 完成。
    harness_names = [n for n in names
                     if n in tool_catalog.HARNESS_TOOL_NAMES]
    if harness_names:
        if len(harness_names) != len(names):
            _planner_error(
                INVALID_TOOL_CALL,
                '请求同时涉及迭代四单类型工具与其他任务类别，请拆分提交',
                {'tools': names})
        unique = sorted(set(harness_names))
        if len(unique) > 1:
            _planner_error(
                INVALID_TOOL_CALL,
                '请求涉及多个任务类别（PCA 与 K-means），一次任务只处理一个类别，请拆分提交',
                {'tools': unique})
        tool_name = unique[0]
        category = tool_catalog.HARNESS_TOOL_CATEGORY[tool_name]
        tool_meta = []
        for tc in tool_calls:
            args = tc.get('arguments')
            if not isinstance(args, dict):
                args = {}
            tool_meta.append({
                'id': tc.get('id'), 'name': tool_name,
                'algorithm': None, 'arguments': args,
            })
        notes = ['大模型自动识别为迭代四任务：%s（%s 单类型工具）'
                 % (tool_name, 'PCA 降维' if category == 'dimensionality_reduction'
                    else 'K-means 聚类')]
        content = (response.get('content') or '').strip()
        if content:
            notes.append('模型说明：%s' % content[:300])
        return {
            'task_type': category,
            'runner': 'harness',
            'tool_hint': tool_name,
            'prompt': text.strip(),
            'notes': notes,
            'routing_source': 'llm_tool_calls',
            'algorithms': [],
            'agent_trace': {
                'source': 'llm_tool_calls',
                'provider': response.get('provider'),
                'model': response.get('model'),
                'finish_reason': response.get('finish_reason'),
                'usage': response.get('usage'),
                'model_content': response.get('content'),
                'tool_calls': tool_meta,
            },
        }

    seen = set()
    parsed = []
    categories = []
    for idx, tc in enumerate(tool_calls):
        name = tc.get('name')
        if name not in available:
            _planner_error(
                INVALID_TOOL_CALL,
                '模型调用了未注册工具 %r；可用工具: %s' % (name, available),
                {'tool': name, 'allowed': available})
        if name in seen:
            _planner_error(INVALID_TOOL_CALL,
                           '模型重复调用同一工具 %r' % name,
                           {'tool': name})
        seen.add(name)
        category, algo = tool_catalog.resolve_analysis_tool(name, acfg)
        if category is None:
            _planner_error(INVALID_TOOL_CALL,
                           '无法识别工具 %r 对应的分析类别' % name)
        if category not in categories:
            categories.append(category)
        args = tool_catalog.validate_tool_arguments(
            category, algo, tc.get('arguments'), acfg)
        parsed.append((name, category, algo, args, tc))

    if len(categories) > 1:
        _planner_error(
            INVALID_TOOL_CALL,
            '请求涉及多个任务类别（%s），一次任务只处理一个类别，请拆分提交'
            % '、'.join(categories),
            {'categories': categories})

    category = categories[0]
    slug = {v: k for k, v in tool_catalog.URL_CATEGORY_ALL.items()}[category]
    plans = []
    tool_meta = []
    for name, cat, algo, args, tc in parsed:
        plan = _single_plan(slug, cat, algo, args)
        plans.append(plan)
        tool_meta.append({
            'id': tc.get('id'),
            'name': name,
            'algorithm': algo,
            'arguments': args,
        })
    merged = _merge_plans(plans, tool_meta, category, response)
    merged['routing_source'] = 'llm_tool_calls'
    return merged
