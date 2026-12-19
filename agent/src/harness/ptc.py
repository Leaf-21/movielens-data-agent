#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
迭代四 PTC（Programmatic Tool Calling）TypeScript 执行器与运行器（成员C）

执行模型生成的 TypeScript 程序：
  · Node v22 直接运行 .ts（可擦除类型子集）；
  · 静态拒绝 import/require/process/fs/network/shell/eval 等危险语法；
  · Node --permission --allow-fs-read 仅允许读取运行沙箱与包装器目录；
  · 程序只能通过全局 async invokeTool(toolName, input) 调用白名单业务工具，
    实际执行、schema 校验、轨迹记录全部由 Python HarnessAdapter 完成；
  · 程序仅把必要摘要通过 console.log(JSON) 或 export default 返回模型，
    完整业务报告由工具自行持久化；
  · 超时强制终止进程组，保留源码、事件日志、部分调用轨迹，不报告虚假 SUCCESS。
"""

import hashlib
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import time

from .adapter import HarnessAdapter
from .common import (
    append_jsonl, call_model, extract_assistant_message, resolve_prompt,
    resolve_run_id, tool_call_verification, utc_now, write_json,
)
from .prompts import save_prompt
from .registry import output_uri_for, TOOL_NAMES, ALLOWED_GENRES
from .usage import extract_usage_record, write_usage_outputs


class PtcValidationError(ValueError):
    def __init__(self, message, violation=None):
        super(PtcValidationError, self).__init__(message)
        self.message = message
        self.violation = violation


_FORBIDDEN_PATTERNS = [
    ('import/require', re.compile(r'\b(import|require)\b')),
    ('process/global', re.compile(
        r'\b(process|globalThis|global|module|exports|__dirname|__filename)\b')),
    ('fs/network/shell', re.compile(
        r'\b(child_process|worker_threads|worker|fs|net|http|https|http2|'
        r'dgram|tls|dns|fetch|XMLHttpRequest|WebSocket|Deno|Bun|Buffer)\b')),
    ('eval/Function', re.compile(r'\b(eval|Function)\b')),
    ('vm', re.compile(r'\bvm\b')),
    # 注意：不再用裸 'node:' 正则；TypeScript 类型注解 `node: unknown`
    # 会被误判。真正加载 node 模块的 import/require 已由上面的规则拦截。
]

_MAX_SOURCE_CHARS = 200000


def _strip_js_literals_and_comments(source):
    """把字符串/模板字符串文本与注释替换为空白，只保留可执行代码供静态校验。

    这样模型在字符串里写 "http://..."（例如判断 URL/artifact）不会被误判为
    调用网络能力；而真正出现在代码或模板 `${...}` 表达式里的 fetch/process/
    import 等仍会被检查。
    """
    out = []
    i = 0
    n = len(source)
    stack = [{'kind': 'code', 'expr': False, 'braces': 0}]
    while i < n:
        cur = stack[-1]
        ch = source[i]
        if cur['kind'] == 'tpl':
            if ch == '\\':
                out.append(' ')
                if i + 1 < n:
                    out.append(' ')
                    i += 2
                else:
                    i += 1
                continue
            if ch == '`':
                out.append(' ')
                i += 1
                stack.pop()
                continue
            if ch == '$' and i + 1 < n and source[i + 1] == '{':
                out.append('  ')
                i += 2
                stack.append({'kind': 'code', 'expr': True, 'braces': 0})
                continue
            out.append('\n' if ch in '\r\n' else ' ')
            i += 1
            continue

        # 可执行代码（顶层或模板表达式内部）
        if ch == '/' and i + 1 < n and source[i + 1] == '/':
            out.append('  ')
            i += 2
            while i < n and source[i] not in '\r\n':
                out.append(' ')
                i += 1
            continue
        if ch == '/' and i + 1 < n and source[i + 1] == '*':
            out.append('  ')
            i += 2
            while i < n:
                if source[i] == '*' and i + 1 < n and source[i + 1] == '/':
                    out.append('  ')
                    i += 2
                    break
                out.append('\n' if source[i] in '\r\n' else ' ')
                i += 1
            continue
        if ch == '`':
            out.append(' ')
            i += 1
            stack.append({'kind': 'tpl'})
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(' ')
            i += 1
            while i < n:
                c = source[i]
                if c == '\\':
                    out.append(' ')
                    i += 1
                    if i < n:
                        out.append(' ')
                        i += 1
                    continue
                if c == quote:
                    out.append(' ')
                    i += 1
                    break
                out.append('\n' if c in '\r\n' else ' ')
                i += 1
            continue
        if cur['expr']:
            if ch == '{':
                cur['braces'] += 1
                out.append(ch)
                i += 1
                continue
            if ch == '}':
                if cur['braces'] > 0:
                    cur['braces'] -= 1
                    out.append(ch)
                else:
                    out.append(' ')
                    stack.pop()
                i += 1
                continue
        out.append(ch)
        i += 1
    return ''.join(out)


def validate_ts_source(source):
    """PTC 源码静态白名单校验；不通过抛 PtcValidationError。"""
    if not isinstance(source, str) or not source.strip():
        raise PtcValidationError('PTC 程序源码为空')
    if len(source) > _MAX_SOURCE_CHARS:
        raise PtcValidationError(
            'PTC 程序源码过大（%d 字符 > %d）' % (len(source), _MAX_SOURCE_CHARS))
    code = _strip_js_literals_and_comments(source)
    for label, pattern in _FORBIDDEN_PATTERNS:
        m = pattern.search(code)
        if m:
            raise PtcValidationError(
                'PTC 程序包含被禁止的语法/能力（%s）: %r'
                % (label, m.group(0)), violation=label)
    return True


def extract_ts_code(text):
    """从模型回答中提取 TypeScript 源码（支持 ```ts 代码块或纯源码）。"""
    if not isinstance(text, str) or not text.strip():
        raise PtcValidationError('模型回答为空，无法提取 TypeScript 程序')
    fenced = re.findall(
        r'```(?:ts|typescript|js|javascript)?[ \t]*\r?\n(.*?)```',
        text, flags=re.S | re.I)
    blocks = [b for b in fenced if b.strip()]
    if blocks:
        return max(blocks, key=len).strip() + '\n'
    # 无代码围栏：若回答整体看起来是代码则直接使用
    stripped = text.strip()
    if stripped.startswith('```'):
        # 模型偶尔忘记闭合围栏：剥掉首行语言标记，保留后续源码
        lines = stripped.splitlines()
        if len(lines) > 1:
            stripped = '\n'.join(lines[1:]).strip()
    if 'invokeTool' in stripped or 'await' in stripped or 'console.log' in stripped:
        return stripped + '\n'
    raise PtcValidationError('模型回答中未找到可执行的 TypeScript 程序代码块')


