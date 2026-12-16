#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
invokeTool 真实工具执行通道（成员C，D2）

把成员 A/B 的单类型业务工具接入统一 Harness 注册表。业务算法完全由 A/B 工具实现，
本模块只负责：
  1. 解析工具规格（Python 模块/文件函数，或外部命令 JSON stdin/stdout 协议）；
  2. 校验工具返回的统一信封（状态值、必需字段、版本/类型/运行 ID 回显）；
  3. 任何异常或契约违约转成规范的 FAILED 信封，保留失败行，不伪造 SUCCESS；
  4. 未交付真实工具时保持 handler=None，由 HarnessAdapter 如实返回 TOOL_NOT_IMPLEMENTED。

工具规格（可通过参数或环境变量注入）：
  · ML_ITER4_TOOL_SPECS：JSON 字符串或 JSON 文件路径，格式 {tool_name: spec}
  · ML_ITER4_PCA_TOOL / ML_ITER4_KMEANS_TOOL：单个工具的 spec
  · spec 形式：
      "module.path:function"
      "path/to/file.py:function"
      callable(payload)->dict
      {"module": "...", "function": "..."} / {"file": "...", "function": "..."}
      {"command": ["python3", "tool.py"], "timeout_s": 600, "cwd": "..."}
        （外部命令从 stdin 读取 payload JSON，stdout 输出统一信封 JSON）
