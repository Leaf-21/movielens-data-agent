# -*- coding: utf-8 -*-
"""文件浏览 API 测试（成员C）：白名单、越界防护、预览上限。

这一层最容易出安全问题，所以重点不在"能不能读到文件"，
而在"能不能读到不该读的文件"。
"""

import os
import sys
import unittest

import _paths  # noqa: F401

_SRC = _paths.AGENT_SRC
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import files_api as F  # noqa: E402


class TestRoots(unittest.TestCase):

    def test_registered_roots(self):
        keys = {r['key'] for r in F.list_roots()}
        for k in ('raw', 'clean', 'artifacts', 'reports'):
            self.assertIn(k, keys)

    def test_each_root_has_label_and_path(self):
        for r in F.list_roots():
            self.assertTrue(r['label'])
            self.assertTrue(r['path'])
            self.assertFalse(os.path.isabs(r['path']),
                             '根目录必须登记为相对路径')


class TestTraversalBlocked(unittest.TestCase):
    """路径穿越必须被拒绝 —— 这是本模块的安全底线。"""

    ATTACKS = [
        '../agent/src/api.py',
        '../../etc/passwd',
        'a/../../etc/passwd',
        '/etc/passwd',
        '....//....//etc/passwd',
        'subdir/../../../etc/passwd',
    ]

    def test_list_dir_rejects_traversal(self):
        for rel in self.ATTACKS:
            res = F.list_dir('raw', rel)
            self.assertFalse(res['ok'], '越界路径竟被允许列目录: %r' % rel)

    def test_read_file_rejects_traversal(self):
        for rel in self.ATTACKS:
            res = F.read_file('raw', rel)
            self.assertFalse(res.get('ok'), '越界路径竟被允许读取: %r' % rel)

    def test_unknown_root_rejected(self):
        self.assertFalse(F.list_dir('not-a-root')['ok'])
        self.assertFalse(F.read_file('not-a-root', 'x')['ok'])


class TestListing(unittest.TestCase):

    def test_raw_dir_lists_dat_files(self):
        res = F.list_dir('raw')
        if not res['ok']:
            self.skipTest('原始数据不在本机')
        names = {e['name'] for e in res['entries']}
        # 本机已解压原始数据时应有这三个文件
        self.assertTrue(names & {'ratings.dat', 'movies.dat', 'users.dat'})

    def test_entries_have_required_fields(self):
        res = F.list_dir('raw')
        if not res['ok']:
            self.skipTest('原始数据不在本机')
        for e in res['entries']:
            for k in ('name', 'path', 'is_dir', 'size', 'ext'):
                self.assertIn(k, e)
            self.assertFalse(os.path.isabs(e['path']),
                             '不应把绝对路径回传给前端')

    def test_dirs_sorted_before_files(self):
        res = F.list_dir('artifacts')
        if not res['ok']:
            self.skipTest('artifacts 不在本机')
        flags = [e['is_dir'] for e in res['entries']]
        if True in flags and False in flags:
            first_file = flags.index(False)
            self.assertNotIn(True, flags[first_file:],
                             '目录应排在文件之前')


class TestPreview(unittest.TestCase):

    def test_text_file_previewed(self):
        res = F.read_file('raw', 'movies.dat')
        if not res.get('ok'):
            self.skipTest('原始数据不在本机')
        self.assertTrue(res['is_text'])
        self.assertIsNotNone(res['content'])
        self.assertIn('::', res['content'], 'MovieLens 用 :: 分隔')

    def test_large_file_not_returned(self):
        """超过上限的文件只给元信息，不回传内容。"""
        res = F.read_file('raw', 'ratings.dat')
        if not res.get('ok'):
            self.skipTest('原始数据不在本机')
        if res['size'] <= F.PREVIEW_MAX_BYTES:
            self.skipTest('该文件未超过预览上限')
        self.assertIsNone(res['content'])
        self.assertIn('超过预览上限', res['note'])

    def test_binary_not_previewed(self):
        """非文本后缀不返回内容。"""
        # 造一个临时的假二进制文件名测试判定逻辑即可（不落盘）
        self.assertFalse(F._is_text('model.pkl'))
        self.assertFalse(F._is_text('graph.dat.gz'))
        self.assertTrue(F._is_text('notes.md'))
        self.assertTrue(F._is_text('data.json'))


if __name__ == '__main__':
    unittest.main()
