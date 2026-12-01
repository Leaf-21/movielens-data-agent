#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""迭代二产物侧车（成员A，推荐侧使用）。

为什么单独一个模块
------------------
设计文档 §6.5 选择"迭代二结果不入图"：图谱只放原始事实（``created_by`` 全为
``source_data``）。但 Wide & Deep 需要 ``user_group`` 稀疏特征、两个算法都需要
画像偏好向量。因此这些派生数据在**运行期**从已登记的产物里读取，与图谱版本
解耦：重跑聚类不会改变 ``graph_version``，只需重新登记 ``analysis_result_versions``。

数据来源（全部已入库）
----------------------
- ``agent/artifacts/profiles/profile-v1.jsonl``  : 27 维画像（含状态与向量）
- ``agent/artifacts/profiles/profile-v1.meta.json``: scaler / T1 / 特征顺序
- ``agent/artifacts/clustering/clusters-kmeans-v1.json`` : user_id -> cluster_id
- ``versions.json`` 的 ``analysis_result_versions`` 提供产物路径与版本号

缺失或不一致时抛 ``UPSTREAM_ARTIFACT_MISSING`` / ``VERSION_MISMATCH``，
**绝不**用随机值或均值顶替（否则推荐结果不可解释）。
"""

import io
import json
import os

from .errors import UPSTREAM_ARTIFACT_MISSING, VERSION_MISMATCH, GraphError


def _read_json(path):
    with open(path, 'r', encoding='utf-8') as f:
        return json.load(f)


def resolve_artifact(repo_dir, versions_cfg, key='iter2-analysis-v1/clustering'):
    seg = (versions_cfg.get('analysis_result_versions') or {}).get(key)
    if not seg:
        raise GraphError(UPSTREAM_ARTIFACT_MISSING,
                         'versions.json 未登记迭代二分析结果 %r' % key,
                         {'registered': sorted((versions_cfg.get(
                             'analysis_result_versions') or {}).keys())})
    return seg


class Iter2Sidecar(object):
    """画像 + 群体标签的只读侧车。惰性加载，一次构建多次复用。"""

    def __init__(self, repo_dir, versions_cfg, profile_version=None,
                 cluster_key='iter2-analysis-v1/clustering',
                 kmeans_artifact=None):
        self.repo_dir = repo_dir
        self.versions_cfg = versions_cfg
        profs = versions_cfg.get('profile_versions') or {}
        if profile_version is None:
            profile_version = next(iter(profs), None)
        self.profile_version = profile_version
        prof = profs.get(profile_version or '')
        if not prof:
            raise GraphError(UPSTREAM_ARTIFACT_MISSING,
                             'versions.json 未登记画像版本 %r' % profile_version)
        self.profile_artifact = os.path.join(repo_dir, *prof['artifact'].split('/'))
        self.profile_meta_path = os.path.join(repo_dir, *prof['meta'].split('/'))
        if not os.path.exists(self.profile_artifact):
            raise GraphError(UPSTREAM_ARTIFACT_MISSING,
                             '画像产物不存在: %s' % self.profile_artifact)
        self.meta = _read_json(self.profile_meta_path)
        self.feature_names = list(self.meta['feature_names'])
        self.scaler = self.meta.get('scaler') or {}

        seg = resolve_artifact(repo_dir, versions_cfg, cluster_key)
        k = ((seg.get('tools') or {}).get('clustering_kmeans') or {})
        art = kmeans_artifact or k.get('artifact')
        if not art:
            raise GraphError(UPSTREAM_ARTIFACT_MISSING,
                             '聚类结果未登记 kmeans.artifact')
        self.cluster_artifact = os.path.join(repo_dir, *art.split('/'))
        if not os.path.exists(self.cluster_artifact):
            raise GraphError(UPSTREAM_ARTIFACT_MISSING,
                             '聚类结果产物不存在: %s' % self.cluster_artifact)
        self.cluster_version = k.get('result_version')

        self._users = None
        self._clusters = None

    # -- 加载 --------------------------------------------------------------
    def _ensure(self):
        if self._users is not None:
            return
        users = {}
        with io.open(self.profile_artifact, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                users[int(rec['user_id'])] = rec
        self._users = users

        cl = _read_json(self.cluster_artifact)
        if list(cl.get('feature_names') or []) != self.feature_names:
            raise GraphError(VERSION_MISMATCH,
                             '聚类结果的 feature_names 与画像 meta 不一致（版本混用）',
                             {'cluster_artifact': self.cluster_artifact,
                              'profile_meta': self.profile_meta_path})
        if cl.get('T1') != self.meta.get('T1'):
            raise GraphError(VERSION_MISMATCH,
                             '聚类结果 T1(%s) 与画像 T1(%s) 不一致'
                             % (cl.get('T1'), self.meta.get('T1')))
        self._clusters = {int(a['user_id']): a for a in cl.get('assignments', [])}

    # -- 接口 --------------------------------------------------------------
    def profile_of(self, user_id):
        """返回画像记录；无训练期历史返回 None（不是错误）。"""
        self._ensure()
        return self._users.get(int(user_id))

    def vector_of(self, user_id):
        rec = self.profile_of(user_id)
        if not rec or not rec.get('vector'):
            return None
        return list(rec['vector'])

    def features_of(self, user_id):
        rec = self.profile_of(user_id)
        return dict(rec['features']) if rec and rec.get('features') else None

    def status_of(self, user_id):
        rec = self.profile_of(user_id)
        return rec.get('status') if rec else 'NO_TRAIN_HISTORY'

    def user_group(self, user_id):
        """群体标签：优先用已登记的 user_group 版本，否则退化为 K-Means 指派。

        返回 (group_label, source)。``source`` 会写进推荐结果的 limitations，
        避免把"迭代二聚类指派"伪装成"正式 user_group 版本"。
        """
        self._ensure()
        a = self._clusters.get(int(user_id))
        if not a or a.get('cluster_id') is None:
            return 'UNASSIGNED', 'kmeans_fallback(%s)' % self.cluster_version
        return 'g%d' % int(a['cluster_id']), 'kmeans_fallback(%s)' % self.cluster_version

    def cluster_id(self, user_id):
        self._ensure()
        a = self._clusters.get(int(user_id))
        return None if not a else a.get('cluster_id')

    def dimensionality_reduction(self):
        return (self.versions_cfg.get('analysis_result_versions') or {})

    def describe(self):
        return {
            'profile_version': self.profile_version,
            'profile_artifact': self.profile_artifact,
            'cluster_version': self.cluster_version,
            'cluster_artifact': self.cluster_artifact,
            'feature_names': self.feature_names,
            'T1': self.meta.get('T1'),
            'T1_epoch': self.meta.get('T1_epoch'),
            'min_train_ratings': self.meta.get('min_train_ratings'),
            'n_profile_ok': self.meta.get('n_profile_ok'),
            'global_train_mean_rating': self.meta.get('global_train_mean_rating'),
        }
