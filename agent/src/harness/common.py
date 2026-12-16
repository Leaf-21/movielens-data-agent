#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""迭代四 Harness 实验执行器公共小件（成员C）。"""

import datetime
import json
import os

from .prompts import resolve_prompt_text


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime(
        '%Y-%m-%dT%H:%M:%S.%fZ')


def write_json(path, obj):
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + '.tmp.%d' % os.getpid()
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write('\n')
    os.replace(tmp, path)
    return path


def resolve_run_id(config):
    run_id = config.get('experiment_run_id') or config.get('run_id')
    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError('实验配置缺少 experiment_run_id（或 run_id）')
    return run_id.strip()


def resolve_prompt(config):
    info = resolve_prompt_text(config)
    if not info.get('rendered_text'):
        raise ValueError('Prompt 文本为空')
    return info


def call_model(model_call, messages, tools):
    """统一模型调用接口：callable(messages, tools) -> OpenAI 兼容响应 dict。"""
    if not callable(model_call):
        raise TypeError('model_call 必须可调用')
    snapshot = [dict(m) for m in messages]
    tool_snapshot = None if tools is None else json.loads(
        json.dumps(tools, ensure_ascii=False))
    return model_call(snapshot, tool_snapshot)


def parse_tool_call(tc, fallback_id):
    """解析 OpenAI 兼容 tool_call；返回 (normalized, error_message|None)。"""
    if not isinstance(tc, dict):
        return None, 'tool_call 不是对象'
    tc_id = tc.get('id')
    if not isinstance(tc_id, str) or not tc_id.strip():
        tc_id = fallback_id
    fn = tc.get('function')
    if not isinstance(fn, dict):
        return {'id': tc_id, 'name': None, 'arguments': {}, 'raw': tc}, \
            'tool_call 缺少 function 对象'
    name = fn.get('name')
    raw_args = fn.get('arguments')
    if raw_args is None or raw_args == '':
        args = {}
    elif isinstance(raw_args, dict):
        args = raw_args
    elif isinstance(raw_args, str):
        try:
            args = json.loads(raw_args)
        except Exception as e:
            return {'id': tc_id, 'name': name, 'arguments': {},
                    'raw': tc}, 'tool_call arguments 不是合法 JSON: %s' % e
    else:
        return {'id': tc_id, 'name': name, 'arguments': {}, 'raw': tc}, \
            'tool_call arguments 类型不支持'
    return {'id': tc_id, 'name': name, 'arguments': args, 'raw': tc}, None


def extract_assistant_message(response):
    """从 OpenAI 兼容响应中取 choices[0].message；不合法返回 (None, error)。"""
    if not isinstance(response, dict):
        return None, '模型响应不是对象'
    choices = response.get('choices')
    if not isinstance(choices, list) or not choices:
        return None, '模型响应缺少 choices'
    first = choices[0]
    if not isinstance(first, dict) or not isinstance(first.get('message'), dict):
        return None, '模型响应缺少 choices[0].message'
    return first['message'], None


def tool_call_verification(adapter, expected_tool_calls,
                           expected_tool_name=None, expected_genres=None,
                           require_genre_order=False):
    stats = adapter.stats()
    expected = expected_tool_calls
    executed = [r for r in adapter.records if r.get('executed')]
    actual_names = [r.get('tool_name') for r in executed]
    actual_genres = [r.get('genre') for r in executed]
    count_ok = (expected is None
                or stats['business_tool_call_count'] == expected)
    if expected_tool_name is None:
        tool_name_ok = True
    else:
        tool_name_ok = bool(actual_names) and all(
            n == expected_tool_name for n in actual_names)
    exp_genres = list(expected_genres) if expected_genres is not None else None
    if exp_genres is None:
        genre_set_ok = True
        genre_order_ok = True
    else:
        genre_set_ok = (
            len(actual_genres) == len(exp_genres)
            and sorted(actual_genres) == sorted(exp_genres))
        genre_order_ok = True if not require_genre_order else (
            actual_genres == exp_genres)
    all_ok = count_ok and tool_name_ok and genre_set_ok and genre_order_ok
    return {
        'expected_tool_calls': expected,
        'actual_tool_call_count': stats['business_tool_call_count'],
        'tool_attempt_count': stats['attempt_count'],
        'rejected_call_count': stats['rejected_call_count'],
        'tool_call_count_matches': bool(count_ok),
        'expected_tool_name': expected_tool_name,
        'actual_tool_names': actual_names,
        'tool_name_matches': bool(tool_name_ok),
        'expected_genres': exp_genres,
        'actual_genres': actual_genres,
        'genre_set_matches': bool(genre_set_ok),
        'genre_order_required': bool(require_genre_order),
        'genre_order_matches': bool(genre_order_ok),
        'all_checks_passed': bool(all_ok),
        'status_counts': stats['status_counts'],
        'total_tool_duration_ms': stats['total_tool_duration_ms'],
    }


def append_jsonl(path, records):
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + '\n')
    return path