"""

import importlib
import importlib.util
import inspect
import json
import os
import subprocess
import sys

from .adapter import make_error_envelope
from .registry import TOOL_NAMES

ALLOWED_STATUSES = (
    'SUCCESS', 'PARTIAL', 'INSUFFICIENT_DATA',
    'DATA_UNAVAILABLE', 'INVALID_INPUT', 'FAILED',
)

REQUIRED_ENVELOPE_FIELDS = (
    'status', 'tool_name', 'genre', 'experiment_run_id',
    'data_version', 'profile_version', 'split_id', 'tool_version',
    'summary', 'report_uri', 'detail_uri', 'metrics', 'error',
)

ECHO_FIELDS = (
    'tool_name', 'genre', 'experiment_run_id',
    'data_version', 'profile_version', 'split_id',
)

AUTO_CANDIDATES = {
    'evaluate_pca_for_genre': (
        'dimensionality_reduction.iter4_pca_tool:run_pca_genre_evaluation',
        'dimensionality_reduction.iter4_pca_tool:run_for_genre',
        'dimensionality_reduction.pca_genre_tool:run_pca_genre_evaluation',
        'dimensionality_reduction.pca_genre_tool:run_for_genre',
        'dimensionality_reduction.pca_tool:run_pca_genre_evaluation',
    ),
    'evaluate_kmeans_for_genre': (
        'clustering.iter4_kmeans_tool:run_kmeans_genre_evaluation',
        'clustering.iter4_kmeans_tool:run_for_genre',
        'clustering.kmeans_genre_tool:run_kmeans_genre_evaluation',
        'clustering.kmeans_genre_tool:run_for_genre',
        'clustering.kmeans_tool:run_kmeans_genre_evaluation',
    ),
}

ENV_TOOL_SPEC_KEYS = {
    'evaluate_pca_for_genre': 'ML_ITER4_PCA_TOOL',
    'evaluate_kmeans_for_genre': 'ML_ITER4_KMEANS_TOOL',
}


class ToolChannelError(RuntimeError):
    code = 'TOOL_CHANNEL_ERROR'

    def __init__(self, message, details=None, code=None):
        super(ToolChannelError, self).__init__(message)
        self.message = message
        self.details = details or {}
        if code:
            self.code = code


def repo_root():
    env = os.environ.get('ML_ITER4_REPO_ROOT')
    if env:
        return os.path.abspath(env)
    here = os.path.dirname(os.path.abspath(__file__))
    # agent/src/harness -> repo root
    return os.path.dirname(os.path.dirname(os.path.dirname(here)))


def _ensure_import_paths(root):
    tools_dir = os.path.join(root, 'agent', 'tools')
    src_dir = os.path.join(root, 'agent', 'src')
    for p in (tools_dir, src_dir, root):
        if os.path.isdir(p) and p not in sys.path:
            sys.path.insert(0, p)


def validate_tool_envelope(envelope, tool_name=None, payload=None):
    """按《迭代四工具接口与结果规范》校验统一信封；违约抛 ToolChannelError。"""
    if not isinstance(envelope, dict):
        raise ToolChannelError(
            '工具返回值不是对象', {'type': type(envelope).__name__},
            code='INVALID_TOOL_RESULT')
    missing = [k for k in REQUIRED_ENVELOPE_FIELDS if k not in envelope]
    if missing:
        raise ToolChannelError(
            '工具返回信封缺少必需字段: %s' % missing,
            {'missing': missing}, code='INVALID_TOOL_RESULT')
    status = envelope.get('status')
    if status not in ALLOWED_STATUSES:
        raise ToolChannelError(
            '工具返回状态值非法: %r（允许: %s）'
            % (status, list(ALLOWED_STATUSES)),
            {'status': status}, code='INVALID_TOOL_RESULT')
    if tool_name is not None and envelope.get('tool_name') != tool_name:
        raise ToolChannelError(
            '工具返回 tool_name 不一致: 期望 %r，实际 %r'
            % (tool_name, envelope.get('tool_name')),
            {'expected': tool_name, 'actual': envelope.get('tool_name')},
            code='INVALID_TOOL_RESULT')
    if payload is not None:
        for field in ECHO_FIELDS:
            if field in payload and envelope.get(field) != payload.get(field):
                raise ToolChannelError(
                    '工具返回 %s 与本次调用入参不一致: 期望 %r，实际 %r'
                    % (field, payload.get(field), envelope.get(field)),
                    {'field': field, 'expected': payload.get(field),
                     'actual': envelope.get(field)},
                    code='INVALID_TOOL_RESULT')
    for field in ('summary', 'metrics'):
        if not isinstance(envelope.get(field), dict):
            raise ToolChannelError(
                '工具返回 %s 必须是对象' % field,
                {'field': field}, code='INVALID_TOOL_RESULT')
    if status in ('SUCCESS', 'PARTIAL'):
        if not envelope.get('report_uri') or not envelope.get('detail_uri'):
            raise ToolChannelError(
                '状态 %s 必须返回非空 report_uri 与 detail_uri' % status,
                {'status': status, 'report_uri': envelope.get('report_uri'),
                 'detail_uri': envelope.get('detail_uri')},
                code='INVALID_TOOL_RESULT')
    return envelope


def _load_python_target(target, root):
    if not isinstance(target, str) or ':' not in target:
        raise ToolChannelError('工具 spec 字符串必须形如 module:function 或 file.py:function')
    location, function_name = target.rsplit(':', 1)
    location = location.strip()
    function_name = function_name.strip()
    if not location or not function_name:
        raise ToolChannelError('工具 spec 缺少模块/函数名: %r' % target)
    _ensure_import_paths(root)

    candidate_path = location
    if not os.path.isabs(candidate_path):
        rel = os.path.join(root, location)
        if os.path.exists(rel):
            candidate_path = rel

    if location.endswith('.py') or os.path.isfile(candidate_path):
        if not os.path.isfile(candidate_path):
            raise ToolChannelError('工具文件不存在: %s' % candidate_path)
        mod_name = '_iter4_tool_%s' % abs(hash(os.path.abspath(candidate_path)))
        spec = importlib.util.spec_from_file_location(mod_name, candidate_path)
        if spec is None or spec.loader is None:
            raise ToolChannelError('无法加载工具文件: %s' % candidate_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        module = mod
    else:
        try:
            module = importlib.import_module(location)
        except Exception as e:
            raise ToolChannelError(
                '无法导入工具模块 %s: %s: %s'
                % (location, type(e).__name__, e),
                {'module': location})
    fn = getattr(module, function_name, None)
    if not callable(fn):
        raise ToolChannelError(
            '模块 %s 中不存在可调用函数 %s' % (location, function_name),
            {'module': location, 'function': function_name})
    return fn


def _call_with_payload(fn, payload):
    """兼容 fn(payload) 与任务书示例的分字段关键字签名。"""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(payload)
    params = list(sig.parameters.values())
    positional = [p for p in params
                  if p.kind in (inspect.Parameter.POSITIONAL_ONLY,
                                inspect.Parameter.POSITIONAL_OR_KEYWORD)]
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params)
    has_var_pos = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
    if len(params) == 1 and (params[0].name in (
            'payload', 'request', 'req', 'input', 'args', 'data')
            or has_var_pos or params[0].kind != inspect.Parameter.KEYWORD_ONLY):
        return fn(payload)
    if len(positional) == 1 and len(params) == 1 and not has_var_kw:
        return fn(payload)
    aliases = {'output_dir': 'output_uri'}
    kwargs = {}
    for p in params:
        if p.kind in (inspect.Parameter.VAR_POSITIONAL,
                      inspect.Parameter.VAR_KEYWORD):
            continue
        name = p.name
        key = name if name in payload else aliases.get(name)
        if key is not None and key in payload:
            kwargs[name] = payload[key]
        elif p.default is inspect.Parameter.empty:
            raise ToolChannelError(
                '工具函数缺少必需参数 %s（payload 可用字段: %s）'
                % (name, sorted(payload.keys())),
                {'parameter': name, 'payload_fields': sorted(payload.keys())})
    return fn(**kwargs)


def _load_spec_callable(spec, root):
    if callable(spec):
        return spec
    if isinstance(spec, str):
        return _load_python_target(spec, root)
    if isinstance(spec, dict):
        if 'concrete' in spec and callable(spec['concrete']):
            return spec['concrete']
        if 'file' in spec:
            target = '%s:%s' % (spec['file'], spec.get('function') or spec.get('entry') or 'run')
            return _load_python_target(target, root)
        if 'module' in spec:
            target = '%s:%s' % (spec['module'], spec.get('function') or spec.get('entry') or 'run')
            return _load_python_target(target, root)
        if callable(spec.get('handler')):
            return spec['handler']
    raise ToolChannelError('无法解析工具规格: %r' % (spec,))


def make_callable_handler(tool_name, spec, root=None):
    """把 Python 可调用工具包装为带契约校验与异常兜底的 handler。"""
    root = root or repo_root()
    fn = _load_spec_callable(spec, root)

    def handle(payload):
        try:
            result = _call_with_payload(fn, payload)
            validate_tool_envelope(result, tool_name=tool_name, payload=payload)
            return result
        except ToolChannelError as e:
            return make_error_envelope(
                tool_name, payload, status='FAILED',
                code=e.code, message=e.message, details=e.details,
                experiment_run_id=payload.get('experiment_run_id'))
        except Exception as e:
            return make_error_envelope(
                tool_name, payload, status='FAILED',
                code='TOOL_EXECUTION_ERROR',
                message='工具执行异常: %s: %s' % (type(e).__name__, e),
                details={'tool_name': tool_name},
                experiment_run_id=payload.get('experiment_run_id'))
    handle.tool_source = spec
    return handle


def make_command_handler(tool_name, spec, root=None):
    """外部命令通道：stdin JSON payload -> stdout JSON envelope。"""
    root = root or repo_root()
    spec = spec if isinstance(spec, dict) else {}
    command = spec.get('command')
    if (not isinstance(command, list) or not command
            or any(not isinstance(x, str) or not x for x in command)):
        raise ToolChannelError('command 必须是非空字符串数组')
    timeout_s = spec.get('timeout_s', 600)
    try:
        timeout_s = float(timeout_s)
    except (TypeError, ValueError):
        timeout_s = 600.0
    cwd = spec.get('cwd') or root
    if not os.path.isabs(cwd):
        cwd = os.path.join(root, cwd)

    def handle(payload):
        try:
            proc = subprocess.run(
                command, input=json.dumps(payload, ensure_ascii=False),
                capture_output=True, text=True, timeout=timeout_s, cwd=cwd)
        except subprocess.TimeoutExpired:
            return make_error_envelope(
                tool_name, payload, status='FAILED', code='TOOL_TIMEOUT',
                message='工具命令执行超时（%.1fs）' % timeout_s,
                details={'timeout_s': timeout_s},
                experiment_run_id=payload.get('experiment_run_id'))
        except Exception as e:
            return make_error_envelope(
                tool_name, payload, status='FAILED',
                code='TOOL_EXECUTION_ERROR',
                message='启动工具命令失败: %s: %s' % (type(e).__name__, e),
                details={'command': command},
                experiment_run_id=payload.get('experiment_run_id'))
        stdout = (proc.stdout or '').strip()
        if proc.returncode != 0:
            return make_error_envelope(
                tool_name, payload, status='FAILED',
                code='TOOL_EXECUTION_ERROR',
                message='工具命令退出码 %s' % proc.returncode,
                details={'exit': proc.returncode,
                         'stderr_tail': (proc.stderr or '')[-1500:],
                         'stdout_tail': stdout[-500:]},
                experiment_run_id=payload.get('experiment_run_id'))
        try:
            result = json.loads(stdout)
        except ValueError:
            last_line = stdout.splitlines()[-1] if stdout else ''
            try:
                result = json.loads(last_line)
            except ValueError as e:
                return make_error_envelope(
                    tool_name, payload, status='FAILED',
                    code='INVALID_TOOL_RESULT',
                    message='工具 stdout 不是合法统一信封 JSON: %s' % e,
                    details={'stdout_tail': stdout[-500:]},
                    experiment_run_id=payload.get('experiment_run_id'))
        try:
            validate_tool_envelope(result, tool_name=tool_name, payload=payload)
            return result
        except ToolChannelError as e:
            return make_error_envelope(
                tool_name, payload, status='FAILED',
                code=e.code, message=e.message, details=e.details,
                experiment_run_id=payload.get('experiment_run_id'))
    handle.tool_source = spec
    return handle


def _make_handler(tool_name, spec, root):
    if isinstance(spec, dict) and 'command' in spec:
        return make_command_handler(tool_name, spec, root)
    return make_callable_handler(tool_name, spec, root)


def _iter_auto_candidates(tool_name, root):
    """显式候选 + 目录扫描（只扫描名称含 iter4/genre 的新工具文件，避开迭代二旧实现）。"""
    seen = set()
    for candidate in AUTO_CANDIDATES.get(tool_name, ()):
        if candidate not in seen:
            seen.add(candidate)
            yield candidate
    categories = {
        'evaluate_pca_for_genre': ('dimensionality_reduction',),
        'evaluate_kmeans_for_genre': ('clustering',),
    }.get(tool_name, ())
    functions = {
        'evaluate_pca_for_genre': (
            'run_pca_genre_evaluation', 'evaluate_pca_for_genre'),
        'evaluate_kmeans_for_genre': (
            'run_kmeans_genre_evaluation', 'evaluate_kmeans_for_genre'),
    }.get(tool_name, ())
    for category in categories:
        directory = os.path.join(root, 'agent', 'tools', category)
        if not os.path.isdir(directory):
            continue
        try:
            names = sorted(os.listdir(directory))
        except OSError:
            continue
        for filename in names:
            if not filename.endswith('.py'):
                continue
            low = filename.lower()
            if 'iter4' not in low and 'genre' not in low:
                continue
            module = '%s.%s' % (category, filename[:-3])
            for fn in functions:
                candidate = '%s:%s' % (module, fn)
                if candidate not in seen:
                    seen.add(candidate)
                    yield candidate


def _parse_specs_value(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if os.path.isfile(text):
            with open(text, 'r', encoding='utf-8') as f:
                return json.load(f)
        if text.startswith('{'):
            return json.loads(text)
    raise ToolChannelError(
        '无法解析工具规格配置（需要 JSON 对象或 JSON 文件路径）')


def _resolve_specs(specs=None, root=None, auto_discover=True):
    root = root or repo_root()
    if specs is not None:
        parsed = _parse_specs_value(specs)
        if not isinstance(parsed, dict):
            raise ToolChannelError('工具规格必须是 {tool_name: spec} 对象')
        unknown = sorted(set(parsed) - set(TOOL_NAMES))
        if unknown:
            raise ToolChannelError('工具规格包含未知工具名: %s' % unknown,
                                   {'unknown': unknown})
        return parsed, {}

    out = {}
    diagnostics = {}
    raw_all = os.environ.get('ML_ITER4_TOOL_SPECS')
    if raw_all:
        parsed = _parse_specs_value(raw_all)
        if not isinstance(parsed, dict):
            raise ToolChannelError('ML_ITER4_TOOL_SPECS 必须是 JSON 对象或文件路径')
        out.update({k: v for k, v in parsed.items() if k in TOOL_NAMES})
    for tool_name, env_key in ENV_TOOL_SPEC_KEYS.items():
        if tool_name in out:
            continue
        val = os.environ.get(env_key)
        if val and val.strip():
            out[tool_name] = val.strip()

    if auto_discover:
        for tool_name in TOOL_NAMES:
            if tool_name in out:
                continue
            errors = []
            loaded = None
            for candidate in _iter_auto_candidates(tool_name, root):
                try:
                    loaded = _load_spec_callable(candidate, root)
                    out[tool_name] = candidate
                    diagnostics[tool_name] = {'source': candidate}
                    break
                except ToolChannelError as e:
                    errors.append('%s: %s' % (candidate, e.message))
            if loaded is None:
                diagnostics[tool_name] = {
                    'source': None,
                    'reason': '未配置且自动发现未找到真实工具',
                    'tried': errors,
                }
    return out, diagnostics


def load_tool_handlers(specs=None, repo_root_path=None, auto_discover=True):
    """解析工具规格并返回 {tool_name: handler}；缺工具时对应键不出现。"""
    root = repo_root_path or repo_root()
    resolved, diagnostics = _resolve_specs(
        specs, root, auto_discover=auto_discover)
    handlers = {}
    for tool_name in TOOL_NAMES:
        spec = resolved.get(tool_name)
        if spec is None:
            continue
        try:
            handlers[tool_name] = _make_handler(tool_name, spec, root)
            diagnostics.setdefault(tool_name, {})
            diagnostics[tool_name]['configured'] = True
            diagnostics[tool_name]['loaded'] = True
        except ToolChannelError as e:
            diagnostics.setdefault(tool_name, {})
            diagnostics[tool_name].update({
                'configured': True, 'loaded': False,
                'error': e.message, 'details': e.details,
            })
    return handlers, diagnostics


def build_real_registry(specs=None, repo_root_path=None, auto_discover=True):
    """构建接入真实执行通道的 Harness ToolRegistry（缺失工具保持未接入）。"""
    from .registry import build_default_registry
    handlers, diagnostics = load_tool_handlers(
        specs=specs, repo_root_path=repo_root_path, auto_discover=auto_discover)
    registry = build_default_registry(handlers)
    registry.real_tool_diagnostics = diagnostics
    return registry


def describe_real_tool_status(specs=None, repo_root_path=None):
    """返回真实工具接入状态（不执行工具），用于启动/联调前检查。"""
    _, diagnostics = load_tool_handlers(
        specs=specs, repo_root_path=repo_root_path, auto_discover=True)
    out = {}
    for name in TOOL_NAMES:
        d = diagnostics.get(name) or {}
        out[name] = {
            'available': bool(d.get('loaded')),
            'source': d.get('source'),
            'reason': d.get('reason') or d.get('error'),
        }
    return out


__all__ = [
    'ALLOWED_STATUSES', 'REQUIRED_ENVELOPE_FIELDS', 'ToolChannelError',
    'validate_tool_envelope', 'make_callable_handler',
    'make_command_handler', 'load_tool_handlers', 'build_real_registry',
    'describe_real_tool_status',
]
