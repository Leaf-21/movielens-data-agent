# -*- coding: utf-8 -*-
"""测试用确定性"模型规划器"：根据 planner 发送的消息与 tools 生成 tool_calls。

仅用于单测/端到端测试，模拟大模型按工具 schema 选择算法的行为；
不访问真实网络，也不代表真实模型的参数选择。
"""

import json


def parse_planner_messages(messages):
    """从 planner 的 system+user 消息中还原 (用户输入文本, 请求结构化字段)。"""
    user_text = ''
    for m in messages or []:
        if isinstance(m, dict) and m.get('role') == 'user':
            user_text = m.get('content') or ''
    text = ''
    start_marker = '【用户输入】\n'
    ctx_marker = '【请求结构化字段（JSON；与用户表述冲突时以此为准）】\n'
    ctx_start = user_text.find(ctx_marker)
    if ctx_start >= 0:
        head = user_text[:ctx_start].strip()
        if head.startswith(start_marker):
            head = head[len(start_marker):]
        text = head.strip()
        if text.startswith('（未提供自然语言'):
            text = ''
    ctx = {}
    if ctx_start >= 0:
        raw = user_text[ctx_start + len(ctx_marker):].strip()
        try:
            obj, _ = json.JSONDecoder().raw_decode(raw)
            if isinstance(obj, dict):
                ctx = obj
        except ValueError:
            pass
    return text, ctx


def _has_any(text, words):
    low = (text or '').lower()
    return any(w in low for w in words)


def _select_algorithms(tool_defs, text, ctx):
    names = [t.get('function', {}).get('name') for t in tool_defs]
    alg = str(ctx.get('algorithm') or '').strip().lower()

    def ensure(category_prefix):
        return [n for n in names if n and n.startswith(category_prefix + '_')]

    if ensure('clustering'):
        if alg in ('kmeans', 'k-means', 'k均值') or _has_any(
                text, ('kmeans', 'k-means', 'k均值', 'k 均值')):
            return ['clustering_kmeans']
        if alg == 'dbscan' or _has_any(text, ('dbscan', '密度聚类')):
            return ['clustering_dbscan']
        return ['clustering_dbscan', 'clustering_kmeans']

    if ensure('classification'):
        if alg == 'gnb' or _has_any(text, ('gnb', '朴素贝叶斯')):
            return ['classification_gnb']
        if alg == 'cart' or _has_any(text, ('cart', '决策树')):
            return ['classification_cart']
        return ['classification_cart', 'classification_gnb']

    if ensure('dimensionality_reduction'):
        if alg == 'pca' or _has_any(text, ('pca', '主成分')):
            return ['dimensionality_reduction_pca']
        if alg == 'tsne' or _has_any(text, ('tsne', 't-sne', 't 分布')):
            return ['dimensionality_reduction_tsne']
        return ['dimensionality_reduction_pca',
                'dimensionality_reduction_tsne']

    if ensure('graph_mining'):
        if alg == 'louvain' or _has_any(text, ('louvain',)):
            return ['graph_mining_louvain']
        if alg == 'lpa' or _has_any(text, ('lpa', '标签传播')):
            return ['graph_mining_lpa']
        return ['graph_mining_louvain', 'graph_mining_lpa']

    if ensure('link_analysis'):
        if alg == 'pagerank':
            return ['link_analysis_pagerank']
        if alg == 'random_walk':
            return ['link_analysis_random_walk']
        has_seed = any(ctx.get(f) is not None for f in
                       ('target_movie_id', 'target_user_id', 'topic'))
        if has_seed:
            return ['link_analysis_pagerank', 'link_analysis_random_walk']
        if _has_any(text, ('pagerank', '全局', '排名', '重要度')):
            return ['link_analysis_pagerank']
        return []

    if ensure('recommendation'):
        if alg in ('wide_deep', 'widedeep', 'wide-deep') or _has_any(
                text, ('wide_deep', 'wide deep', 'wide & deep')):
            return ['recommendation_wide_deep']
        if alg == 'kgat' or _has_any(text, ('kgat',)):
            return ['recommendation_kgat']
        return ['recommendation_kgat', 'recommendation_wide_deep']
    return []


def _filter_args(tool_def, req):
    fn = tool_def.get('function') or {}
    props = ((fn.get('parameters') or {}).get('properties') or {})
    args = {}
    for k, v in (req or {}).items():
        if k in ('algorithm', 'query', 'prompt'):
            continue
        if k not in props:
            continue
        if k == 'parameters':
            if not isinstance(v, dict):
                continue
            sub_props = (props.get('parameters') or {}).get('properties') or {}
            sub = {pk: pv for pk, pv in v.items() if pk in sub_props}
            if sub:
                args[k] = sub
            continue
        args[k] = v
    return args


def _required_present(tool_def, args):
    schema = ((tool_def.get('function') or {}).get('parameters') or {})
    for k in schema.get('required') or []:
        if k not in args or args[k] is None:
            return False
    return True


def tool_planner_response(messages, tools):
    """返回规划器期望的规范化响应 dict（不含 raw）。"""
    text, ctx = parse_planner_messages(messages)
    tool_defs = []
    for t in tools or []:
        if isinstance(t, dict) and isinstance(t.get('function'), dict):
            tool_defs.append(t)
    by_name = {t['function'].get('name'): t for t in tool_defs}
    selected = _select_algorithms(tool_defs, text, ctx)
    calls = []
    for idx, name in enumerate(selected):
        td = by_name.get(name)
        if td is None:
            continue
        args = _filter_args(td, ctx)
        if not _required_present(td, args):
            continue
        calls.append({
            'id': 'call_%d' % (idx + 1),
            'name': name,
            'arguments': args,
            'arguments_raw': json.dumps(args, ensure_ascii=False),
            'parse_error': None,
        })
    if not calls:
        return {
            'content': '缺少必要参数或目标，无法选择分析工具',
            'tool_calls': [],
            'finish_reason': 'stop',
            'usage': {'prompt_tokens': 1, 'completion_tokens': 1,
                      'total_tokens': 2},
            'model': 'fake-planner',
            'provider': 'fake',
        }
    return {
        'content': None,
        'tool_calls': calls,
        'finish_reason': 'tool_calls',
        'usage': {'prompt_tokens': 1, 'completion_tokens': 1,
                  'total_tokens': 2},
        'model': 'fake-planner',
        'provider': 'fake',
    }


def openai_response_from_plan(messages, tools):
    """把 tool_planner_response 转成 OpenAI chat/completions 响应体。"""
    norm = tool_planner_response(messages, tools)
    raw_calls = []
    for tc in norm.get('tool_calls') or []:
        raw_calls.append({
            'id': tc['id'],
            'type': 'function',
            'function': {
                'name': tc['name'],
                'arguments': json.dumps(tc['arguments'], ensure_ascii=False),
            },
        })
    message = {'role': 'assistant', 'content': norm.get('content')}
    finish = 'stop'
    if raw_calls:
        message['tool_calls'] = raw_calls
        finish = 'tool_calls'
    return {
        'id': 'chatcmpl-fake',
        'model': 'fake-planner',
        'choices': [{
            'index': 0,
            'message': message,
            'finish_reason': finish,
        }],
        'usage': {'prompt_tokens': 1, 'completion_tokens': 1,
                  'total_tokens': 2},
    }
