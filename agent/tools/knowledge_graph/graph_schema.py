#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""知识图谱 schema 工具（I3-02，成员A）。

用途
----
- ``--emit-schema``：生成 schema + 字段字典 + 词表快照（I3-02 交付物，
  可直接贴进设计文档或作为 B/C 的评审输入）；
- ``--validate-request``：校验一份 build 请求，返回规范化后的请求与阻塞项，
  **不构图**（供评审与 CI 快速检查）。

单独运行::

    python3 agent/tools/knowledge_graph/graph_schema.py --emit-schema \\
        --output reports/iteration3/graph-schema-v1.json
"""

import os
import sys

# `-I` 隔离模式下 sys.path 不含脚本目录，先把本目录补回来才能 import kg_common
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kg_common                                        # noqa: F401,E402  (入径)
from knowledge_graph import schema                     # noqa: E402
from knowledge_graph.errors import (GraphError, INVALID_REQUEST,  # noqa: E402
                                    UPSTREAM_ARTIFACT_MISSING,
                                    TIME_BOUNDARY_INVALID)

TASK_TYPE = 'graph_schema'


def build_schema_document(rules, versions):
    genres = schema.valid_genres(rules)
    return {
        'schema_version': schema.GRAPH_SCHEMA_VERSION,
        'module_version': __import__('knowledge_graph').GRAPH_MODULE_VERSION,
        'node_types': list(schema.NODE_TYPES),
        'relation_types': list(schema.RELATION_TYPES),
        'relation_endpoints': schema.RELATION_ENDPOINTS,
        'relation_direction': schema.RELATION_DIRECTION,
        'node_fields': list(schema.NODE_COMMON_FIELDS),
        'edge_fields': list(schema.EDGE_FIELDS),
        'attribute_fields': {k: list(v)
                             for k, v in schema.NODE_ATTRIBUTE_FIELDS.items()},
        'field_dictionary': schema.field_dictionary(),
        'genres': {
            'count': len(genres),
            'valid': genres,
            'source': 'hadoop/config/rules.json#genres.valid',
            '_note': "以名称作 Genre 主键；注意 Children's 带撇号",
        },
        'alias': {'BELONGS_TO': 'HAS_GENRE', '_note': '作业七旧称，仅作别名，不写入图谱'},
        'created_by_values': list(schema.CREATED_BY_VALUES),
        'rating_domain': [schema.RATING_MIN, schema.RATING_MAX],
        'train_cutoff_epoch': int(rules['time']['T1_epoch']),
        'dataset_version': rules['output_version'],
        'rule_version': rules['rule_version'],
        'registered_profile_versions': sorted(
            (versions.get('profile_versions') or {}).keys()),
        'registered_analysis_results': sorted(
            (versions.get('analysis_result_versions') or {}).keys()),
        'registered_graph_versions': sorted(
            k for k in (versions.get('graph_versions') or {}) if not k.startswith('_')),
        'notes': list(schema.SCHEMA_NOTES),
    }


def validate_build_request(req, rules, versions):
    """返回 (normalized_request, blocking[, warnings])。

    只做**请求级**校验：必填项、版本登记、T1/T2 与时窗一致性；
    数据文件存在性 / 行数 / sha256 归 ``graph_build`` 的 I3-01 阶段。
    """
    blocking = []
    warnings = []
    req = dict(req or {})

    for k in ('task_id', 'data_version', 'profile_version'):
        if not req.get(k):
            blocking.append({'code': INVALID_REQUEST, 'message': '缺少必填字段 %s' % k})

    if req.get('data_version') and req['data_version'] != rules['output_version']:
        blocking.append({'code': 'VERSION_MISMATCH',
                         'message': '请求数据版本(%s) 与 rules.json output_version(%s) 不一致'
                                    % (req['data_version'], rules['output_version'])})

    prof = (versions.get('profile_versions') or {}).get(req.get('profile_version') or '')
    if req.get('profile_version') and prof is None:
        blocking.append({'code': UPSTREAM_ARTIFACT_MISSING,
                         'message': 'profile_version %r 未在 versions.json 登记'
                                    % req['profile_version']})

    t1 = int(rules['time']['T1_epoch'])
    t2 = int(rules['time']['T2_epoch'])
    if 'T1_epoch' in req and int(req['T1_epoch']) != t1:
        blocking.append({'code': TIME_BOUNDARY_INVALID,
                         'message': '请求 T1_epoch(%s) 与 rules.json(%s) 不一致'
                                    % (req['T1_epoch'], t1)})
    if 'T2_epoch' in req and int(req['T2_epoch']) != t2:
        blocking.append({'code': TIME_BOUNDARY_INVALID,
                         'message': '请求 T2_epoch(%s) 与 rules.json(%s) 不一致'
                                    % (req['T2_epoch'], t2)})

    for k in ('classifier_model', 'user_group'):
        if not req.get(k):
            warnings.append({
                'field': k,
                'message': ('versions.json 尚未登记独立版本号；本次请求未提供，'
                            'manifest 将如实记为 null（不阻断构图）。'
                            '推荐侧若需要 user_group，会退化为 profile-v1 的聚类指派并在 '
                            'limitations 中声明。'),
            })

    normalized = {
        'task_id': req.get('task_id'),
        'task_type': req.get('task_type', 'knowledge_graph'),
        'data_version': req.get('data_version') or rules['output_version'],
        'profile_version': req.get('profile_version'),
        'user_group': req.get('user_group'),
        'classifier_model': req.get('classifier_model'),
        'T1_epoch': t1,
        'T2_epoch': t2,
        'train_cutoff': t1,
        'graph_version': req.get('graph_version'),
        'user_sample': req.get('user_sample'),
        'dry_run': bool(req.get('dry_run')),
    }
    return normalized, blocking, warnings


def main(args, req):
    rules = kg_common.load_rules()
    versions = kg_common.load_versions()
    out = kg_common.envelope(TASK_TYPE)
    payload = {}
    if args.request:
        normalized, blocking, warnings = validate_build_request(req, rules, versions)
        payload['normalized_request'] = normalized
        payload['blocking'] = blocking
        payload['warnings'] = warnings
        if blocking:
            raise GraphError(blocking[0]['code'], blocking[0]['message'],
                             {'blocking': blocking})
    doc = build_schema_document(rules, versions)
    payload['schema'] = doc
    out['result'] = payload
    return out


if __name__ == '__main__':
    sys.exit(kg_common.run_tool(main, TASK_TYPE,
                                description='迭代三知识图谱 schema 工具（I3-02）'))
