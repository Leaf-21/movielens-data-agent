#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
知识图谱状态检查（成员B，任务书 §3.3 / 接口规范 §3.3）

职责：在推荐 / 图挖掘 / 链接分析执行**之前**统一判定图谱是否可用。
未通过则返回 GRAPH_NOT_READY 或 VERSION_MISMATCH，**绝不降级为示例数据**。

图谱由成员A 构建。本模块只做"读状态 + 校验"，不构建图谱。
成员A 的图谱状态登记文件约定为 agent/artifacts/knowledge_graph/status.json，
若该文件不存在则视为未就绪——这是**如实反映**，不是错误掩盖。

登记文件期望结构（与成员A 约定，见 reports/iteration3/接口协作记录.md）：
  {
    "graph_version": "graph-v1",
    "schema_version": "kg-schema-v1",
    "status": "SUCCESS",              # SUCCESS / BUILDING / FAILED
    "validation": {"passed": true, "checks": [...]},
    "entity_counts": {"user": n, "movie": n, "genre": n},
    "relationship_counts": {"rated": n, "has_genre": n},
    "train_cutoff": "2000-11-22",
    "built_at": "...",
    "code_version": "..."
  }
"""

import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_SRC_DIR = os.path.join(os.path.dirname(_HERE), 'src')
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

import config                                               # noqa: E402
from errors import (GRAPH_NOT_READY, VERSION_MISMATCH,      # noqa: E402
                    UPSTREAM_ARTIFACT_MISSING)


class GraphNotReady(Exception):
    """图谱不可用。携带接口规范 §8 的错误对象字段。"""

    def __init__(self, code, message, details=None, stage='GRAPH_CHECK'):
        super(GraphNotReady, self).__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}
        self.stage = stage

    def to_error_dict(self):
        return {'code': self.code, 'message': self.message,
                'stage': self.stage, 'details': self.details}


def status_path(acfg=None):
    """图谱状态登记文件路径（可在 analysis.json 覆盖）。"""
    acfg = acfg or config.load_analysis()
    rel = ((acfg.get('graph') or {}).get('status_file')
           or 'agent/artifacts/knowledge_graph/status.json')
    return config.resolve_repo_path(rel)


def read_status(acfg=None):
    """
    读取图谱状态。文件缺失 -> None（未构建）。

    不抛异常：由 check() 决定如何转成错误对象。
    """
    p = status_path(acfg)
    if not os.path.isfile(p):
        return None, p
    try:
        with open(p, 'r', encoding='utf-8') as f:
            return json.load(f), p
    except (IOError, OSError, ValueError) as e:
        return {'__parse_error__': str(e)}, p


def check(requested_version=None, acfg=None):
    """
    图谱前置检查。通过返回状态 dict；不通过抛 GraphNotReady。

    检查顺序（任一不通过即停止，不继续降级）：
      1. 状态文件存在
      2. 状态为 SUCCESS
      3. validation.passed 为真
      4. graph_version 与请求/登记一致
      5. 训练截止时间与 rules.json 的 T1 一致（防混用不同时间边界）
      6. 实体/关系计数非零
    """
    acfg = acfg or config.load_analysis()
    st, path = read_status(acfg)

    if st is None:
        raise GraphNotReady(
            GRAPH_NOT_READY,
            '知识图谱尚未构建：未找到状态登记文件 %s。'
            '推荐 / 图挖掘 / 链接分析必须先完成图谱构建与校验。' % path,
            {'status_file': path, 'hint': '由成员A 执行图谱构建'})

    if isinstance(st, dict) and '__parse_error__' in st:
        raise GraphNotReady(
            GRAPH_NOT_READY,
            '图谱状态登记文件无法解析：%s' % st['__parse_error__'],
            {'status_file': path})

    registered = acfg.get('graph', {}).get('graph_version')
    gv = st.get('graph_version')

    if str(st.get('status')).upper() != 'SUCCESS':
        raise GraphNotReady(
            GRAPH_NOT_READY,
            '知识图谱状态为 %r（需 SUCCESS 才可执行分析任务）'
            % st.get('status'),
            {'status_file': path, 'status': st.get('status'),
             'validation': st.get('validation')})

    val = st.get('validation') or {}
    if not val.get('passed'):
        failed = [c for c in (val.get('checks') or [])
                  if isinstance(c, dict) and not c.get('passed')]
        raise GraphNotReady(
            GRAPH_NOT_READY,
            '知识图谱未通过构建校验（validation.passed != true）',
            {'status_file': path, 'failed_checks': failed[:20],
             'n_failed': len(failed)})

    want = (requested_version or registered)
    if want and gv != want:
        raise GraphNotReady(
            VERSION_MISMATCH,
            '图谱版本不匹配：请求/登记 %r，实际 %r；'
            '分析任务必须使用同一图谱版本' % (want, gv),
            {'requested': want, 'actual': gv, 'status_file': path})

    # 训练截止时间一致性
    try:
        rcfg = config.load_rules()
        t1 = config.epoch_to_date(int(rcfg['time']['T1_epoch']))
    except Exception:
        t1 = None
    cutoff = st.get('train_cutoff')
    if t1 and cutoff and str(cutoff) != str(t1):
        raise GraphNotReady(
            VERSION_MISMATCH,
            '图谱训练截止时间 %r 与项目登记的 T1=%r 不一致，'
            '可能混入了验证/测试期关系' % (cutoff, t1),
            {'graph_train_cutoff': cutoff, 'project_T1': t1,
             'status_file': path})

    ents = st.get('entity_counts') or {}
    rels = st.get('relationship_counts') or {}
    if not (sum(v for v in ents.values() if isinstance(v, int)) > 0
            and sum(v for v in rels.values() if isinstance(v, int)) > 0):
        raise GraphNotReady(
            UPSTREAM_ARTIFACT_MISSING,
            '图谱实体或关系计数为 0，图谱虽标记 SUCCESS 但内容为空，拒绝执行',
            {'entity_counts': ents, 'relationship_counts': rels,
             'status_file': path})

    return st


def graph_version(acfg=None):
    """当前生效的图谱版本（优先状态文件，其次 analysis.json 登记）。"""
    acfg = acfg or config.load_analysis()
    st, _p = read_status(acfg)
    if st and st.get('graph_version'):
        return st['graph_version']
    return (acfg.get('graph') or {}).get('graph_version')
