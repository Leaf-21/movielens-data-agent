# -*- coding: utf-8 -*-
"""图谱前置检查（asset/graph_state）测试。

覆盖两种登记来源：
  · agent/artifacts/knowledge_graph/status.json（原约定，status=SUCCESS）
  · data/graphs/<version>/manifest.json（成员A 真实产物，status=PUBLISHED）

以及六项检查的每一条失败路径。全部用临时目录 + 临时 analysis.json，
不读写仓库里的真实图谱，也不访问网络。
"""

import json
import os
import shutil
import sys
import unittest
import uuid

import _paths  # noqa: F401

_SRC = _paths.AGENT_SRC
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import config        # noqa: E402
import graph_state   # noqa: E402
from errors import (GRAPH_NOT_READY, UPSTREAM_ARTIFACT_MISSING,  # noqa: E402
                    VERSION_MISMATCH)

_TMP_ROOT = os.path.join(_paths.REPO_DIR, 'agent', 'runtime', 'tmp-graph-state')

_T1_EPOCH = 974862386      # rules.json 的 T1，2000-11-22
_T2_EPOCH = 976422054      # rules.json 的 T2，2000-12-10


def _mkdtemp():
    """沙箱内 tempfile.mkdtemp 的 0700 目录不可遍历，这里自建普通目录。"""
    os.makedirs(_TMP_ROOT, exist_ok=True)
    p = os.path.join(_TMP_ROOT, 'case-' + uuid.uuid4().hex[:12])
    os.makedirs(p)
    return p


def _write_json(path, obj):
    d = os.path.dirname(path)
    if d and not os.path.isdir(d):
        os.makedirs(d)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


def _manifest(version='v1', status='PUBLISHED', passed=True, t1=_T1_EPOCH,
              entities=None, relations=None):
    return {
        'graph_version': version,
        'schema_version': 'graph-schema-v1',
        'kind': 'knowledge_graph',
        'status': status,
        'dataset_version': 'movielens-1m-v2-clean-v1',
        'rule_version': 'rule-v2',
        'T1': '2000-11-22',
        'T2': '2000-12-10',
        'T1_epoch': t1,
        'T2_epoch': _T2_EPOCH,
        'entity_counts': entities if entities is not None else {
            'user': 6025, 'movie': 3883, 'genre': 18},
        'relationship_counts': relations if relations is not None else {
            'rated': 698039, 'has_genre': 6408},
        'validation': {'passed': passed, 'checks': [
            {'name': 'pk_uniqueness', 'passed': True},
            {'name': 'rated_endpoints', 'passed': passed},
        ]},
        'coverage': {'user_coverage_of_users_dat': 0.997517},
        'anomaly_count': 2374,
        'code_version': 'e65c790',
        'build_time': '2026-12-01T06:00:00Z',
    }


