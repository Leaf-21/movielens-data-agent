# -*- coding: utf-8 -*-
"""测试用确定性"模型规划器"：根据 planner 发送的消息与 tools 生成 tool_calls。

仅用于单测/端到端测试，模拟大模型按工具 schema 识别任务类别并选择算法；
不访问真实网络，也不代表真实模型的参数选择。
"""

import json
import re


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


CATEGORY_PREFIXES = ('clustering', 'classification',
                     'dimensionality_reduction', 'graph_mining',
                     'link_analysis', 'recommendation')

CATEGORY_KEYWORDS = {
    'clustering': ('聚类', '分群', '群体', '簇', 'kmeans', 'k-means',
                   'k均值', 'dbscan', '密度聚类'),
    'classification': ('分类', '预测', '高分', '是否喜欢', '会不会喜欢',
                       'gnb', '朴素贝叶斯', 'cart', '决策树'),
    'dimensionality_reduction': ('降维', '主成分', 'pca', 'tsne', 't-sne',
                                 't 分布', '二维', '投影'),
    'graph_mining': ('图挖掘', '社区', '社团', 'louvain', 'lpa',
                     '标签传播', '模块度'),
    'link_analysis': ('链接分析', 'pagerank', '随机游走', 'random_walk',
                      '重要度', '影响力', '中心性'),
    'recommendation': ('推荐', '猜你喜欢', 'kgat', 'wide_deep',
                       'wide deep', 'wide & deep'),
}

ALGO_TO_CATEGORY = {
    'kmeans': 'clustering', 'k-means': 'clustering', 'k均值': 'clustering',
    'dbscan': 'clustering',
    'gnb': 'classification', 'cart': 'classification',
    'pca': 'dimensionality_reduction',
    'tsne': 'dimensionality_reduction', 't-sne': 'dimensionality_reduction',
    'louvain': 'graph_mining', 'lpa': 'graph_mining',
    'pagerank': 'link_analysis', 'random_walk': 'link_analysis',
    'wide_deep': 'recommendation', 'kgat': 'recommendation',
}


def _available_categories(names):
    out = {}
    for pref in CATEGORY_PREFIXES:
        matched = [n for n in names if n and n.startswith(pref + '_')]
        if matched:
            out[pref] = matched
    return out


def _detect_category(cats, text, ctx, unified=False):
    avail = list(cats.keys())
    if len(avail) == 1 and not unified:
        return avail[0]
    alg = str(ctx.get('algorithm') or '').strip().lower()
    if alg:
        if alg in ALGO_TO_CATEGORY and ALGO_TO_CATEGORY[alg] in avail:
            return ALGO_TO_CATEGORY[alg]
        squeezed = alg.replace('-', '').replace('_', '')
        if squeezed in ('kmeans',) and 'clustering' in avail:
            return 'clustering'
        if squeezed in ('widedeep',) and 'recommendation' in avail:
            return 'recommendation'
    low = (text or '').lower()
    hits = []
    for cat in avail:
        if any(k in low for k in CATEGORY_KEYWORDS[cat]):
            hits.append(cat)
    if len(hits) == 1:
        return hits[0]
    if ctx.get('movie_id') is not None and 'classification' in avail:
        return 'classification'
    if ctx.get('target_movie_id') is not None or ctx.get('target_user_id') is not None \
            or ctx.get('topic') is not None:
        if 'link_analysis' in avail:
            return 'link_analysis'
    return None


