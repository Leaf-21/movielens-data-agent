#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""知识图谱查询 / 版本状态工具（I3-03 图查询接口，成员A）。

三个用途（全部只读，绝不修改图）
--------------------------------
1. ``--action status``（默认）：列出可用图谱版本、登记表指针与发布状态；
2. ``--action describe``：返回指定版本的 manifest 摘要 + schema + 覆盖统计，
   供 B/C 联调与报告引用；
3. ``--action neighbours``：给 B/C 的图挖掘/链接分析取邻居
   （``--node Movie:1196 [--via rated|genre]``）。

未发布（缺 ``_SUCCESS``）的版本一律 ``GRAPH_NOT_READY``，不返回部分数据。
"""

import os
import sys

# `-I` 隔离模式下 sys.path 不含脚本目录，先把本目录补回来才能 import kg_common
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kg_common                                        # noqa: E402
from knowledge_graph import schema, store              # noqa: E402
from knowledge_graph.errors import (GraphError, GRAPH_NOT_READY,  # noqa: E402
                                    INVALID_PARAMETER, UNKNOWN_MOVIE)
from knowledge_graph.query import GraphView             # noqa: E402

TASK_TYPE = 'knowledge_graph_query'


def _status():
    versions = kg_common.load_versions()
    reg = versions.get('graph_versions') or {}
    return {
        'latest': reg.get('_latest'),
        'registered': [{'graph_version': k,
                        'published_dir': v.get('artifact_dir'),
                        'validation_passed': v.get('validation_passed'),
                        'entity_counts': v.get('entity_counts'),
                        'relationship_counts': v.get('relationship_counts'),
                        'user_sample': v.get('user_sample')}
                       for k, v in reg.items() if not k.startswith('_')],
        'on_disk': store.list_versions(kg_common.REPO_DIR),
        'graphs_root': store.graphs_root(kg_common.REPO_DIR),
    }


def _describe(args):
    g = store.load_graph(kg_common.REPO_DIR, args.graph_version,
                         versions_path=kg_common.VERSIONS_PATH)
    view = GraphView(g)
    m = g['manifest']
    return {
        'graph_version': g['graph_version'],
        'schema_version': m.get('schema_version'),
        'kind': m.get('kind'),
        'dataset_version': m.get('dataset_version'),
        'rule_version': m.get('rule_version'),
        'T1_epoch': m.get('T1_epoch'),
        'T2_epoch': m.get('T2_epoch'),
        'entity_counts': m.get('entity_counts'),
        'relationship_counts': m.get('relationship_counts'),
        'coverage': m.get('coverage'),
        'genre_coverage': view.genre_coverage(),
        'anomaly_count': m.get('anomaly_count'),
        'validation': {'passed': (m.get('validation') or {}).get('passed'),
                       'checks': [{'check': c['check'], 'passed': c['passed'],
                                   'summary': c['summary']}
                                  for c in (m.get('validation') or {}).get('checks', [])]},
        'iteration2_versions': m.get('iteration2_versions'),
        'limitations': m.get('limitations'),
        'build_time': m.get('build_time'),
        'code_version': m.get('code_version'),
    }


def _neighbours(args, req):
    node = req.get('node') or args.node
    via = req.get('via') or args.via or 'rated'
    g = store.load_graph(kg_common.REPO_DIR, args.graph_version,
                         versions_path=kg_common.VERSIONS_PATH)
    view = GraphView(g)
    if not node or ':' not in node:
        raise GraphError(INVALID_PARAMETER, 'node 形如 Movie:1196 / User:1 / Genre:Sci-Fi')
    ntype, key = node.split(':', 1)
    if ntype not in schema.NODE_TYPES:
        raise GraphError(INVALID_PARAMETER, '未知节点类型 %r' % ntype)
    if ntype == 'Movie':
        mid = int(key)
        view.movie(mid)
        items = view.neighbours_of_movie(mid, via=via)
        return {'node': node, 'via': via, 'count': len(items),
                'neighbours': items}
    if ntype == 'User':
        uid = int(key)
        view.user(uid)
        return {'node': node, 'via': 'rated', 'count': len(view.rated_movie_ids(uid)),
                'rated_movie_ids': view.rated_movie_ids(uid)}
    gname = key
    if gname not in view.genre_by_key:
        raise GraphError(UNKNOWN_MOVIE,
                         '未知类型节点 %r（词表见 rules.json genres.valid）' % gname)
    mids = view.movies_of_genre(gname)
    return {'node': node, 'via': 'genre', 'count': len(mids), 'movie_ids': mids}


def main(args, req):
    action = (req.get('action') or args.action or 'status')
    out = kg_common.envelope(TASK_TYPE)
    if action == 'status':
        out['result'] = _status()
    elif action == 'describe':
        out['result'] = _describe(args)
        out['graph_version'] = out['result']['graph_version']
    elif action == 'neighbours':
        out['result'] = _neighbours(args, req)
        out['graph_version'] = (store.load_graph(
            kg_common.REPO_DIR, args.graph_version,
            versions_path=kg_common.VERSIONS_PATH)['graph_version'])
    else:
        raise GraphError(INVALID_PARAMETER,
                         "action 只能是 status / describe / neighbours")
    if action == 'describe' or action == 'neighbours':
        if not out['result']:
            raise GraphError(GRAPH_NOT_READY, '图谱不可用')
    return out


def _extra_args(ap):
    ap.add_argument('--action', default=None,
                    choices=('status', 'describe', 'neighbours'))
    ap.add_argument('--node', help='如 Movie:1196 / User:1 / Genre:Sci-Fi')
    ap.add_argument('--via', default=None, choices=('rated', 'genre'))


if __name__ == '__main__':
    sys.exit(kg_common.run_tool(main, TASK_TYPE, argv=sys.argv[1:],
                                description='迭代三知识图谱查询（成员A）',
                                extra=_extra_args))
