#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""知识图谱工具的共用引导（成员A）。

职责
----
1. sys.path 入径：工具以 ``python3 -I`` 启动（隔离模式，见
   ``agent/src/analysis_runner.py`` 的注释：WSL2 下隔离崩溃），因此 ``-I``
   不含脚本目录与用户 site-packages，工具必须自己把需要的位置补上；
2. 统一请求/输出：``--request req.json --output out.json``；
3. 统一失败协议：``GraphError`` -> stdout 打印 FAILED 信封 + 退出码 2
   （与迭代二工具一致，调度层按退出码 2 读取语义错误）；
4. 统一信封字段：``task_id/status/task_type/graph_version/...`` 按
   ``迭代三接口规范 §2``。

这个文件刻意不引入 numpy：图谱构建纯标准库即可，``-I`` 下不会因依赖
缺失而在 import 阶段崩溃。
"""

import argparse
import json
import os
import sys
import traceback


def bootstrap_paths():
    """把 agent/src 与 agent/tools 加入 sys.path（幂等）。"""
    here = os.path.dirname(os.path.abspath(__file__))          # agent/tools/knowledge_graph
    tools_dir = os.path.dirname(here)                          # agent/tools
    src_dir = os.path.join(os.path.dirname(tools_dir), 'src')   # agent/src
    repo_dir = os.path.dirname(os.path.dirname(tools_dir))      # 仓库根
    for p in (src_dir, tools_dir):
        if p not in sys.path:
            sys.path.insert(0, p)
    return {'here': here, 'tools_dir': tools_dir, 'src_dir': src_dir,
            'repo_dir': repo_dir}


PATHS = bootstrap_paths()
REPO_DIR = PATHS['repo_dir']
VERSIONS_PATH = os.path.join(REPO_DIR, 'agent', 'config', 'versions.json')


def _alias_hook():
    """让 `python3 -I <tool>.py` 也能 import 同目录的 kg_common。

    迭代二工具按接口规范以 `-I`（隔离模式）启动，此时 sys.path **不含脚本
    目录**，`import kg_common` 会 ModuleNotFoundError。这里在 import 阶段即把
    本目录放回 sys.path（先于下面的 import），从而同时满足两种启动方式：
      · `python3 agent/tools/knowledge_graph/graph_build.py`（普通模式）
      · `python3 -I agent/tools/knowledge_graph/graph_build.py`（隔离模式）
    纯标准库，不引入任何第三方依赖。
    """
    if PATHS['here'] not in sys.path:
        sys.path.insert(0, PATHS['here'])


_alias_hook()


def load_rules():
    import config                                   # agent/src/config.py
    return config.load_rules()


def load_versions():
    with open(VERSIONS_PATH, 'r', encoding='utf-8') as f:
        return json.load(f)


def clean_dir():
    """清洗快照目录：环境变量 ML_CLEAN_DIR 优先，否则 data/<output_version>。"""
    rules = load_rules()
    env = os.environ.get('ML_CLEAN_DIR')
    if env:
        return env
    return os.path.join(REPO_DIR, 'data', rules['output_version'])


def envelope(task_type, graph_version=None, **extra):
    env = {
        'task_id': None,
        'status': 'SUCCESS',
        'task_type': task_type,
        'graph_version': graph_version,
        'projection_version': None,
        'algorithm': None,
        'algorithm_version': None,
        'parameters': {},
        'result': {},
        'error': None,
    }
    env.update(extra)
    return env


def parse_args(argv=None, description='', extra=None):
    """通用参数 + （可选）工具特有参数。

    ``extra(parser)`` 由具体工具提供，用于追加 ``--action/--node/--via`` 等；
    所有工具因此共享同一套 ``--request/--output/--graph-version/--data-dir``。
    """
    ap = argparse.ArgumentParser(description=description)
    ap.add_argument('--request', help='请求 JSON 路径')
    ap.add_argument('--output', help='输出 JSON 路径（缺省打印 stdout）')
    ap.add_argument('--graph-version', help='目标图谱版本（缺省取 versions.json _latest）')
    ap.add_argument('--data-dir', help='清洗快照目录（缺省 data/<output_version>）')
    if extra:
        extra(ap)
    return ap.parse_args(argv)


def read_request(path):
    if not path:
        return {}
    with open(path, 'r', encoding='utf-8') as f:
        return json.load(f)


def _write(obj, fallback_path=None, status='SUCCESS', code=0):
    text = json.dumps(obj, ensure_ascii=False, indent=2)
    if fallback_path:
        d = os.path.dirname(os.path.abspath(fallback_path))
        if d and not os.path.isdir(d):
            os.makedirs(d)
        with open(fallback_path, 'w', encoding='utf-8') as f:
            f.write(text + '\n')
    else:
        sys.stdout.write(text + '\n')
    return code


def run_tool(fn, task_type, argv=None, description='', extra=None):
    """执行工具函数并统一处理异常。

    ``fn(args, request)`` 返回信封 dict；抛 GraphError 时按协议失败退出。
    """
    from knowledge_graph.errors import GraphError             # noqa: E402
    import knowledge_graph.errors as E                        # noqa: E402

    args = parse_args(argv, description, extra=extra)
    out_path = args.output
    try:
        req = read_request(args.request)
        env = fn(args, req)
        env.setdefault('task_id', (req or {}).get('task_id'))
        return _write(env, out_path)
    except GraphError as e:
        body = {
            'task_id': None, 'status': 'FAILED', 'task_type': task_type,
            'graph_version': args.graph_version, 'projection_version': None,
            'algorithm': None, 'algorithm_version': None, 'parameters': {},
            'result': {}, 'error': e.to_error_dict(),
        }
        sys.stdout.write(json.dumps(body, ensure_ascii=False) + '\n')
        if out_path:
            _write(body, out_path)
        return 2
    except Exception as e:                       # 未分类内部错误
        body = {
            'task_id': None, 'status': 'FAILED', 'task_type': task_type,
            'graph_version': args.graph_version, 'projection_version': None,
            'algorithm': None, 'algorithm_version': None, 'parameters': {},
            'result': {},
            'error': {'code': E.INTERNAL_ERROR,
                      'message': '%s: %s' % (type(e).__name__, e),
                      'details': {'traceback': traceback.format_exc()[-2000:]}},
        }
        sys.stdout.write(json.dumps(body, ensure_ascii=False) + '\n')
        if out_path:
            _write(body, out_path)
        return 3
