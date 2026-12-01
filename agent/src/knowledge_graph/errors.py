#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""知识图谱错误码与异常（成员A，迭代三）。

与迭代二 ``agent/tools/common/common.py`` 的 ``AnalysisError`` 保持**同一形状**
（``code`` / ``message`` / ``details`` / ``to_error_dict()``），但错误码取
``docs/迭代三/分工/迭代三接口规范.md §8`` 登记的迭代三码表（外加迭代二
通用码作为兜底）。两者刻意分开：

- 迭代二的码表由成员B维护，改名会破坏迭代一/二既有调用；
- 迭代三新增 ``GRAPH_*`` / ``UPSTREAM_ARTIFACT_MISSING`` / ``TIME_BOUNDARY_INVALID``
  等码，只作用于图谱与推荐链路。

工具层（``agent/tools/knowledge_graph/*``）在子进程里抛本异常，CLI 按统一协议
打印 ``{"status": "FAILED", "error": {...}}`` 并以退出码 2 结束，调度层原样转写。
"""

# --- 迭代三新增（接口规范 §8）------------------------------------------------
INVALID_REQUEST = 'INVALID_REQUEST'
UPSTREAM_ARTIFACT_MISSING = 'UPSTREAM_ARTIFACT_MISSING'
VERSION_MISMATCH = 'VERSION_MISMATCH'
TIME_BOUNDARY_INVALID = 'TIME_BOUNDARY_INVALID'
GRAPH_NOT_READY = 'GRAPH_NOT_READY'
EMPTY_PROJECTION = 'EMPTY_PROJECTION'
UNKNOWN_USER = 'UNKNOWN_USER'
UNKNOWN_MOVIE = 'UNKNOWN_MOVIE'
INSUFFICIENT_HISTORY = 'INSUFFICIENT_HISTORY'
INSUFFICIENT_CANDIDATES = 'INSUFFICIENT_CANDIDATES'
NO_VALID_CONNECTION = 'NO_VALID_CONNECTION'
ALGORITHM_NOT_READY = 'ALGORITHM_NOT_READY'
ALGORITHM_FAILED = 'ALGORITHM_FAILED'
INTERNAL_ERROR = 'INTERNAL_ERROR'

# --- 与迭代二共用的通用码（成员A 任务书 §4.4 / 接口规范 §8）------------------
DATA_UNAVAILABLE = 'DATA_UNAVAILABLE'
INVALID_PARAMETER = 'INVALID_PARAMETER'
MODEL_NOT_FOUND = 'MODEL_NOT_FOUND'

# --- 迭代三内部细分码（图谱构建链路专用，前端可按 GRAPH_NOT_READY 兜底）-------
# 构建请求本身合法、但产出的图未通过 7 项校验：绝不允许发布，因此与
# GRAPH_NOT_READY（查询阶段）区分开，避免把"构建失败"显示成"图谱不存在"。
GRAPH_VALIDATION_FAILED = 'GRAPH_VALIDATION_FAILED'

ERROR_CODES = (
    INVALID_REQUEST, UPSTREAM_ARTIFACT_MISSING, VERSION_MISMATCH,
    TIME_BOUNDARY_INVALID, GRAPH_NOT_READY, EMPTY_PROJECTION, UNKNOWN_USER,
    UNKNOWN_MOVIE, INSUFFICIENT_HISTORY, INSUFFICIENT_CANDIDATES,
    NO_VALID_CONNECTION, ALGORITHM_NOT_READY, ALGORITHM_FAILED, INTERNAL_ERROR,
    DATA_UNAVAILABLE, INVALID_PARAMETER, MODEL_NOT_FOUND,
    GRAPH_VALIDATION_FAILED,
)


class GraphError(Exception):
    """图谱/推荐链路失败：必须携带登记过的错误码，绝不伪造成功结果。"""

    def __init__(self, code, message, details=None, stage=None):
        assert code in ERROR_CODES, '未登记的错误码: %r' % code
        super(GraphError, self).__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}
        self.stage = stage

    def to_error_dict(self):
        d = {'code': self.code, 'message': self.message}
        if self.stage:
            d['stage'] = self.stage
        if self.details:
            d['details'] = self.details
        return d


# 别名：工具层按迭代二习惯写 `from knowledge_graph.errors import KGError`
KGError = GraphError

__all__ = ['GraphError', 'KGError', 'ERROR_CODES'] + list(ERROR_CODES)
