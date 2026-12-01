#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""知识图谱构建工具（I3-01 / I3-03 / I3-03b / I3-03c，成员A）。

请求（接口规范 §3.1，本工具只依赖其中与图有关的字段）::

    {
      "task_id": "kg-20261201-001",
      "task_type": "knowledge_graph",
      "data_version": "movielens-1m-v2-clean-v1",
      "profile_version": "profile-v1",
      "user_group": null,
      "classifier_model": null,
      "graph_version": null,          // 为空则自动生成 YYYYMMDD_NNN
      "user_sample": null,            // 整数 = mini 开发图
      "dry_run": false
    }

输出信封（接口规范 §3.2）::

    {
      "task_id": ..., "status": "SUCCESS", "task_type": "knowledge_graph",
      "graph_version": "20261201_001",
      "result": {
        "manifest": {...},            // 完整 manifest（含 validation/anomalies/coverage）
        "entity_counts": {...}, "relationship_counts": {...},
        "validation": {...}, "coverage": {...}, "anomalies": {...},
        "inventory": {...}
      },
      "error": null
    }

命令行::

    python3 agent/tools/knowledge_graph/graph_build.py \\
        --request req.json --output out.json
    python3 agent/tools/knowledge_graph/graph_build.py --dry-run        # 只需 --data-dir
    python3 agent/tools/knowledge_graph/graph_build.py --user-sample 300 \\
        --graph-version mini-001
"""

import json
import os
import sys

# `-I` 隔离模式下 sys.path 不含脚本目录，先把本目录补回来才能 import kg_common
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kg_common                                        # noqa: E402
from knowledge_graph import builder, store             # noqa: E402
from knowledge_graph.errors import (GraphError, INVALID_REQUEST,  # noqa: E402
                                    UPSTREAM_ARTIFACT_MISSING,
                                    VERSION_MISMATCH)

TASK_TYPE = 'knowledge_graph'


def _validate_request(req, rules, versions):
    """请求 → (参数 dict)。任何不一致都以登记错误码失败，不做"猜测修正"。"""
    req = dict(req or {})
    data_version = req.get('data_version') or rules['output_version']
    if data_version != rules['output_version']:
        raise GraphError(VERSION_MISMATCH,
                         '请求 data_version(%s) 与 rules.json output_version(%s) 不一致'
                         % (data_version, rules['output_version']),
                         {'requested': data_version,
                          'registered': rules['output_version']},
                         stage='PARSE_REQUEST')

    profs = versions.get('profile_versions') or {}
    profile_version = req.get('profile_version')
    if not profile_version and profs:
        profile_version = next(iter(profs))
    if profile_version not in profs:
        raise GraphError(UPSTREAM_ARTIFACT_MISSING,
                         'profile_version %r 未在 versions.json 登记' % profile_version,
                         {'registered': sorted(profs)}, stage='INPUT_CHECK')

    users = int(rules['id_domains']['users']['max'])
    user_sample = req.get('user_sample')
    if user_sample is not None:
        try:
            user_sample = int(user_sample)
        except (TypeError, ValueError):
            raise GraphError(INVALID_PARAMETER, 'user_sample 必须是正整数或 null')
        if user_sample <= 0 or user_sample > users:
            raise GraphError(INVALID_PARAMETER,
                             'user_sample 必须在 1..%d 之间' % users)

    return {
        'task_id': req.get('task_id'),
        'data_version': data_version,
        'profile_version': profile_version,
        'cluster_version': req.get('user_group'),
        'classifier_model': req.get('classifier_model'),
        'user_group': req.get('user_group'),
        'graph_version': req.get('graph_version'),
        'user_sample': user_sample,
        'sample_seed': int(req.get('sample_seed', 42)),
        'dry_run': bool(req.get('dry_run')),
    }


def main(args, req):
    rules = kg_common.load_rules()
    versions = kg_common.load_versions()
    p = _validate_request(req, rules, versions)
    if args.graph_version:
        p['graph_version'] = args.graph_version
    if not req.get('user_sample') and args.request is None:
        p['user_sample'] = None

    cdir = args.data_dir or kg_common.clean_dir()
    profile_meta = None
    prof = (versions.get('profile_versions') or {}).get(p['profile_version']) or {}
    if prof.get('meta'):
        mp = os.path.join(kg_common.REPO_DIR, *prof['meta'].split('/'))
        if os.path.exists(mp):
            with open(mp, 'r', encoding='utf-8') as f:
                profile_meta = json.load(f)

    logs = []
    manifest = builder.build_graph(
        repo_dir=kg_common.REPO_DIR,
        clean_dir=cdir,
        rules_cfg=rules,
        versions_cfg=versions,
        profile_version=p['profile_version'],
        cluster_version=p['cluster_version'],
        classifier_model=p['classifier_model'],
        user_group=p['user_group'],
        profile_meta=profile_meta,
        user_sample=p['user_sample'],
        sample_seed=p['sample_seed'],
        graph_version=p['graph_version'],
        publish=not p['dry_run'],
        versions_path=kg_common.VERSIONS_PATH if not p['dry_run'] else None,
        min_train_ratings=int(versions.get('profile_versions', {})
                              .get(p['profile_version'], {})
                              .get('min_train_ratings', 10) or 10),
        progress=logs.append,
    )

    out = kg_common.envelope(TASK_TYPE, graph_version=manifest.get('graph_version'),
                            algorithm=None)
    out['status'] = 'SUCCESS'
    out['parameters'] = {'data_version': p['data_version'],
                         'profile_version': p['profile_version'],
                         'user_sample': p['user_sample'],
                         'dry_run': p['dry_run'],
                         'data_dir': cdir}
    out['result'] = {
        'manifest': manifest,
        'entity_counts': manifest['entity_counts'],
        'relationship_counts': manifest['relationship_counts'],
        'validation': manifest['validation'],
        'coverage': manifest['coverage'],
        'anomalies': manifest['anomalies'],
        'inventory': manifest['inventory'],
        'limitations': manifest['limitations'],
        'log': logs,
    }
    return out


if __name__ == '__main__':
    sys.exit(kg_common.run_tool(main, TASK_TYPE,
                                description='迭代三知识图谱构建（成员A）'))