def _node_bin():
    return os.environ.get('ML_NODE') or shutil.which('node') or 'node'


def _kill_process_group(proc):
    try:
        if os.name != 'nt':
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        else:
            proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _extract_program_summary(result_value, logs):
    # 程序没有 export default 时，Node 动态 import 的 default 可能是空对象；
    # 此时应回退到 console.log(JSON) 输出的真实摘要，而不是把 {} 当成结果。
    if result_value is not None and not (
            isinstance(result_value, (dict, list)) and len(result_value) == 0):
        return result_value
    for log in reversed(logs):
        text = log.get('text') if isinstance(log, dict) else None
        if not isinstance(text, str):
            continue
        try:
            parsed = json.loads(text)
        except Exception:
            continue
        if isinstance(parsed, (dict, list)) and len(parsed) > 0:
            return parsed
    return result_value


def _write_exec_outputs(artifact_dir, events, log_lines, source_sha,
                        program_path, extra=None):
    events_path = os.path.join(artifact_dir, 'execution_events.json')
    write_json(events_path, {
        'program_path': program_path,
        'program_source_sha256': source_sha,
        'events': events,
        **(extra or {}),
    })
    log_path = os.path.join(artifact_dir, 'execution.log')
    with open(log_path, 'w', encoding='utf-8') as f:
        for line in log_lines:
            f.write(line + '\n')
    return events_path, log_path


