#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
结果解释（Agent"解释"职责，接口规范第 2.1 / 14 节）

职责：把第 13 节的结构化结果翻译成用户能读懂的中文说明，
并支持任务完成后的追问（POST /api/tasks/{task_id}/ask）。

三条硬规则：
  1. 解释中出现的一切数字只能取自结果 JSON（真实执行产物）；
     取不到就说"未执行/无数据"，不编造。
  2. 措辞纪律（迭代一需求第 91 行）：
     隔离(isolated) ≠ 修复(fixed)；删除 ≠ 修复。模板文案里逐条体现。
  3. 模板路径是主路径，任何环境（含无 API Key 的评测机）都必须能回答；
     大模型仅在模板未覆盖问题且 LLM 可用时兜底，且只允许引用给定证据。
"""

import os
import re
import sys

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

import llm                                   # noqa: E402
from models import (DIM_ORDER, DIM_CN, SUCCESS, FAILED,
                    PENDING, RUNNING)        # noqa: E402
import parser as parser_mod                  # noqa: E402

SEVERITY_CN = {'high': '高', 'medium': '中', 'low': '低', 'info': '提示'}
ACTION_CN = {'fix': '修复', 'dedupe': '去重', 'isolate': '隔离',
             'keep': '保留（已确认非错误）', 'observe': '仅观察'}

# 各错误码的下一步指引（接口规范第 6 节：失败要说明环节和原因，并给出建议）
FAILURE_GUIDANCE = {
    'INVALID_REQUEST': '请检查请求字段后重新提交。',
    'DATA_NOT_FOUND': '数据文件缺失。请确认已解压 ml-1m.zip 且 Hadoop 服务的 '
                      '--data-dir 指向包含 ratings.dat / movies.dat / users.dat 的目录。',
    'INVALID_DATA_VERSION': '请使用已登记的数据版本（movielens-1m-v2 或 clean 产物版本）。',
    'INVALID_RULE_VERSION': '请使用已登记的规则版本（当前为 rule-v2），或传 "default"。',
    'HADOOP_EXECUTION_ERROR': 'Hadoop 环节执行失败。请检查 Hadoop 服务是否存活'
                              '（GET /health）以及作业日志，确认后可重新提交任务。',
    'QUALITY_SCORE_ERROR': '质量评分环节失败，评分结果不可信，系统未输出任何占位分数。'
                           '请检查成员A的评分作业输出后重新提交。',
    'AGENT_EXECUTION_ERROR': 'Agent 调度环节失败。任务记录与已完成的中间结果仍可查看，'
                             '修正后可用同一 data_version 重新提交。',
    'INTERNAL_ERROR': '系统内部错误。请查看 error.detail 字段并联系开发成员。',
    # 迭代二接口扩展规范 §2.1/§六 新增码的指引
    'DATA_UNAVAILABLE': '清洗快照不可用。请确认 hadoop/output/clean/ 存在且为 '
                        'movielens-1m-v2-clean-v1（可先重跑迭代一清洗任务）。',
    'VERSION_MISMATCH': '数据/画像版本与分析口径不匹配。分析任务固定使用 '
                        'analysis.json 登记的版本，请修正请求字段后重新提交。',
    'UNKNOWN_USER': '目标用户不存在于 users.dat。请核对用户 ID 范围（1-6040）'
                    '与清洗快照后重新提交。',
    'UNKNOWN_MOVIE': '目标电影不存在于 movies.dat，请核对电影 ID。',
    'INSUFFICIENT_HISTORY': '用户训练期评分数低于最小历史要求，画像不可用；'
                            '系统未强行给出群体结论，可换用户或调低阈值（须重新登记口径）。',
    'MODEL_NOT_FOUND': '该算法尚未在 agent/config/analysis.json 登记实现。'
                       '聚类类别当前提供 kmeans/dbscan；分类与降维等成员A/C工具合入后自动生效。',
    'INVALID_PARAMETER': '算法参数不在 analysis.json allowed_parameters 白名单或超出取值范围。'
                         '请按 error.detail 中的允许清单修正。',
    'ALGORITHM_ERROR': '算法子进程执行失败（含超时/崩溃且重试无效）。'
                       'error.detail 记录退出码与 stderr 尾部，可据此排查后重新提交。',
}


# ---------------------------------------------------------------------------
# 摘要（模板主路径）
# ---------------------------------------------------------------------------

def _fmt(v):
    return 'null' if v is None else ('%.4f' % v)


def _delta_text(dc):
    if dc is None:
        return '无数据'
    if abs(dc) < 1e-9:
        return '持平（0）'
    return '提升 %.4f' % dc if dc > 0 else '下降 %.4f' % abs(dc)


def summarize(result):
    """完整任务摘要，多条目组合，全部数字取自 result。"""
    lines = []
    b, a = result.get('before_score') or {}, result.get('after_score')
    if b.get('overall') is not None:
        if a and a.get('overall') is not None:
            lines.append('综合质量分：清洗前 %s → 清洗后 %s（%s）。'
                         % (_fmt(b['overall']), _fmt(a['overall']),
                            _delta_text(round(a['overall'] - b['overall'], 4))))
        else:
            lines.append('综合质量分：清洗前 %s。本任务未执行清洗，无清洗后得分。'
                         % _fmt(b['overall']))

    st = result.get('statistics') or {}
    if st.get('fixed_count') is not None:
        lines.append(
            '数据量：清洗前 %s 条 → 清洗后 %s 条；修复 %s 条、去重 %s 条、隔离 %s 条。'
            '注意：隔离是把无法确证正确值的记录移出主数据集单独保存，'
            '问题本身并未被修正，不计入"已修复"。'
            % (st.get('before_count'), st.get('after_count'),
               st.get('fixed_count'), st.get('deduplicated_count'),
               st.get('isolated_count')))
    elif st.get('before_count') is not None:
        lines.append('原始数据总量 %s 条；清洗未执行，无处置统计。' % st['before_count'])

    probs = result.get('problems') or []
    if probs:
        parts = ['%s（%s，%d 条）' % (p['subject'],
                                     SEVERITY_CN.get(p['severity'], p['severity']),
                                     p['count']) for p in probs]
        lines.append('识别出的问题：' + '；'.join(parts) + '。')
    else:
        lines.append('本次评分未识别出任何违规项。')

    unres = result.get('unresolved_problems') or []
    if unres:
        lines.append('清洗后依然存在的问题：%s。'
                     % '；'.join('%s（%d 条）' % (p['subject'], p['count'])
                                 for p in unres))
    elif a:
        lines.append('清洗后不存在未解决的违规项。')
    return lines




def failure_answer(record):
    """失败任务的状态回答：环节 + 原因 + 指引 + 已有部分结果。"""
    err = record.get('error') or {}
    lines = ['任务状态：FAILED，环节：%s。原因：%s'
             % (err.get('stage') or record.get('stage') or '未知',
                err.get('message') or record.get('message') or '无详细说明')]
    if err.get('code'):
        lines.append('错误码：%s。%s'
                     % (err['code'], FAILURE_GUIDANCE.get(err['code'], '')))
    partial = record.get('result')
    if partial and (partial.get('before_score') or {}).get('overall') is not None:
        lines.append('失败前已完成环节的真实结果仍然有效：'
                     + ' '.join(summarize(partial)[:1])
                     + '（清洗后数据缺失处为 null，不代表 0。）')
    return lines




# ---------------------------------------------------------------------------
# 追问入口（模板优先，LLM 兜底）
# ---------------------------------------------------------------------------

def build_evidence(record):
    """给 LLM 的只读证据摘录：只放已执行产生的数字与文案，控制体积。"""
    r = record.get('result') or {}
    if (r.get('task_type') or record.get('task_type')) == 'harness':
        return {
            'task_id': record.get('task_id'),
            'task_type': 'harness',
            'status': record.get('status'),
            'mode': r.get('mode'),
            'prompt': r.get('prompt') or record.get('prompt'),
            'model_id': r.get('model_id'),
            'answer': r.get('answer') or r.get('final_answer'),
            'usage': r.get('usage') or r.get('usage_summary'),
            'tool_calls': r.get('tool_calls') or [],
            'verification': r.get('verification'),
            'error': r.get('error'),
        }
    report = r.get('report') or {}
    return {
        'task_id': record.get('task_id'),
        'status': record.get('status'),
        'before_score': r.get('before_score'),
        'after_score': r.get('after_score'),
        'score_change': r.get('score_change'),
        'statistics': r.get('statistics'),
        'problems': r.get('problems'),
        'unresolved_problems': r.get('unresolved_problems'),
        'versions': {'input': r.get('input_version'), 'output': r.get('output_version'),
                     'rule': r.get('rule_version')},
        'T1': r.get('T1'), 'T2': r.get('T2'), 'split_rule': r.get('split_rule'),
        'method': report.get('method'),
        'limitations': [x.get('topic') for x in report.get('limitations') or []],
    }


# 迭代二的分析任务 + 迭代三的三类图任务，都走"分析结果取证"这条路径。
# 之前只含迭代二，导致图挖掘/推荐/链接分析的结果无法追问
# （会被当成清洗任务去取五维评分，取不到就答"无法回答"）。
_ANALYSIS_TYPES = ('clustering', 'classification', 'dimensionality_reduction',
                   'graph_mining', 'recommendation', 'link_analysis')
_UID_RX = re.compile(r'(?:用户|user[_\s]*(?:id)?)[=：:\s]*(\d+)', re.I)
_CLUSTER_RX = re.compile(r'(?:群体|簇|cluster)[\s=]*([0-9]+)', re.I)


UNAVAILABLE_TEXT = (
    '当前未配置可用的语言模型，无法回答追问。\n'
    '请在仓库根 .env 中配置大模型（模板见 .env.example，配置项见 README'
    '「大模型增强层」），重启 Agent 后即可追问。\n'
    '任务结果本身不受影响，可直接查看 GET /api/tasks/{id}/result 的原始字段'
    '（metrics / cluster_summaries / limitations 等）。'
)

LLM_FAILED_TEXT = (
    '调用语言模型失败，无法回答追问。\n'
    '具体原因见 Agent 日志中 [agent.llm] 开头的记录（鉴权 / 网络 / 限流 / 模型名）。\n'
    '任务结果本身不受影响，可直接查看 GET /api/tasks/{id}/result 的原始字段。'
)


#: metrics 里的说明性长文本：对回答没有帮助，却会显著拉长 prompt
_METRIC_PROSE_KEYS = ('definition', 'k_selection_rule', '_note')

#: 每个群体保留几部代表作品（原数据是 5 部，回答里通常只引用前几部）
_MAX_REP_MOVIES = 3

#: 图挖掘证据里最多保留的社区数。Louvain 在全量图上会分出数百个社区，
#: 全部塞进 prompt 既慢又容易截断；保留前 N 个（按后端已排好的规模序）
#: 并显式给出总数，足以回答"有几个社区/最大的社区是什么"这类问题。
_MAX_COMMUNITIES = 10
_MAX_RECS = 10
_MAX_REC_EVIDENCE = 3


def _slim_metrics(metrics):
    """去掉 metrics 里的说明性长文本，只留数字与结构（显著减小 prompt）。"""
    if not isinstance(metrics, dict):
        return metrics
    return {k: v for k, v in metrics.items() if k not in _METRIC_PROSE_KEYS}


def _slim_summaries(summaries):
    """压缩群体摘要：代表作品只留前 N 部，其余字段原样保留。"""
    out = []
    for c in summaries or []:
        if not isinstance(c, dict):
            continue
        item = dict(c)
        reps = item.get('representative_movies')
        if isinstance(reps, list) and len(reps) > _MAX_REP_MOVIES:
            item['representative_movies'] = reps[:_MAX_REP_MOVIES]
            item['representative_movies_total'] = len(reps)
        out.append(item)
    return out


def _analysis_evidence(record):
    """
    迭代二/三分析任务的只读证据摘录。

    迭代三推荐算法把产物放在 results[i].result 中（外层是统一信封），
    图挖掘/链接分析则把字段平铺在 results[i]。这里统一先读 payload，
    再回退外层，避免追问时把真实推荐结果读成一堆 null。

    体积控制（重要）：assignments 只保留**本次请求涉及的**用户（没有请求
    用户时保留前 50 条样例），coordinates 只给总数与前 5 条样例；推荐只保留
    前 10 条、每条最多 3 条证据。否则会导致上下文过大或关键证据被截断。
    """
    result = record.get('result') or {}
    plan = record.get('plan') or {}
    requested = list(result.get('requested_user_ids') or [])
    plan_user = plan.get('user_id')
    wanted = set(requested)
    if not wanted and plan_user is not None:
        wanted.add(plan_user)

    algos = []
    heard_users = []
    for e in result.get('results') or []:
        payload = e.get('result') if isinstance(e.get('result'), dict) else {}
        item = {k: e.get(k) for k in (
            'algorithm', 'algorithm_tool', 'algorithm_name', 'model_version',
            'result_version', 'parameters', 'information_retention',
            'resource_usage', 'clustering_comparison', 'limitations',
            'original_dimensions', 'reduced_dimensions', 'axis_meaning',
            # 迭代三图任务的字段（图挖掘/推荐/链接分析）
            'graph_version', 'projection_version', 'train_only',
            'n_communities', 'communities', 'projection_stats',
            'algorithm_source', 'recommendations', 'scores', 'scope',
            # 链接分析：排名/分数语义/目标种子/图来源（成员C 补充）
            'ranking', 'score_semantics', 'score_meaning', 'target',
            'graph_source')}
        # 推荐工具的产物在 payload 里；图挖掘/链接分析的字段在外层。
        # 只覆盖真实存在且非 null 的值，避免 payload 的空值盖掉外层字段。
        for key in (
                'recommendations', 'scores', 'ranking', 'target',
                'score_semantics', 'score_meaning', 'graph_source',
                'n_communities', 'communities', 'projection_stats',
                'limitations', 'user_id', 'user_group'):
            value = payload.get(key)
            if value is not None:
                item[key] = value

        item['metrics'] = _slim_metrics(e.get('metrics'))
        item['cluster_summaries'] = _slim_summaries(e.get('cluster_summaries'))
        # 图挖掘的 communities 可能多达数百个，每个还带 subgraph；
        # 原样塞进证据会让 prompt 达到数 MB。这里只保留前若干个的摘要字段，
        # 并显式标注总数，让模型能把"显示了多少/共有多少"说清楚。
        comms = item.get('communities')
        if isinstance(comms, list) and comms:
            if item.get('n_communities') is None:
                item['n_communities'] = len(comms)
            keep = []
            for c in comms[:_MAX_COMMUNITIES]:
                if not isinstance(c, dict):
                    continue
                keep.append({k: c.get(k) for k in (
                    'community_id', 'size', 'summary', 'summary_basis',
                    'representative_movies', 'structure_stats',
                    'genre_distribution')})
                reps = keep[-1].get('representative_movies')
                if isinstance(reps, list) and len(reps) > _MAX_REP_MOVIES:
                    keep[-1]['representative_movies'] = reps[:_MAX_REP_MOVIES]
                    keep[-1]['representative_movies_total'] = len(reps)
            item['communities'] = keep
            item['communities_total'] = len(comms)
            item['communities_truncated'] = max(0, len(comms) - len(keep))
        else:
            item.pop('communities', None)

        # 聚类：assignments 只留请求用户；若没有请求用户（旧任务/匿名），
        # 保留前 50 条并标注总数，避免把 4783 条归属全塞进 prompt。
        assignments = e.get('assignments')
        if isinstance(assignments, list):
            if wanted:
                item['assignments'] = [a for a in assignments
                                       if isinstance(a, dict)
                                       and a.get('user_id') in wanted]
            else:
                item['assignments'] = assignments[:50]
                item['assignments_truncated'] = max(0, len(assignments) - 50)
        coords = e.get('coordinates')
        if isinstance(coords, list) and coords:
            item['coordinates_count'] = len(coords)
            item['coordinates_sample'] = coords[:5]
            item.pop('coordinates', None)

        # 链接分析的 ranking 可能有 top_k 条、每条带 relations 证据，
        # 只保留前 10 条并压缩证据，避免 prompt 过长（成员C）。
        ranking = item.get('ranking')
        if isinstance(ranking, list) and ranking:
            slim = []
            for row in ranking[:10]:
                if not isinstance(row, dict):
                    continue
                ev = row.get('evidence') if isinstance(row.get('evidence'), dict) else {}
                rels = ev.get('relations') if isinstance(ev.get('relations'), list) else []
                slim.append({
                    'rank': row.get('rank'),
                    'node_id': row.get('node_id'),
                    'title': row.get('title'),
                    'score': row.get('score'),
                    'is_seed': ev.get('is_seed'),
                    'adjacent_to_seed': ev.get('adjacent_to_seed'),
                    'relations': rels[:3],
                })
            item['ranking'] = slim
            item['ranking_total'] = len(ranking)
            item['ranking_truncated'] = max(0, len(ranking) - len(slim))

        # 推荐：只保留排序与证据，不把每条都重复的 parameters 塞进 prompt。
        recs = item.get('recommendations')
        if isinstance(recs, list) and recs:
            slim = []
            for row in recs[:_MAX_RECS]:
                if not isinstance(row, dict):
                    continue
                ev = row.get('evidence')
                if isinstance(ev, list):
                    ev = ev[:_MAX_REC_EVIDENCE]
                slim.append({
                    'rank': row.get('rank'),
                    'movie_id': row.get('movie_id'),
                    'title': row.get('title'),
                    'score': row.get('score'),
                    'score_probability': row.get('score_probability'),
                    'algorithm': row.get('algorithm'),
                    'algorithm_version': row.get('algorithm_version'),
                    'evidence': ev,
                })
            item['recommendations'] = slim
            item['recommendations_total'] = len(recs)
            item['recommendations_truncated'] = max(0, len(recs) - len(slim))

        uid = item.get('user_id')
        if uid is not None:
            heard_users.append(uid)
        algos.append(item)

    if not requested:
        seen = set()
        for uid in heard_users:
            key = str(uid)
            if key not in seen:
                seen.add(key)
                requested.append(uid)
    if not requested and plan_user is not None:
        requested = [plan_user]

    target = result.get('target')
    if target is None:
        for a in algos:
            if a.get('target') is not None:
                target = a.get('target')
                break

    return {
        'task_id': record.get('task_id'),
        'task_type': (result.get('task_type') or plan.get('task_type')
                      or record.get('task_type')),
        'status': record.get('status'),
        'data_version': result.get('data_version'),
        'profile_version': result.get('profile_version'),
        'analysis_version': result.get('analysis_version'),
        'T1': result.get('T1'), 'T2': result.get('T2'),
        'requested_user_ids': requested,
        'target': target,
        'result_versions': result.get('result_versions'),
        'algorithms': algos,
    }


def _state_evidence(record):
    """进行中 / 已失败任务的只读证据：状态、阶段、错误与已完成部分结果。"""
    plan = record.get('plan') or {}
    result = record.get('result') or {}
    task_type = (record.get('task_type') or plan.get('task_type')
                 or result.get('task_type'))
    is_analysis = task_type in _ANALYSIS_TYPES
    ev = {
        'task_id': record.get('task_id'),
        'task_type': task_type,
        'status': record.get('status'),
        'stage': record.get('stage'),
        'message': record.get('message'),
        'prompt': record.get('prompt'),
        'understanding': plan.get('notes'),
        'data_version': plan.get('data_version') or result.get('data_version'),
        'profile_version': plan.get('profile_version') or result.get('profile_version'),
        'graph_version': plan.get('graph_version') or result.get('graph_version'),
    }
    err = record.get('error')
    if isinstance(err, dict):
        ev['error'] = err
        code = err.get('code')
        if code in FAILURE_GUIDANCE:
            ev['failure_guidance'] = FAILURE_GUIDANCE[code]
    if record.get('status') == FAILED and result:
        try:
            if is_analysis or result.get('results'):
                ev['partial_result'] = _analysis_evidence(record)
            else:
                ev['partial_result'] = build_evidence(record)
        except Exception:
            # 证据裁剪失败不影响对话；保留原始错误信息即可
            pass
    return ev


def answer(record, question, history=None):
    """
    返回 (answer_text, source)。

    source ∈ state / llm / unavailable：
      · state        未配置大模型时，对未完成 / 已失败任务如实报告状态与失败环节
      · llm          大模型基于任务证据生成的回答（成功 / 进行中 / 失败均可用）
      · unavailable  大模型不可用或调用失败 —— 明确说明，不退回模板

    模板答案已按团队决定移除：有模型时语言表达一律交给大模型；
    模型不可用时如实说明，绝不用规则拼一段看似完整的答案顶替。
    """
    q = (question or '').strip()
    status = record.get('status')
    task_type = record.get('task_type') or record.get('plan', {}).get('task_type')
    is_analysis = task_type in _ANALYSIS_TYPES

    # ---- 未配置大模型：状态类任务给出确定性事实说明，成功任务明确不可用 ----
    if not llm.enabled():
        if status in (PENDING, RUNNING):
            stage = record.get('stage')
            if is_analysis:
                text = ('分析任务尚未完成（状态 %s，环节：%s）。聚类拟合可能需要数分钟。'
                        % (status, stage or '排队中'))
            else:
                text = ('任务尚未完成（当前状态 %s，环节：%s）。完成后即可追问结果。'
                        % (status, stage or '排队中'))
            notes = record.get('plan', {}).get('notes') or ''
            if notes:
                text += '\nAgent 对本需求的理解：' + (
                    ' '.join(notes) if isinstance(notes, list) else notes)
            return text, 'state'
        if status == FAILED:
            return '\n'.join(failure_answer(record)), 'state'
        return UNAVAILABLE_TEXT, 'unavailable'

    # ---- 有模型：成功 / 进行中 / 失败任务统一进入对话，证据只含真实字段 ----
    if status in (PENDING, RUNNING, FAILED):
        evidence = _state_evidence(record)
    else:
        evidence = _analysis_evidence(record) if is_analysis else build_evidence(record)
    # 多轮：把同一任务的既有问答带上，让"那第二个呢？"这类指代能接上
    text = llm.answer_question(q, evidence, max_tokens=1024, history=history)
    if not text:
        return LLM_FAILED_TEXT, 'unavailable'
    return text, 'llm'
