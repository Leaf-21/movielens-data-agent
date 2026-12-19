#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
可选的大模型增强层（多服务商；仅用标准库 HTTP）

设计红线（接口规范第 2.2 节 + 迭代一需求"不得编造结果"）：
  1. LLM 只用于【理解用户表述】和【解释已经真实执行的结果】，
     绝不生成或修改任何评分、条数、版本、时间边界。
  2. 传给模型的是结果 JSON 的只读摘录 + 强制"只引用给定数字"的系统提示。
  3. 本层完全可选：未配置凭据、或调用失败时，所有函数返回 None，
     调用方回退到确定性模板路径。
     —— 没有 API Key 的环境（如本项目评测机）中，系统功能不受影响，
     这正是把模板路径设计为主路径的原因。

支持的服务商（两种协议，均用标准库 urllib 实现，**无需安装任何包**）：

  anthropic 协议  POST {base}/v1/messages
    · Anthropic Claude（官方或经 ANTHROPIC_BASE_URL 中转）

  openai 协议     POST {base}/chat/completions
    · OpenAI、DeepSeek、通义千问(DashScope 兼容模式)、Moonshot、
      智谱 GLM、SiliconFlow、火山方舟、Ollama / vLLM / OneAPI 等自建网关
      —— 只要是 OpenAI 兼容接口即可，填 base_url + 模型名即可接入

凭据与配置（优先级：真实环境变量 > .env > 代码默认值）：

  ML_LLM_PROVIDER      服务商，见下方 PROVIDERS；不填则按已配凭据自动判断
  ML_LLM_API_KEY       统一凭据（优先于各服务商专用变量）
  ML_LLM_BASE_URL      接口地址（不填则用该服务商的默认地址）
  ML_LLM_MODEL         模型名（不填则用该服务商的建议默认值）
  ML_LLM_TIMEOUT       单次调用超时秒数（默认 60）
  ML_LLM_MAX_RETRIES   网络类失败的重试次数（默认 1）
  ML_LLM_TEMPERATURE   可选，采样温度；不设则不下发该字段（兼容推理类模型）
  ML_LLM_DISABLE=1     强制关闭，即使配了凭据

  兼容旧变量：ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN /
             ANTHROPIC_BASE_URL / OPENAI_API_KEY