def execute_ts_program(program_source, adapter, artifact_dir, timeout_s=30.0,
                       program_filename='program.ts'):
    """在受控 Node 环境中执行 TypeScript 程序，返回结构化执行结果。"""
    start = time.monotonic()
    artifact_dir = os.path.abspath(artifact_dir)
    os.makedirs(artifact_dir, exist_ok=True)
    sandbox = os.path.join(artifact_dir, 'sandbox')
    if os.path.exists(sandbox):
        shutil.rmtree(sandbox)
    os.makedirs(sandbox, exist_ok=True)
    program_path = os.path.join(sandbox, program_filename)
    source_str = program_source if isinstance(program_source, str) else ''
    with open(program_path, 'w', encoding='utf-8') as f:
        f.write(source_str)
    source_sha = hashlib.sha256(source_str.encode('utf-8')).hexdigest()

    events = []
    log_lines = []
    logs = []
    stderr_lines = []
    done_payload = None
    error_payload = None
    timed_out = False
    exec_error = None
    tool_start_idx = len(adapter.records)

    def add_log(text):
        log_lines.append('[%s] %s' % (utc_now(), text))

    # 1) 静态校验（未通过不启动 Node）
    try:
        validate_ts_source(source_str)
    except PtcValidationError as e:
        err = {'code': 'PTC_SOURCE_REJECTED', 'message': e.message,
               'details': {'violation': e.violation}}
        add_log('source rejected: %s' % e.message)
        events.append({'timestamp': utc_now(), 'type': 'source_rejected',
                       'message': e.message, 'violation': e.violation})
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        ev_path, log_path = _write_exec_outputs(
            artifact_dir, events, log_lines, source_sha, program_path,
            extra={'status': 'FAILED', 'error': err})
        return {
            'status': 'FAILED', 'error': err, 'summary': None,
            'logs': logs, 'events': events, 'events_path': ev_path,
            'log_path': log_path, 'program_path': program_path,
            'program_source_sha256': source_sha,
            'duration_ms': elapsed_ms, 'tool_call_count': 0,
            'tool_call_records': [], 'timed_out': False,
        }

    wrapper_path = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), 'ptc_wrapper.mjs')
    wrapper_dir = os.path.dirname(wrapper_path)
    node = _node_bin()
    cmd = [
        node,
        '--permission',
        '--allow-fs-read=' + sandbox,
        '--allow-fs-read=' + wrapper_dir,
        '--no-warnings',
        wrapper_path,
        program_path,
    ]
    add_log('start node: %s' % ' '.join(cmd))

    proc = None
    try:
        popen_kwargs = dict(
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding='utf-8',
            errors='replace', bufsize=1, cwd=sandbox)
        if os.name != 'nt':
            popen_kwargs['start_new_session'] = True
        proc = subprocess.Popen(cmd, **popen_kwargs)
    except FileNotFoundError:
        err = {'code': 'NODE_UNAVAILABLE', 'message': 'Node 可执行文件不可用: %s' % node}
        add_log(err['message'])
        events.append({'timestamp': utc_now(), 'type': 'error', **err})
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        ev_path, log_path = _write_exec_outputs(
            artifact_dir, events, log_lines, source_sha, program_path,
            extra={'status': 'FAILED', 'error': err})
        return {
            'status': 'FAILED', 'error': err, 'summary': None,
            'logs': logs, 'events': events, 'events_path': ev_path,
            'log_path': log_path, 'program_path': program_path,
            'program_source_sha256': source_sha,
            'duration_ms': elapsed_ms, 'tool_call_count': 0,
            'tool_call_records': [], 'timed_out': False,
        }
    except Exception as e:
        err = {'code': 'NODE_START_FAILED',
               'message': 'Node 启动失败: %s: %s' % (type(e).__name__, e)}
        add_log(err['message'])
        events.append({'timestamp': utc_now(), 'type': 'error', **err})
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        ev_path, log_path = _write_exec_outputs(
            artifact_dir, events, log_lines, source_sha, program_path,
            extra={'status': 'FAILED', 'error': err})
        return {
            'status': 'FAILED', 'error': err, 'summary': None,
            'logs': logs, 'events': events, 'events_path': ev_path,
            'log_path': log_path, 'program_path': program_path,
            'program_source_sha256': source_sha,
            'duration_ms': elapsed_ms, 'tool_call_count': 0,
            'tool_call_records': [], 'timed_out': False,
        }

    q = queue.Queue()
    stdout_eof = threading.Event()
    stderr_eof = threading.Event()

    def read_stream(stream, kind, eof_event):
        try:
            for line in iter(stream.readline, ''):
                q.put((kind, line.rstrip('\r\n')))
        except Exception as e:
            q.put((kind + '_error', str(e)))
        finally:
            eof_event.set()
            q.put((kind + '_eof', ''))

    threads = [
        threading.Thread(target=read_stream,
                         args=(proc.stdout, 'stdout', stdout_eof), daemon=True),
        threading.Thread(target=read_stream,
                         args=(proc.stderr, 'stderr', stderr_eof), daemon=True),
    ]
    for t in threads:
        t.start()

    deadline = time.monotonic() + float(timeout_s)
    finished = False
    while not finished:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            timed_out = True
            break
        try:
            kind, line = q.get(timeout=min(remaining, 0.2))
        except queue.Empty:
            if proc.poll() is not None and stdout_eof.is_set():
                break
            continue
        if kind == 'stderr':
            if line:
                stderr_lines.append(line)
            continue
        if kind in ('stderr_eof', 'stdout_eof', 'stderr_error', 'stdout_error'):
            if kind == 'stderr_error':
                stderr_lines.append(line)
            if (kind == 'stdout_eof' and proc.poll() is not None
                    and not finished):
                # 等一小会儿看是否已排队 done/error 事件
                try:
                    extra = q.get(timeout=0.05)
                except queue.Empty:
                    break
                q.put(extra)
            continue
        if kind != 'stdout':
            continue
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            events.append({'timestamp': utc_now(), 'type': 'raw_stdout',
                           'text': line})
            add_log('raw stdout: %s' % line[:500])
            continue

        msg_type = msg.get('type') if isinstance(msg, dict) else None
        if msg_type == 'ready':
            events.append({'timestamp': utc_now(), 'type': 'ready'})
            add_log('program ready')
        elif msg_type == 'log':
            log_entry = {'level': msg.get('level'), 'text': msg.get('text')}
            logs.append(log_entry)
            events.append({'timestamp': utc_now(), 'type': 'program_log',
                           **log_entry})
            add_log('program log [%s]: %s' % (
                log_entry.get('level'), str(log_entry.get('text'))[:500]))
        elif msg_type == 'tool_call':
            call_id = msg.get('call_id')
            tool_name = msg.get('tool_name')
            tool_input = msg.get('input')
            events.append({
                'timestamp': utc_now(), 'type': 'tool_call',
                'call_id': call_id, 'tool_name': tool_name,
                'input': tool_input,
            })
            add_log('tool_call #%s %s genre=%s' % (
                call_id, tool_name,
                tool_input.get('genre') if isinstance(tool_input, dict) else None))
            try:
                result = adapter.invoke_tool(tool_name, tool_input)
            except Exception as e:
                result = None
                response = {
                    'type': 'tool_result', 'call_id': call_id,
                    'error': '%s: %s' % (type(e).__name__, e),
                }
            else:
                response = {'type': 'tool_result', 'call_id': call_id,
                            'result': result}
            events.append({
                'timestamp': utc_now(), 'type': 'tool_result',
                'call_id': call_id,
                'status': result.get('status') if isinstance(result, dict) else None,
                'report_uri': result.get('report_uri') if isinstance(result, dict) else None,
                'detail_uri': result.get('detail_uri') if isinstance(result, dict) else None,
                'error': result.get('error') if isinstance(result, dict) else response.get('error'),
            })
            add_log('tool_result #%s status=%s' % (
                call_id, result.get('status') if isinstance(result, dict) else 'ERROR'))
            try:
                proc.stdin.write(json.dumps(response, ensure_ascii=False) + '\n')
                proc.stdin.flush()
            except Exception as e:
                exec_error = {'code': 'PTC_TOOL_RESPONSE_FAILED',
                              'message': '向 Node 回传工具结果失败: %s' % e}
                break
        elif msg_type == 'done':
            done_payload = msg
            events.append({'timestamp': utc_now(), 'type': 'done',
                           'has_result': msg.get('result') is not None})
            add_log('program done')
            finished = True
        elif msg_type == 'error':
            error_payload = msg
            events.append({'timestamp': utc_now(), 'type': 'program_error',
                           'message': msg.get('message')})
            add_log('program error: %s' % str(msg.get('message'))[:500])
            finished = True
        else:
            events.append({'timestamp': utc_now(), 'type': 'unknown_message',
                           'message': msg})
            add_log('unknown message: %s' % line[:300])

    # 超时或结束时确保子进程退出
    if timed_out:
        add_log('timeout after %.2fs; terminating process group' % timeout_s)
        _kill_process_group(proc)
    try:
        if proc.stdin and not proc.stdin.closed:
            proc.stdin.close()
    except Exception:
        pass
    try:
        proc.wait(timeout=2.0)
    except Exception:
        _kill_process_group(proc)
        try:
            proc.wait(timeout=2.0)
        except Exception:
            pass
    for t in threads:
        t.join(timeout=1.0)
    for stream in (proc.stdout, proc.stderr):
        try:
            if stream is not None and not stream.closed:
                stream.close()
        except Exception:
            pass
    # 收集剩余 stderr
    while True:
        try:
            kind, line = q.get_nowait()
        except queue.Empty:
            break
        if kind == 'stderr' and line:
            stderr_lines.append(line)
        elif kind == 'stdout' and line:
            try:
                msg = json.loads(line)
                events.append({'timestamp': utc_now(), 'type': 'late_message',
                               'message': msg})
            except Exception:
                events.append({'timestamp': utc_now(), 'type': 'raw_stdout',
                               'text': line})
    if stderr_lines:
        events.append({'timestamp': utc_now(), 'type': 'stderr',
                       'lines': stderr_lines})
        for line in stderr_lines:
            add_log('stderr: %s' % line[:500])

    new_records = adapter.records_since(tool_start_idx)
    executed_new = [r for r in new_records if r.get('executed')]
    exit_code = proc.returncode

    if timed_out:
        status = 'FAILED'
        error = {'code': 'PTC_TIMEOUT',
                 'message': 'PTC 程序执行超时（%.2fs）' % timeout_s,
                 'details': {'timeout_s': timeout_s,
                             'completed_tool_calls': len(executed_new)}}
    elif error_payload is not None:
        status = 'FAILED'
        error = {'code': 'PTC_PROGRAM_ERROR',
                 'message': str(error_payload.get('message') or '程序抛出异常'),
                 'details': {'completed_tool_calls': len(executed_new)}}
    elif exec_error is not None:
        status = 'FAILED'
        error = exec_error
    elif done_payload is None:
        status = 'FAILED'
        error = {'code': 'PTC_EXECUTION_FAILED',
                 'message': 'PTC 进程未正常完成（exit_code=%r）' % exit_code,
                 'details': {'exit_code': exit_code,
                             'completed_tool_calls': len(executed_new)}}
    else:
        status = 'SUCCESS'
        error = None

    summary = None
    if status == 'SUCCESS' and done_payload is not None:
        summary = _extract_program_summary(done_payload.get('result'), logs)
    elapsed_ms = int((time.perf_counter() - start) * 1000)
    ev_path, log_path = _write_exec_outputs(
        artifact_dir, events, log_lines, source_sha, program_path,
        extra={'status': status, 'error': error, 'exit_code': exit_code})
    return {
        'status': status,
        'error': error,
        'summary': summary,
        'logs': logs,
        'events': events,
        'events_path': ev_path,
        'log_path': log_path,
        'program_path': program_path,
        'program_source_sha256': source_sha,
        'duration_ms': elapsed_ms,
        'tool_call_count': len(executed_new),
        'tool_call_records': new_records,
        'timed_out': timed_out,
        'exit_code': exit_code,
    }


