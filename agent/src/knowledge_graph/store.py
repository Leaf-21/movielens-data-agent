#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""图仓库与版本管理（I3-03c，成员A）。

目录布局（全部在 ``data/graphs/`` 下，不进 Git；仓库只提交 schema/脚本/摘要）::

    data/graphs/
      staging/                         # 构建中间产物（nodes/edges JSONL）
      <graph_version>/                 # 已发布版本
        nodes.jsonl
        edges.jsonl
        manifest.json
        _SUCCESS                       # 校验通过才写；无此文件即"不可用版本"

版本指针登记在 ``agent/config/versions.json`` 的 ``graph_versions`` 段
（与 ``profile_versions`` / ``analysis_result_versions`` 同格式）。
"""

import io
import json
import os
import shutil

from .errors import GraphError, GRAPH_NOT_READY, VERSION_MISMATCH, UPSTREAM_ARTIFACT_MISSING

SUCCESS_MARKER = '_SUCCESS'
NODES_FILE = 'nodes.jsonl'
EDGES_FILE = 'edges.jsonl'
MANIFEST_FILE = 'manifest.json'


# ---------------------------------------------------------------------------
# 路径
# ---------------------------------------------------------------------------
def graphs_root(repo_dir):
    return os.path.join(repo_dir, 'data', 'graphs')


def staging_dir(repo_dir):
    return os.path.join(graphs_root(repo_dir), 'staging')


def version_dir(repo_dir, graph_version):
    return os.path.join(graphs_root(repo_dir), graph_version)


def version_files(repo_dir, graph_version):
    d = version_dir(repo_dir, graph_version)
    return {
        'dir': d,
        'nodes': os.path.join(d, NODES_FILE),
        'edges': os.path.join(d, EDGES_FILE),
        'manifest': os.path.join(d, MANIFEST_FILE),
        'success': os.path.join(d, SUCCESS_MARKER),
    }


def is_published(repo_dir, graph_version):
    f = version_files(repo_dir, graph_version)
    return os.path.exists(f['success']) and os.path.exists(f['manifest'])


# ---------------------------------------------------------------------------
# 版本登记（agent/config/versions.json -> graph_versions）
# ---------------------------------------------------------------------------
def load_version_registry(versions_path):
    with open(versions_path, 'r', encoding='utf-8') as f:
        return json.load(f)


def registered_graph_versions(versions_path):
    reg = load_version_registry(versions_path)
    return reg.get('graph_versions', {}) or {}


def latest_graph_version(versions_path):
    """取登记表里的 ``latest`` 指针；缺失返回 None（调用方转 GRAPH_NOT_READY）。"""
    reg = load_version_registry(versions_path)
    seg = reg.get('graph_versions', {}) or {}
    return seg.get('_latest')


def next_version_id(versions_path, today_str):
    """生成 ``YYYYMMDD_NNN``（同一天内自增），依据登记表与磁盘目录双重比对。"""
    reg = registered_graph_versions(versions_path)
    prefix = today_str.replace('-', '') + '_'
    used = set()
    for v in reg.keys():
        if v.startswith(prefix):
            try:
                used.add(int(v.split('_', 1)[1]))
            except (IndexError, ValueError):
                pass
    n = 1
    while n in used:
        n += 1
    return '%s%03d' % (prefix, n)


def register_graph_version(versions_path, graph_version, entry, set_latest=True):
    """把已发布版本写进 versions.json（保留文件其余内容与键顺序）。"""
    with open(versions_path, 'r', encoding='utf-8') as f:
        reg = json.load(f)
    seg = reg.setdefault('graph_versions', {})
    seg[graph_version] = entry
    if set_latest:
        seg['_latest'] = graph_version
    tmp = versions_path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(reg, f, ensure_ascii=False, indent=2)
        f.write('\n')
    os.replace(tmp, versions_path)
    return reg


# ---------------------------------------------------------------------------
# JSONL 读写
# ---------------------------------------------------------------------------
def write_jsonl(path, rows):
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + '.tmp'
    with io.open(tmp, 'w', encoding='utf-8') as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + '\n')
    os.replace(tmp, path)


def read_jsonl(path):
    rows = []
    with io.open(path, 'r', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def write_json(path, obj):
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write('\n')
    os.replace(tmp, path)


def read_json(path):
    with open(path, 'r', encoding='utf-8') as f:
        return json.load(f)


# ---------------------------------------------------------------------------
# 发布 / 加载
# ---------------------------------------------------------------------------
def publish(repo_dir, graph_version, nodes, edges, manifest):
    """把 staging 数据落成正式版本目录，最后才写 ``_SUCCESS``。

    顺序刻意如此：任何一步失败都不会留下"看着完整但没校验"的目录。
    """
    files = version_files(repo_dir, graph_version)
    if os.path.isdir(files['dir']) and os.path.exists(files['success']):
        raise GraphError(VERSION_MISMATCH,
                         '图谱版本 %s 已存在且已发布，拒绝覆盖（重跑请用新版本号）'
                         % graph_version,
                         {'graph_version': graph_version, 'dir': files['dir']})
    if os.path.isdir(files['dir']):
        shutil.rmtree(files['dir'])
    os.makedirs(files['dir'], exist_ok=True)
    write_jsonl(files['nodes'], nodes)
    write_jsonl(files['edges'], edges)
    write_json(files['manifest'], manifest)
    with open(files['success'], 'w', encoding='utf-8') as f:
        f.write('%s\n' % graph_version)
    return files


def load_graph(repo_dir, graph_version=None, versions_path=None):
    """加载一个**已发布**的图谱。

    ``graph_version`` 为空时取 versions.json 的 ``_latest`` 指针。
    未发布（无 ``_SUCCESS``）或未登记 -> GRAPH_NOT_READY / VERSION_MISMATCH。
    """
    if not graph_version:
        if not versions_path:
            raise GraphError(GRAPH_NOT_READY, '未指定 graph_version 且无版本登记表可用')
        graph_version = latest_graph_version(versions_path)
        if not graph_version:
            raise GraphError(GRAPH_NOT_READY,
                             '尚未构建任何图谱（versions.json 无 graph_versions._latest）')
    files = version_files(repo_dir, graph_version)
    if not os.path.isdir(files['dir']):
        raise GraphError(GRAPH_NOT_READY,
                         '图谱版本 %s 不存在于 %s' % (graph_version, files['dir']),
                         {'graph_version': graph_version})
    if not os.path.exists(files['success']):
        raise GraphError(GRAPH_NOT_READY,
                         '图谱版本 %s 未通过校验（缺少 _SUCCESS），不得作为可查询版本'
                         % graph_version, {'graph_version': graph_version})
    if not os.path.exists(files['manifest']):
        raise GraphError(UPSTREAM_ARTIFACT_MISSING,
                         '图谱版本 %s 缺少 manifest.json' % graph_version)
    return {
        'graph_version': graph_version,
        'manifest': read_json(files['manifest']),
        'nodes': read_jsonl(files['nodes']),
        'edges': read_jsonl(files['edges']),
        'dir': files['dir'],
    }


def list_versions(repo_dir):
    root = graphs_root(repo_dir)
    if not os.path.isdir(root):
        return []
    out = []
    for name in sorted(os.listdir(root)):
        p = os.path.join(root, name)
        if not os.path.isdir(p) or name == 'staging':
            continue
        f = version_files(repo_dir, name)
        out.append({'graph_version': name,
                    'published': os.path.exists(f['success']),
                    'has_manifest': os.path.exists(f['manifest'])})
    return out


def assert_version_match(graph_version, manifest, expected_dataset_version=None):
    """版本一致性：图谱 manifest 登记的数据版本必须与请求一致。"""
    if expected_dataset_version is None:
        return True
    got = manifest.get('dataset_version')
    if got != expected_dataset_version:
        raise GraphError(VERSION_MISMATCH,
                         '图谱数据版本(%s) 与请求数据版本(%s) 不一致'
                         % (got, expected_dataset_version),
                         {'graph_dataset_version': got,
                          'requested_dataset_version': expected_dataset_version})
    return True
