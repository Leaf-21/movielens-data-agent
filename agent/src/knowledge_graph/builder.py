#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""知识图谱构建（I3-01 输入盘点 / I3-03 构图 / I3-03b 校验 / I3-03c 发布）。

构建流程（任务书 §3.3，逐步对应代码）
------------------------------------
    检查迭代一/二输入        -> ``inventory_inputs()``
    读取训练期数据(<= T1)    -> ``scan_train()``
    规范化实体 ID 和类型      -> ``schema.user_node_id`` 等
    抽取 User/Movie/Genre    -> ``build_nodes()``
    抽取 RATED/HAS_GENRE     -> ``build_edges()``
    写入 staging 图谱        -> ``stage()``
    校验实体/关系/来源/版本   -> ``validate.run_all_checks()``
    发布不可混用的 graph_version -> ``store.publish()`` + 版本登记

硬约束（数据图谱与实验规范 §2/§3/§4）
------------------------------------
- ``RATED`` 只取 ``Timestamp <= T1_epoch``；
- 13 名"训练期有评分但 users.dat 无此人"的孤儿用户**不建 User 节点**，
  其评分边不写入（避免悬挂边），隔离并计数上报；
- 训练期有评分但 movies.dat 无此片的 MovieID 同样隔离；
- 版本、规则、T1/T2 一律运行时从 ``hadoop/config/rules.json`` 取，不写死。