# ---------------------------------------------------------------------------
# PTC 运行器
# ---------------------------------------------------------------------------

def build_ptc_interface_text(registry):
    tools = registry.api_descriptions()
    lines = [
        '你是 PTC（Programmatic Tool Calling）模式下的程序生成器。',
        '请生成一段可擦除语法子集的 TypeScript 程序，由运行环境通过 Node v22 直接执行。',
        '运行环境只提供以下全局异步函数：',
        '  await invokeTool(toolName: string, input: object): Promise<ToolResult>',
        'invokeTool 只允许调用下列白名单业务工具；每次只允许传入一个 genre；',
        'experiment_run_id 与 output_uri 由运行环境适配器自动注入，请勿写入 input。',
        '请保持程序简洁（建议 20~80 行）：直接从每次调用返回对象的 status、summary、',
        'report_uri、detail_uri 取任务要求字段，不要编写兼容陌生字段名的通用解析逻辑；',
        '批量任务使用固定 genre 数组循环，收集每类的 {genre, status, summary, report_uri, detail_uri} 数组后输出。',
        '禁止使用 import/require、process、fs、网络、Shell、eval、Function、Buffer 等能力。',
        '程序应通过循环/汇总逻辑只输出任务所需的摘要（不要返回完整报告）；',
        '最终摘要可用 console.log(JSON.stringify(summary)) 输出，或 export default summary。',
        '可用工具与入参 schema（JSON）：',
        json.dumps(tools, ensure_ascii=False, indent=2),
    ]
    return '\n'.join(lines) + '\n'


