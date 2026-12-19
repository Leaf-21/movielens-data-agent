#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
迭代四标准模式（STANDARD）执行器（成员C）

模型直接发起工具调用；Harness 通过统一适配器执行并将完整工具结果返回模型；
批量任务由模型实际发起 10 次单类型工具调用（允许同一响应中并行多个调用）。
本模块不重新计算任何业务指标，只负责调用、记录、落盘和计数核验。
"""

import json
import os

from .adapter import HarnessAdapter, make_error_envelope
from .common import (
    append_jsonl, call_model, extract_assistant_message, parse_tool_call,
    resolve_prompt, resolve_run_id, tool_call_verification, utc_now,
    write_json,
)
from .prompts import save_prompt
from .usage import extract_usage_record, write_usage_outputs
from .registry import output_uri_for, TOOL_NAMES, ALLOWED_GENRES


def _model_response_log(round_idx, response, usage_record):
    msg = None
    if isinstance(response, dict):
        choices = response.get('choices')
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            msg = choices[0].get('message')
    return {
        'round': round_idx,
        'timestamp': utc_now(),
        'response_id': response.get('id') if isinstance(response, dict) else None,
        'response_model': response.get('model') if isinstance(response, dict) else None,
        'usage_record': usage_record,
        'message': msg,
    }


def run_standard_experiment(config, registry, model_call, artifact_dir):
    """运行一组标准模式实验并落盘，返回结果摘要 dict。"""
    if not isinstance(config, dict):
        raise TypeError('config 必须为字典')
    if str(config.get('mode', 'STANDARD')).upper() != 'STANDARD':
        raise ValueError('run_standard_experiment 仅接受 mode=STANDARD')
    artifact_dir = os.path.abspath(artifact_dir)
    os.makedirs(artifact_dir, exist_ok=True)
    started_at = utc_now()
    experiment_id = config.get('experiment_id')
    run_id = resolve_run_id(config)
    # 校验 run_id 安全性（复用输出 URI 规则）
    output_uri_for(run_id, TOOL_NAMES[0], ALLOWED_GENRES[0])
    model_id = config.get('model_id')
    prompt_info = resolve_prompt(config)
    prompt_path, prompt_meta_path, prompt_meta = save_prompt(
        artifact_dir, prompt_info)

    trajectory_path = os.path.join(artifact_dir, 'trajectory.jsonl')
    if os.path.exists(trajectory_path):
        os.remove(trajectory_path)
    adapter = HarnessAdapter(registry, run_id,
                             trajectory_path=trajectory_path)

    system_context = config.get('system_context')
    if isinstance(system_context, str) and system_context.strip():
        messages = [
            {'role': 'system', 'content': system_context.strip()},
            {'role': 'user', 'content': prompt_info['rendered_text']},
        ]
    else:
        messages = [{'role': 'user', 'content': prompt_info['rendered_text']}]
    tools = registry.openai_tools()
    usage_records = []
    response_logs = []
    events = []
    final_answer = None
    error = None
    warnings = []
    max_rounds = int(config.get('max_rounds', 20))

    for round_idx in range(1, max_rounds + 1):
        try:
            response = call_model(model_call, messages, tools)
        except Exception as e:
            usage_rec = extract_usage_record(
                None, experiment_id, 'STANDARD', model_id)
            usage_records.append(usage_rec)
            error = {'code': 'MODEL_CALL_FAILED',
                     'message': '模型调用异常: %s: %s' % (type(e).__name__, e)}
            events.append({'round': round_idx, 'event': 'model_call_failed',
                           'error': error})
            break

        usage_rec = extract_usage_record(
            response, experiment_id, 'STANDARD', model_id)
        usage_records.append(usage_rec)
        response_logs.append(_model_response_log(round_idx, response, usage_rec))

        msg, m_err = extract_assistant_message(response)
        if m_err:
            error = {'code': 'INVALID_MODEL_RESPONSE', 'message': m_err}
            events.append({'round': round_idx, 'event': 'invalid_response',
                           'error': error})
            break

        tool_calls = msg.get('tool_calls')
        if not isinstance(tool_calls, list) or not tool_calls:
            content = msg.get('content')
            final_answer = '' if content is None else str(content)
            messages.append({'role': 'assistant', 'content': final_answer})
            events.append({'round': round_idx, 'event': 'final_answer'})
            break

        normalized_tcs = []
        parsed_calls = []
        for idx, tc in enumerate(tool_calls):
            norm, perr = parse_tool_call(
                tc, 'call_%d_%d' % (round_idx, idx))
            args_for_log = norm.get('arguments') if norm else {}
            normalized_tcs.append({
                'id': norm['id'] if norm else 'call_%d_%d' % (round_idx, idx),
                'type': 'function',
                'function': {
                    'name': norm.get('name') if norm else None,
                    'arguments': json.dumps(
                        args_for_log if isinstance(args_for_log, dict) else {},
                        ensure_ascii=False),
                },
            })
            parsed_calls.append((norm, perr))

        messages.append({
            'role': 'assistant',
            'content': msg.get('content'),
            'tool_calls': normalized_tcs,
        })

        for norm, perr in parsed_calls:
            tc_id = norm['id'] if norm else 'unknown'
            name = norm.get('name') if norm else None
            if perr:
                result = make_error_envelope(
                    name or '', norm.get('arguments') if norm else None,
                    status='INVALID_INPUT', code='INVALID_TOOL_ARGUMENTS',
                    message=perr, details={'tool_call_id': tc_id},
                    experiment_run_id=run_id)
                events.append({
                    'round': round_idx, 'event': 'tool_call_parse_error',
                    'tool_call_id': tc_id, 'tool_name': name,
                    'error': perr,
                })
            else:
                result = adapter.invoke_tool(name, norm.get('arguments'))
                events.append({
                    'round': round_idx, 'event': 'tool_invoked',
                    'tool_call_id': tc_id, 'tool_name': name,
                    'genre': norm.get('arguments', {}).get('genre')
                    if isinstance(norm.get('arguments'), dict) else None,
                    'status': result.get('status'),
                    'report_uri': result.get('report_uri'),
                    'detail_uri': result.get('detail_uri'),
                })
            messages.append({
                'role': 'tool',
                'tool_call_id': tc_id,
                'name': name,
                'content': json.dumps(result, ensure_ascii=False),
            })
    else:
        if final_answer is None and error is None:
            error = {'code': 'MAX_ROUNDS_EXCEEDED',
                     'message': '达到最大模型轮数 %d 仍未得到最终回答' % max_rounds}

    if final_answer is None and error is None:
        error = {'code': 'NO_FINAL_ANSWER', 'message': '模型未返回最终回答'}

    adapter.write_trajectory(trajectory_path)
    transcript_path = os.path.join(artifact_dir, 'transcript.json')
    write_json(transcript_path, messages)
    responses_path = append_jsonl(
        os.path.join(artifact_dir, 'model_responses.jsonl'), response_logs)
    extra = {
        'mode': 'STANDARD',
        'experiment_id': experiment_id,
        'experiment_run_id': run_id,
        'model_id': model_id,
        'model_parameters': config.get('model_parameters') or {},
    }
    usage_requests_path, usage_summary_path, usage_summary = \
        write_usage_outputs(artifact_dir, usage_records, adapter.stats(),
                            extra=extra)
    verification = tool_call_verification(
        adapter, config.get('expected_tool_calls'),
        expected_tool_name=config.get('tool_name'),
        expected_genres=config.get('genres'),
        require_genre_order=False)
    status = 'SUCCESS' if error is None else 'FAILED'
    if status == 'SUCCESS' and not verification.get('all_checks_passed', True):
        status = 'PARTIAL'
        warnings.append(
            '工具调用核验未通过：实际调用数 %s / 期望 %s，实际工具 %s，'
            '实际类型 %s，期望类型 %s'
            % (verification['actual_tool_call_count'],
               verification['expected_tool_calls'],
               verification.get('actual_tool_names'),
               verification.get('actual_genres'),
               verification.get('expected_genres')))

    files = {
        'prompt': prompt_path,
        'prompt_meta': prompt_meta_path,
        'transcript': transcript_path,
        'trajectory': trajectory_path,
        'model_responses': responses_path,
        'usage_requests': usage_requests_path,
        'usage_summary': usage_summary_path,
    }
    result = {
        'status': status,
        'mode': 'STANDARD',
        'experiment_id': experiment_id,
        'experiment_run_id': run_id,
        'model_id': model_id,
        'model_parameters': config.get('model_parameters') or {},
        'prompt_id': prompt_meta.get('prompt_id'),
        'prompt_rendered_sha256': prompt_meta.get('rendered_sha256'),
        'final_answer': final_answer,
        'error': error,
        'warnings': warnings,
        'verification': verification,
        'usage_summary': usage_summary,
        'events': events,
        'artifact_dir': artifact_dir,
        'files': files,
        'started_at': started_at,
        'finished_at': utc_now(),
    }
    result['result_json'] = write_json(
        os.path.join(artifact_dir, 'result.json'), result)
    return result
