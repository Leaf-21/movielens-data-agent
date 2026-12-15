#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
迭代四统一工具调用适配器（成员C）

invokeTool(toolName, input) -> ToolResult

职责（接口与结果规范 §六、任务书 §三.1）：
  1. 白名单校验（仅 evaluate_pca_for_genre / evaluate_kmeans_for_genre）；
  2. 入参 schema 校验（拒绝 genres 多类型；拒绝未定义字段/缺少版本）；
  3. 由 Harness 注入 experiment_run_id 与 output_uri（模型/程序传入的旧值被覆盖并记录）；
  4. 同一 run_id 内同一 (tool, genre) 只允许实际执行一次；重复调用明确拒绝；
  5. 记录调用序号、工具名、参数摘要、开始/结束时间、耗时、状态、报告引用；
  6. 原样返回业务工具的统一信封，不生成或改写任何指标。
"""

import datetime
import hashlib
import json
import os
import time

from .registry import (
    INJECTED_FIELDS, SHARED_INPUT_FIELDS,
    ToolInputError, ToolNotAllowedError, output_uri_for,
)


def _utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime(
        '%Y-%m-%dT%H:%M:%S.%fZ')


def _canonical_sha256(obj):
    try:
        data = json.dumps(obj, ensure_ascii=False, sort_keys=True,
                          separators=(',', ':'), default=str).encode('utf-8')
        return hashlib.sha256(data).hexdigest()
    except Exception:
        return None


def _as_str(v):
    return v.strip() if isinstance(v, str) and v.strip() else None


def make_error_envelope(tool_name, raw_input=None, status='INVALID_INPUT',
                        code='INVALID_INPUT', message='', details=None,
                        experiment_run_id=None):
    """适配器/运行器层的统一信封错误（不冒充业务工具的真实结果）。"""
    raw = raw_input if isinstance(raw_input, dict) else {}
    return {
        'status': status,
        'tool_name': tool_name,
        'genre': raw.get('genre') if isinstance(raw.get('genre'), str) else None,
        'experiment_run_id': experiment_run_id or _as_str(
            raw.get('experiment_run_id')),
        'data_version': _as_str(raw.get('data_version')),
        'profile_version': _as_str(raw.get('profile_version')),
        'split_id': _as_str(raw.get('split_id')),
        'tool_version': 'harness-adapter-v1',
        'summary': {},
        'report_uri': None,
        'detail_uri': None,
        'metrics': {},
        'error': {
            'code': code,
            'message': message,
            'details': details or {},
        },
        'warnings': [],
    }


class HarnessAdapter(object):
    """标准模式与 PTC 模式共用的工具调用适配器。"""

    def __init__(self, registry, experiment_run_id, trajectory_path=None):
        self.registry = registry
        self.experiment_run_id = experiment_run_id
        self.trajectory_path = trajectory_path
        self.records = []
        self._seen = set()
        if trajectory_path:
            parent = os.path.dirname(os.path.abspath(trajectory_path))
            if parent:
                os.makedirs(parent, exist_ok=True)

    # -- 轨迹 -------------------------------------------------------------
    def _append_record(self, record):
        self.records.append(record)
        if self.trajectory_path:
            with open(self.trajectory_path, 'a', encoding='utf-8') as f:
                f.write(json.dumps(record, ensure_ascii=False) + '\n')

    def write_trajectory(self, path=None):
        target = path or self.trajectory_path
        if not target:
            raise ValueError('未指定轨迹输出路径')
        parent = os.path.dirname(os.path.abspath(target))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(target, 'w', encoding='utf-8') as f:
            for rec in self.records:
                f.write(json.dumps(rec, ensure_ascii=False) + '\n')
        return target

    # -- 统计 -------------------------------------------------------------
    def stats(self):
        executed = [r for r in self.records if r.get('executed')]
        statuses = {}
        for r in executed:
            st = r.get('status') or 'UNKNOWN'
            statuses[st] = statuses.get(st, 0) + 1
        return {
            'attempt_count': len(self.records),
            'business_tool_call_count': len(executed),
            'rejected_call_count': len(self.records) - len(executed),
            'status_counts': statuses,
            'total_tool_duration_ms': sum(
                r.get('duration_ms', 0) for r in executed),
            'tool_durations_ms': [r.get('duration_ms') for r in executed],
        }

    def records_since(self, start_index):
        return self.records[start_index:]

    # -- 统一调用入口 -----------------------------------------------------
    def invoke_tool(self, tool_name, tool_input):
        seq = len(self.records) + 1
        start_iso = _utc_now()
        start_mono = time.perf_counter()
        raw = tool_input if isinstance(tool_input, dict) else {}
        raw_genre = raw.get('genre') if isinstance(raw.get('genre'), str) else None
        overridden = []

        def record_and_return(result, executed, normalized=None, payload=None,
                              error=None):
            duration_ms = int(round((time.perf_counter() - start_mono) * 1000))
            rec = {
                'call_seq': seq,
                'business_call_index': (
                    sum(1 for r in self.records if r.get('executed')) + 1
                    if executed else None),
                'experiment_run_id': self.experiment_run_id,
                'tool_name': tool_name,
                'genre': (payload or normalized or {}).get(
                    'genre', raw_genre),
                'input_summary': {
                    k: (payload or normalized or {}).get(k)
                    for k in (SHARED_INPUT_FIELDS + INJECTED_FIELDS)
                },
                'injected': {
                    'experiment_run_id': self.experiment_run_id,
                    'output_uri': (payload or {}).get('output_uri'),
                },
                'overridden_input_fields': list(overridden),
                'started_at': start_iso,
                'ended_at': _utc_now(),
                'duration_ms': duration_ms,
                'executed': bool(executed),
                'status': result.get('status'),
                'report_uri': result.get('report_uri'),
                'detail_uri': result.get('detail_uri'),
                'error': error if error is not None else result.get('error'),
                'result_sha256': _canonical_sha256(result) if result is not None else None,
            }
            self._append_record(rec)
            return result

        # 1) 白名单
        if not self.registry.is_allowed(tool_name):
            err = ToolNotAllowedError(
                '工具不在白名单内: %r' % (tool_name,),
                {'tool_name': tool_name, 'allowed_tools': self.registry.names()})
            result = make_error_envelope(
                tool_name, raw, status='INVALID_INPUT',
                code='TOOL_NOT_ALLOWED', message=err.message,
                details=err.details,
                experiment_run_id=self.experiment_run_id)
            return record_and_return(result, False, error=err.to_error())

        # 2) 模型/程序若自带注入字段：剥离并记录，随后由 Harness 覆盖
        if isinstance(tool_input, dict):
            stripped = dict(tool_input)
            for field in INJECTED_FIELDS:
                if field in stripped:
                    stripped.pop(field)
                    overridden.append(field)
            raw_for_validation = stripped
        else:
            raw_for_validation = tool_input

        # 3) schema 校验
        try:
            normalized = self.registry.validate_input(
                tool_name, raw_for_validation)
        except ToolInputError as e:
            result = make_error_envelope(
                tool_name, raw, status='INVALID_INPUT', code=e.code,
                message=e.message, details=e.details,
                experiment_run_id=self.experiment_run_id)
            return record_and_return(result, False, error=e.to_error())

        # 4) 注入 run_id / output_uri 与同 run 内重复类型保护
        try:
            output_uri = output_uri_for(
                self.experiment_run_id, tool_name, normalized['genre'])
        except ToolInputError as e:
            result = make_error_envelope(
                tool_name, raw, status='INVALID_INPUT', code=e.code,
                message=e.message, details=e.details,
                experiment_run_id=self.experiment_run_id)
            return record_and_return(result, False, error=e.to_error())

        payload = dict(normalized)
        payload['experiment_run_id'] = self.experiment_run_id
        payload['output_uri'] = output_uri

        dedup_key = (tool_name, normalized['genre'])
        if dedup_key in self._seen:
            err = ToolInputError(
                '同一 run 内该工具/类型已执行过，禁止重复调用: %s / %s'
                % (tool_name, normalized['genre']),
                {'tool_name': tool_name, 'genre': normalized['genre'],
                 'experiment_run_id': self.experiment_run_id})
            result = make_error_envelope(
                tool_name, raw, status='INVALID_INPUT', code='DUPLICATE_CALL',
                message=err.message, details=err.details,
                experiment_run_id=self.experiment_run_id)
            return record_and_return(result, False, normalized=normalized,
                                     payload=payload, error=err.to_error())

        handler = self.registry.handler_for(tool_name)
        if handler is None:
            result = make_error_envelope(
                tool_name, raw, status='FAILED', code='TOOL_NOT_IMPLEMENTED',
                message='工具已登记但尚未接入执行器: %s' % tool_name,
                details={'tool_name': tool_name},
                experiment_run_id=self.experiment_run_id)
            return record_and_return(result, False, normalized=normalized,
                                     payload=payload,
                                     error=result['error'])

        self._seen.add(dedup_key)
        try:
            result = handler(payload)
        except Exception as e:  # 业务工具异常：如实返回 FAILED
            result = make_error_envelope(
                tool_name, raw, status='FAILED', code='TOOL_EXECUTION_ERROR',
                message='工具执行异常: %s: %s' % (type(e).__name__, e),
                details={'tool_name': tool_name},
                experiment_run_id=self.experiment_run_id)
            return record_and_return(result, True, normalized=normalized,
                                     payload=payload, error=result['error'])

        if not isinstance(result, dict):
            result = make_error_envelope(
                tool_name, raw, status='FAILED', code='INVALID_TOOL_RESULT',
                message='工具返回值不是对象，无法作为统一信封',
                details={'tool_name': tool_name, 'result_type': type(result).__name__},
                experiment_run_id=self.experiment_run_id)
            return record_and_return(result, True, normalized=normalized,
                                     payload=payload, error=result['error'])
        if 'status' not in result:
            result = make_error_envelope(
                tool_name, raw, status='FAILED', code='INVALID_TOOL_RESULT',
                message='工具返回缺少 status 字段',
                details={'tool_name': tool_name},
                experiment_run_id=self.experiment_run_id)
            return record_and_return(result, True, normalized=normalized,
                                     payload=payload, error=result['error'])

        # 原样返回业务工具结果（不复制、不改写任何字段）
        return record_and_return(result, True, normalized=normalized,
                                 payload=payload)

    # 任务书抽象名别名
    def invokeTool(self, toolName, input):  # noqa: N802 - 对外协议名
        return self.invoke_tool(toolName, input)