def _ptc_response_log(round_idx, response, usage_record):
    message = None
    if isinstance(response, dict):
        choices = response.get('choices')
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            message = choices[0].get('message')
    return {
        'round': round_idx,
        'timestamp': utc_now(),
        'response_id': response.get('id') if isinstance(response, dict) else None,
        'response_model': response.get('model') if isinstance(response, dict) else None,
        'usage_record': usage_record,
        'message': message,
    }


def run_ptc_experiment(config, registry, model_call, artifact_dir,
                       timeout_s=30.0, adapter=None):
    """运行一组 PTC 模式实验：生成程序 -> 受控执行 -> 返回摘要 -> 模型总结。"""
    if not isinstance(config, dict):
        raise TypeError('config 必须为字典')
    if str(config.get('mode', 'PTC')).upper() != 'PTC':
        raise ValueError('run_ptc_experiment 仅接受 mode=PTC')
    artifact_dir = os.path.abspath(artifact_dir)
    os.makedirs(artifact_dir, exist_ok=True)
    experiment_id = config.get('experiment_id')
    run_id = resolve_run_id(config)
    output_uri_for(run_id, TOOL_NAMES[0], ALLOWED_GENRES[0])
    model_id = config.get('model_id')
    timeout_s = float(config.get('ptc_timeout_s', timeout_s))
    prompt_info = resolve_prompt(config)
    prompt_path, prompt_meta_path, prompt_meta = save_prompt(
        artifact_dir, prompt_info)

    interface_text = config.get('ptc_interface_text') or \
        build_ptc_interface_text(registry)
    system_context = config.get('system_context')
    if isinstance(system_context, str) and system_context.strip():
        interface_text = interface_text.rstrip() + '\n\n' + system_context.strip() + '\n'
    interface_path = os.path.join(artifact_dir, 'ptc_interface.txt')
    with open(interface_path, 'w', encoding='utf-8') as f:
        f.write(interface_text)

    trajectory_path = os.path.join(artifact_dir, 'trajectory.jsonl')
    if adapter is None:
        if os.path.exists(trajectory_path):
            os.remove(trajectory_path)
        adapter = HarnessAdapter(registry, run_id,
                                 trajectory_path=trajectory_path)

    messages = [
        {'role': 'system', 'content': interface_text},
        {'role': 'user', 'content': prompt_info['rendered_text']},
    ]
    usage_records = []
    response_logs = []
    events = []
    warnings = []
    error = None
    final_answer = None
    exec_result = None
    program_source = None
    program_code_path = os.path.join(artifact_dir, 'program.ts')
    ptc_summary = None
    summary_path = os.path.join(artifact_dir, 'ptc_summary.json')

    # --- 请求 1：模型生成 TypeScript 程序 ---
    try:
        response1 = call_model(model_call, messages, None)
    except Exception as e:
        response1 = None
        error = {'code': 'MODEL_CALL_FAILED',
                 'message': '模型调用异常: %s: %s' % (type(e).__name__, e)}
    usage_rec1 = extract_usage_record(
        response1, experiment_id, 'PTC', model_id)
    usage_records.append(usage_rec1)
    response_logs.append(_ptc_response_log(1, response1, usage_rec1))
    events.append({'round': 1, 'event': 'model_program_request',
                   'status': 'FAILED' if error else 'OK'})

    if error is None:
        msg1, m_err = extract_assistant_message(response1)
        if m_err:
            error = {'code': 'INVALID_MODEL_RESPONSE', 'message': m_err}
        else:
            content1 = msg1.get('content')
            messages.append({'role': 'assistant',
                             'content': '' if content1 is None else str(content1)})
            try:
                program_source = extract_ts_code(content1)
            except PtcValidationError as e:
                error = {'code': 'PTC_PROGRAM_GENERATION_FAILED',
                         'message': e.message}
            if program_source is not None:
                with open(program_code_path, 'w', encoding='utf-8') as f:
                    f.write(program_source)

    # --- 执行程序（静态校验 + 受控 Node + 适配器工具调用）---
    if error is None and program_source is not None:
        exec_result = execute_ts_program(
            program_source, adapter, artifact_dir, timeout_s=timeout_s)
        if exec_result['status'] != 'SUCCESS':
            error = exec_result.get('error') or {
                'code': 'PTC_EXECUTION_FAILED', 'message': 'PTC 程序执行失败'}
            events.append({'event': 'ptc_execution_failed',
                           'error': error,
                           'completed_tool_calls':
                               exec_result.get('tool_call_count', 0)})
        else:
            ptc_summary = exec_result.get('summary')
            write_json(summary_path, ptc_summary)
            # --- 请求 2：仅把执行环境汇总的必要摘要返回模型 ---
            summary_msg = (
                'PTC 程序执行完成。以下仅返回执行环境汇总的必要摘要；'
                '完整报告与明细已由业务工具持久化保存，不在本消息中重复发送。\n'
                + json.dumps(ptc_summary, ensure_ascii=False))
            messages.append({'role': 'user', 'content': summary_msg})
            try:
                response2 = call_model(model_call, messages, None)
            except Exception as e:
                response2 = None
                error = {'code': 'MODEL_CALL_FAILED',
                         'message': '模型调用异常: %s: %s' % (type(e).__name__, e)}
            usage_rec2 = extract_usage_record(
                response2, experiment_id, 'PTC', model_id)
            usage_records.append(usage_rec2)
            response_logs.append(_ptc_response_log(2, response2, usage_rec2))
            events.append({'round': 2, 'event': 'model_summary_request',
                           'status': 'FAILED' if error else 'OK'})
            if error is None:
                msg2, m_err = extract_assistant_message(response2)
                if m_err:
                    error = {'code': 'INVALID_MODEL_RESPONSE', 'message': m_err}
                else:
                    content2 = msg2.get('content')
                    final_answer = '' if content2 is None else str(content2)
                    messages.append({'role': 'assistant',
                                     'content': final_answer})
                    events.append({'round': 2, 'event': 'final_answer'})

    adapter.write_trajectory(trajectory_path)
    transcript_path = os.path.join(artifact_dir, 'transcript.json')
    write_json(transcript_path, messages)
    responses_path = append_jsonl(
        os.path.join(artifact_dir, 'model_responses.jsonl'), response_logs)
    extra_usage = {
        'mode': 'PTC',
        'experiment_id': experiment_id,
        'experiment_run_id': run_id,
        'model_id': model_id,
        'model_parameters': config.get('model_parameters') or {},
        'ptc_result_fields_returned_to_model': [
            'program summary object only (not full tool reports)'],
    }
    usage_requests_path, usage_summary_path, usage_summary = \
        write_usage_outputs(artifact_dir, usage_records, adapter.stats(),
                            extra=extra_usage)
    verification = tool_call_verification(
        adapter, config.get('expected_tool_calls'),
        expected_tool_name=config.get('tool_name'),
        expected_genres=config.get('genres'),
        require_genre_order=(str(config.get('task_scope') or '').lower()
                             == 'batch'))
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
        'ptc_interface': interface_path,
        'program_source': (program_code_path
                           if program_source is not None else None),
        'ptc_summary': (summary_path if ptc_summary is not None else None),
        'transcript': transcript_path,
        'trajectory': trajectory_path,
        'model_responses': responses_path,
        'usage_requests': usage_requests_path,
        'usage_summary': usage_summary_path,
    }
    if exec_result is not None:
        files['execution_events'] = exec_result.get('events_path')
        files['execution_log'] = exec_result.get('log_path')

    result = {
        'status': status,
        'mode': 'PTC',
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
        'program_source_sha256': (
            exec_result.get('program_source_sha256')
            if exec_result is not None else None),
        'ptc_summary': ptc_summary,
        'execution': ({
            'status': exec_result.get('status'),
            'duration_ms': exec_result.get('duration_ms'),
            'timed_out': exec_result.get('timed_out'),
            'tool_call_count': exec_result.get('tool_call_count'),
            'events_path': exec_result.get('events_path'),
            'log_path': exec_result.get('log_path'),
        } if exec_result is not None else None),
        'events': events,
        'artifact_dir': artifact_dir,
        'files': files,
        'finished_at': utc_now(),
    }
    result['result_json'] = write_json(
        os.path.join(artifact_dir, 'result.json'), result)
    return result
