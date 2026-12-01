#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""已加载图谱上的查询与证据构造（成员A，I3-03 图查询接口）。

`GraphView` 是对一份已发布图谱的**只读**索引，推荐工具（W&D / KGAT）与
B/C 的图挖掘/链接分析都通过它取子图、取邻居、构造 evidence，避免各自
重复实现反查逻辑（也避免各自对 schema 产生不同理解）。

设计要点
--------
- 索引在构造时一次性建好（节点表、邻接表、Genre→Movie 倒排），
  之后所有查询 O(度数) 或 O(1)，不做全量扫描；
- 所有查询都返回**真实记录**（`source_record_id` 可回查原文件行号），
  `evidence` 结构严格按 ``迭代三接口规范 §4``：
  ``evidence_type / source_node / relation / target_node / source_record``
  （另附 ``weight`` 供排序，属扩展字段，不替代五个必填字段）；
- 找不到目标实体一律抛 ``UNKNOWN_USER`` / ``UNKNOWN_MOVIE``，
  绝不返回空列表冒充成功（课程硬性要求：不得编造结果）。
"""

import collections

from . import schema
from .errors import (GraphError, UNKNOWN_USER, UNKNOWN_MOVIE,
                     INSUFFICIENT_HISTORY)

EVIDENCE_REQUIRED = ('evidence_type', 'source_node', 'relation',
                     'target_node', 'source_record')


class GraphView(object):
    """已发布图谱的只读索引。"""

    def __init__(self, graph):
        self.graph_version = graph['graph_version']
        self.manifest = graph['manifest']
        self.nodes = graph['nodes']
        self.edges = graph['edges']

        self.node_by_id = {}
        self.user_by_key = {}
        self.movie_by_key = {}
        self.genre_by_key = {}
        for n in self.nodes:
            self.node_by_id[n['node_id']] = n
            if n['node_type'] == 'User':
                self.user_by_key[int(n['key'])] = n
            elif n['node_type'] == 'Movie':
                self.movie_by_key[int(n['key'])] = n
            elif n['node_type'] == 'Genre':
                self.genre_by_key[n['key']] = n

        # User -> [(Movie节点, 边)]，Movie -> [(User节点, 边)]
        self.user_rated = collections.defaultdict(list)
        self.movie_rated = collections.defaultdict(list)
        # Movie -> [Genre节点]，Genre -> [Movie节点]
        self.movie_genres = collections.defaultdict(list)
        self.genre_movies = collections.defaultdict(list)
        for e in self.edges:
            if e['relation'] == 'RATED':
                src = self.node_by_id.get(e['source_node'])
                tgt = self.node_by_id.get(e['target_node'])
                if src is None or tgt is None:
                    continue                      # 校验通过的图不应出现
                self.user_rated[int(src['key'])].append((tgt, e))
                self.movie_rated[int(tgt['key'])].append((src, e))
            elif e['relation'] == 'HAS_GENRE':
                src = self.node_by_id.get(e['source_node'])
                tgt = self.node_by_id.get(e['target_node'])
                if src is None or tgt is None:
                    continue
                self.movie_genres[int(src['key'])].append(tgt)
                self.genre_movies[tgt['key']].append(src)

    # -- 基本查询 ----------------------------------------------------------
    def counts(self):
        return {'entity_counts': self.manifest.get('entity_counts'),
                'relationship_counts': self.manifest.get('relationship_counts')}

    def user(self, user_id):
        u = self.user_by_key.get(int(user_id))
        if u is None:
            raise GraphError(UNKNOWN_USER, '图上不存在用户 %s' % user_id,
                             {'user_id': user_id, 'graph_version': self.graph_version})
        return u

    def movie(self, movie_id):
        m = self.movie_by_key.get(int(movie_id))
        if m is None:
            raise GraphError(UNKNOWN_MOVIE, '图上不存在电影 %s' % movie_id,
                             {'movie_id': movie_id,
                              'graph_version': self.graph_version})
        return m

    def has_user(self, user_id):
        return int(user_id) in self.user_by_key

    def rated_movie_ids(self, user_id):
        return [int(m['key']) for (m, _e) in self.user_rated.get(int(user_id), [])]

    def user_rating_stats(self, user_id):
        """训练期评分条数与均值（用于 INSUFFICIENT_HISTORY 判定）。"""
        rows = self.user_rated.get(int(user_id), [])
        n = len(rows)
        s = sum(e['attributes']['rating'] for (_m, e) in rows)
        return n, (s / float(n) if n else 0.0)

    def high_rated(self, user_id, threshold=4):
        """用户在训练期给出 >= threshold 的 (movie_node, edge) 列表。"""
        return [(m, e) for (m, e) in self.user_rated.get(int(user_id), [])
                if e['attributes']['rating'] >= threshold]

    def genres_of(self, movie_id):
        return [g['key'] for g in self.movie_genres.get(int(movie_id), [])]

    def movies_of_genre(self, genre_name):
        return [int(m['key']) for m in self.genre_movies.get(genre_name, [])]

    def popular_movies(self, top_n=200):
        """按训练期 RATED 入度排序的热门电影（候选集与冷启动兜底）。"""
        ranked = sorted(self.movie_rated.items(), key=lambda kv: -len(kv[1]))
        return [mid for mid, rows in ranked[:top_n] if rows]

    def all_movie_ids(self):
        return sorted(self.movie_by_key)

    def genre_coverage(self):
        out = {}
        for g in sorted(self.genre_by_key):
            out[g] = len(self.genre_movies.get(g, []))
        return out

    # -- 证据构造 ----------------------------------------------------------
    def rated_evidence(self, user_id, movie_id, evidence_type='graph_relation'):
        """单条 RATED 边的证据（若不存在返回 None）。"""
        for (m, e) in self.user_rated.get(int(user_id), []):
            if int(m['key']) == int(movie_id):
                return {
                    'evidence_type': evidence_type,
                    'source_node': e['source_node'],
                    'relation': 'RATED',
                    'target_node': e['target_node'],
                    'source_record': e['source_record_id'],
                    'weight': e['attributes'].get('rating'),
                }
        return None

    def genre_match_evidence(self, user_id, movie_id, threshold=4,
                             max_items=3):
        """W&D 用的证据：目标影片的每个 Genre 回查该用户的高分同类型影片。"""
        out = []
        for g in self.genres_of(movie_id):
            cnt = 0
            for (m, e) in self.user_rated.get(int(user_id), []):
                if cnt >= max_items:
                    break
                if e['attributes']['rating'] < threshold:
                    continue
                if g in self.genres_of(int(m['key'])):
                    out.append({
                        'evidence_type': 'genre_match',
                        'source_node': e['source_node'],
                        'relation': 'RATED',
                        'target_node': e['target_node'],
                        'source_record': e['source_record_id'],
                        'via_genre': g,
                        'weight': e['attributes']['rating'],
                    })
                    cnt += 1
        return out

    def two_hop_paths(self, user_id, movie_id, max_paths=3,
                      threshold=4):
        """KGAT 用的高阶路径证据：
        ``User -RATED-> Movie_i -HAS_GENRE-> Genre <-HAS_GENRE- Movie_j <-RATED- User``
        这里返回"用户高分影片 -> 共享类型 -> 目标影片"的具体三元组链。"""
        target_genres = set(self.genres_of(movie_id))
        if not target_genres:
            return []
        out = []
        for (m, e) in self.user_rated.get(int(user_id), []):
            if len(out) >= max_paths:
                break
            if e['attributes']['rating'] < threshold:
                continue
            shared = target_genres & set(self.genres_of(int(m['key'])))
            if not shared:
                continue
            g = sorted(shared)[0]
            mid = int(m['key'])
            _usr, rated_edge = self._edge(user_id, mid)
            mid_node = schema.movie_node_id(mid)
            g_node = schema.genre_node_id(g)
            tgt_node = schema.movie_node_id(int(movie_id))
            out.append({
                'evidence_type': 'kg_two_hop_path',
                'source_node': rated_edge['source_node'],
                'relation': 'RATED',
                'target_node': rated_edge['target_node'],
                'source_record': rated_edge['source_record_id'],
                'path': [rated_edge['source_node'], 'RATED', mid_node,
                         'HAS_GENRE', g_node, 'HAS_GENRE', tgt_node],
                'weight': e['attributes']['rating'],
            })
        return out

    def _edge(self, user_id, movie_id):
        for (m, e) in self.user_rated.get(int(user_id), []):
            if int(m['key']) == int(movie_id):
                src = self.node_by_id[e['source_node']]
                return src, e
        return None, None

    def neighbours_of_movie(self, movie_id, via='rated'):
        """图挖掘/链接分析用的邻居（B/C 接口复用）。"""
        mid = int(movie_id)
        if via == 'rated':
            return [{'node_id': u['node_id'], 'node_type': 'User',
                     'edge': e['edge_id'], 'weight': e['attributes'].get('rating')}
                    for (u, e) in self.movie_rated.get(mid, [])]
        if via == 'genre':
            return [{'node_id': g['node_id'], 'node_type': 'Genre'}
                    for g in self.movie_genres.get(mid, [])]
        raise GraphError('INVALID_PARAMETER', "via 只能是 'rated' 或 'genre'")


def assert_enough_history(view, user_id, min_train_ratings=10):
    n, _avg = view.user_rating_stats(user_id)
    if n < int(min_train_ratings):
        raise GraphError(INSUFFICIENT_HISTORY,
                         '用户 %s 训练期评分 %d 条 < 最少 %d 条，无法给出可信推荐'
                         % (user_id, n, min_train_ratings),
                         {'user_id': user_id, 'n_train_ratings': n,
                          'min_train_ratings': int(min_train_ratings)})
    return n


def validate_evidence(items):
    """校验 evidence 结构符合接口规范 §4（推荐工具自检用）。"""
    bad = []
    for i, ev in enumerate(items):
        missing = [k for k in EVIDENCE_REQUIRED if not ev.get(k)]
        if missing:
            bad.append({'index': i, 'missing': missing})
    return bad
