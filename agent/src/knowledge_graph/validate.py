#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""知识图谱校验（I3-03b）：成员A任务书 §3.4 的 7 项 + 覆盖统计（成员A）。

7 项校验逐条对应任务书原文
--------------------------
1. ``pk_uniqueness``：主键唯一性、实体重复和关系重复；
2. ``rated_endpoints``：``RATED`` 的 User/Movie 两端是否存在（含 13 名孤儿用户）；
3. ``has_genre_endpoints``：``HAS_GENRE`` 的 Movie/Genre 两端是否存在；
4. ``field_domain``：评分、类型等字段解析和取值是否合法；
5. ``provenance``：来源记录、训练截止时间、数据版本和图谱版本是否齐全；
6. ``derived_provenance``：派生结果是否标记算法来源及版本；
7. ``isolation_report``：隔离/异常数据数量及原因是否可查询。

任何一条 ``passed=False`` 都会阻止发布（builder 不写 ``_SUCCESS``）。
校验函数是纯函数（只吃已加载的图 + rules），便于单测直接造数据验证。
"""

import collections

from . import schema


def _check(name, title, passed, summary, details=None):
    return {'check': name, 'title': title, 'passed': bool(passed),
            'summary': summary, 'details': details or {}}


# ---------------------------------------------------------------------------
# 1. 主键唯一性
# ---------------------------------------------------------------------------
def check_pk_uniqueness(nodes, edges):
    dup_nodes = collections.Counter(n['node_id'] for n in nodes)
    dup_edges = collections.Counter(e['edge_id'] for e in edges)
    # 业务主键重复（同类型同 key 出现多次）同样属于"实体重复"
    dup_keys = collections.Counter((n['node_type'], n['key']) for n in nodes)
    bad_nodes = sorted(k for k, c in dup_nodes.items() if c > 1)
    bad_keys = sorted('%s:%s' % k for k, c in dup_keys.items() if c > 1)
    bad_edges = sorted(k for k, c in dup_edges.items() if c > 1)
    ok = not (bad_nodes or bad_keys or bad_edges)
    return _check(
        'pk_uniqueness', '主键唯一性 / 实体重复 / 关系重复', ok,
        '节点 %d，边 %d；重复 node_id=%d，重复业务主键=%d，重复 edge_id=%d'
        % (len(nodes), len(edges), len(bad_nodes), len(bad_keys), len(bad_edges)),
        {'duplicate_node_ids': bad_nodes[:50],
         'duplicate_business_keys': bad_keys[:50],
         'duplicate_edge_ids': bad_edges[:50]})


# ---------------------------------------------------------------------------
# 2. RATED 两端存在性
# ---------------------------------------------------------------------------
def check_rated_endpoints(nodes, edges, ratable_ratings=None,
                          dangling_user_samples=50):
    """``ratable_ratings``：训练期原始评分数，用于报告"应收边数 vs 实收边数"。"""
    node_index = {(n['node_type'], n['key']) for n in nodes}
    dangling = []
    by_type = collections.Counter()
    for e in edges:
        if e['relation'] != 'RATED':
            continue
        src, tgt = e['source_node'], e['target_node']
        uid = int(src.split(':', 1)[1])
        mid = int(tgt.split(':', 1)[1])
        if ('User', uid) not in node_index:
            by_type['missing_user'] += 1
            if len(dangling) < dangling_user_samples:
                dangling.append({'edge_id': e['edge_id'],
                                 'missing': 'User:%d' % uid,
                                 'source_record_id': e['source_record_id']})
        if ('Movie', mid) not in node_index:
            by_type['missing_movie'] += 1
            if len(dangling) < dangling_user_samples:
                dangling.append({'edge_id': e['edge_id'],
                                 'missing': 'Movie:%d' % mid,
                                 'source_record_id': e['source_record_id']})
    n_rated = sum(1 for e in edges if e['relation'] == 'RATED')
    summary = 'RATED 边 %d 条；悬挂 User 端=%d，悬挂 Movie 端=%d' % (
        n_rated, by_type['missing_user'], by_type['missing_movie'])
    if ratable_ratings is not None:
        summary += '；入图训练期评分 %d 条（与边数应相等）' % ratable_ratings
    ok = not by_type and (ratable_ratings is None or ratable_ratings == n_rated)
    return _check('rated_endpoints', 'RATED 的 User/Movie 两端是否存在', ok,
                  summary, {'counts': dict(by_type),
                            'dangling_samples': dangling,
                            'rated_edges': n_rated,
                            'ratable_train_ratings': ratable_ratings})


# ---------------------------------------------------------------------------
# 3. HAS_GENRE 两端存在性
# ---------------------------------------------------------------------------
def check_has_genre_endpoints(nodes, edges, valid_genres=None):
    node_index = {(n['node_type'], n['key']) for n in nodes}
    valid = set(valid_genres) if valid_genres else None
    missing_movie = 0
    missing_genre = 0
    out_of_vocab = []
    n_hg = 0
    for e in edges:
        if e['relation'] != 'HAS_GENRE':
            continue
        n_hg += 1
        mid = int(e['source_node'].split(':', 1)[1])
        g = e['target_node'].split(':', 1)[1]
        if ('Movie', mid) not in node_index:
            missing_movie += 1
        if ('Genre', g) not in node_index:
            missing_genre += 1
        if valid is not None and g not in valid:
            out_of_vocab.append(g)
    ok = not (missing_movie or missing_genre or out_of_vocab)
    return _check('has_genre_endpoints', 'HAS_GENRE 的 Movie/Genre 两端是否存在',
                  ok,
                  'HAS_GENRE 边 %d 条；悬挂 Movie 端=%d，悬挂 Genre 端=%d，'
                  '越出词表类型=%d' % (n_hg, missing_movie, missing_genre,
                                       len(out_of_vocab)),
                  {'has_genre_edges': n_hg, 'missing_movie': missing_movie,
                   'missing_genre': missing_genre,
                   'out_of_vocabulary': sorted(set(out_of_vocab))[:50]})


# ---------------------------------------------------------------------------
# 4. 字段解析与取值合法性
# ---------------------------------------------------------------------------
def check_field_domain(nodes, edges, rules_cfg):
    """评分域、时间域、类型域、用户属性域、标题年份域。"""
    problems = collections.Counter()
    samples = collections.defaultdict(list)

    rmin = int(rules_cfg['ratings']['rating_min'])
    rmax = int(rules_cfg['ratings']['rating_max'])
    ts_min = int(rules_cfg['ratings']['timestamp_min'])
    ts_max = int(rules_cfg['ratings']['timestamp_max'])
    t1 = int(rules_cfg['time']['T1_epoch'])
    genres_valid = set(schema.valid_genres(rules_cfg))
    valid_gender = set(rules_cfg['users']['valid_gender'])
    valid_age = set(rules_cfg['users']['valid_age'])
    occ_min = int(rules_cfg['users']['occupation_min'])
    occ_max = int(rules_cfg['users']['occupation_max'])
    year_min = int(rules_cfg['movies']['title_year_min'])
    year_max = int(rules_cfg['movies']['title_year_max'])

    for e in edges:
        if e['relation'] != 'RATED':
            continue
        a = e.get('attributes') or {}
        r = a.get('rating')
        ts = a.get('timestamp')
        if not isinstance(r, int) or not (rmin <= r <= rmax):
            problems['rating_out_of_range'] += 1
            if len(samples['rating_out_of_range']) < 10:
                samples['rating_out_of_range'].append(
                    {'edge_id': e['edge_id'], 'rating': r})
        if not isinstance(ts, int) or not (ts_min <= ts <= ts_max):
            problems['timestamp_out_of_range'] += 1
            if len(samples['timestamp_out_of_range']) < 10:
                samples['timestamp_out_of_range'].append(
                    {'edge_id': e['edge_id'], 'timestamp': ts})
        elif ts > t1:                       # 防泄漏红线（同时由 provenance 检查）
            problems['timestamp_after_cutoff'] += 1

    for n in nodes:
        if n['node_type'] == 'Movie':
            for g in (n.get('genres') or []):
                if g not in genres_valid:
                    problems['movie_genre_out_of_vocab'] += 1
                    if len(samples['movie_genre_out_of_vocab']) < 10:
                        samples['movie_genre_out_of_vocab'].append(
                            {'node_id': n['node_id'], 'genre': g})
            y = n.get('year')
            if y is not None and not (year_min <= int(y) <= year_max):
                problems['movie_year_out_of_range'] += 1
        elif n['node_type'] == 'User':
            if n.get('gender') not in valid_gender:
                problems['user_gender_invalid'] += 1
            if str(n.get('age')) not in valid_age:
                problems['user_age_invalid'] += 1
            occ = n.get('occupation')
            if not isinstance(occ, int) or not (occ_min <= occ <= occ_max):
                problems['user_occupation_invalid'] += 1
        elif n['node_type'] == 'Genre':
            if n['key'] not in genres_valid:
                problems['genre_node_out_of_vocab'] += 1

    ok = not problems
    return _check('field_domain', '评分/类型等字段解析与取值是否合法', ok,
                  '违例计数: %s' % (dict(problems) or '0（全部合法）'),
                  {'problems': dict(problems),
                   'samples': {k: v for k, v in samples.items()},
                   'domain': {'rating': [rmin, rmax],
                              'timestamp': [ts_min, ts_max],
                              'train_cutoff': t1,
                              'genres': sorted(genres_valid),
                              'gender': sorted(valid_gender),
                              'age': sorted(valid_age),
                              'occupation': [occ_min, occ_max],
                              'title_year': [year_min, year_max]}})


# ---------------------------------------------------------------------------
# 5. 来源/版本字段齐全
# ---------------------------------------------------------------------------
REQUIRED_PROVENANCE = ('source_dataset_version', 'source_rule_version',
                       'source_record_id', 'train_cutoff', 'created_by',
                       'artifact_version')


def check_provenance(nodes, edges, expected):
    """``expected``：{'dataset_version','rule_version','train_cutoff','artifact_version'}"""
    problems = collections.Counter()
    for kind, items, fields in (('node', nodes, REQUIRED_PROVENANCE),
                                ('edge', edges, REQUIRED_PROVENANCE)):
        for it in items:
            for f in fields:
                if it.get(f) in (None, ''):
                    problems['%s_missing_%s' % (kind, f)] += 1
            if it.get('source_dataset_version') not in (
                    None, expected.get('dataset_version')):
                problems['%s_dataset_version_mismatch' % kind] += 1
            if it.get('source_rule_version') not in (
                    None, expected.get('rule_version')):
                problems['%s_rule_version_mismatch' % kind] += 1
            if it.get('artifact_version') not in (
                    None, expected.get('artifact_version')):
                problems['%s_artifact_version_mismatch' % kind] += 1
            if (it.get('train_cutoff') is not None
                    and int(it['train_cutoff']) != int(expected.get('train_cutoff', -1))):
                problems['%s_train_cutoff_mismatch' % kind] += 1
            if it.get('created_by') not in schema.CREATED_BY_VALUES:
                problems['%s_created_by_invalid' % kind] += 1
    ok = not problems
    return _check('provenance', '来源记录/训练截止/数据版本/图谱版本是否齐全', ok,
                  '缺失或错配计数: %s' % (dict(problems) or '0（全部齐全且一致）'),
                  {'problems': dict(problems), 'expected': expected})


# ---------------------------------------------------------------------------
# 6. 派生结果必须标算法来源
# ---------------------------------------------------------------------------
def check_derived_provenance(nodes, edges):
    missing = []
    n_derived = 0
    for kind, items in (('node', nodes), ('edge', edges)):
        for it in items:
            if it.get('created_by') != 'algorithm':
                continue
            n_derived += 1
            if not (it.get('algo_name') and it.get('algo_version')
                    and it.get('algo_params') is not None):
                if len(missing) < 20:
                    missing.append({'kind': kind,
                                    'id': it.get('node_id') or it.get('edge_id')})
    ok = not missing
    if n_derived == 0:
        summary = ('图中无派生元素（迭代二结果按设计不入图，见 §6.5 选项 A），'
                   '本条以"零派生元素"通过；manifest 另行登记迭代二各产物版本')
    else:
        summary = '派生元素 %d 个；缺少算法名/版本/参数的 %d 个' % (
            n_derived, len(missing))
    return _check('derived_provenance', '派生结果是否标记算法来源及版本', ok,
                  summary, {'derived_elements': n_derived, 'missing': missing})


# ---------------------------------------------------------------------------
# 7. 隔离/异常数据可查询
# ---------------------------------------------------------------------------
def check_isolation_report(anomalies):
    """``anomalies``：builder 收集的隔离与异常记录（每类含 count/rows/samples）。"""
    required_keys = ('orphan_users', 'ratings_of_orphan_users',
                     'ratings_of_unknown_movies', 'movies_without_genres',
                     'movies_without_train_ratings', 'duplicate_pairs')
    missing = [k for k in required_keys if k not in anomalies]
    queryable = all(isinstance(anomalies.get(k), dict)
                    and 'count' in anomalies[k] for k in required_keys if k in anomalies)
    ok = not missing and queryable
    return _check('isolation_report', '隔离/异常数据数量及原因是否可查询', ok,
                  '异常类别 %d 项齐全=%s；总异常条目 %d'
                  % (len(required_keys), not missing,
                     sum(anomalies.get(k, {}).get('count', 0)
                         for k in required_keys if k in anomalies)),
                  {'required': list(required_keys), 'missing': missing,
                   'counts': {k: anomalies.get(k, {}).get('count')
                              for k in required_keys if k in anomalies}})


# ---------------------------------------------------------------------------
# 覆盖率统计（构建响应 §3.2 的 coverage 字段）
# ---------------------------------------------------------------------------
def coverage_stats(nodes, edges, rules_cfg, profile_meta=None):
    """实体/关系的覆盖率：不是"校验"，但同样是必须产出的可核验统计。"""
    n_users = sum(1 for n in nodes if n['node_type'] == 'User')
    n_movies = sum(1 for n in nodes if n['node_type'] == 'Movie')
    n_genres = sum(1 for n in nodes if n['node_type'] == 'Genre')
    rated_movies = {e['target_node'] for e in edges if e['relation'] == 'RATED'}
    movies_with_genre = {e['source_node'] for e in edges
                         if e['relation'] == 'HAS_GENRE'}
    genre_keys_with_movies = {e['target_node'] for e in edges
                              if e['relation'] == 'HAS_GENRE'}
    movie_ids = {n['node_id'] for n in nodes if n['node_type'] == 'Movie'}
    n_rated = sum(1 for e in edges if e['relation'] == 'RATED')
    n_hg = sum(1 for e in edges if e['relation'] == 'HAS_GENRE')
    users_dat = int(rules_cfg.get('id_domains', {}).get('users', {}).get('max', 0))
    out = {
        'user_coverage_of_users_dat': round(n_users / users_dat, 6) if users_dat else None,
        'movie_with_train_rating_ratio': round(len(rated_movies) / n_movies, 6)
        if n_movies else None,
        'movie_with_genre_ratio': round(len(movies_with_genre) / n_movies, 6)
        if n_movies else None,
        'genres_without_any_movie': sorted(
            g['node_id'] for g in nodes
            if g['node_type'] == 'Genre' and g['node_id'] not in genre_keys_with_movies),
        'interaction_density': round(
            n_rated / float(max(len(rated_movies), 1) * max(n_users, 1)), 8),
        'n_movies_without_train_rating': len(movie_ids - rated_movies),
        'n_rated_edges': n_rated,
        'n_has_genre_edges': n_hg,
        'n_genre_nodes': n_genres,
        'n_user_nodes': n_users,
        'n_movie_nodes': n_movies,
    }
    if profile_meta:
        out['profile_ok_user_ratio'] = round(
            int(profile_meta.get('n_profile_ok', 0)) / float(n_users or 1), 6)
        out['users_without_profile_history'] = int(
            profile_meta.get('n_no_train_history', 0))
    return out


def run_all_checks(nodes, edges, rules_cfg, expected, anomalies,
                   ratable_ratings=None, profile_meta=None):
    """执行 7 项校验，返回 (checks 列表, passed 布尔, coverage dict)。"""
    checks = [
        check_pk_uniqueness(nodes, edges),
        check_rated_endpoints(nodes, edges, ratable_ratings=ratable_ratings),
        check_has_genre_endpoints(nodes, edges,
                                  valid_genres=schema.valid_genres(rules_cfg)),
        check_field_domain(nodes, edges, rules_cfg),
        check_provenance(nodes, edges, expected),
        check_derived_provenance(nodes, edges),
        check_isolation_report(anomalies),
    ]
    passed = all(c['passed'] for c in checks)
    cov = coverage_stats(nodes, edges, rules_cfg, profile_meta=profile_meta)
    return checks, passed, cov
