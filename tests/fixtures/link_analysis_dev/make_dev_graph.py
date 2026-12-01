#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
开发用链接分析小图生成器（成员C）

产出（写入本目录）：
  dev-graph-v0.json  —— 与成员B 投影同构的小图（dev=true，禁止用于最终展示）
  status.json        —— 与 graph_state.check() 六项校验对齐的图谱状态登记

为什么需要它：成员A 的知识图谱尚未交付，但链接分析工具必须能先开发、
先测试。本图**只**用于开发与单测，页面上必须显著标注"开发用示例数据"。

运行：python tests/fixtures/link_analysis_dev/make_dev_graph.py
"""

import datetime
import hashlib
import json
import os
import random

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, '..', '..', '..'))

GRAPH_VERSION = 'dev-fixture-v0'
KIND = 'movie-co-rating'
GENRES = ['Action', 'Comedy', 'Drama', 'Horror', 'SciFi', 'Romance']
PER_CLUSTER = 8
ISOLATED = [49, 50, 51, 52]


def _t1_date():
    """T1 只从 hadoop/config/rules.json 读取，绝不写死日历值。"""
    with open(os.path.join(REPO, 'hadoop', 'config', 'rules.json'), 'r',
              encoding='utf-8') as f:
        rules = json.load(f)
    t1 = int(rules['time']['T1_epoch'])
    return datetime.datetime.fromtimestamp(
        t1, datetime.timezone.utc).strftime('%Y-%m-%d')


def build():
    rng = random.Random(20261021)
    nodes, titles, genres = [], {}, {}

    for gi, g in enumerate(GENRES):
        for k in range(PER_CLUSTER):
            mid = gi * PER_CLUSTER + k + 1
            nodes.append(mid)
            titles[str(mid)] = 'Dev %s %02d' % (g, k + 1)
            genres[str(mid)] = [g] if k % 5 else [g, 'Drama' if g != 'Drama' else 'Comedy']
    for mid in ISOLATED:
        nodes.append(mid)
        titles[str(mid)] = 'Dev Isolated %02d' % mid
        genres[str(mid)] = [GENRES[mid % len(GENRES)]]

    edges, weights = [], []

    def add(u, v, w):
        if u == v:
            return
        a, b = (u, v) if u < v else (v, u)
        edges.append([a, b])
        weights.append(float(w))

    # 簇内：密集共现（同类型观众常一起看）
    for gi in range(len(GENRES)):
        base = gi * PER_CLUSTER
        for i in range(PER_CLUSTER):
            for j in range(i + 1, PER_CLUSTER):
                if rng.random() < 0.75:
                    add(base + i + 1, base + j + 1, rng.randint(3, 40))

    # 簇间：少量弱桥（真实投影里也有，用来检验跨社区排序）
    bridges = [(1, 9), (2, 17), (10, 25), (18, 33), (26, 41), (34, 5), (42, 13)]
    for u, v in bridges:
        add(u, v, rng.randint(3, 6))

    spec = {
        'node_type': 'Movie',
        'edge_semantics': 'two movies co-rated >=4 by the same user in train window',
        'directed': False,
        'weight': 'number of shared users',
        'min_shared_users': 3,
        'min_rating': 4,
        'time_window': 'timestamp <= T1',
        'self_loops': False,
        'dev_fixture': True,
    }
    core = json.dumps({'kind': KIND, 'graph': GRAPH_VERSION, 'spec': spec},
                      sort_keys=True, ensure_ascii=False)
    pv = 'mp-%s' % hashlib.sha256(core.encode('utf-8')).hexdigest()[:12]

    n, m = len(nodes), len(edges)
    t1 = _t1_date()
    graph = {
        'dev': True,
        'kind': KIND,
        'graph_version': GRAPH_VERSION,
        'projection_version': pv,
        'spec': spec,
        'nodes': sorted(nodes),
        'edges': edges,
        'weights': weights,
        'titles': titles,
        'genres': genres,
        'user_liked': {
            # 训练期给出 >=4 分的电影
            '101': [1, 2, 3, 4, 5, 9],
            '102': [33, 34, 35, 36, 41],
            '103': [17, 18, 19],
            # 只有低分记录：用于 INSUFFICIENT_HISTORY 用例
            '104': [],
        },
        'stats': {
            'n_nodes': n,
            'n_edges': m,
            'density': round(2.0 * m / (n * (n - 1)), 8) if n > 1 else 0.0,
            'isolated_count': len(ISOLATED),
            'directed': False,
            'note': 'dev fixture：用于开发与单测，不得用于最终展示/报告',
        },
        'source_stats': {
            'train_rows': 0,
            'nodes_used': n,
            'kept_edges': m,
            'T1_epoch': None,
            'source': 'synthetic dev fixture (tests/fixtures/link_analysis_dev)',
            'input_fingerprint': 'dev-fixture|%d|%d' % (n, m),
        },
        'limitations': [
            '本图是合成的小规模开发图，边权与社区结构均为人工生成。',
            '仅用于验证算法实现与前端契约，不代表真实 MovieLens 数据。',
        ],
    }

    status = {
        'graph_version': GRAPH_VERSION,
        'schema_version': 'kg-schema-v1',
        'status': 'SUCCESS',
        'validation': {
            'passed': True,
            'checks': [
                {'name': 'referential_integrity', 'passed': True},
                {'name': 'no_duplicate_edges', 'passed': True},
                {'name': 'required_attributes', 'passed': True},
                {'name': 'train_cutoff_registered', 'passed': True},
                {'name': 'dev_fixture', 'passed': True,
                 'note': '开发用小图，A 的图谱交付后必须替换'},
            ],
        },
        'entity_counts': {'user': 4, 'movie': n, 'genre': len(GENRES)},
        'relationship_counts': {'rated': 20, 'has_genre': n},
        'train_cutoff': t1,
        'built_at': '2026-12-01T00:00:00Z',
        'code_version': 'dev-fixture',
        'dev_fixture': True,
    }
    return graph, status


def main():
    graph, status = build()
    with open(os.path.join(HERE, 'dev-graph-v0.json'), 'w', encoding='utf-8') as f:
        json.dump(graph, f, ensure_ascii=False, indent=1, sort_keys=True)
    with open(os.path.join(HERE, 'status.json'), 'w', encoding='utf-8') as f:
        json.dump(status, f, ensure_ascii=False, indent=2, sort_keys=True)
    print(json.dumps({'nodes': len(graph['nodes']), 'edges': len(graph['edges']),
                      'projection_version': graph['projection_version'],
                      'T1': status['train_cutoff']}, ensure_ascii=False))


if __name__ == '__main__':
    main()
