#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
迭代四统一 18 维高分占比用户画像与全局用户划分（成员A，供 A/B 共用）

口径来源（M0 已于 2026-12-14 冻结）：
  · docs/迭代四/第四次迭代实验.pdf 第 4 页
  · docs/迭代四/分工/迭代四M0冻结清单.md
  · docs/迭代四/分工/迭代四实验配置.json
  · docs/迭代四/分工/成员A_数据准备与PCA降维任务书.md

核心冻结口径：
  1. 数据快照：movielens-1m-v2-clean-v1（默认查找 hadoop/output/clean 或 data/<data_version>）
  2. 时间边界：Timestamp <= T1（含等于；T1 = 974862386，来自 hadoop/config/rules.json）
  3. 用户域：以 users.dat 为准；T1 前孤儿 UserID 评分排除并在元数据登记
  4. 基础合格用户：截至 T1 有效评分数 >= 20 且至少 1 条高分（Rating >= 4）
  5. 18 维画像（方案 A，不做逐维标准化）：
       x(u, g) = count(Timestamp<=T1 and Rating>=4 and movie includes genre g)
                 / count(Timestamp<=T1 and Rating>=4)
     多类型电影在分子分别计入各类型，分母为用户高分总次数；特征按英文类型名升序排列
  6. 全局划分：合格用户按 UserID 升序 -> Python 标准库 random.Random(42).shuffle
     -> 在 floor(0.64N)、floor(0.80N) 切分为 fit / validation / test 并持久化

