#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
D1 mock 业务工具（成员C，仅用于 Harness / PTC 骨架验证）

⚠ 明确标注：本模块输出为 mock 数据，只能用于验证调用次数、轨迹、Token 记录和
TypeScript 执行链路，严禁写入 E1-E8 正式实验结果或冒充真实算法结果。

真实接入时由成员A/B的单类型工具替换 handlers；注册表/schema/接口不变。
"""

import copy
import json
import os


def write_json(path, obj):
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write('\n')


class MockToolSet(object):
    """两个单类型工具的 mock 处理器集合（可注入失败类型）。"""

    def __init__(self, base_dir=None, fail_genres=None):
        self.base_dir = base_dir
        self.fail_genres = set(fail_genres or ())
        self.calls = []

    def _handler(self, tool_name):
        direction = 'pca' if tool_name == 'evaluate_pca_for_genre' else 'kmeans'

        def handle(payload):
            self.calls.append(copy.deepcopy(payload))
            genre = payload.get('genre')
            run_id = payload.get('experiment_run_id')
            output_uri = payload.get('output_uri')
            tool_version = 'mock-%s-v0' % direction
            if genre in self.fail_genres:
                err = {
                    'status': 'DATA_UNAVAILABLE',
                    'tool_name': tool_name,
                    'genre': genre,
                    'experiment_run_id': run_id,
                    'data_version': payload.get('data_version'),
                    'profile_version': payload.get('profile_version'),
                    'split_id': payload.get('split_id'),
                    'tool_version': tool_version,
                    'summary': {},
                    'report_uri': output_uri + '/report.json',
                    'detail_uri': output_uri + '/detail.json',
                    'metrics': {},
                    'error': {
                        'code': 'DATA_UNAVAILABLE',
                        'message': 'mock 注入失败（仅用于 Harness 异常分支测试）',
                        'details': {'genre': genre, 'mock': True},
                    },
                    'warnings': [],
                }
                return err

            report_uri = output_uri + '/report.json'
            detail_uri = output_uri + '/detail.json'
            if direction == 'pca':
                summary = {
                    'mock': True,
                    'fit_user_count': 10,
                    'validation_user_count': 5,
                    'test_user_count': 5,
                    'selected_dimension': 6,
                    'acceptance_status': 'PASS',
                }
                detail = {'mock': True, 'genre': genre, 'test_users': []}
            else:
                summary = {
                    'mock': True,
                    'fit_user_count': 10,
                    'validation_user_count': 5,
                    'test_user_count': 5,
                    'selected_k': 3,
                    'validation_silhouette': 0.5,
                    'test_silhouette': 0.4,
                    'test_mean_squared_centroid_distance': 0.1,
                    'needs_review_count': 0,
                    'audit_user_count': 5,
                    'worst_audit_user_id': 1,
                    'worst_audit_user_silhouette': 0.2,
                }
                detail = {'mock': True, 'genre': genre, 'test_users': []}
            if self.base_dir:
                write_json(os.path.join(self.base_dir, output_uri, 'report.json'), {
                    'mock': True,
                    'tool_name': tool_name,
                    'genre': genre,
                    'experiment_run_id': run_id,
                    'report_uri': report_uri,
                    'detail_uri': detail_uri,
                    'summary': summary,
                })
                write_json(os.path.join(self.base_dir, output_uri, 'detail.json'),
                           detail)
            return {
                'status': 'SUCCESS',
                'tool_name': tool_name,
                'genre': genre,
                'experiment_run_id': run_id,
                'data_version': payload.get('data_version'),
                'profile_version': payload.get('profile_version'),
                'split_id': payload.get('split_id'),
                'tool_version': tool_version,
                'summary': summary,
                'report_uri': report_uri,
                'detail_uri': detail_uri,
                'metrics': {'mock': True},
                'error': None,
                'warnings': ['MOCK 工具结果：仅用于 Harness 骨架验证，不是正式实验数据'],
            }
        return handle

    def handlers(self):
        return {
            'evaluate_pca_for_genre': self._handler('evaluate_pca_for_genre'),
            'evaluate_kmeans_for_genre': self._handler(
                'evaluate_kmeans_for_genre'),
        }


def build_mock_handlers(base_dir=None, fail_genres=None):
    return MockToolSet(base_dir=base_dir, fail_genres=fail_genres).handlers()
