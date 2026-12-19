#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
迭代四 Token usage 解析与组级汇总（成员C）

口径（M0 第 13 项 / 对照实验规范 §五）：
  · 服务端 usage（OpenAI 兼容参考映射）：
      input_tokens  <- prompt_tokens
      output_tokens <- completion_tokens
      total_tokens  <- total_tokens
      request_id    <- 响应 id
  · 保留原始 usage 全部子字段（prompt_tokens_details / completion_tokens_details 等）；
  · 缺失字段为 None 并写入 missing_fields，标注「不可获取」；不估算、不填 0；
  · 服务端无 total_tokens 但 input/output 均可得时：total = input+output，
    并标注 total_tokens_source='按 input+output 汇总'；
  · 组级汇总：可在全部请求字段齐全时求和；任一请求缺失则该组汇总为 None 并记录缺失数，
    不把部分和伪装成完整总量。
"""

import copy
import datetime
import json
import os

TOKEN_FIELDS = ('input_tokens', 'output_tokens', 'total_tokens')


def _utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime(
        '%Y-%m-%dT%H:%M:%S.%fZ')


def _valid_token(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, int) and v >= 0:
        return v
    return None


def extract_usage_record(response, experiment_id, mode, model_id,
                         timestamp=None):
    """从一次模型响应中提取逐请求 usage 记录（不估算）。"""
    raw_usage = None
    response_id = None
    response_model = None
    if isinstance(response, dict):
        u = response.get('usage')
        if isinstance(u, dict):
            raw_usage = copy.deepcopy(u)
        if isinstance(response.get('id'), str) and response.get('id').strip():
            response_id = response['id'].strip()
        if isinstance(response.get('model'), str) and response.get('model').strip():
            response_model = response['model'].strip()

    input_tokens = (_valid_token(raw_usage.get('prompt_tokens'))
                    if raw_usage is not None else None)
    output_tokens = (_valid_token(raw_usage.get('completion_tokens'))
                     if raw_usage is not None else None)
    total_tokens = (_valid_token(raw_usage.get('total_tokens'))
                    if raw_usage is not None else None)
    if total_tokens is not None:
        total_source = 'server'
    elif input_tokens is not None and output_tokens is not None:
        total_tokens = input_tokens + output_tokens
        total_source = '按 input+output 汇总'
    else:
        total_source = '不可获取'

    missing = []
    if input_tokens is None:
        missing.append('input_tokens')
    if output_tokens is None:
        missing.append('output_tokens')
    if total_tokens is None:
        missing.append('total_tokens')
    if response_id is None:
        missing.append('request_id')
    if model_id is None and response_model is None:
        missing.append('model_id')

    token_missing = any(f in missing for f in TOKEN_FIELDS)
    if raw_usage is None or (input_tokens is None and output_tokens is None
                             and total_tokens is None):
        usage_status = 'unavailable'
    elif token_missing:
        usage_status = 'partial'
    else:
        usage_status = 'complete'

    return {
        'experiment_id': experiment_id,
        'mode': mode,
        'model_id': model_id if model_id is not None else response_model,
        'response_model': response_model,
        'request_id': response_id,
        'timestamp': timestamp or _utc_now(),
        'input_tokens': input_tokens,
        'output_tokens': output_tokens,
        'total_tokens': total_tokens,
        'total_tokens_source': total_source,
        'usage_status': usage_status,
        'missing_fields': missing,
        'raw_usage': raw_usage,
    }


class UsageRecorder(object):
    """逐请求 usage 记录器；可选实时追加 JSONL。"""

    def __init__(self, path=None):
        self.path = path
        self.records = []
        if path:
            parent = os.path.dirname(os.path.abspath(path))
            if parent:
                os.makedirs(parent, exist_ok=True)

    def add(self, record):
        self.records.append(record)
        if self.path:
            with open(self.path, 'a', encoding='utf-8') as f:
                f.write(json.dumps(record, ensure_ascii=False) + '\n')
        return record

    def record_response(self, response, experiment_id, mode, model_id,
                        timestamp=None):
        rec = extract_usage_record(
            response, experiment_id, mode, model_id, timestamp=timestamp)
        return self.add(rec)

    def write_jsonl(self, path=None):
        target = path or self.path
        if not target:
            raise ValueError('未指定 usage 输出路径')
        parent = os.path.dirname(os.path.abspath(target))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(target, 'w', encoding='utf-8') as f:
            for rec in self.records:
                f.write(json.dumps(rec, ensure_ascii=False) + '\n')
        return target


def _sum_field(records, field):
    if not records:
        return None, len(records), '不可获取'
    vals = [r.get(field) for r in records]
    missing_count = sum(1 for v in vals if v is None)
    if missing_count:
        return None, missing_count, '不可获取'
    return sum(vals), 0, 'complete'


def summarize_usage(records, tool_stats=None, extra=None):
    """组级 usage 汇总；缺失字段不填 0，不用部分和冒充总量。"""
    records = list(records or [])
    input_total, input_missing, input_status = _sum_field(
        records, 'input_tokens')
    output_total, output_missing, output_status = _sum_field(
        records, 'output_tokens')
    total_total, total_missing, total_status = _sum_field(
        records, 'total_tokens')
    sources = sorted(set(r.get('total_tokens_source') or '不可获取'
                         for r in records))

    summary = {
        'model_request_count': len(records),
        'input_tokens_total': input_total,
        'output_tokens_total': output_total,
        'total_tokens_total': total_total,
        'tokens_status': {
            'input_tokens': input_status,
            'output_tokens': output_status,
            'total_tokens': total_status,
        },
        'missing_request_counts': {
            'input_tokens': input_missing,
            'output_tokens': output_missing,
            'total_tokens': total_missing,
        },
        'total_tokens_sources': sources,
        'usage_complete': bool(
            records and input_status == 'complete'
            and output_status == 'complete' and total_status == 'complete'),
        'unavailable_fields': sorted(
            set(f for r in records for f in (r.get('missing_fields') or []))),
        'ptc_program_token_note': (
            'PTC 程序生成 Token 已计入对应模型请求输出 Token，不单独重复计数'),
        'tool_call_count': None,
        'tool_attempt_count': None,
        'tool_total_duration_ms': None,
        'tool_durations_ms': [],
        'tool_status_counts': {},
    }
    if tool_stats is not None:
        summary.update({
            'tool_call_count': tool_stats.get('business_tool_call_count'),
            'tool_attempt_count': tool_stats.get('attempt_count'),
            'tool_total_duration_ms': tool_stats.get('total_tool_duration_ms'),
            'tool_durations_ms': tool_stats.get('tool_durations_ms', []),
            'tool_status_counts': tool_stats.get('status_counts', {}),
        })
    if extra:
        summary.update(extra)
    return summary


def summarize_agent_trace(trace, task_id, mode, tool_call_count=0,
                          tool_duration_ms=0):
    """把旧任务 agent_trace.usage 转成与 Harness 一致的 usage 记录与汇总。

    只读取服务端返回的 usage；缺失字段保持 None/不可获取，不估算、不填 0。
    """
    trace = trace if isinstance(trace, dict) else {}
    raw_usage = trace.get('usage')
    if isinstance(raw_usage, dict) and isinstance(raw_usage.get('raw'), dict):
        raw_usage = raw_usage.get('raw')
    if not isinstance(raw_usage, dict):
        raw_usage = {}
    model_id = trace.get('model')
    record = extract_usage_record(
        {'usage': raw_usage, 'model': model_id},
        task_id, mode, model_id)
    tool_stats = {
        'attempt_count': int(tool_call_count or 0),
        'business_tool_call_count': int(tool_call_count or 0),
        'rejected_call_count': 0,
        'status_counts': ({'SUCCESS': int(tool_call_count or 0)}
                          if tool_call_count else {}),
        'total_tool_duration_ms': int(tool_duration_ms or 0),
        'tool_durations_ms': [],
    }
    summary = summarize_usage([record], tool_stats=tool_stats)
    return record, summary


def write_usage_outputs(artifact_dir, records, tool_stats=None, extra=None):
    """把逐请求 usage JSONL 与组级汇总写入产物目录，返回 (requests_path, summary_path, summary)。"""
    os.makedirs(artifact_dir, exist_ok=True)
    requests_path = os.path.join(artifact_dir, 'usage_requests.jsonl')
    with open(requests_path, 'w', encoding='utf-8') as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + '\n')
    summary = summarize_usage(records, tool_stats=tool_stats, extra=extra)
    summary_path = os.path.join(artifact_dir, 'usage_summary.json')
    with open(summary_path, 'w', encoding='utf-8') as f:
        json.dump(summary, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write('\n')
    return requests_path, summary_path, summary
