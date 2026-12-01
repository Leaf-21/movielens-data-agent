#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
文件浏览（成员C 前端侧栏用）

用途：给前端右侧「文件」面板提供**真实**的数据集结构与文件预览。
不是通用文件服务器 —— 安全边界是本节最重要的部分：

  1. **白名单根目录**：只允许访问 FILES_ROOTS 里登记的目录，
     客户端传的 path 是相对该根目录的路径，根目录本身不可由客户端指定。
  2. **路径规范化后再校验**：resolve 之后必须仍在根目录之内，
     用 os.path.commonpath 判定，能挡住 ../ 与符号链接穿越。
  3. **不返回绝对路径**：响应里只给相对路径与展示名，
     避免把工作机的目录结构暴露出去。
  4. **预览有大小上限**：超过 PREVIEW_MAX_BYTES 的文件只报告大小，
     不回传内容，防止一次请求把几十 MB 塞进浏览器。

只读：本模块不提供任何写入/删除入口。
"""

import os

#: 可浏览的根目录（相对仓库根）。加新目录必须在这里登记，否则一律拒绝。
FILES_ROOTS = {
    'raw': ('数据（原始）', 'data/ml-1m-v2'),
    'clean': ('数据（清洗后）', 'hadoop/output/clean'),
    'artifacts': ('分析产物', 'agent/artifacts'),
    'reports': ('报告', 'reports'),
}

#: 单文件预览上限（字节）。超出只返回元信息。
PREVIEW_MAX_BYTES = 512 * 1024

#: 只对这些后缀做文本预览；其余按二进制处理（只显示大小）
TEXT_EXTS = {'.md', '.txt', '.json', '.jsonl', '.csv', '.tsv', '.dat',
             '.yml', '.yaml', '.log', '.py', '.sh'}


def _repo_dir():
    # 与 config.REPO_DIR 保持一致：agent/src/files_api.py -> 仓库根
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.dirname(os.path.dirname(here))


def _root_dir(key):
    """返回 (展示名, 绝对路径)；非法 key 返回 (None, None)。"""
    item = FILES_ROOTS.get(key)
    if not item:
        return None, None
    label, rel = item
    return label, os.path.join(_repo_dir(), rel)


def _safe_join(root, rel):
    """
    把客户端传的相对路径拼到 root 下，并确认结果没跑出 root。
    返回绝对路径；越界或非法返回 None。
    """
    if rel is None:
        rel = ''
    rel = str(rel).replace('\\', '/').strip('/')
    if rel in ('', '.'):
        return root
    # 逐段拒绝 ..，再整体 resolve 兜底（防符号链接）
    parts = [p for p in rel.split('/') if p not in ('', '.')]
    if any(p == '..' for p in parts):
        return None
    target = os.path.join(root, *parts)
    real_target = os.path.realpath(target)
    real_root = os.path.realpath(root)
    try:
        if os.path.commonpath([real_target, real_root]) != real_root:
            return None
    except ValueError:
        return None
    return real_target


def _is_text(name):
    return os.path.splitext(name)[1].lower() in TEXT_EXTS


def list_roots():
    """返回各根目录的存在情况，供前端决定显示哪些分组。"""
    out = []
    for key, (label, rel) in FILES_ROOTS.items():
        d = os.path.join(_repo_dir(), rel)
        out.append({'key': key, 'label': label, 'path': rel,
                    'exists': os.path.isdir(d)})
    return out


def list_dir(root_key, rel=''):
    """
    列目录。返回：
      {ok, root, path, entries:[{name, path, is_dir, size, ext}], error}
    entries 只含一层，按「目录在前、再按名称」排序。
    """
    label, root = _root_dir(root_key)
    if not root:
        return {'ok': False, 'error': '未知目录分组: %r' % root_key,
                'entries': []}
    if not os.path.isdir(root):
        return {'ok': False, 'error': '目录不存在或不可浏览（未登记实体）',
                'entries': []}
    target = _safe_join(root, rel)
    if target is None:
        return {'ok': False, 'error': '非法路径（越界）', 'entries': []}
    if not os.path.isdir(target):
        return {'ok': False, 'error': '不是目录', 'entries': []}

    entries = []
    try:
        for name in os.listdir(target):
            if name.startswith('.'):
                continue
            fp = os.path.join(target, name)
            is_dir = os.path.isdir(fp)
            try:
                size = 0 if is_dir else os.path.getsize(fp)
            except OSError:
                size = 0
            entries.append({
                'name': name,
                'path': os.path.relpath(fp, root).replace('\\', '/'),
                'is_dir': is_dir,
                'size': size,
                'ext': '' if is_dir else os.path.splitext(name)[1].lower(),
            })
    except OSError as e:
        return {'ok': False, 'error': '读取目录失败: %s' % e, 'entries': []}

    entries.sort(key=lambda x: (not x['is_dir'], x['name'].lower()))
    return {'ok': True, 'root': root_key,
            'label': label,
            'path': os.path.relpath(target, root).replace('\\', '/')
                    if target != root else '',
            'entries': entries}


def read_file(root_key, rel):
    """
    读单个文件做预览。返回：
      {ok, name, path, size, is_text, content, truncated, error}
    非文本或超大文件不回传 content，只给元信息。
    """
    _, root = _root_dir(root_key)
    if not root:
        return {'ok': False, 'error': '未知目录分组: %r' % root_key}
    target = _safe_join(root, rel)
    if target is None:
        return {'ok': False, 'error': '非法路径（越界）'}
    if not os.path.isfile(target):
        return {'ok': False, 'error': '文件不存在'}
    try:
        size = os.path.getsize(target)
    except OSError as e:
        return {'ok': False, 'error': '无法读取文件信息: %s' % e}

    name = os.path.basename(target)
    info = {'ok': True, 'name': name,
            'path': os.path.relpath(target, root).replace('\\', '/'),
            'size': size, 'is_text': _is_text(name),
            'truncated': False, 'content': None}

    if not info['is_text']:
        info['note'] = '二进制或不可预览的格式，仅显示大小'
        return info
    if size > PREVIEW_MAX_BYTES:
        info['note'] = '文件较大（%.1f KB），超过预览上限 %.0f KB'
        info['note'] %= (size / 1024.0, PREVIEW_MAX_BYTES / 1024.0)
        return info

    try:
        with open(target, 'r', encoding='utf-8', errors='replace') as f:
            text = f.read(PREVIEW_MAX_BYTES)
        info['content'] = text
    except OSError as e:
        info['ok'] = False
        info['error'] = '读取失败: %s' % e
    return info