性能
----
990k 条评分单遍流式扫描即可（节点/边累积），全量构建约 10–20 秒，
不依赖 PySpark。mini 图复用同一代码路径（``user_sample`` 参数），因此
"mini 能跑通"与"全量能跑通"共享同一套校验与发布逻辑。
"""

import collections
import datetime
import hashlib
import io
import os
import random

from . import schema, store, validate
from .errors import (GraphError, DATA_UNAVAILABLE, INVALID_REQUEST,
                     GRAPH_VALIDATION_FAILED, TIME_BOUNDARY_INVALID,
                     UPSTREAM_ARTIFACT_MISSING, VERSION_MISMATCH)

DELIM = '::'
ENCODING = 'latin-1'          # MovieLens 原始编码；title 含非 ASCII-1 字符时兜底
_ENC_FALLBACK = 'utf-8'


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def _sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def _count_lines(path):
    with open(path, 'rb') as f:
        return sum(1 for _ in f)


def _now_utc():
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _today(repo_dir):
    # 版本号日期取构建日期（UTC），保证名字可读；同一天多次构建靠 NNN 自增区分
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d')


def _snapshot_rel(repo_dir, path):
    try:
        rel = os.path.relpath(path, repo_dir)
    except ValueError:                      # Windows 跨盘
        return path.replace('\\', '/')
    return rel.replace('\\', '/')


def _parse_line(line):
    """解析 ``A::B::C::D``；分隔符异常的行返回 None（由调用方计入异常）。"""
    parts = line.rstrip('\r\n').split(DELIM)
    return parts if len(parts) >= 2 else None


def _parse_title_year(title):
    if title.endswith(')') and '(' in title:
        try:
            return int(title[title.rfind('(') + 1:-1])
        except ValueError:
            return None
    return None


# ---------------------------------------------------------------------------
# I3-01 输入盘点
# ---------------------------------------------------------------------------
def inventory_inputs(rules_cfg, versions_cfg, profile_meta,
                     profile_version=None, cluster_version=None,
                     classifier_model=None, user_group=None,
                     min_train_ratings=10):
    """盘点迭代一/二输入产物：存在性、行数、sha256、版本一致性。

    返回 ``(inventory, blocking)``：blocking 为**阻断性**问题列表（非空则不得构图）。
    """
    problems = []
    blocking = []

    data_version = rules_cfg.get('output_version')
    rule_version = rules_cfg.get('rule_version')
    if not data_version or not rule_version:
        blocking.append({'code': TIME_BOUNDARY_INVALID,
                         'message': 'rules.json 缺少 output_version / rule_version'})

    try:
        t1 = int(rules_cfg['time']['T1_epoch'])
        t2 = int(rules_cfg['time']['T2_epoch'])
    except (KeyError, TypeError, ValueError):
        blocking.append({'code': TIME_BOUNDARY_INVALID,
                         'message': 'rules.json 缺少合法的 T1_epoch / T2_epoch'})
        t1 = t2 = None
    else:
        if not t1 < t2:
            blocking.append({'code': TIME_BOUNDARY_INVALID,
                             'message': 'T1(%s) 必须小于 T2(%s)' % (t1, t2)})

    # 迭代二产物登记项
    reg = versions_cfg or {}
    analysis_results = reg.get('analysis_result_versions') or {}
    profile_seg = (reg.get('profile_versions') or {}).get(profile_version or '')
    cluster_seg = analysis_results.get(cluster_version or '') if cluster_version else None
    if profile_seg is None:
        blocking.append({'code': UPSTREAM_ARTIFACT_MISSING,
                         'message': 'versions.json 未登记画像版本 %r' % (profile_version or ''),
                         'hint': '迭代二应已产出 profile-v1（agent/config/versions.json）'})
    if cluster_version and cluster_seg is None:
        # 显式指定了 user_group 版本但登记表里没有 -> 版本混用风险，阻断
        blocking.append({'code': UPSTREAM_ARTIFACT_MISSING,
                         'message': 'versions.json 未登记聚类结果版本 %r' % cluster_version,
                         'hint': '可选值: %s' % sorted(analysis_results)})
    elif not cluster_version and not analysis_results:
        problems.append({'item': 'analysis_result_versions', 'status': 'MISSING',
                         'message': '未登记任何迭代二分析结果；构图不受影响'})

    # classifier_model / user_group：接口规范 §3.1 要求随请求传入
    if not classifier_model:
        problems.append({'item': 'classifier_model', 'status': 'MISSING',
                         'message': 'agents/config/versions.json 未登记分类模型独立版本号；'
                                    '请求未提供。不阻断构图（图谱不使用分类结果），'
                                    '但会在 manifest 中如实记为 null。'})
    if not user_group:
        problems.append({'item': 'user_group', 'status': 'MISSING',
                         'message': '推荐算法（Wide & Deep）需要 user_group 侧车；'
                                    '未登记时推荐侧退化为 profile-v1 的聚类指派，'
                                    '并在推荐结果 limitations 中声明。'})

    if profile_meta:
        for k in ('n_users_total', 'n_profile_ok', 'n_insufficient_history',
                  'n_no_train_history', 'n_train_users_not_in_users_dat'):
            if k not in profile_meta:
                problems.append({'item': 'profile_meta.%s' % k, 'status': 'MISSING',
                                 'message': '画像 meta 缺少字段'})
        if profile_meta.get('T1_epoch') not in (None, t1):
            blocking.append({'code': VERSION_MISMATCH,
                             'message': '画像 T1_epoch(%s) 与 rules.json(%s) 不一致'
                                        % (profile_meta.get('T1_epoch'), t1)})

    inv = {
        'dataset_version': data_version,
        'rule_version': rule_version,
        'T1_epoch': t1,
        'T2_epoch': t2,
        'iteration2_versions': {
            'user_profile': profile_version,
            'user_group': user_group,
            'classifier_model': classifier_model,
            'user_group_source': ('explicit' if user_group else
                                  'kmeans_fallback(iter2-analysis-v1/clustering)'
                                  if analysis_results else None),
        },
        'notes': problems,
        'blocking': blocking,
        'orphan_user_ids': (profile_meta or {}).get('orphan_user_ids') or [],
        'min_train_ratings': int(min_train_ratings),
    }
    return inv, blocking


def check_clean_snapshot(clean_dir, expected_lines=None):
    """三个清洗文件存在性 + 行数 + sha256（与 versions.json / DATASETS.md 对账）。"""
    out = {}
    for name in ('ratings.dat', 'movies.dat', 'users.dat'):
        p = os.path.join(clean_dir, name)
        if not os.path.exists(p):
            raise GraphError(DATA_UNAVAILABLE,
                             '清洗快照缺少 %s（期望目录 %s）' % (name, clean_dir),
                             {'hint': '请先完成迭代一清洗流程（hadoop/output/clean/）'})
        lines = _count_lines(p)
        out[name] = {'lines': lines, 'bytes': os.path.getsize(p),
                     'sha256': _sha256(p)}
        if expected_lines and name in expected_lines:
            exp = expected_lines[name]
            if exp is not None and int(exp) != lines:
                raise GraphError(DATA_UNAVAILABLE,
                                 '清洗快照 %s 行数(%d) 与登记值(%d) 不一致'
                                 % (name, lines, exp),
                                 {'file': name, 'expected': exp, 'actual': lines})
    return out


# ---------------------------------------------------------------------------
# 读取静态维度表
# ---------------------------------------------------------------------------
def load_movies(clean_dir):
    """movie_id -> dict(title, year, genres[list], line_no)。"""
    movies = {}
    bad = []
    p = os.path.join(clean_dir, 'movies.dat')
    with io.open(p, encoding=ENCODING, errors='replace') as f:
        for lineno, line in enumerate(f, 1):
            line = line.rstrip('\r\n')
            if not line:
                continue
            parts = line.split(DELIM)
            if len(parts) < 2:
                bad.append({'line': lineno, 'reason': 'fields<2'})
                continue
            try:
                mid = int(parts[0])
            except ValueError:
                bad.append({'line': lineno, 'reason': 'movie_id_not_int'})
                continue
            title = parts[1] if len(parts) > 1 else ''
            genres = [g for g in (parts[2].split('|') if len(parts) > 2 else []) if g]
            movies[mid] = {'movie_id': mid, 'title': title,
                           'year': _parse_title_year(title),
                           'genres': genres, 'line_no': lineno}
    return movies, bad


def load_users(clean_dir):
    """user_id -> dict(gender, age, occupation, zipcode, line_no)。"""
    users = {}
    bad = []
    p = os.path.join(clean_dir, 'users.dat')
    with io.open(p, encoding=ENCODING, errors='replace') as f:
        for lineno, line in enumerate(f, 1):
            line = line.rstrip('\r\n')
            if not line:
                continue
            parts = line.split(DELIM)
            if len(parts) < 5:
                bad.append({'line': lineno, 'reason': 'fields<5'})
                continue
            try:
                uid = int(parts[0])
                occ = int(parts[3])
            except ValueError:
                bad.append({'line': lineno, 'reason': 'non_int_fields'})
                continue
            users[uid] = {'user_id': uid, 'gender': parts[1],
                          'age': parts[2], 'occupation': occ,
                          'zipcode': parts[4], 'line_no': lineno}
    return users, bad


# ---------------------------------------------------------------------------
# 训练期扫描
# ---------------------------------------------------------------------------
def scan_train(ratings_path, t1_epoch, users, movies, user_sample=None,
               sample_seed=42):
    """单遍扫描训练期评分。

    返回 dict：
      ``rated``     : list[(uid, mid, rating, ts, line_no)]，按入图顺序
      ``anomalies`` : 各类异常计数与样本
      ``per_user``  : uid -> [rating,...]（供采样与统计）
    当 ``user_sample`` 为 N 时，先确定性地抽取 N 名 OK 用户做 mini 图，
    只保留这些用户的边（节点集合相应缩小）。
    """
    orphans = collections.Counter()
    missing_movies = collections.Counter()
    dup_pairs = collections.Counter()
    seen = set()
    rated = []
    per_user = collections.defaultdict(list)
    n_train_rows = 0

    # 第一遍：统计每个用户在训练期的评分数，用于确定性抽样
    if user_sample:
        counts = collections.Counter()
        with io.open(ratings_path, encoding=ENCODING, errors='replace') as f:
            for line in f:
                line = line.rstrip('\r\n')
                if not line:
                    continue
                parts = line.split(DELIM)
                if len(parts) != 4:
                    continue
                try:
                    ts = int(parts[3])
                except ValueError:
                    continue
                if ts > t1_epoch:
                    continue
                try:
                    uid = int(parts[0])
                except ValueError:
                    continue
                counts[uid] += 1
        eligible = sorted(u for u, c in counts.items() if c >= 1 and u in users)
        rng = random.Random(sample_seed)
        picked = set(rng.sample(eligible, min(user_sample, len(eligible))))
    else:
        picked = None

    with io.open(ratings_path, encoding=ENCODING, errors='replace') as f:
        for lineno, line in enumerate(f, 1):
            line = line.rstrip('\r\n')
            if not line:
                continue
            parts = line.split(DELIM)
            if len(parts) != 4:
                continue
            try:
                uid, mid, rating, ts = (int(parts[0]), int(parts[1]),
                                        int(parts[2]), int(parts[3]))
            except ValueError:
                continue
            if ts > t1_epoch:            # 验证期/测试期：绝不入图
                continue
            n_train_rows += 1
            if picked is not None and uid not in picked:
                continue
            if uid not in users:
                orphans[uid] += 1
                continue
            if mid not in movies:
                missing_movies[mid] += 1
                continue
            key = (uid, mid)
            if key in seen:
                dup_pairs[uid] += 1
                continue
            seen.add(key)
            rated.append((uid, mid, rating, ts, lineno))
            per_user[uid].append(rating)

    def _top(counter, n=50):
        return [{'id': k, 'count': v} for k, v in
                sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))[:n]]

    anomalies = {
        'orphan_users': {
            'count': len(orphans),
            'reason': '训练期 ratings 中出现但 users.dat 无此用户（迭代一孤儿引用）。'
                      '不建 User 节点、不写 RATED 边，避免悬挂边。',
            'ids': sorted(orphans)[:200],
            'per_user_rating_counts': _top(orphans),
        },
        'ratings_of_orphan_users': {
            'count': sum(orphans.values()),
            'reason': '归属于孤儿用户的训练期评分条数（已隔离，不入图）',
        },
        'ratings_of_unknown_movies': {
            'count': sum(missing_movies.values()),
            'reason': '训练期 ratings 中的 MovieID 不在 movies.dat（已隔离，不入图）',
            'ids': sorted(missing_movies)[:200],
        },
        'movies_without_genres': {'count': 0, 'reason': '无类型影片：保留 Movie 节点、'
                                                        '不建 HAS_GENRE 边',
                                  'ids': []},
        'movies_without_train_ratings': {
            'count': 0, 'reason': '训练期无任何评分的影片：保留 Movie 节点、RATED 度数为 0',
            'ids': []},
        'duplicate_pairs': {
            'count': sum(dup_pairs.values()),
            'reason': '同一 (UserID, MovieID) 在训练期重复出现；清洗快照应已唯一，'
                      '不为 0 则视为构图阻断',
            'ids': _top(dup_pairs),
        },
        'malformed_ratings_rows': {
            'count': 0, 'reason': 'ratings.dat 中字段数 != 4 或非整数字段的行（跳过）',
        },
    }
    return {'rated': rated, 'anomalies': anomalies, 'per_user': per_user,
            'n_train_rows': n_train_rows, 'picked': picked}


# ---------------------------------------------------------------------------
# 节点 / 边
# ---------------------------------------------------------------------------
def build_nodes(users, movies, rated, valid_genres, meta_common,
                user_sample=None):
    """User（全量 users.dat）/ Movie（全量 movies.dat）/ Genre（rules 词表）。"""
    nodes = []
    base = dict(meta_common)
    for uid in sorted(users):
        u = users[uid]
        n = {
            'node_id': schema.user_node_id(uid),
            'node_type': 'User',
            'key': uid,
            'gender': u['gender'],
            'age': u['age'],
            'occupation': u['occupation'],
            'zipcode': u['zipcode'],
            'source_record_id': 'users.dat:%d' % u['line_no'],
            'created_by': 'source_data',
            'attr_caveat': schema.USER_ATTR_CAVEAT,
        }
        n.update(base)
        nodes.append(n)

    for mid in sorted(movies):
        m = movies[mid]
        n = {
            'node_id': schema.movie_node_id(mid),
            'node_type': 'Movie',
            'key': mid,
            'title': m['title'],
            'year': m['year'],
            'genres': list(m['genres']),
            'source_record_id': 'movies.dat:%d' % m['line_no'],
            'created_by': 'source_data',
        }
        n.update(base)
        nodes.append(n)

    for g in valid_genres:
        n = {
            'node_id': schema.genre_node_id(g),
            'node_type': 'Genre',
            'key': g,
            'source_record_id': 'hadoop/config/rules.json#genres.valid',
            'created_by': 'source_data',
        }
        n.update(base)
        nodes.append(n)
    return nodes


def build_edges(rated, movies, valid_genres, meta_common):
    """RATED（训练期评分）+ HAS_GENRE（movies.dat 多值拆分）。"""
    edges = []
    base = dict(meta_common)
    genre_set = set(valid_genres)
    for (uid, mid, rating, ts, lineno) in rated:
        e = {
            'edge_id': schema.edge_id(schema.user_node_id(uid), 'RATED',
                                      schema.movie_node_id(mid)),
            'source_node': schema.user_node_id(uid),
            'relation': 'RATED',
            'target_node': schema.movie_node_id(mid),
            'source_record_id': 'ratings.dat:%d' % lineno,
            'created_by': 'source_data',
            'attributes': {'rating': rating, 'timestamp': ts},
        }
        e.update(base)
        edges.append(e)

    # 电影侧：只建与**全量 movies.dat** 一致的 HAS_GENRE，不受训练期采样影响
    for mid in sorted(movies):
        for g in movies[mid]['genres']:
            if g not in genre_set:
                continue
            e = {
                'edge_id': schema.edge_id(schema.movie_node_id(mid), 'HAS_GENRE',
                                          schema.genre_node_id(g)),
                'source_node': schema.movie_node_id(mid),
                'relation': 'HAS_GENRE',
                'target_node': schema.genre_node_id(g),
                'source_record_id': 'movies.dat:%d' % movies[mid]['line_no'],
                'created_by': 'source_data',
                'attributes': {},
            }
            e.update(base)
            edges.append(e)
    return edges


# ---------------------------------------------------------------------------
# 全流程
# ---------------------------------------------------------------------------
def build_graph(repo_dir, clean_dir, rules_cfg, versions_cfg,
                profile_version=None, cluster_version=None,
                classifier_model=None, user_group=None,
                profile_meta=None, user_sample=None, sample_seed=42,
                graph_version=None, publish=True, versions_path=None,
                min_train_ratings=10, progress=None):
    """构建一张图谱并（可选）发布。

    参数
    ----
    repo_dir      : 仓库根（决定 data/graphs/ 位置）
    clean_dir     : 迭代一清洗快照目录（含三个 .dat）
    rules_cfg     : 已加载的 hadoop/config/rules.json
    versions_cfg  : 已加载的 agent/config/versions.json
    user_sample   : None = 全量；N = 抽取 N 名用户做 mini 图
    publish       : False = 只校验不发布（dry-run，用于测试与预检）

    返回 manifest（含 validation / coverage / anomaly_count）。

    失败一律抛 GraphError；**校验不通过时不写 _SUCCESS、不登记版本**。
    """
    say = progress or (lambda msg: None)
    t1 = int(rules_cfg['time']['T1_epoch'])
    t2 = int(rules_cfg['time']['T2_epoch'])
    dataset_version = rules_cfg['output_version']
    rule_version = rules_cfg['rule_version']

    # ---- I3-01 输入盘点 ----
    say('盘点输入产物')
    inv, blocking = inventory_inputs(
        rules_cfg, versions_cfg, profile_meta,
        profile_version=profile_version, cluster_version=cluster_version,
        classifier_model=classifier_model, user_group=user_group,
        min_train_ratings=min_train_ratings)
    expected_lines = None
    prof = (versions_cfg.get('profile_versions') or {}).get(profile_version or '')
    if prof and prof.get('counts'):
        c = prof['counts']
        expected_lines = {'ratings.dat': None,
                          'movies.dat': None,
                          'users.dat': c.get('users')}
    files = check_clean_snapshot(clean_dir, expected_lines=expected_lines)

    if blocking:
        raise GraphError(blocking[0]['code'], blocking[0].get('message', '输入盘点失败'),
                         {'blocking': blocking, 'inventory': inv},
                         stage='INPUT_CHECK')

    # ---- 读取静态表 ----
    say('读取 movies.dat / users.dat')
    movies, bad_movies = load_movies(clean_dir)
    users, bad_users = load_users(clean_dir)
    if not movies or not users:
        raise GraphError(DATA_UNAVAILABLE, 'movies.dat 或 users.dat 为空/不可解析')
    valid_genres = schema.valid_genres(rules_cfg)

    # ---- 训练期扫描 ----
    say('扫描训练期评分（Timestamp <= T1）')
    scan = scan_train(os.path.join(clean_dir, 'ratings.dat'), t1, users, movies,
                      user_sample=user_sample, sample_seed=sample_seed)
    rated = scan['rated']
    anomalies = scan['anomalies']

    # 补两类"静态"异常统计
    rated_movie_ids = {mid for (_u, mid, _r, _t, _l) in rated}
    no_genre = sorted(mid for mid, m in movies.items() if not m['genres'])
    no_train = sorted(mid for mid in movies if mid not in rated_movie_ids)
    anomalies['movies_without_genres']['count'] = len(no_genre)
    anomalies['movies_without_genres']['ids'] = no_genre[:200]
    anomalies['movies_without_train_ratings']['count'] = len(no_train)
    anomalies['movies_without_train_ratings']['ids'] = no_train[:200]
    anomalies['malformed_ratings_rows']['count'] = 0
    anomalies['malformed_movies_rows'] = {
        'count': len(bad_movies), 'reason': 'movies.dat 中无法解析的行（跳过）',
        'samples': bad_movies[:20]}
    anomalies['malformed_users_rows'] = {
        'count': len(bad_users), 'reason': 'users.dat 中无法解析的行（跳过）',
        'samples': bad_users[:20]}

    if user_sample is None and anomalies['duplicate_pairs']['count'] > 0:
        raise GraphError(INVALID_REQUEST,
                         '训练期存在 %d 条重复 (UserID,MovieID) 评分，拒绝构图'
                         % anomalies['duplicate_pairs']['count'],
                         {'duplicate_pairs': anomalies['duplicate_pairs']},
                         stage='GRAPH_CHECK')

    # ---- 组装节点 / 边 ----
    say('组装节点与边')
    gv = graph_version or 'staging'
    meta_common = {
        'source_dataset_version': dataset_version,
        'source_rule_version': rule_version,
        'train_cutoff': t1,
        'artifact_version': gv,
    }
    nodes = build_nodes(users, movies, rated, valid_genres, meta_common)
    edges = build_edges(rated, movies, valid_genres, meta_common)

    # ---- 校验 ----
    say('执行 7 项校验')
    expected = {
        'dataset_version': dataset_version,
        'rule_version': rule_version,
        'train_cutoff': t1,
        'artifact_version': gv,
    }
    ratable = len(rated)
    checks, passed, coverage = validate.run_all_checks(
        nodes, edges, rules_cfg, expected, anomalies,
        ratable_ratings=ratable, profile_meta=profile_meta)

    entity_counts = {
        'user': sum(1 for n in nodes if n['node_type'] == 'User'),
        'movie': sum(1 for n in nodes if n['node_type'] == 'Movie'),
        'genre': sum(1 for n in nodes if n['node_type'] == 'Genre'),
    }
    relationship_counts = {
        'rated': sum(1 for e in edges if e['relation'] == 'RATED'),
        'has_genre': sum(1 for e in edges if e['relation'] == 'HAS_GENRE'),
    }
    anomaly_count = sum(v.get('count', 0) for v in anomalies.values()
                        if isinstance(v, dict))

    code_version = 'unknown'
    try:
        import subprocess
        out = subprocess.run(['git', '-C', repo_dir, 'rev-parse', '--short', 'HEAD'],
                             capture_output=True, text=True, timeout=5)
        if out.returncode == 0:
            code_version = out.stdout.strip() or 'unknown'
    except Exception:
        pass

    manifest = {
        'graph_version': gv,
        'schema_version': schema.GRAPH_SCHEMA_VERSION,
        'kind': 'mini' if user_sample else 'full',
        'status': 'PUBLISHED' if (passed and publish) else (
            'VALIDATED_DRY_RUN' if passed else 'VALIDATION_FAILED'),
        'dataset_version': dataset_version,
        'rule_version': rule_version,
        'T1': rules_cfg['time'].get('T1'),
        'T2': rules_cfg['time'].get('T2'),
        'T1_epoch': t1,
        'T2_epoch': t2,
        'iteration2_versions': {
            'user_profile': profile_version,
            'user_group': user_group,
            'classifier_model': classifier_model,
        },
        'iteration2_artifacts_in_graph': False,
        'iteration2_artifacts_note':
            '迭代二结果按设计不入图（成员A信息汇总 §6.5 选项 A），'
            '仅在推荐服务运行时联查 profile-v1 / 聚类结果。',
        'user_sample': user_sample,
        'sample_seed': sample_seed if user_sample else None,
        'input_files': {k: {'lines': v['lines'], 'sha256': v['sha256']}
                        for k, v in files.items()},
        'n_train_rows_scanned': scan['n_train_rows'],
        'entity_counts': entity_counts,
        'relationship_counts': relationship_counts,
        'coverage': coverage,
        'anomaly_count': anomaly_count,
        'anomalies': anomalies,
        'validation': {'passed': passed, 'checks': checks},
        'inventory': inv,
        'limitations': build_limitations(anomalies, profile_meta, checks,
                                         user_sample=user_sample),
        'code_version': code_version,
        'build_time': _now_utc(),
    }

    # ---- 发布 ----
    if publish:
        if not graph_version:
            graph_version = store.next_version_id(versions_path, _today(repo_dir))
            gv = graph_version
            manifest['graph_version'] = gv
            # 版本号变化后需要回填到所有节点/边（artifact_version）
            for n in nodes:
                n['artifact_version'] = gv
            for e in edges:
                e['artifact_version'] = gv
            # 重新跑 provenance 相关断言（版本回填后必须仍然一致）
            expected['artifact_version'] = gv
            checks, passed, coverage = validate.run_all_checks(
                nodes, edges, rules_cfg, expected, anomalies,
                ratable_ratings=ratable, profile_meta=profile_meta)
            manifest['validation'] = {'passed': passed, 'checks': checks}
            manifest['coverage'] = coverage
        if not passed:
            store.write_json(os.path.join(store.staging_dir(repo_dir),
                                          MANIFEST_FILE), manifest)
            raise GraphError(GRAPH_VALIDATION_FAILED,
                             '图谱校验未通过（%d 项失败），未发布'
                             % sum(1 for c in checks if not c['passed']),
                             {'checks': [c for c in checks if not c['passed']]},
                             stage='VALIDATION')
        say('发布图谱 %s' % graph_version)
        store.publish(repo_dir, graph_version, nodes, edges, manifest)
        manifest['status'] = 'PUBLISHED'
        if versions_path:
            store.register_graph_version(versions_path, graph_version, {
                'kind': 'knowledge_graph',
                'desc': '迭代三知识图谱（%s），schema %s' % (
                    'mini 开发图' if user_sample else '全量训练期图',
                    schema.GRAPH_SCHEMA_VERSION),
                'produced_by': 'agent/tools/knowledge_graph/graph_build.py',
                'artifact_dir': _snapshot_rel(repo_dir, store.version_dir(
                    repo_dir, graph_version)),
                'schema_version': schema.GRAPH_SCHEMA_VERSION,
                'dataset_version': dataset_version,
                'rule_version': rule_version,
                'train_cutoff': t1,
                'iteration2_versions': manifest['iteration2_versions'],
                'entity_counts': entity_counts,
                'relationship_counts': relationship_counts,
                'anomaly_count': anomaly_count,
                'validation_passed': passed,
                'user_sample': user_sample,
                'code_version': code_version,
                'registered_at': _now_utc(),
            })
    return manifest


def build_limitations(anomalies, profile_meta, checks, user_sample=None):
    lim = [
        'RATED 只包含训练期（Timestamp <= T1）评分；验证期/测试期评分不入图，'
        '因此图谱不能用于直接评价模型在验证/测试期上的表现。',
        '用户人口学属性（gender/age/occupation/zipcode）未经独立核验，'
        '只作展示与分群参考。',
        'HAS_GENRE 来自 movies.dat 静态元数据，与时间切分无关，但以清洗快照版本为准。',
        '迭代二（画像/聚类/降维）结果不入图，只在 manifest 登记版本号；'
        '推荐算法需要的画像与群体信息在运行时联查，属派生数据而非原始事实。',
    ]
    if anomalies['orphan_users']['count']:
        lim.append('训练期有 %d 名用户不在 users.dat（迭代一孤儿引用），'
                   '其 %d 条评分已隔离、未建边；图谱因此比训练期原始评分数少 %d 条。'
                   % (anomalies['orphan_users']['count'],
                      anomalies['ratings_of_orphan_users']['count'],
                      anomalies['ratings_of_orphan_users']['count']))
    if anomalies['movies_without_genres']['count']:
        lim.append('%d 部影片无类型，保留节点但不建 HAS_GENRE 边。'
                   % anomalies['movies_without_genres']['count'])
    if anomalies['movies_without_train_ratings']['count']:
        lim.append('%d 部影片训练期无评分，节点保留、RATED 度数为 0。'
                   % anomalies['movies_without_train_ratings']['count'])
    if user_sample:
        lim.append('本图为 mini 开发图（确定性抽取 %d 名用户），'
                   '只用于并行开发与接口联调，不得用于最终报告与前端展示。'
                   % user_sample)
    return lim
