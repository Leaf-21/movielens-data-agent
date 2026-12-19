#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Harness 真实模型调用适配（成员C，D2「标准模式调用配置」）

把 agent/src/llm.py 的 provider 配置（OpenAI 兼容 / Anthropic）包装成
Harness 标准模式与 PTC 模式共用的 model_call(messages, tools) -> OpenAI 兼容响应：
  · 保留服务端 response.id / model / usage（含缓存、推理等原始子字段）；
  · 不估算 Token，缺失字段保持缺失，由 harness/usage.py 标注「不可获取」；
  · 每次调用只使用传入 messages（无跨实验共享状态，天然支持每组独立新会话）；
  · 支持 model_parameters.temperature / max_tokens 覆盖单次请求（配对实验冻结参数）；
  · 未配置模型或调用失败时抛出异常，由 runner 记录 MODEL_CALL_FAILED，不伪造响应。
"""

import json

import llm as llm_module


def default_model_id():
    """当前 .env / 环境变量配置的实际模型标识；未配置返回 None。"""
    info = llm_module.display_name() or {}
    return info.get('model') if info.get('enabled') else None


def model_identity():
    """返回当前模型身份（用于实验元数据登记；不回显密钥）。"""
    info = llm_module.display_name() or {}
    return {
        'enabled': bool(info.get('enabled')),
        'provider': info.get('provider'),
        'model': info.get('model'),
        'label': info.get('label'),
    }


def _anthropic_like_to_openai_response(resp):
    message = {'role': 'assistant', 'content': resp.get('content')}
    raw_calls = resp.get('tool_calls') or []
    if raw_calls:
        converted = []
        for idx, tc in enumerate(raw_calls):
            args = tc.get('arguments')
            if isinstance(args, str):
                args_text = args
            elif isinstance(args, dict):
                args_text = json.dumps(args, ensure_ascii=False)
            else:
                args_text = tc.get('arguments_raw') or '{}'
            converted.append({
                'id': tc.get('id') or 'call_%d' % idx,
                'type': 'function',
                'function': {'name': tc.get('name'), 'arguments': args_text},
            })
        message['tool_calls'] = converted
        finish_reason = 'tool_calls'
    else:
        raw_finish = resp.get('finish_reason')
        finish_reason = {
            None: 'stop', 'end_turn': 'stop', 'max_tokens': 'length',
            'tool_use': 'tool_calls', 'stop': 'stop', 'length': 'length',
            'tool_calls': 'tool_calls',
        }.get(raw_finish, raw_finish or 'stop')

    norm_usage = resp.get('usage') if isinstance(resp.get('usage'), dict) else {}
    raw_usage = norm_usage.get('raw') if isinstance(
        norm_usage.get('raw'), dict) else {}
    usage = dict(raw_usage)
    for src, dst in (('prompt_tokens', 'prompt_tokens'),
                     ('completion_tokens', 'completion_tokens'),
                     ('total_tokens', 'total_tokens')):
        if usage.get(dst) is None and norm_usage.get(src) is not None:
            usage[dst] = norm_usage[src]

    raw = resp.get('raw') if isinstance(resp.get('raw'), dict) else {}
    out = {
        'choices': [{
            'index': 0,
            'message': message,
            'finish_reason': finish_reason,
        }],
    }
    if raw.get('id') or resp.get('id'):
        out['id'] = raw.get('id') or resp.get('id')
    if raw.get('model') or resp.get('model'):
        out['model'] = raw.get('model') or resp.get('model')
    if usage:
        out['usage'] = usage
    return out


def to_openai_compatible_response(resp):
    """把 llm.chat_with_tools() 的规范化返回转成 Harness 需要的 OpenAI 响应。"""
    if not isinstance(resp, dict):
        raise RuntimeError('模型返回不是对象')
    raw = resp.get('raw')
    if isinstance(raw, dict) and isinstance(raw.get('choices'), list):
        # OpenAI 兼容协议：原始响应本身就是 Harness 所需格式，原样保留 id/usage
        return raw
    return _anthropic_like_to_openai_response(resp)


def make_model_call(model_config=None):
    """
    生成 Harness 使用的 model_call(messages, tools) -> OpenAI 兼容响应 dict。
    model_config 可含 max_tokens / model_parameters.temperature / max_tokens。
    """
    config = model_config if isinstance(model_config, dict) else {}
    params = config.get('model_parameters') if isinstance(
        config.get('model_parameters'), dict) else {}

    def _as_int(value, default):
        if isinstance(value, bool) or value is None:
            return default
        try:
            n = int(value)
        except (TypeError, ValueError):
            return default
        return n if n > 0 else default

    max_tokens = _as_int(
        params.get('max_tokens', config.get('max_tokens')), 2048)
    temperature = params.get('temperature', config.get('temperature'))
    if isinstance(temperature, bool):
        temperature = None
    if temperature is not None:
        try:
            temperature = float(temperature)
        except (TypeError, ValueError):
            temperature = None
    timeout = config.get('timeout_s', params.get('timeout_s'))
    if timeout is not None and not isinstance(timeout, bool):
        try:
            timeout = float(timeout)
            if timeout <= 0:
                timeout = None
        except (TypeError, ValueError):
            timeout = None
    else:
        timeout = None

    def model_call(messages, tools=None):
        if not llm_module.enabled():
            diag = llm_module.diagnose() or {}
            reason = diag.get('reason') if isinstance(diag, dict) else None
            raise RuntimeError(
                '模型未接入或已禁用%s；请配置 ML_LLM_* 后重试'
                % (('（%s）' % reason) if reason else ''))
        kwargs = dict(messages=messages, tools=tools,
                      max_tokens=max_tokens, temperature=temperature)
        if timeout is not None:
            kwargs['timeout'] = timeout
        resp = llm_module.chat_with_tools(**kwargs)
        if not resp:
            detail = None
            getter = getattr(llm_module, 'get_last_tool_error', None)
            if callable(getter):
                try:
                    detail = getter()
                except Exception:
                    detail = None
            raise RuntimeError(
                '模型调用失败%s'
                % (('：%s' % detail) if detail else '（详见 Agent 日志 [agent.llm]）'))
        return to_openai_compatible_response(resp)

    return model_call


__all__ = [
    'default_model_id', 'model_identity', 'to_openai_compatible_response',
    'make_model_call',
]
