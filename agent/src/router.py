#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
迭代二分析计划构建（成员B）

自然语言理解统一由大模型工具调用规划器（agent_planner.py）完成；
本模块只负责把**已经结构化的分析请求**（algorithm / user_ids /
parameters / 版本字段）校验并组装成执行计划：
  · 信息不足时如实返回 INVALID_REQUEST，绝不猜一个算法/用户；
  · 参数只接受 analysis.json allowed_parameters 白名单，按算法裁剪；
  · 不做关键词规则解析，也不调用大模型做类别校验。
"""

import os
import sys

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)
_TOOLS_DIR = os.path.join(os.path.dirname(_SRC_DIR), 'tools')
for _p in (_TOOLS_DIR, os.path.join(_TOOLS_DIR, 'clustering'),
           os.path.join(_TOOLS_DIR, 'dimensionality_reduction')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import config  # noqa: E402
import registry  # noqa: E402
from clustering.schemas import (validate_parameters, normalize_targets)  # noqa: E402
# 降维参数白名单校验（成员C）：与 analysis.json allowed_parameters.pca/tsne 同构，
# 偏离即 INVALID_PARAMETER，绝不静默忽略
from dr_common import validate_dr_params  # noqa: E402
from common import (AnalysisError, INVALID_REQUEST,      # noqa: E402
                    VERSION_MISMATCH)

URL_CATEGORY = {'clustering': 'clustering',
                'classification': 'classification',
                'dimensionality-reduction': 'dimensionality_reduction'}


def route(url_category, payload):
    """兼容旧调用入口：等价于确定性 build_plan（不再做关键词或 LLM 类别校验）。"""
    return build_plan(url_category, payload)


def build_plan(url_category, payload, notes=None):
    """确定性计划构建（不含 query 类别一致性 LLM 校验）。"""
    if url_category not in URL_CATEGORY:
        raise AnalysisError(INVALID_REQUEST, '未知分析类别: %s' % url_category)
    category = URL_CATEGORY[url_category]
    if not isinstance(payload, dict):
        raise AnalysisError(INVALID_REQUEST, '请求体必须是 JSON 对象')

    acfg = config.load_analysis()
    rcfg = config.load_rules()
    text = payload.get('query') or payload.get('prompt') or ''
    if not isinstance(text, str) or len(text) > 2000:
        raise AnalysisError(INVALID_REQUEST, 'query 必须是不超过 2000 字符的字符串')
    notes = list(notes or [])

    # ---- 1) 版本校验（配置口径唯一，不匹配即 VERSION_MISMATCH）----
    dv = payload.get('data_version')
    if dv is None:
        dv = acfg['input']['data_version']
    else:
        dv_known, err = config.validate_data_version(dv, rcfg)
        if err:
            # 迭代一码 INVALID_DATA_VERSION 在分析接口按规范 §2.1 归为
            # VERSION_MISMATCH（统一分析错误码集，不向调用方泄漏双码表）
            raise AnalysisError('VERSION_MISMATCH',
                                '%s（分析任务要求版本 %s）'
                                % (err['message'], acfg['input']['data_version']),
                                err.get('detail'))
        if dv != acfg['input']['data_version']:
            raise AnalysisError(
                VERSION_MISMATCH,
                '本迭代分析口径固定使用 %s，请求版本 %s 与画像/时间窗不匹配'
                % (acfg['input']['data_version'], dv))
    pv = payload.get('profile_version')
    if pv is None:
        pv = acfg['profile_version']
    elif pv != acfg['profile_version']:
        raise AnalysisError(VERSION_MISMATCH,
                            '画像版本 %r 未登记（当前: %s）' % (pv, acfg['profile_version']))

    # ---- 2) 算法解析（配置注册表权威）----
    impl = registry.algorithm_names(category, acfg)
    algo_raw = payload.get('algorithm')
    if isinstance(algo_raw, str) and algo_raw.strip():
        slug = algo_raw.strip().lower().replace('-', '').replace('_', '')
        alias = {'kmeans': 'kmeans', 'k均值': 'kmeans', 'dbscan': 'dbscan'}
        algo = alias.get(slug, slug)
        if algo not in impl:
            raise AnalysisError(
                'MODEL_NOT_FOUND',
                '算法 %r 在类别 %s 下未登记实现；可用: %s' % (algo_raw, category, impl or '无'))
        algorithms = [algo]
    else:
        if not impl:
            raise AnalysisError(
                'MODEL_NOT_FOUND',
                '类别 %s 尚无登记算法。已注册工具: %s'
                % (category, registry.implemented_tools(acfg)))
        algorithms = impl
        notes.append('未指定算法，按登记顺序执行 %s 做对照' % impl)

    # ---- 3) 目标用户（只取结构化字段，不再从 query 关键词解析）----
    body_ids = []
    if payload.get('user_id') is not None:
        body_ids.append(payload['user_id'])
    if payload.get('user_ids') is not None:
        if not isinstance(payload['user_ids'], list):
            raise AnalysisError(INVALID_REQUEST, 'user_ids 必须是数组')
        body_ids += payload['user_ids']
    if body_ids:
        user_ids = normalize_targets({'user_ids': body_ids})
    else:
        if category == 'dimensionality_reduction':
            user_ids = None
            notes.append('未指定用户集合，使用已登记的拟合画像用户')
        else:
            raise AnalysisError(
                INVALID_REQUEST,
                '无法确定目标用户：请提供 user_id/user_ids 字段；Agent 不会替你挑选用户')

    classification_target = None
    if category == 'classification':
        if not user_ids or len(user_ids) != 1:
            raise AnalysisError(INVALID_REQUEST,
                                '分类预测必须且只能指定一个 user_id')
        try:
            movie_id = int(str(payload.get('movie_id', '')).strip())
        except (TypeError, ValueError):
            raise AnalysisError(INVALID_REQUEST,
                                '分类预测必须提供正整数 movie_id')
        if movie_id <= 0:
            raise AnalysisError(INVALID_REQUEST,
                                '分类预测必须提供正整数 movie_id')
        classification_target = {'user_id': user_ids[0], 'movie_id': movie_id}

    # ---- 3b) 创建时快速拒绝"全部目标用户未知"（规范 §六，不产生僵尸任务）。
    #      users.dat 可读时做请求级检查；不可读则留给工具执行时如实报错。----
    if user_ids is not None:
        try:
            import build_profile as _bp
            known_set = _bp.load_users(
                config.resolve_repo_path(acfg['input']['clean_dir']))
            if all(u not in known_set for u in user_ids):
                raise AnalysisError(
                    'UNKNOWN_USER',
                    '目标用户均不存在于 users.dat（清洗快照 %s）' % acfg['input']['data_version'],
                    {'unknown': [str(u) for u in user_ids]})
            unknown_some = [u for u in user_ids if u not in known_set]
            if unknown_some:
                notes.append('用户 %s 不在 users.dat，将按 UNKNOWN_USER 逐用户标注，'
                             '不给出归属' % unknown_some)
                user_ids = [u for u in user_ids if u in known_set]
                if not user_ids:
                    raise AnalysisError('UNKNOWN_USER', '过滤未知用户后无可执行目标')
        except AnalysisError:
            raise
        except Exception:
            pass  # 快照不可读不在此处判死，执行环节兜底

    # ---- 4) 参数白名单（按算法裁剪）----
    raw_params = payload.get('parameters') or {}
    if not isinstance(raw_params, dict):
        raise AnalysisError(INVALID_REQUEST, 'parameters 必须是对象')
    allowed = acfg.get('allowed_parameters', {})
    params_by_algo = {}
    unknown_keys = set(raw_params) - set().union(
        *[set(allowed.get(a, {})) for a in algorithms]) if algorithms else set(raw_params)
    if unknown_keys:
        raise AnalysisError(
            'INVALID_PARAMETER',
            '参数 %s 不在任何所选算法的允许清单内；允许清单: %s'
            % (sorted(unknown_keys), {a: sorted(allowed.get(a, {})) for a in algorithms}))
    for a in algorithms:
        sub = {k: v for k, v in raw_params.items() if k in allowed.get(a, {})}
        dropped = sorted(set(raw_params) - set(sub))
        if category == 'dimensionality_reduction':
            # 降维参数（target_dimensions/perplexity/...）复用工具内白名单+范围校验
            params_by_algo[a] = validate_dr_params(sub)
        else:
            params_by_algo[a] = validate_parameters(a, sub, allowed)
        if dropped:
            notes.append('参数 %s 对算法 %s 不适用，已忽略' % (dropped, a))

    plan = {
        'task_type': category,
        'algorithms': algorithms,
        'user_ids': user_ids,
        'classification_target': classification_target,
        'parameters_by_algorithm': params_by_algo,
        'data_version': dv,
        'profile_version': pv,
        'notes': '；'.join(notes) if notes else
                 '按请求字段解析：类别=%s，算法=%s，用户=%d 个'
                 % (category, algorithms, len(user_ids or [])),
    }
    return plan