class _Base(unittest.TestCase):
    """把 config 指向临时仓库根，每个用例独立。"""

    def setUp(self):
        self.base = _mkdtemp()
        self._old_env = {k: os.environ.get(k) for k in
                         ('ML_ANALYSIS_BASE', 'ML_ANALYSIS_CONFIG', 'ML_RULES')}
        self._old_versions_path = config.VERSIONS_PATH
        config._ANALYSIS_CACHE = None
        config._VERSIONS_CACHE = None
        config._RULES_CACHE = None
        os.environ['ML_ANALYSIS_BASE'] = self.base
        self._write_analysis()

    def tearDown(self):
        config._ANALYSIS_CACHE = None
        config._VERSIONS_CACHE = None
        config._RULES_CACHE = None
        config.VERSIONS_PATH = self._old_versions_path
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.base, ignore_errors=True)

    def _write_analysis(self, graph_version='v1',
                        status_file='agent/artifacts/knowledge_graph/status.json'):
        cfg = {
            'analysis_version': 'test-analysis',
            'input': {'data_version': 'movielens-1m-v2-clean-v1',
                      'clean_dir': 'hadoop/output/clean'},
            'graph': {
                'graph_version': graph_version,
                'schema_version': 'graph-schema-v1',
                'graphs_dir': 'data/graphs',
                'status_file': status_file,
                'projection': {'kind': 'movie-co-rating',
                               'default_params': {'min_shared_users': 3,
                                                  'min_rating': 4}},
            },
            'algorithms': {},
            'allowed_parameters': {},
            'artifacts': {},
        }
        p = os.path.join(self.base, 'analysis.json')
        _write_json(p, cfg)
        os.environ['ML_ANALYSIS_CONFIG'] = p

    def _write_manifest(self, version, **kw):
        p = os.path.join(self.base, 'data', 'graphs', version, 'manifest.json')
        _write_json(p, _manifest(version=version, **kw))
        return p

    def _write_status(self, **overrides):
        doc = {
            'graph_version': 'v1',
            'schema_version': 'kg-schema-v1',
            'status': 'SUCCESS',
            'validation': {'passed': True, 'checks': []},
            'entity_counts': {'user': 6025, 'movie': 3883, 'genre': 18},
            'relationship_counts': {'rated': 698039, 'has_genre': 6408},
            'train_cutoff': '2000-11-22',
            'built_at': '2026-12-01T06:00:00Z',
            'code_version': 'e65c790',
        }
        doc.update(overrides)
        p = os.path.join(self.base, graph_state.STATUS_FILE_DEFAULT)
        _write_json(p, doc)
        return p


class TestManifestSource(_Base):

    def _write_analysis(self, graph_version='v1', status_file=''):
        # 测 manifest 回落：不能显式指定 status_file，否则 read_status 只认那份文件。
        super(TestManifestSource, self)._write_analysis(
            graph_version=graph_version, status_file=status_file)

    def test_manifest_published_is_ready(self):
        self._write_manifest('v1')
        st = graph_state.check(acfg=config.load_analysis())
        self.assertEqual(st['graph_version'], 'v1')
        self.assertEqual(st['status'], 'PUBLISHED')
        self.assertEqual(st['__source__'], 'manifest')
        # manifest 没有 train_cutoff，由 T1_epoch 换算得到
        self.assertEqual(st['train_cutoff'], '2000-11-22')
        self.assertEqual(st['entity_counts']['movie'], 3883)

    def test_manifest_success_status_also_ready(self):
        self._write_manifest('v1', status='SUCCESS')
        self.assertEqual(graph_state.check()['status'], 'SUCCESS')

    def test_manifest_without_validation_block_rejected(self):
        p = os.path.join(self.base, 'data', 'graphs', 'v1', 'manifest.json')
        m = _manifest('v1')
        del m['validation']
        _write_json(p, m)
        with self.assertRaises(graph_state.GraphNotReady) as ctx:
            graph_state.check()
        self.assertEqual(ctx.exception.code, GRAPH_NOT_READY)
        self.assertIn('validation', ctx.exception.message)

    def test_manifest_validation_failed_rejected(self):
        self._write_manifest('v1', passed=False)
        with self.assertRaises(graph_state.GraphNotReady) as ctx:
            graph_state.check()
        self.assertEqual(ctx.exception.code, GRAPH_NOT_READY)
        self.assertEqual(ctx.exception.details['n_failed'], 1)

    def test_manifest_building_rejected(self):
        self._write_manifest('v1', status='BUILDING')
        with self.assertRaises(graph_state.GraphNotReady) as ctx:
            graph_state.check()
        self.assertEqual(ctx.exception.code, GRAPH_NOT_READY)
        self.assertIn('BUILDING', ctx.exception.message)

    def test_manifest_empty_counts_rejected(self):
        self._write_manifest('v1', entities={}, relations={})
        with self.assertRaises(graph_state.GraphNotReady) as ctx:
            graph_state.check()
        self.assertEqual(ctx.exception.code, UPSTREAM_ARTIFACT_MISSING)

    def test_manifest_train_cutoff_mismatch_rejected(self):
        self._write_manifest('v1', t1=_T2_EPOCH)
        with self.assertRaises(graph_state.GraphNotReady) as ctx:
            graph_state.check()
        self.assertEqual(ctx.exception.code, VERSION_MISMATCH)
        self.assertIn('训练截止时间', ctx.exception.message)

    def test_requested_version_mismatch(self):
        self._write_manifest('v2')
        with self.assertRaises(graph_state.GraphNotReady) as ctx:
            graph_state.check(requested_version='v3')
        self.assertEqual(ctx.exception.code, VERSION_MISMATCH)

    def test_requested_version_match_ok(self):
        self._write_manifest('v2')
        self.assertEqual(graph_state.check(requested_version='v2')['graph_version'], 'v2')

    def test_latest_registry_wins_when_other_artifact_exists(self):
        """versions.json 登记了更新的版本且该版本工件存在 -> 未显式请求时拒绝混用。"""
        self._write_manifest('v1')
        self._write_manifest('v2')
        reg = {'graph_versions': {'_latest': 'v2', 'v1': {}, 'v2': {}}}
        reg_path = os.path.join(self.base, 'versions.json')
        _write_json(reg_path, reg)
        config.VERSIONS_PATH = reg_path
        config._VERSIONS_CACHE = None
        with self.assertRaises(graph_state.GraphNotReady) as ctx:
            graph_state.check()
        self.assertEqual(ctx.exception.code, VERSION_MISMATCH)
        self.assertIn('v2', ctx.exception.details['latest'])

    def test_placeholder_registered_version_is_tolerated(self):
        """analysis.json 里还是占位版本（无对应工件）时，以产物为准不误报。"""
        self._write_analysis(graph_version='graph-v1')
        self._write_manifest('v9')
        self.assertEqual(graph_state.check()['graph_version'], 'v9')

    def test_no_source_at_all(self):
        with self.assertRaises(graph_state.GraphNotReady) as ctx:
            graph_state.check()
        self.assertEqual(ctx.exception.code, GRAPH_NOT_READY)
        self.assertIn('data', ctx.exception.details['graphs_dir'])

    def test_graph_version_helper_prefers_source(self):
        self._write_manifest('v1')
        self.assertEqual(graph_state.graph_version(), 'v1')


