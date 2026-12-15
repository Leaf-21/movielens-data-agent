#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
需求解析（Prompt → 执行计划）

自然语言理解统一交给大模型（llm.classify_intent），不再使用关键词规则：
  · 大模型只负责识别用户意图（是否清洗、关注维度、提示词中出现的版本），
    不允许生成任何数值；
  · 请求字段 data_version / rule_version 始终优先于提示词中的版本；
  · 大模型未接入或调用失败时如实返回 LLM_UNAVAILABLE，不猜流程、不静默降级。

为什么不解析"只评某几个维度"：
  成员A的评分作业始终计算全部五维（driver 无按维度开关的入口），
  score_config 在契约里按第 9 节原样传递。解析出的"关注维度"
  只影响【结果解释的侧重】，不影响评分口径 —— 保证第 11 节
  "清洗前后同一口径"不被用户话术破坏。
"""

import os
import sys

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)
_TOOLS_DIR = os.path.join(os.path.dirname(_SRC_DIR), 'tools')
_CLU_DIR = os.path.join(_TOOLS_DIR, 'clustering')
for _p in (_TOOLS_DIR, _CLU_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import llm                                             # noqa: E402
from common import AnalysisError, LLM_UNAVAILABLE      # noqa: E402

DIM_ORDER = ('accurate', 'complete', 'unique', 'up_to_date', 'consistent')


def build_plan(prompt, data_version, rule_version, score_config=None):
    """
    把自然语言需求 + 结构化参数解析为执行计划（自然语言由大模型识别）。

    返回 dict：
      do_clean         是否执行清洗与 After 评分
      focus_dimensions 用户关注的维度（只影响解释侧重）
      data_version     生效的数据版本（请求字段优先）
      rule_version     生效的规则版本（请求字段优先）
      score_config     原样传递给 Hadoop 的评分配置（可为 None）
      notes            解析过程的可见说明
      llm_used         本次解析使用了大模型（恒为 True）
    """
    try:
        verdict = llm.classify_intent(prompt or '')
    except Exception:
        verdict = None
    if not verdict or 'do_clean' not in verdict:
        diag = {}
        try:
            diag = llm.diagnose() or {}
        except Exception:
            diag = {}
        reason = diag.get('reason') if isinstance(diag, dict) else None
        raise AnalysisError(
            LLM_UNAVAILABLE,
            '大模型未接入或调用失败，无法解析自然语言需求%s；请配置 ML_LLM_* 后重试'
            % (('（%s）' % reason) if reason else ''),
            {'reason': reason})

    do_clean = bool(verdict['do_clean'])
    notes = ['由大模型解析需求：%s。'
             % ('完整流程（评估+清洗+对比）' if do_clean else '仅评估')]

    raw_focus = verdict.get('focus_dimensions') or []
    if not isinstance(raw_focus, list):
        raw_focus = []
    focus = [d for d in DIM_ORDER if d in raw_focus]
    if focus:
        notes.append('用户关注维度：%s（评分仍按五维全量执行，解释将侧重这些维度）。'
                     % '、'.join(focus))

    # 版本：请求字段优先；提示词中识别出的版本只登记说明，不改写生效值
    dv_from_prompt = verdict.get('data_version')
    if isinstance(dv_from_prompt, str) and dv_from_prompt.strip():
        dv_from_prompt = dv_from_prompt.strip()
        if dv_from_prompt != data_version:
            notes.append('提示词中出现数据版本 %s，但请求字段 data_version=%s 优先。'
                         % (dv_from_prompt, data_version))
    else:
        dv_from_prompt = None

    rv_from_prompt = verdict.get('rule_version')
    if isinstance(rv_from_prompt, str) and rv_from_prompt.strip():
        rv_from_prompt = rv_from_prompt.strip()
        if rule_version and rv_from_prompt != rule_version:
            notes.append('提示词中出现规则版本 %s，但请求字段 rule_version=%s 优先。'
                         % (rv_from_prompt, rule_version))
    else:
        rv_from_prompt = None

    return {
        'do_clean': do_clean,
        'clean_intent_source': 'llm',
        'focus_dimensions': focus,
        'data_version': data_version,
        'rule_version': rule_version,
        'score_config': score_config,
        'notes': notes,
        'llm_used': True,
    }