Prompt 全文见 agent/config/prompts/，便于团队审查与迭代（交付物之一）。
"""

import json
import os
import sys
import urllib.error
import urllib.request
from urllib.parse import urlsplit

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

# 必须在读取任何凭据/模型相关变量之前加载 .env，
# 否则模块级默认值会被定死。
import dotenv                      # noqa: E402
dotenv.load()

PROMPT_DIR = os.path.join(os.path.dirname(_SRC_DIR), 'config', 'prompts')

#: 标准库 HTTP 通路恒可用；是否真正启用由 enabled() 判断。
#: （保留该常量是为了兼容 parser.py 里 `and llm.AVAILABLE` 的写法）
AVAILABLE = True
SDK_ERROR = None                   # 历史字段，保留以免调用方 KeyError
_LAST_TOOL_ERROR = None            # 最近一次 chat_with_tools 失败原因（脱敏）


def get_last_tool_error():
    """返回最近一次 chat_with_tools 失败原因字符串（无则为 None）。"""
    return _LAST_TOOL_ERROR

# 服务商 → (协议, 默认 base_url, 建议默认模型)
PROVIDERS = {
    'anthropic': ('anthropic', 'https://api.anthropic.com', 'claude-opus-5'),
    'openai':    ('openai', 'https://api.openai.com/v1', 'gpt-4o-mini'),
    'deepseek':  ('openai', 'https://api.deepseek.com/v1', 'deepseek-chat'),
    'qwen':      ('openai',
                  'https://dashscope.aliyuncs.com/compatible-mode/v1', 'qwen-plus'),
    'moonshot':  ('openai', 'https://api.moonshot.cn/v1', 'moonshot-v1-8k'),
    'zhipu':     ('openai', 'https://open.bigmodel.cn/api/paas/v4', 'glm-4-plus'),
    'ollama':    ('openai', 'http://127.0.0.1:11434/v1', 'qwen2.5'),
}

#: 各服务商的凭据环境变量（按顺序取第一个非空的）
_CRED_VARS = {
    'anthropic': ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN'),
    'openai':    ('OPENAI_API_KEY',),
}
_UNIFIED_KEY = 'ML_LLM_API_KEY'
_DEFAULT_TIMEOUT = 60.0
_DEFAULT_MAX_RETRIES = 1


def _env(name, default=None):
    v = os.environ.get(name)
    return v if (v is not None and str(v).strip() != '') else default


def _first_env(names):
    for n in names:
        v = _env(n)
        if v:
            return n, v
    return None, None


def disabled_by_flag():
    return str(os.environ.get('ML_LLM_DISABLE', '')).strip().lower() in (
        '1', 'true', 'yes', 'on')


def _auto_provider():
    """未显式指定时，按已配置的凭据推断服务商。"""
    if _first_env(_CRED_VARS['anthropic'] + (_UNIFIED_KEY,))[1]:
        # 只有 ANTHROPIC_* 时才判为 anthropic
        name, _ = _first_env(_CRED_VARS['anthropic'])
        if name or _env(_UNIFIED_KEY):
            if name:
                return 'anthropic'
    if _first_env(_CRED_VARS['openai'])[1]:
        return 'openai'
    if _env(_UNIFIED_KEY):
        return 'openai'
    return None


def resolve():
    """
    解析当前生效的配置。返回 dict（不含敏感字段的完整回显由 diagnose 控制），
    未配置任何凭据时返回 None。
    """
    raw_provider = (_env('ML_LLM_PROVIDER') or '').strip().lower()
    if raw_provider and raw_provider not in PROVIDERS:
        # 认不出的服务商名：不静默回退，直接视为未配置，由 diagnose 说明
        return {'error': '未知服务商 %r（可选: %s）'
                         % (raw_provider, ', '.join(sorted(PROVIDERS)))}
    provider = raw_provider or _auto_provider()
    if not provider:
        return None

    protocol, default_base, default_model = PROVIDERS[provider]

    key_var = None
    api_key = _env(_UNIFIED_KEY)
    if api_key:
        key_var = _UNIFIED_KEY
    else:
        cands = _CRED_VARS.get(protocol, ())
        key_var, api_key = _first_env(cands)

    # 本地 Ollama 不要求密钥
    if not api_key and provider == 'ollama':
        api_key = 'ollama'
        key_var = '(本地无需密钥)'

    if not api_key:
        return None

    base_url = (_env('ML_LLM_BASE_URL')
                or (_env('ANTHROPIC_BASE_URL') if protocol == 'anthropic' else None)
                or default_base)
    model = _env('ML_LLM_MODEL') or default_model
    try:
        timeout = float(_env('ML_LLM_TIMEOUT', _DEFAULT_TIMEOUT))
    except ValueError:
        timeout = _DEFAULT_TIMEOUT
    try:
        retries = int(_env('ML_LLM_MAX_RETRIES', _DEFAULT_MAX_RETRIES))
    except ValueError:
        retries = _DEFAULT_MAX_RETRIES
    temp = _env('ML_LLM_TEMPERATURE')
    try:
        temperature = float(temp) if temp is not None else None
    except ValueError:
        temperature = None

    return {'provider': provider, 'protocol': protocol,
            'base_url': base_url.rstrip('/'), 'api_key': api_key,
            'key_var': key_var, 'model': model,
            'timeout': timeout, 'max_retries': max(0, retries),
            'temperature': temperature}


def enabled():
    """是否可用（已配置凭据 + 未被显式关闭 + 服务商合法）。"""
    if disabled_by_flag():
        return False
    cfg = resolve()
    return bool(cfg) and 'error' not in cfg


def diagnose():
    """
    配置诊断：暴露"有没有/是什么"，**绝不回显密钥内容**。
    供 GET /health 与排障使用。
    """
    cfg = resolve()
    out = {'enabled': False, 'disabled_by_flag': disabled_by_flag(),
           'supported_providers': sorted(PROVIDERS),
           'env_file_keys': dotenv.loaded_keys()}
    if cfg is None:
        out['reason'] = '未配置任何凭据'
        return out
    if 'error' in cfg:
        out['reason'] = cfg['error']
        return out
    key = cfg['api_key']
    out.update({
        'enabled': not out['disabled_by_flag'],
        'provider': cfg['provider'],
        'protocol': cfg['protocol'],
        'model': cfg['model'],
        'base_url_host': urlsplit(cfg['base_url']).netloc or cfg['base_url'],
        'credential_var': cfg['key_var'],
        'credential_masked': (key[:6] + '***' + key[-4:])
                             if len(key) > 12 else '***',
        'timeout_s': cfg['timeout'],
        'max_retries': cfg['max_retries'],
        'temperature': cfg['temperature'],
    })
    if out['disabled_by_flag']:
        out['reason'] = 'ML_LLM_DISABLE 已开启'
    return out


#: 服务商的中文展示名，用于前端「当前接入的大模型」一栏。
#: 未登记的服务商回退为原始标识，不做臆造。
PROVIDER_LABELS = {
    'anthropic': 'Anthropic',
    'openai': 'OpenAI',
    'deepseek': 'DeepSeek',
    'qwen': '通义千问',
    'moonshot': 'Moonshot',
    'zhipu': '智谱 GLM',
    'ollama': 'Ollama（本地）',
}


def display_name():
    """
    前端展示用的「当前接入的大模型」名称。

    返回 dict：
      enabled   —— 是否真的可用（配了凭据且未被 ML_LLM_DISABLE 关闭）
      name      —— 展示名，形如 "qwen3-max"(模型名)；不可用时为 None
      model     —— 模型标识本身（未配置为 None）
      provider  —— 服务商标识（未配置为 None）
      label     —— 服务商中文名，便于前端直接拼「模型 · 服务商」

    红线：不配置就返回 None 并令 enabled=False，绝不用默认模型名冒充为
    "已接入"——否则前端会显示一个本地根本不存在的模型。这与
    diagnose() 的口径一致（它是权威来源，本函数只是给前端的窄接口）。
    """
    cfg = resolve()
    if not cfg or 'error' in cfg:
        return {'enabled': False, 'name': None, 'model': None,
                'provider': None, 'label': None}
    enabled = not disabled_by_flag()
    provider = cfg['provider']
    model = cfg['model']
    return {'enabled': enabled,
            'name': model if enabled else None,
            'model': model,
            'provider': provider,
            'label': PROVIDER_LABELS.get(provider, provider)}


def _system(name):
    with open(os.path.join(PROMPT_DIR, name), 'r', encoding='utf-8') as f:
        return f.read()


def _post_json(url, body, headers, timeout):
    """发 POST 并解析 JSON。失败抛 RuntimeError（消息里不回显密钥）。"""
    data = json.dumps(body, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(url, data=data, headers=headers, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        detail = ''
        try:
            detail = e.read().decode('utf-8', 'replace')[:300]
        except Exception:                     # pragma: no cover
            pass
        raise RuntimeError('HTTP %s %s' % (e.code, detail))
    except urllib.error.URLError as e:
        raise RuntimeError('网络错误 %s' % (getattr(e, 'reason', e),))
    except Exception as e:                    # 超时等
        raise RuntimeError('%s: %s' % (type(e).__name__, e))
    try:
        return json.loads(raw)
    except ValueError:
        raise RuntimeError('响应不是 JSON: %s' % raw[:200])


def _join_v1(base, path):
    """anthropic 协议：base 可能已带 /v1，避免重复拼接。"""
    b = base.rstrip('/')
    if b.endswith('/v1'):
        return b + path
    return b + '/v1' + path


def _call_anthropic(cfg, system_text, user_text, max_tokens):
    url = _join_v1(cfg['base_url'], '/messages')
    body = {'model': cfg['model'], 'max_tokens': max_tokens,
            'system': system_text,
            'messages': [{'role': 'user', 'content': user_text}]}
    if cfg['temperature'] is not None:
        body['temperature'] = cfg['temperature']
    headers = {'content-type': 'application/json',
               'anthropic-version': '2023-06-01',
               'x-api-key': cfg['api_key']}
    data = _post_json(url, body, headers, cfg['timeout'])
    if data.get('stop_reason') not in (None, 'end_turn', 'max_tokens'):
        return None                        # refusal / pause_turn 等不信任
    for block in data.get('content') or []:
        if block.get('type') == 'text':
            return block.get('text')
    return None


def _call_openai(cfg, system_text, user_text, max_tokens):
    url = cfg['base_url'] + '/chat/completions'
    body = {'model': cfg['model'], 'max_tokens': max_tokens,
            'messages': [{'role': 'system', 'content': system_text},
                         {'role': 'user', 'content': user_text}]}
    if cfg['temperature'] is not None:
        body['temperature'] = cfg['temperature']
    headers = {'content-type': 'application/json'}
    if cfg['api_key'] and cfg['provider'] != 'ollama':
        headers['authorization'] = 'Bearer ' + cfg['api_key']
    data = _post_json(url, body, headers, cfg['timeout'])
    choices = data.get('choices') or []
    if not choices:
        return None
    if choices[0].get('finish_reason') not in (None, 'stop', 'length'):
        return None
    return (choices[0].get('message') or {}).get('content')


def _call(system_text, user_text, effort=None, max_tokens=4096):
    """
    统一调用入口。返回文本；任何失败返回 None（调用方回退模板）。
    effort 参数仅为兼容旧调用点保留，不再下发（各服务商支持不一致）。
    """
    cfg = resolve()
    if not cfg or 'error' in cfg or disabled_by_flag():
        return None
    try:
        if cfg['protocol'] == 'anthropic':
            fn = _call_anthropic
        else:
            fn = _call_openai
        attempts = cfg['max_retries'] + 1
        last = None
        for i in range(attempts):
            try:
                return fn(cfg, system_text, user_text, max_tokens)
            except RuntimeError as e:
                last = e
                # 4xx 属于配置/鉴权问题，重试无意义
                if 'HTTP 4' in str(e):
                    break
        print('[agent.llm] 调用失败（%s），追问将返回“不可用”提示: %s'
              % (cfg['provider'], last))
        return None
    except Exception as e:                  # 兜底：绝不影响主流程
        print('[agent.llm] 调用异常，追问将返回“不可用”提示: %s' % e)
        return None


# ---------------------------------------------------------------------------
# Function Calling / Tool Use 客户端（不改变上面纯文本调用路径）
# ---------------------------------------------------------------------------

def _normalize_openai_tool_calls(message):
    out = []
    for idx, tc in enumerate((message or {}).get('tool_calls') or []):
        if not isinstance(tc, dict):
            out.append({'id': 'call_%d' % idx, 'name': None,
                        'arguments': None, 'arguments_raw': None,
                        'parse_error': 'tool_call 不是对象'})
            continue
        tc_id = tc.get('id') or 'call_%d' % idx
        fn = tc.get('function') if isinstance(tc.get('function'), dict) else {}
        name = fn.get('name')
        raw_args = fn.get('arguments')
        parse_error = None
        args = None
        if isinstance(raw_args, dict):
            args = raw_args
            raw_text = json.dumps(raw_args, ensure_ascii=False)
        elif raw_args is None:
            args = {}
            raw_text = '{}'
        elif isinstance(raw_args, str):
            raw_text = raw_args
            try:
                parsed = json.loads(raw_args) if raw_args.strip() else {}
                if isinstance(parsed, dict):
                    args = parsed
                else:
                    parse_error = 'arguments 不是 JSON 对象'
            except ValueError as e:
                parse_error = 'arguments 不是合法 JSON: %s' % e
        else:
            raw_text = str(raw_args)
            parse_error = 'arguments 类型不支持'
        out.append({
            'id': tc_id,
            'name': name,
            'arguments': args,
            'arguments_raw': raw_text,
            'parse_error': parse_error,
        })
    return out


def _normalize_usage(data):
    """把 OpenAI / Anthropic 的 usage 统一成 prompt/completion/total。"""
    usage = data.get('usage') if isinstance(data.get('usage'), dict) else {}
    if 'prompt_tokens' in usage or 'completion_tokens' in usage:
        p = usage.get('prompt_tokens')
        c = usage.get('completion_tokens')
        t = usage.get('total_tokens')
        if t is None and isinstance(p, int) and isinstance(c, int):
            t = p + c
        return {'prompt_tokens': p, 'completion_tokens': c,
                'total_tokens': t, 'raw': usage}
    p = usage.get('input_tokens')
    c = usage.get('output_tokens')
    t = None
    if isinstance(p, int) and isinstance(c, int):
        t = p + c
    return {'prompt_tokens': p, 'completion_tokens': c,
            'total_tokens': t, 'raw': usage}


def _call_openai_tools(cfg, messages, tools, max_tokens, temperature=None,
                       timeout=None):
    url = cfg['base_url'] + '/chat/completions'
    body = {'model': cfg['model'], 'max_tokens': max_tokens,
            'messages': messages}
    if tools:
        body['tools'] = tools
        body['tool_choice'] = 'auto'
    temp = cfg['temperature'] if temperature is None else temperature
    if temp is not None:
        body['temperature'] = temp
    headers = {'content-type': 'application/json'}
    if cfg['api_key'] and cfg['provider'] != 'ollama':
        headers['authorization'] = 'Bearer ' + cfg['api_key']
    effective_timeout = cfg['timeout'] if timeout is None else float(timeout)
    data = _post_json(url, body, headers, effective_timeout)
    choices = data.get('choices') or []
    if not choices:
        raise RuntimeError('响应缺少 choices')
    choice = choices[0] if isinstance(choices[0], dict) else {}
    finish = choice.get('finish_reason')
    if finish not in (None, 'stop', 'length', 'tool_calls', 'function_call'):
        return None
    msg = choice.get('message') if isinstance(choice.get('message'), dict) else {}
    return {
        'content': msg.get('content'),
        'tool_calls': _normalize_openai_tool_calls(msg),
        'finish_reason': finish,
        'usage': _normalize_usage(data),
        'model': data.get('model') or cfg['model'],
        'provider': cfg['provider'],
        'raw': data,
    }


def _openai_tools_to_anthropic(tools):
    out = []
    for t in tools or []:
        if not isinstance(t, dict):
            continue
        fn = t.get('function') if isinstance(t.get('function'), dict) else t
        name = fn.get('name')
        if not name:
            continue
        out.append({
            'name': name,
            'description': fn.get('description') or '',
            'input_schema': fn.get('parameters') or {'type': 'object',
                                                      'properties': {}},
        })
    return out


def _to_anthropic_input(tool_call):
    """OpenAI assistant 消息里的 tool_call -> Anthropic tool_use.input。"""
    fn = tool_call.get('function') if isinstance(tool_call.get('function'), dict) else {}
    raw = fn.get('arguments')
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw) if raw.strip() else {}
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    return {}


def _anthropic_messages(messages):
    """OpenAI 风格 messages -> (system_text, anthropic messages)。"""
    systems = []
    out = []
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        role = m.get('role')
        content = m.get('content')
        if role == 'system':
            if isinstance(content, str) and content:
                systems.append(content)
            continue
        if role == 'assistant':
            blocks = []
            if isinstance(content, str) and content:
                blocks.append({'type': 'text', 'text': content})
            for tc in m.get('tool_calls') or []:
                fn = tc.get('function') if isinstance(tc.get('function'), dict) else {}
                blocks.append({
                    'type': 'tool_use',
                    'id': tc.get('id') or 'call_0',
                    'name': fn.get('name') or tc.get('name'),
                    'input': _to_anthropic_input(tc),
                })
            out.append({'role': 'assistant',
                        'content': blocks or (content or '')})
            continue
        if role == 'tool':
            text = content if isinstance(content, str) else json.dumps(
                content, ensure_ascii=False)
            block = {'type': 'tool_result',
                     'tool_use_id': m.get('tool_call_id') or '',
                     'content': text}
            if out and out[-1].get('role') == 'user' and isinstance(
                    out[-1].get('content'), list) and all(
                    b.get('type') == 'tool_result' for b in out[-1]['content']):
                out[-1]['content'].append(block)
            else:
                out.append({'role': 'user', 'content': [block]})
            continue
        # user / 其它按 user 处理
        if isinstance(content, list):
            out.append({'role': 'user', 'content': content})
        else:
            out.append({'role': 'user', 'content': content if content is not None else ''})
    return '\n\n'.join(systems), out


def _call_anthropic_tools(cfg, messages, tools, max_tokens, temperature=None,
                          timeout=None):
    system_text, anthropic_messages = _anthropic_messages(messages)
    url = _join_v1(cfg['base_url'], '/messages')
    body = {'model': cfg['model'], 'max_tokens': max_tokens,
            'messages': anthropic_messages}
    if system_text:
        body['system'] = system_text
    if tools:
        body['tools'] = _openai_tools_to_anthropic(tools)
    temp = cfg['temperature'] if temperature is None else temperature
    if temp is not None:
        body['temperature'] = temp
    headers = {'content-type': 'application/json',
               'anthropic-version': '2023-06-01',
               'x-api-key': cfg['api_key']}
    effective_timeout = cfg['timeout'] if timeout is None else float(timeout)
    data = _post_json(url, body, headers, effective_timeout)
    stop = data.get('stop_reason')
    if stop not in (None, 'end_turn', 'max_tokens', 'tool_use'):
        return None
    texts = []
    tool_calls = []
    for block in data.get('content') or []:
        if not isinstance(block, dict):
            continue
        if block.get('type') == 'text':
            texts.append(block.get('text') or '')
        elif block.get('type') == 'tool_use':
            inp = block.get('input')
            if not isinstance(inp, dict):
                inp = {}
            tool_calls.append({
                'id': block.get('id') or 'call_%d' % len(tool_calls),
                'name': block.get('name'),
                'arguments': inp,
                'arguments_raw': json.dumps(inp, ensure_ascii=False),
                'parse_error': None,
            })
    return {
        'content': ''.join(texts) or None,
        'tool_calls': tool_calls,
        'finish_reason': stop,
        'usage': _normalize_usage(data),
        'model': data.get('model') or cfg['model'],
        'provider': cfg['provider'],
        'raw': data,
    }


def chat_with_tools(messages, tools=None, max_tokens=2048, temperature=None,
                    timeout=None):
    """
    带 tools 的模型调用，返回规范化 dict：
      {content, tool_calls:[{id,name,arguments,arguments_raw,parse_error}],
       finish_reason, usage, model, provider, raw}
    未配置 / 调用失败返回 None（调用方据此如实返回不可用，不静默降级）。
    temperature / timeout 仅用于单次调用覆盖（Harness 实验参数冻结），
    None 表示沿用配置。
    """
    global _LAST_TOOL_ERROR
    _LAST_TOOL_ERROR = None
    cfg = resolve()
    if not cfg or 'error' in cfg or disabled_by_flag():
        _LAST_TOOL_ERROR = '大模型未配置或已禁用'
        return None
    if not isinstance(messages, list) or not messages:
        _LAST_TOOL_ERROR = 'messages 为空'
        return None
    try:
        if cfg['protocol'] == 'anthropic':
            fn = _call_anthropic_tools
        else:
            fn = _call_openai_tools
        attempts = cfg['max_retries'] + 1
        last = None
        for _ in range(attempts):
            try:
                return fn(cfg, messages, tools, max_tokens, temperature,
                          timeout)
            except RuntimeError as e:
                last = e
                if 'HTTP 4' in str(e):
                    break
        _LAST_TOOL_ERROR = str(last) if last is not None else '未知错误'
        print('[agent.llm] 工具调用失败（%s）: %s'
              % (cfg['provider'], last), flush=True)
        return None
    except Exception as e:                  # 兜底：绝不影响主流程
        _LAST_TOOL_ERROR = '%s: %s' % (type(e).__name__, e)
        print('[agent.llm] 工具调用异常: %s' % e, flush=True)
        return None


def classify_intent(prompt):
    """
    需求解析（迭代一）：由大模型识别是否清洗、关注维度与提示词中出现的版本。
    返回规范化 dict 或 None（不可用/调用失败/输出不合规）。
    调用方（parser.build_plan）据此返回 LLM_UNAVAILABLE，不静默降级。
    """
    if not enabled():
        return None
    text = _call(_system('system_intent.txt'), prompt or '', max_tokens=512)
    if not text:
        return None
    # 模型可能带围栏或说明文字：取第一个 JSON 对象
    start, end = text.find('{'), text.rfind('}')
    if start < 0 or end <= start:
        return None
    try:
        obj = json.loads(text[start:end + 1])
    except ValueError:
        return None
    if not isinstance(obj, dict) or 'do_clean' not in obj:
        return None
    focus = obj.get('focus_dimensions')
    if not isinstance(focus, list):
        focus = []
    clean_focus = [str(x).strip() for x in focus if isinstance(x, str)]
    dv = obj.get('data_version')
    rv = obj.get('rule_version')
    return {
        'do_clean': bool(obj['do_clean']),
        'focus_dimensions': clean_focus,
        'data_version': dv.strip() if isinstance(dv, str) and dv.strip() else None,
        'rule_version': rv.strip() if isinstance(rv, str) and rv.strip() else None,
        'confidence': obj.get('confidence') or 'low',
    }


def classify_chat_action(query, task_context):
    """
    对话分流：判断新输入是讨论当前任务的追问（followup），还是发起新任务（new_task）。
    返回 {'action': 'followup'|'new_task', 'reason': str} 或 None。
    """
    if not enabled():
        return None
    system_text = _system('system_chat_route.txt')
    user_text = (
        '【当前任务上下文（JSON）】\n%s\n\n【用户新输入】\n%s'
        % (json.dumps(task_context or {}, ensure_ascii=False, indent=2),
           query or ''))
    text = _call(system_text, user_text, max_tokens=200)
    if not text:
        return None
    start, end = text.find('{'), text.rfind('}')
    if start < 0 or end <= start:
        return None
    try:
        obj = json.loads(text[start:end + 1])
    except ValueError:
        return None
    action = str(obj.get('action') or '').strip().lower()
    if action not in ('followup', 'new_task'):
        return None
    return {'action': action, 'reason': str(obj.get('reason') or '')}


#: 多轮对话保留的历史轮数。太多会冲淡"证据优先"的约束，也拉长响应。
MAX_HISTORY_TURNS = 6


def answer_question(question, evidence, max_tokens=1024, history=None):
    """
    基于结果证据生成回答。
    evidence 只含已经真实执行产生的数字；返回 None 表示调用失败。

    history：同一任务的既有问答，形如 [{'role': 'user'|'assistant',
    'text': str}]。只取最近 MAX_HISTORY_TURNS 轮，让追问能接着上文
    （"那第二个呢？"这类指代才有意义），但**证据约束不变** ——
    历史里出现过的数字同样必须来自 evidence，不得由历史自行推导新数字。

    max_tokens 默认 1024：系统提示已要求回答 <=300 字，给太大反而会让
    模型长篇发挥、显著拉长响应时间。
    """
    if not enabled():
        return None
    parts = ['【任务结果 JSON（真实执行产物，唯一数字来源）】\n%s'
             % json.dumps(evidence, ensure_ascii=False, indent=2,
                          sort_keys=True)]
    turns = _trim_history(history)
    if turns:
        lines = []
        for m in turns:
            who = '用户' if m.get('role') == 'user' else '助手'
            text = str(m.get('text') or '').strip()
            if text:
                lines.append('%s：%s' % (who, text))
        if lines:
            parts.append('【此前的对话（仅供理解指代，其中的数字同样以此处'
                         '上方 JSON 为准，不得据此推演新数字）】\n' + '\n'.join(lines))
    parts.append('【用户问题】\n%s' % question)
    return _call(_system('system_explain.txt'), '\n\n'.join(parts),
                 max_tokens=max_tokens)


def _trim_history(history):
    """只保留最近 MAX_HISTORY_TURNS 条，并丢弃空消息。"""
    if not history:
        return []
    items = [m for m in history
             if isinstance(m, dict) and str(m.get('text') or '').strip()]
    if len(items) > MAX_HISTORY_TURNS:
        items = items[-MAX_HISTORY_TURNS:]
    return items
