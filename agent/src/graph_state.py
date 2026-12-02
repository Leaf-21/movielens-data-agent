#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
知识图谱状态检查（成员B，任务书 §3.3 / 接口规范 §3.3）

职责：在推荐 / 图挖掘 / 链接分析执行**之前**统一判定图谱是否可用。
未通过则返回 GRAPH_NOT_READY 或 VERSION_MISMATCH，**绝不降级为示例数据**。

图谱由成员A 构建。本模块只做"读状态 + 校验"，不构建图谱。
支持两种登记来源（按顺序）：

  1. agent/artifacts/knowledge_graph/status.json —— 原有约定（analysis.json 的
     graph.status_file 可覆盖）；status 取值 SUCCESS / BUILDING / FAILED。
  2. data/graphs/<graph_version>/manifest.json —— 成员A 图谱构建工具实际产出的
     工件清单；其中 status 取值为 PUBLISHED / BUILDING / FAILED，且没有
     train_cutoff 字段，训练期截止由 T1_epoch 换算得到。

第 2 种来源是成员A 的真实产物。第 1 种文件由任何一侧写入都兼容，便于过渡期
同时存在；两者都在时以 status_file 为准，避免同一份图谱出现两种口径。

登记文件期望结构（status.json 口径；manifest.json 会被归一化成同一形状）：
  {
    "graph_version": "20261201_001",
    "schema_version": "graph-schema-v1",
    "status": "SUCCESS",              # SUCCESS / PUBLISHED 视为就绪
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

STATUS_FILE_DEFAULT = 'agent/artifacts/knowledge_graph/status.json'
GRAPHS_DIR_DEFAULT = 'data/graphs'
READY_STATUSES = ('SUCCESS', 'PUBLISHED')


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
           or STATUS_FILE_DEFAULT)
    return config.resolve_repo_path(rel)


def graphs_dir(acfg=None):
    """成员A 图谱产物根目录（data/graphs，可在 analysis.json 覆盖）。"""
    acfg = acfg or config.load_analysis()
    rel = (acfg.get('graph') or {}).get('graphs_dir') or GRAPHS_DIR_DEFAULT
    return config.resolve_repo_path(rel)


def _manifest_path(version, acfg=None):
    return os.path.join(graphs_dir(acfg), version, 'manifest.json')


def has_artifact(version, acfg=None):
    """该版本在 data/graphs 下是否有可读的 manifest。"""
    if not version:
        return False
    return os.path.isfile(_manifest_path(version, acfg))


def latest_registered(acfg=None):
    """versions.json 登记的图谱最新版本（读不到返回 None）。"""
    try:
        reg = config.load_versions_registry()
    except Exception:
        return None
    return (reg.get('graph_versions') or {}).get('_latest')


def artifact_versions(acfg=None):
    """data/graphs 下带 manifest.json 的版本。

    顺序：analysis.json 登记的版本 → versions.json 的最新版本 → 其余按
    manifest 修改时间从新到旧。避免目录名排序把 mini-dev-001 之类排到前面。
    """
    root = graphs_dir(acfg)
    names = []
    if os.path.isdir(root):
        for name in os.listdir(root):
            if os.path.isfile(os.path.join(root, name, 'manifest.json')):
                names.append(name)
    prefer = []
    for v in ((acfg.get('graph') or {}).get('graph_version'),
              latest_registered(acfg)):
        if v and v in names and v not in prefer:
            prefer.append(v)
    rest = [n for n in names if n not in prefer]

    def _mtime(name):
        try:
            return os.path.getmtime(os.path.join(root, name, 'manifest.json'))
        except OSError:
            return 0.0

    rest.sort(key=_mtime, reverse=True)
    return prefer + rest


def _from_manifest(manifest, path):
    """把成员A 的 manifest.json 归一化成 status.json 的形状。"""
    t1_date = None
    if manifest.get('T1_epoch') is not None:
        try:
            t1_date = config.epoch_to_date(manifest['T1_epoch'])
        except (TypeError, ValueError, OSError):
            t1_date = None
    return {
        'graph_version': manifest.get('graph_version'),
        'schema_version': manifest.get('schema_version'),
        'status': manifest.get('status'),
        'validation': manifest.get('validation') or {},
        'entity_counts': manifest.get('entity_counts') or {},
        'relationship_counts': manifest.get('relationship_counts') or {},
        'train_cutoff': (manifest.get('train_cutoff') or t1_date
                         or manifest.get('T1')),
        'T1_epoch': manifest.get('T1_epoch'),
        'built_at': manifest.get('build_time') or manifest.get('built_at'),
        'code_version': manifest.get('code_version'),
        'artifact_dir': os.path.dirname(path),
        'coverage': manifest.get('coverage'),
        'anomaly_count': manifest.get('anomaly_count'),
        '__source__': 'manifest',
        '__manifest__': manifest,
    }


def _load_json(path):
    with open(path, 'r', encoding='utf-8') as f:
        return json.load(f)