class TestStatusFileSource(_Base):

    def test_status_file_success_is_ready(self):
        self._write_status()
        st = graph_state.check()
        self.assertEqual(st['__source__'], 'status')
        self.assertEqual(st['train_cutoff'], '2000-11-22')

    def test_status_file_takes_precedence_over_manifest(self):
        self._write_status(graph_version='v1')
        self._write_manifest('v1')
        self.assertEqual(graph_state.check()['__source__'], 'status')

    def test_status_file_unparseable(self):
        p = os.path.join(self.base, graph_state.STATUS_FILE_DEFAULT)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'w', encoding='utf-8') as f:
            f.write('{not json')
        with self.assertRaises(graph_state.GraphNotReady) as ctx:
            graph_state.check()
        self.assertEqual(ctx.exception.code, GRAPH_NOT_READY)
        self.assertIn('无法解析', ctx.exception.message)

    def test_status_file_failed_status(self):
        self._write_status(status='FAILED')
        with self.assertRaises(graph_state.GraphNotReady) as ctx:
            graph_state.check()
        self.assertIn('FAILED', ctx.exception.message)

    def test_status_file_train_cutoff_mismatch(self):
        self._write_status(train_cutoff='2000-12-10')
        with self.assertRaises(graph_state.GraphNotReady) as ctx:
            graph_state.check()
        self.assertEqual(ctx.exception.code, VERSION_MISMATCH)

    def test_error_objects_have_contract_fields(self):
        with self.assertRaises(graph_state.GraphNotReady) as ctx:
            graph_state.check()
        err = ctx.exception.to_error_dict()
        self.assertEqual(set(err), {'code', 'message', 'stage', 'details'})
        self.assertEqual(err['stage'], 'GRAPH_CHECK')


if __name__ == '__main__':
    unittest.main()