零第三方依赖（仅 Python 标准库），与 agent/tools/data_common 保持一致。
"""

import argparse
import datetime
import hashlib
import io
import json
import os
import random
import subprocess
import sys

DEFAULT_DATA_VERSION = 'movielens-1m-v2-clean-v1'
DEFAULT_PROFILE_VERSION = 'profile-iter4-v1'
DEFAULT_SPLIT_ID = 'split-iter4-v1'
DEFAULT_T1 = 974862386

MIN_RATINGS = 20
HIGH_RATING_THRESHOLD = 4
SPLIT_SEED = 42
MIN_GENRE_HIGH_RATINGS = 5

FEATURE_ORDER = (
    'Action', 'Adventure', 'Animation', "Children's", 'Comedy', 'Crime',
    'Documentary', 'Drama', 'Fantasy', 'Film-Noir', 'Horror', 'Musical',
    'Mystery', 'Romance', 'Sci-Fi', 'Thriller', 'War', 'Western',
)
FEATURE_SET = frozenset(FEATURE_ORDER)

BATCH_GENRES = (
    'Action', 'Adventure', 'Animation', 'Comedy', 'Crime',
    'Drama', 'Horror', 'Romance', 'Sci-Fi', 'Thriller',
)
BATCH_GENRE_SET = frozenset(BATCH_GENRES)

DELIM = '::'
FORMULA_OPTION_A = (
    'x(u,g) = count(Timestamp<=T1 and Rating>=4 and movie includes genre g) '
    '/ count(Timestamp<=T1 and Rating>=4)'
)


class Iter4DataUnavailableError(RuntimeError):
    """输入数据、画像或全局划分缺失/不可读/版本不匹配（映射 DATA_UNAVAILABLE）。"""

    code = 'DATA_UNAVAILABLE'

    def __init__(self, message, details=None):
        super(Iter4DataUnavailableError, self).__init__(message)
        self.message = message
        self.details = details or {}


def repo_root():
    env = os.environ.get('ML_ITER4_REPO_ROOT')
    if env and env.strip():
        return os.path.abspath(env.strip())
    here = os.path.dirname(os.path.abspath(__file__))
    # agent/tools/data_common -> repo root
    return os.path.dirname(os.path.dirname(os.path.dirname(here)))


def default_artifact_dir(root=None):
    env = os.environ.get('ML_ITER4_ARTIFACT_DIR')
    if env and env.strip():
        return os.path.abspath(env.strip())
    return os.path.join(root or repo_root(), 'agent', 'artifacts', 'iter4')


def resolve_clean_dir(clean_dir=None, data_version=DEFAULT_DATA_VERSION, root=None):
    """按优先级解析清洗数据目录：显式参数 > ML_ITER4_CLEAN_DIR > ML_CLEAN_DIR
    > hadoop/output/clean > data/<data_version>。"""
    candidates = []
    if clean_dir:
        candidates.append(clean_dir)
    for key in ('ML_ITER4_CLEAN_DIR', 'ML_CLEAN_DIR'):
        val = os.environ.get(key)
        if val and val.strip():
            candidates.append(val.strip())
    base = root or repo_root()
    candidates.append(os.path.join(base, 'hadoop', 'output', 'clean'))
    candidates.append(os.path.join(base, 'data', data_version))

    for cand in candidates:
        p = os.path.abspath(cand)
        if os.path.isdir(p) and all(
            os.path.isfile(os.path.join(p, name))
            for name in ('ratings.dat', 'movies.dat', 'users.dat')
        ):
            return p

    raise Iter4DataUnavailableError(
        '找不到完整的清洗数据目录（需包含 ratings.dat/movies.dat/users.dat）',
        {'data_version': data_version, 'searched': candidates},
    )


def load_t1_from_rules(root=None):
    """优先从 hadoop/config/rules.json 读取 T1_epoch，避免口径漂移。"""
    p = os.environ.get('ML_RULES') or os.path.join(
        root or repo_root(), 'hadoop', 'config', 'rules.json')
    if not os.path.isfile(p):
        return DEFAULT_T1
    with open(p, 'r', encoding='utf-8') as f:
        cfg = json.load(f)
    return int(cfg['time']['T1_epoch'])


def sha256_file(path, block_size=1 << 20):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        while True:
            chunk = f.read(block_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def count_lines(path):
    with open(path, 'rb') as f:
        return sum(1 for _ in f)


def now_utc():
    return datetime.datetime.now(datetime.timezone.utc).strftime(
        '%Y-%m-%dT%H:%M:%SZ')


def epoch_to_date(ts):
    return datetime.datetime.fromtimestamp(
        int(ts), datetime.timezone.utc).strftime('%Y-%m-%d')


def code_commit(root=None):
    base = root or repo_root()
    try:
        proc = subprocess.run(
            ['git', '-C', base, 'rev-parse', '--short', 'HEAD'],
            capture_output=True, text=True, timeout=5)
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except Exception:
        pass
    return 'unknown'


def _write_json(path, obj):
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write('\n')


def _validate_version_token(name, value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('%s 必须为非空字符串' % name)
    v = value.strip()
    if '/' in v or '\\' in v or '..' in v or v in ('.', '..'):
        raise ValueError('%s 不能包含路径分隔或回溯段: %r' % (name, v))
    return v


def artifact_paths(profile_version=DEFAULT_PROFILE_VERSION,
                   split_id=DEFAULT_SPLIT_ID,
                   artifact_dir=None, root=None):
    pv = _validate_version_token('profile_version', profile_version)
    sid = _validate_version_token('split_id', split_id)
    base = os.path.abspath(artifact_dir) if artifact_dir else default_artifact_dir(root)
    return {
        'dir': base,
        'profile_jsonl': os.path.join(base, '%s.jsonl' % pv),
        'profile_meta': os.path.join(base, '%s.meta.json' % pv),
        'split_json': os.path.join(base, '%s.json' % sid),
    }


def load_users(clean_dir):
    path = os.path.join(clean_dir, 'users.dat')
    if not os.path.isfile(path):
        raise Iter4DataUnavailableError('缺少 users.dat: %s' % path, {'path': path})
    users = set()
    dup_users = 0
    malformed = 0
    with io.open(path, 'r', encoding='latin-1') as f:
        for line in f:
            s = line.rstrip('\r\n')
            if not s:
                continue
            parts = s.split(DELIM)
            if not parts or not parts[0].strip():
                malformed += 1
                continue
            try:
                uid = int(parts[0])
            except ValueError:
                malformed += 1
                continue
            if uid in users:
                dup_users += 1
            users.add(uid)
    if not users:
        raise Iter4DataUnavailableError('users.dat 无有效用户记录: %s' % path, {'path': path})
    return users, {'duplicate_user_ids': dup_users, 'malformed_user_rows': malformed}


def load_movies(clean_dir):
    path = os.path.join(clean_dir, 'movies.dat')
    if not os.path.isfile(path):
        raise Iter4DataUnavailableError('缺少 movies.dat: %s' % path, {'path': path})
    movies = {}
    dup_movies = 0
    malformed = 0
    unknown_genres = set()
    with io.open(path, 'r', encoding='latin-1') as f:
        for line in f:
            s = line.rstrip('\r\n')
            if not s:
                continue
            parts = s.split(DELIM)
            if len(parts) < 3:
                malformed += 1
                continue
            try:
                mid = int(parts[0])
            except ValueError:
                malformed += 1
                continue
            raw_genres = [g.strip() for g in parts[2].split('|') if g.strip()]
            known = []
            seen_g = set()
            for g in raw_genres:
                if g in FEATURE_SET:
                    if g not in seen_g:
                        seen_g.add(g)
                        known.append(g)
                else:
                    unknown_genres.add(g)
            if mid in movies:
                dup_movies += 1
            movies[mid] = tuple(known)
    if not movies:
        raise Iter4DataUnavailableError('movies.dat 无有效电影记录: %s' % path, {'path': path})
    return movies, {
        'duplicate_movie_ids': dup_movies,
        'malformed_movie_rows': malformed,
        'unknown_genre_tags': sorted(unknown_genres),
    }


def compute_global_split(eligible_user_ids, seed=SPLIT_SEED):
    """严格按冻结口径划分拟合/验证/测试三集：
    UserID 升序 -> Python random.Random(seed).shuffle -> floor(0.64N), floor(0.80N)。
    各集输出按 UserID 升序排列（便于下游算法与核查直接消费）。
    """
    ordered = sorted(int(u) for u in set(eligible_user_ids))
    n = len(ordered)
    shuffled = list(ordered)
    rng = random.Random(seed)
    rng.shuffle(shuffled)
    # 使用精确整除实现 floor(0.64N) 与 floor(0.80N)，规避浮点舍入误差
    cut_fit = (64 * n) // 100
    cut_val_end = (80 * n) // 100
    fit_uids = sorted(shuffled[:cut_fit])
    val_uids = sorted(shuffled[cut_fit:cut_val_end])
    test_uids = sorted(shuffled[cut_val_end:])

    # 互斥与覆盖自检
    s_fit, s_val, s_test = set(fit_uids), set(val_uids), set(test_uids)
    assert not (s_fit & s_val) and not (s_fit & s_test) and not (s_val & s_test)
    assert (s_fit | s_val | s_test) == set(ordered)

    return {
        'n_eligible': n,
        'cut_fit': cut_fit,
        'cut_val_end': cut_val_end,
        'fit': fit_uids,
        'validation': val_uids,
        'test': test_uids,
    }


def build_feature_dictionary():
    return [
        {
            'index': idx,
            'name': genre,
            'definition': (
                '截至 T1 含类型 %s 电影的高分（Rating>=4）次数 / '
                '截至 T1 该用户的高分（Rating>=4）总次数' % genre
            ),
            'denominator_option': 'A',
            'multi_genre_rule': '多类型电影在分子分别计入对应类型，分母不随类型重复累加',
            'standardization': 'none',
        }
        for idx, genre in enumerate(FEATURE_ORDER)
    ]


def build_iter4_profile_and_split(
    clean_dir=None,
    artifact_dir=None,
    data_version=DEFAULT_DATA_VERSION,
    profile_version=DEFAULT_PROFILE_VERSION,
    split_id=DEFAULT_SPLIT_ID,
    t1=None,
    seed=SPLIT_SEED,
    min_ratings=MIN_RATINGS,
    high_rating_threshold=HIGH_RATING_THRESHOLD,
    root=None,
):
    """从清洗数据构建 18 维高分占比画像与全局划分并持久化落盘。"""
    base_root = root or repo_root()
    t1_val = load_t1_from_rules(base_root) if t1 is None else int(t1)
    if t1_val <= 0:
        raise ValueError('t1 必须为正整数 epoch，收到 %r' % (t1,))

    cdir = resolve_clean_dir(clean_dir=clean_dir, data_version=data_version,
                             root=base_root)
    paths = artifact_paths(profile_version=profile_version, split_id=split_id,
                           artifact_dir=artifact_dir, root=base_root)

    users_domain, user_stats = load_users(cdir)
    movies, movie_stats = load_movies(cdir)

    rpath = os.path.join(cdir, 'ratings.dat')
    if not os.path.isfile(rpath):
        raise Iter4DataUnavailableError('缺少 ratings.dat: %s' % rpath, {'path': rpath})

    total_ratings_rows = 0
    malformed_rating_rows = 0
    ratings_le_t1_rows = 0
    in_domain_ratings_le_t1_rows = 0
    orphan_user_ratings_le_t1 = 0
    orphan_movie_ratings_le_t1 = 0
    duplicate_pairs_le_t1 = 0
    seen_pairs = set()

    user_total = {}
    user_high = {}
    user_genre_high = {}

    with io.open(rpath, 'r', encoding='latin-1') as f:
        for line in f:
            s = line.rstrip('\r\n')
            if not s:
                continue
            total_ratings_rows += 1
            parts = s.split(DELIM)
            if len(parts) != 4:
                malformed_rating_rows += 1
                continue
            try:
                uid = int(parts[0])
                mid = int(parts[1])
                rating = float(parts[2])
                ts = int(parts[3])
            except ValueError:
                malformed_rating_rows += 1
                continue
            if ts > t1_val:
                continue
            ratings_le_t1_rows += 1
            pair = (uid, mid)
            if pair in seen_pairs:
                duplicate_pairs_le_t1 += 1
            else:
                seen_pairs.add(pair)

            if uid not in users_domain:
                orphan_user_ratings_le_t1 += 1
                continue
            in_domain_ratings_le_t1_rows += 1
            user_total[uid] = user_total.get(uid, 0) + 1
            m_genres = movies.get(mid)
            if m_genres is None:
                orphan_movie_ratings_le_t1 += 1
                m_genres = ()
            if rating >= high_rating_threshold:
                user_high[uid] = user_high.get(uid, 0) + 1
                gcounts = user_genre_high.get(uid)
                if gcounts is None:
                    gcounts = {}
                    user_genre_high[uid] = gcounts
                for g in m_genres:
                    gcounts[g] = gcounts.get(g, 0) + 1

    excluded_no_t1_ratings = 0
    excluded_lt_min_ratings = 0
    excluded_no_high_rating = 0
    records = []
    vec_sums = []

    for uid in sorted(users_domain):
        n_tot = user_total.get(uid, 0)
        if n_tot == 0:
            excluded_no_t1_ratings += 1
            continue
        if n_tot < min_ratings:
            excluded_lt_min_ratings += 1
            continue
        n_high = user_high.get(uid, 0)
        if n_high < 1:
            excluded_no_high_rating += 1
            continue
        raw_gc = user_genre_high.get(uid, {})
        gc_full = {g: int(raw_gc.get(g, 0)) for g in FEATURE_ORDER}
        vec = [gc_full[g] / float(n_high) for g in FEATURE_ORDER]
        vsum = sum(vec)
        vec_sums.append(vsum)
        records.append({
            'user_id': uid,
            'total_ratings_t1': n_tot,
            'high_rating_count_t1': n_high,
            'genre_high_counts': gc_full,
            'vector': vec,
            'vector_sum': vsum,
        })

    eligible_uids = [r['user_id'] for r in records]
    split_res = compute_global_split(eligible_uids, seed=seed)

    fit_set = set(split_res['fit'])
    val_set = set(split_res['validation'])
    test_set = set(split_res['test'])

    genre_eligible_counts = {}
    for g in FEATURE_ORDER:
        c_fit = c_val = c_test = 0
        for rec in records:
            if rec['genre_high_counts'][g] >= MIN_GENRE_HIGH_RATINGS:
                uid = rec['user_id']
                if uid in fit_set:
                    c_fit += 1
                elif uid in val_set:
                    c_val += 1
                elif uid in test_set:
                    c_test += 1
        genre_eligible_counts[g] = {
            'total': c_fit + c_val + c_test,
            'fit': c_fit,
            'validation': c_val,
            'test': c_test,
        }

    input_files = {}
    input_sha256 = {}
    for fname in ('ratings.dat', 'movies.dat', 'users.dat'):
        fpath = os.path.join(cdir, fname)
        digest = sha256_file(fpath)
        input_sha256[fname] = digest
        input_files[fname] = {
            'lines': count_lines(fpath),
            'bytes': os.path.getsize(fpath),
            'sha256': digest,
        }

    generated_at = now_utc()
    commit = code_commit(base_root)
    vec_sum_stats = {
        'min': min(vec_sums) if vec_sums else None,
        'max': max(vec_sums) if vec_sums else None,
        'mean': (sum(vec_sums) / float(len(vec_sums))) if vec_sums else None,
        'note': '方案 A 下多类型电影在分子分别计入，18 维之和 > 1 属预期正常现象',
    }

    data_quality = {
        'users_in_domain': len(users_domain),
        'movies_in_catalog': len(movies),
        'total_ratings_rows': total_ratings_rows,
        'malformed_rating_rows': malformed_rating_rows,
        'ratings_le_t1_rows': ratings_le_t1_rows,
        'in_domain_ratings_le_t1_rows': in_domain_ratings_le_t1_rows,
        'orphan_user_ratings_le_t1': orphan_user_ratings_le_t1,
        'orphan_movie_ratings_le_t1': orphan_movie_ratings_le_t1,
        'duplicate_user_movie_pairs_le_t1': duplicate_pairs_le_t1,
        'users_with_t1_ratings': len(user_total),
        'excluded_no_t1_ratings': excluded_no_t1_ratings,
        'excluded_lt_min_ratings': excluded_lt_min_ratings,
        'excluded_no_high_rating': excluded_no_high_rating,
        'eligible_users': len(records),
        'user_table_anomalies': user_stats,
        'movie_table_anomalies': movie_stats,
    }

    os.makedirs(paths['dir'], exist_ok=True)
    with open(paths['profile_jsonl'], 'w', encoding='utf-8') as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + '\n')

    profile_meta = {
        'profile_version': profile_version,
        'split_id': split_id,
        'data_version': data_version,
        't1': t1_val,
        't1_display': epoch_to_date(t1_val),
        'denominator_option': 'A',
        'formula': FORMULA_OPTION_A,
        'min_ratings': min_ratings,
        'high_rating_threshold': high_rating_threshold,
        'need_at_least_one_high_rating': True,
        'standardization': 'none',
        'user_domain': 'users.dat（孤儿评分排除并在报告登记）',
        'feature_count': len(FEATURE_ORDER),
        'feature_order': list(FEATURE_ORDER),
        'feature_dictionary': build_feature_dictionary(),
        'input_files': input_files,
        'input_sha256': input_sha256,
        'data_quality': data_quality,
        'vector_sum_stats': vec_sum_stats,
        'split_counts': {
            'fit': len(split_res['fit']),
            'validation': len(split_res['validation']),
            'test': len(split_res['test']),
            'total': split_res['n_eligible'],
        },
        'genre_eligible_counts': genre_eligible_counts,
        'generated_at': generated_at,
        'code_commit': commit,
        'files': {
            'profile_jsonl': os.path.basename(paths['profile_jsonl']),
            'split_json': os.path.basename(paths['split_json']),
        },
    }
    _write_json(paths['profile_meta'], profile_meta)

    split_manifest = {
        'split_id': split_id,
        'profile_version': profile_version,
        'data_version': data_version,
        't1': t1_val,
        't1_display': epoch_to_date(t1_val),
        'seed': seed,
        'shuffle_implementation': 'python_stdlib_random.Random(%d).shuffle' % seed,
        'cut_rule': 'UserID ascending -> shuffle(seed=%d) -> floor(0.64N), floor(0.80N)' % seed,
        'n_eligible': split_res['n_eligible'],
        'cut_fit': split_res['cut_fit'],
        'cut_val_end': split_res['cut_val_end'],
        'counts': {
            'fit': len(split_res['fit']),
            'validation': len(split_res['validation']),
            'test': len(split_res['test']),
        },
        'splits': {
            'fit': split_res['fit'],
            'validation': split_res['validation'],
            'test': split_res['test'],
        },
        'genre_counts_min5': genre_eligible_counts,
        'input_sha256': input_sha256,
        'generated_at': generated_at,
        'code_commit': commit,
    }
    _write_json(paths['split_json'], split_manifest)

    return {
        'paths': paths,
        'profile_meta': profile_meta,
        'split_manifest': split_manifest,
    }


def load_iter4_profile_and_split(
    profile_version=DEFAULT_PROFILE_VERSION,
    split_id=DEFAULT_SPLIT_ID,
    data_version=None,
    t1=None,
    artifact_dir=None,
    root=None,
):
    """加载已持久化的 18 维画像与全局划分清单，并做完整版本与口径校验（供 A/B 共用）。"""
    try:
        paths = artifact_paths(profile_version=profile_version, split_id=split_id,
                               artifact_dir=artifact_dir, root=root)
    except ValueError as e:
        raise Iter4DataUnavailableError(str(e), {'profile_version': profile_version,
                                                 'split_id': split_id})

    for key in ('profile_jsonl', 'profile_meta', 'split_json'):
        p = paths[key]
        if not os.path.isfile(p):
            raise Iter4DataUnavailableError(
                '缺少迭代四画像/划分产物文件: %s' % p,
                {'missing_file': p, 'profile_version': profile_version,
                 'split_id': split_id},
            )

    try:
        with open(paths['profile_meta'], 'r', encoding='utf-8') as f:
            meta = json.load(f)
        with open(paths['split_json'], 'r', encoding='utf-8') as f:
            split = json.load(f)
    except (IOError, OSError, ValueError) as e:
        raise Iter4DataUnavailableError(
            '无法解析画像或划分元数据: %s' % e,
            {'profile_version': profile_version, 'split_id': split_id},
        )

    if meta.get('profile_version') != profile_version:
        raise Iter4DataUnavailableError(
            '画像元数据 profile_version 不匹配: 期望 %r，实际 %r'
            % (profile_version, meta.get('profile_version')))
    if split.get('split_id') != split_id:
        raise Iter4DataUnavailableError(
            '划分清单 split_id 不匹配: 期望 %r，实际 %r'
            % (split_id, split.get('split_id')))
    if split.get('profile_version') != profile_version:
        raise Iter4DataUnavailableError(
            '划分清单关联的 profile_version 不匹配: 期望 %r，实际 %r'
            % (profile_version, split.get('profile_version')))
    if data_version is not None:
        if meta.get('data_version') != data_version or split.get('data_version') != data_version:
            raise Iter4DataUnavailableError(
                'data_version 与已持久化产物不一致: 请求 %r，产物 (%r, %r)'
                % (data_version, meta.get('data_version'), split.get('data_version')))
    if t1 is not None:
        if int(meta.get('t1', -1)) != int(t1) or int(split.get('t1', -1)) != int(t1):
            raise Iter4DataUnavailableError(
                't1 与已持久化产物不一致: 请求 %r，产物 (%r, %r)'
                % (t1, meta.get('t1'), split.get('t1')))
    if list(meta.get('feature_order') or []) != list(FEATURE_ORDER):
        raise Iter4DataUnavailableError('画像特征顺序与冻结的 18 维英文升序不一致')
    if meta.get('standardization') != 'none':
        raise Iter4DataUnavailableError('画像标准化配置不是 none，违反迭代四口径')

    profiles = {}
    with open(paths['profile_jsonl'], 'r', encoding='utf-8') as f:
        for lineno, line in enumerate(f, 1):
            s = line.strip()
            if not s:
                continue
            try:
                rec = json.loads(s)
            except ValueError as e:
                raise Iter4DataUnavailableError(
                    '画像文件第 %d 行 JSON 非法: %s' % (lineno, e))
            uid = int(rec['user_id'])
            vec = rec.get('vector')
            if not isinstance(vec, list) or len(vec) != len(FEATURE_ORDER):
                raise Iter4DataUnavailableError(
                    '用户 %d 画像维度不是 18' % uid)
            profiles[uid] = rec

    splits = split.get('splits') or {}
    fit_ids = [int(u) for u in splits.get('fit', [])]
    val_ids = [int(u) for u in splits.get('validation', [])]
    test_ids = [int(u) for u in splits.get('test', [])]
    s_fit, s_val, s_test = set(fit_ids), set(val_ids), set(test_ids)
    if (s_fit & s_val) or (s_fit & s_test) or (s_val & s_test):
        raise Iter4DataUnavailableError('全局划分三集合存在重叠用户，清单已损坏')
    all_split = s_fit | s_val | s_test
    if all_split != set(profiles.keys()):
        raise Iter4DataUnavailableError(
            '全局划分用户集合与画像用户集合不一致（split=%d, profile=%d）'
            % (len(all_split), len(profiles)))

    return {
        'paths': paths,
        'meta': meta,
        'split': split,
        'profiles': profiles,
        'splits': {
            'fit': sorted(fit_ids),
            'validation': sorted(val_ids),
            'test': sorted(test_ids),
        },
    }


def select_genre_splits(bundle, genre, min_high_ratings=MIN_GENRE_HIGH_RATINGS):
    """在全局 fit/validation/test 划分中筛选当前电影类型高分次数 >= min_high_ratings 的用户。
    不重新洗牌或划分；每个集合内均按 UserID 升序排列。
    """
    if genre not in FEATURE_SET:
        raise ValueError('未知电影类型: %r' % (genre,))
    profiles = bundle['profiles']
    out = {}
    for split_name in ('fit', 'validation', 'test'):
        selected = []
        for uid in sorted(bundle['splits'][split_name]):
            rec = profiles[uid]
            cnt = int((rec.get('genre_high_counts') or {}).get(genre, 0))
            if cnt >= min_high_ratings:
                selected.append({
                    'user_id': uid,
                    'vector': rec['vector'],
                    'genre_high_count': cnt,
                    'total_ratings_t1': rec['total_ratings_t1'],
                    'high_rating_count_t1': rec['high_rating_count_t1'],
                })
        out[split_name] = selected
    return out


def main(argv=None):
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    if hasattr(sys.stderr, 'reconfigure'):
        sys.stderr.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser(
        description='构建迭代四 18 维高分占比画像与全局划分清单（成员A）')
    ap.add_argument('--clean-dir', default=None, help='清洗快照目录')
    ap.add_argument('--artifact-dir', default=None, help='产物输出目录')
    ap.add_argument('--data-version', default=DEFAULT_DATA_VERSION)
    ap.add_argument('--profile-version', default=DEFAULT_PROFILE_VERSION)
    ap.add_argument('--split-id', default=DEFAULT_SPLIT_ID)
    ap.add_argument('--t1', type=int, default=None, help='T1 epoch 整数')
    ap.add_argument('--seed', type=int, default=SPLIT_SEED)
    args = ap.parse_args(argv)
    try:
        res = build_iter4_profile_and_split(
            clean_dir=args.clean_dir,
            artifact_dir=args.artifact_dir,
            data_version=args.data_version,
            profile_version=args.profile_version,
            split_id=args.split_id,
            t1=args.t1,
            seed=args.seed,
        )
    except Iter4DataUnavailableError as e:
        sys.stderr.write('[%s] %s\n' % (e.code, e.message))
        return 2
    meta = res['profile_meta']
    print(json.dumps({
        'status': 'SUCCESS',
        'profile_version': meta['profile_version'],
        'split_id': meta['split_id'],
        'data_version': meta['data_version'],
        't1': meta['t1'],
        'eligible_users': meta['data_quality']['eligible_users'],
        'split_counts': meta['split_counts'],
        'orphan_user_ratings_le_t1': meta['data_quality']['orphan_user_ratings_le_t1'],
        'vector_sum_stats': meta['vector_sum_stats'],
        'paths': res['paths'],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