def read_status(acfg=None):
    """
    读取图谱状态。返回 (doc, path)；找不到任何来源时返回 (None, 首选路径)。

    doc 里的 __source__ 标明来源：'status'（约定文件）或 'manifest'（成员A 工件）。
    不抛异常：由 check() 决定如何转成错误对象。
    """
    acfg = acfg or config.load_analysis()
    p = status_path(acfg)
    # 显式指定 status_file（开发配置/测试夹具）视为"只认这份状态"：
    # 文件缺失就报未就绪，不再回落到 data/graphs 的 manifest，
    # 否则开发配置会被真实图谱"顶替"，测试也会误判。
    explicit = bool((acfg.get('graph') or {}).get('status_file'))

    if os.path.isfile(p):
        try:
            doc = _load_json(p)
        except (IOError, OSError, ValueError) as e:
            return {'__parse_error__': str(e), '__source__': 'status'}, p
        if isinstance(doc, dict):
            doc.setdefault('__source__', 'status')
        return doc, p

    if explicit:
        return None, p

    for version in artifact_versions(acfg):
        mp = _manifest_path(version, acfg)
        try:
            manifest = _load_json(mp)
        except (IOError, OSError, ValueError):
            continue
        if isinstance(manifest, dict):
            return _from_manifest(manifest, mp), mp
    return None, p


def _version_conflict(doc_version, acfg):
    """
    未显式请求版本时，判定 doc_version 与登记口径是否冲突。

    返回 (want, reason)：
      - want 为 None 表示无冲突（登记值是占位符或没有可比对的登记）；
      - want 非空表示应使用该登记版本，调用方据此报 VERSION_MISMATCH。
    """
    registered = (acfg.get('graph') or {}).get('graph_version')
    latest = latest_registered(acfg)
    if registered and registered != doc_version and has_artifact(registered, acfg):
        return registered, 'analysis.json 登记了另一份已存在的图谱'
    if latest and latest != doc_version and has_artifact(latest, acfg):
        return latest, 'versions.json 登记的最新图谱不是当前读取的版本'
    if registered and registered == doc_version:
        return None, None
    if registered and not has_artifact(registered, acfg):
        # 登记值是占位符（如 graph-v1），以产物 meta 为准
        return None, None
    return None, None


def check(requested_version=None, acfg=None):
    """
    图谱前置检查。通过返回状态 dict；不通过抛 GraphNotReady。

    检查顺序（任一不通过即停止，不继续降级）：
      1. 状态来源存在（status.json 或 data/graphs/<v>/manifest.json）
      2. 状态为 SUCCESS 或 PUBLISHED
      3. validation.passed 为真
      4. graph_version 与请求/登记一致
      5. 训练截止时间与 rules.json 的 T1 一致（防混用不同时间边界）
      6. 实体/关系计数非零
    """
    acfg = acfg or config.load_analysis()
    st, path = read_status(acfg)

    if st is None:
        graph_cfg = acfg.get('graph') or {}
        if graph_cfg.get('status_file'):
            # 显式配置了状态文件：只认它，不回落到 data/graphs（开发/测试常用）
            message = ('知识图谱尚未构建：显式指定的状态登记文件 %s 不存在，'
                       '本配置不回落到 %s/<版本>/manifest.json。'
                       '推荐 / 图挖掘 / 链接分析必须先完成图谱构建与校验。'
                       % (path, graphs_dir(acfg)))
        else:
            message = ('知识图谱尚未构建：未找到状态登记文件 %s，也未找到 %s/<版本>/manifest.json。'
                       '推荐 / 图挖掘 / 链接分析必须先完成图谱构建与校验。'
                       % (path, graphs_dir(acfg)))
        raise GraphNotReady(
            GRAPH_NOT_READY, message,
            {'status_file': path, 'graphs_dir': graphs_dir(acfg),
             'hint': '由成员A 执行图谱构建（graph_build.py）'})

    if isinstance(st, dict) and '__parse_error__' in st:
        raise GraphNotReady(
            GRAPH_NOT_READY,
            '图谱状态登记文件无法解析：%s' % st['__parse_error__'],
            {'status_file': path})

    gv = st.get('graph_version')
    status = str(st.get('status')).upper()
    if status not in READY_STATUSES:
        raise GraphNotReady(
            GRAPH_NOT_READY,
            '知识图谱状态为 %r（需 SUCCESS 或 PUBLISHED 才可执行分析任务）'
            % st.get('status'),
            {'status_file': path, 'status': st.get('status'),
             'source': st.get('__source__'),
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

    if requested_version:
        if gv != requested_version:
            raise GraphNotReady(
                VERSION_MISMATCH,
                '图谱版本不匹配：请求 %r，实际 %r；'
                '分析任务必须使用同一图谱版本'
                % (requested_version, gv),
                {'requested': requested_version, 'actual': gv,
                 'status_file': path})
    else:
        # 显式 status_file 的配置（开发/测试）不与 versions.json 的 _latest 比对：
        # 那份登记描述的是真实图谱，和夹具不是同一份东西。
        explicit = bool((acfg.get('graph') or {}).get('status_file'))
        want, reason = (None, None) if explicit else _version_conflict(gv, acfg)
        if want:
            raise GraphNotReady(
                VERSION_MISMATCH,
                '图谱版本不匹配：当前读取 %r，但%s为 %r；'
                '分析任务必须使用同一图谱版本'
                % (gv, reason, want),
                {'registered': (acfg.get('graph') or {}).get('graph_version'),
                 'latest': latest_registered(acfg),
                 'actual': gv, 'status_file': path})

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
            '图谱实体或关系计数为 0，图谱虽标记就绪但内容为空，拒绝执行',
            {'entity_counts': ents, 'relationship_counts': rels,
             'status_file': path})

    return st


def graph_version(acfg=None):
    """当前生效的图谱版本（优先状态来源，其次 analysis.json 登记）。"""
    acfg = acfg or config.load_analysis()
    st, _p = read_status(acfg)
    if st and st.get('graph_version'):
        return st['graph_version']
    return (acfg.get('graph') or {}).get('graph_version')