def _select_algorithms(category, names, text, ctx):
    alg = str(ctx.get('algorithm') or '').strip().lower()
    if category == 'clustering':
        if alg in ('kmeans', 'k-means', 'k均值') or _has_any(
                text, ('kmeans', 'k-means', 'k均值', 'k 均值')):
            return ['clustering_kmeans']
        if alg == 'dbscan' or _has_any(text, ('dbscan', '密度聚类')):
            return ['clustering_dbscan']
        return [n for n in names if n.startswith('clustering_')]

    if category == 'classification':
        if alg == 'gnb' or _has_any(text, ('gnb', '朴素贝叶斯')):
            return ['classification_gnb']
        if alg == 'cart' or _has_any(text, ('cart', '决策树')):
            return ['classification_cart']
        return [n for n in names if n.startswith('classification_')]

    if category == 'dimensionality_reduction':
        if alg == 'pca' or _has_any(text, ('pca', '主成分')):
            return ['dimensionality_reduction_pca']
        if alg == 'tsne' or _has_any(text, ('tsne', 't-sne', 't 分布')):
            return ['dimensionality_reduction_tsne']
        return [n for n in names
                if n.startswith('dimensionality_reduction_')]

    if category == 'graph_mining':
        if alg == 'louvain' or _has_any(text, ('louvain',)):
            return ['graph_mining_louvain']
        if alg == 'lpa' or _has_any(text, ('lpa', '标签传播')):
            return ['graph_mining_lpa']
        return [n for n in names if n.startswith('graph_mining_')]

    if category == 'link_analysis':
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
        if _has_any(text, ('random_walk', '随机游走')):
            return ['link_analysis_random_walk']
        return []

    if category == 'recommendation':
        if alg in ('wide_deep', 'widedeep', 'wide-deep') or _has_any(
                text, ('wide_deep', 'wide deep', 'wide & deep')):
            return ['recommendation_wide_deep']
        if alg == 'kgat' or _has_any(text, ('kgat',)):
            return ['recommendation_kgat']
        return [n for n in names if n.startswith('recommendation_')]
    return []


def _filter_args(tool_def, req, text, category):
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
    # 测试夹具模拟模型从自然语言提取必要目标
    uids = [int(x) for x in re.findall(r'用户\s*(\d+)', text or '')]
    mids = [int(x) for x in re.findall(r'电影\s*(\d+)', text or '')]
    if category in ('clustering', 'dimensionality_reduction'):
        if 'user_ids' not in args and uids:
            args['user_ids'] = uids
    if category == 'classification':
        if 'user_id' not in args and uids:
            args['user_id'] = uids[0]
        if 'movie_id' not in args and mids:
            args['movie_id'] = mids[0]
    if category == 'recommendation':
        if 'user_id' not in args and uids:
            args['user_id'] = uids[0]
    if category == 'link_analysis':
        if 'target_movie_id' not in args and mids and args.get('target_user_id') is None:
            args['target_movie_id'] = mids[0]
    return args


def _required_present(tool_def, args):
    schema = ((tool_def.get('function') or {}).get('parameters') or {})
    for k in schema.get('required') or []:
        if k not in args or args[k] is None:
            return False
    return True


def _cleaning_args(text):
    low = (text or '').lower()
    do_clean = not any(w in low for w in (
        '只评估', '仅评估', '不清洗', '不要清洗', '别清洗',
        '只评分', '只打分', 'score-only', 'evaluate only'))
    dim_words = {
        'accurate': ('准确', '合法'),
        'complete': ('完整', '缺失'),
        'unique': ('唯一', '重复', '去重'),
        'up_to_date': ('时效', '新鲜'),
        'consistent': ('一致', '孤儿', '引用'),
    }
    focus = [d for d, ws in dim_words.items() if any(w in low for w in ws)]
    args = {'do_clean': do_clean}
    if focus:
        args['focus_dimensions'] = focus
    return args


def tool_planner_response(messages, tools):
    """返回规划器期望的规范化响应 dict（不含 raw）。"""
    text, ctx = parse_planner_messages(messages)
    tool_defs = []
    for t in tools or []:
        if isinstance(t, dict) and isinstance(t.get('function'), dict):
            tool_defs.append(t)
    by_name = {t['function'].get('name'): t for t in tool_defs}
    names = list(by_name.keys())
    cats = _available_categories(names)
    unified = 'cleaning_pipeline' in by_name
    category = _detect_category(cats, text, ctx, unified=unified)

    low = (text or '').lower()
    clean_intent = _has_any(low, ('清洗', '治理', '评估', '质量', '去重',
                                  '隔离', '评分', '打分'))
    selected = []
    cleaning_call = None
    if 'cleaning_pipeline' in by_name and clean_intent and category is None:
        cleaning_call = {
            'id': 'call_1',
            'name': 'cleaning_pipeline',
            'arguments': _cleaning_args(text),
            'arguments_raw': '',
            'parse_error': None,
        }
    elif category:
        selected = _select_algorithms(category, names, text, ctx)

    calls = []
    if cleaning_call:
        calls.append(cleaning_call)
        cleaning_call['arguments_raw'] = json.dumps(
            cleaning_call['arguments'], ensure_ascii=False)
    for idx, name in enumerate(selected):
        td = by_name.get(name)
        if td is None:
            continue
        args = _filter_args(td, ctx, text, category)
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
