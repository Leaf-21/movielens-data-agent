# -*- coding: utf-8 -*-
"""迭代四 18 维画像与全局用户划分单元测试（成员A，M1）。"""

import json
import os
import random
import tempfile
import unittest

import _paths  # noqa: F401

from data_common import iter4_profile as P  # noqa: E402


def _write_clean_dataset(clean_dir, users, movies, ratings):
    os.makedirs(clean_dir, exist_ok=True)
    with open(os.path.join(clean_dir, 'users.dat'), 'w', encoding='latin-1') as f:
        for uid in users:
            f.write('%d::M::25::1::10001\n' % uid)
    with open(os.path.join(clean_dir, 'movies.dat'), 'w', encoding='latin-1') as f:
        for mid, title, genres in movies:
            f.write('%d::%s::%s\n' % (mid, title, '|'.join(genres)))
    with open(os.path.join(clean_dir, 'ratings.dat'), 'w', encoding='latin-1') as f:
        for uid, mid, rating, ts in ratings:
            f.write('%d::%d::%d::%d\n' % (uid, mid, rating, ts))


class TestIter4ProfileAndSplit(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clean_dir = os.path.join(self.tmp.name, 'clean')
        self.art_dir = os.path.join(self.tmp.name, 'artifacts')

    def test_feature_order_is_18d_english_ascending(self):
        self.assertEqual(len(P.FEATURE_ORDER), 18)
        self.assertEqual(list(P.FEATURE_ORDER), sorted(P.FEATURE_ORDER))
        self.assertIn("Children's", P.FEATURE_ORDER)
        self.assertEqual(len(P.BATCH_GENRES), 10)
        for g in P.BATCH_GENRES:
            self.assertIn(g, P.FEATURE_ORDER)

    def test_base_filter_boundaries_option_a_and_no_standardization(self):
        t1 = 1000
        # 构造 5 个用户测试全部边界：
        # u1: 19 条高分（<=T1）+ 5 条 >T1 高分 -> 应排除（总评分 19 < 20）
        # u2: 20 条评分（<=T1），最高 3 分 -> 应排除（无高分）
        # u3: 20 条评分（<=T1），恰有 1 条 4 分（Action|Comedy）-> 应纳入，vector[Action]=1.0, vector[Comedy]=1.0
        # u4: 20 条评分（<=T1，含一条恰好 ts==T1 的 5 分），4 条高分（含 2 部 Action|Drama，2 部 Action）
        #     -> Action=4/4=1.0, Drama=2/4=0.5, sum=1.5（验证方案 A 与不做标准化）
        # u5: 孤儿用户 999 不在 users.dat，25 条高分 -> 应排除并计入 orphan_user_ratings_le_t1
        movies = [
            (1, 'M1 (2000)', ['Action', 'Comedy']),
            (2, 'M2 (2000)', ['Action', 'Drama']),
            (3, 'M3 (2000)', ['Action']),
            (4, 'M4 (2000)', ["Children's"]),
        ]
        ratings = []
        # u1: 19 条 <=T1 + 5 条 >T1
        for i in range(19):
            ratings.append((1, 1 + (i % 4), 5, t1 - i))
        for i in range(5):
            ratings.append((1, 1, 5, t1 + 1 + i))
        # u2: 20 条评分均为 3 分
        for i in range(20):
            ratings.append((2, 1 + (i % 4), 3, t1 - i))
        # u3: 19 条 3 分 + 1 条 4 分（movie 1: Action|Comedy）
        for i in range(19):
            ratings.append((3, 4, 3, t1 - 1 - i))
        ratings.append((3, 1, 4, t1))  # ts == T1 必须计入
        # u4: 16 条 2 分 + 2 条 4 分（movie 2: Action|Drama）+ 2 条 5 分（movie 3: Action）
        for i in range(16):
            ratings.append((4, 4, 2, t1 - 10 - i))
        ratings.append((4, 2, 4, t1 - 3))
        ratings.append((4, 2, 4, t1 - 2))
        ratings.append((4, 3, 5, t1 - 1))
        ratings.append((4, 3, 5, t1))
        # 孤儿用户 999: 25 条 <=T1
        for i in range(25):
            ratings.append((999, 1, 5, t1 - i))

        _write_clean_dataset(self.clean_dir, [1, 2, 3, 4], movies, ratings)
        res = P.build_iter4_profile_and_split(
            clean_dir=self.clean_dir, artifact_dir=self.art_dir,
            data_version='test-v1', profile_version='prof-t1',
            split_id='split-t1', t1=t1)

        dq = res['profile_meta']['data_quality']
        self.assertEqual(dq['eligible_users'], 2)
        self.assertEqual(dq['excluded_lt_min_ratings'], 1)
        self.assertEqual(dq['excluded_no_high_rating'], 1)
        self.assertEqual(dq['orphan_user_ratings_le_t1'], 25)
        self.assertEqual(res['profile_meta']['standardization'], 'none')
        self.assertEqual(res['profile_meta']['denominator_option'], 'A')

        bundle = P.load_iter4_profile_and_split(
            profile_version='prof-t1', split_id='split-t1',
            data_version='test-v1', t1=t1, artifact_dir=self.art_dir)
        self.assertEqual(sorted(bundle['profiles'].keys()), [3, 4])

        idx_action = P.FEATURE_ORDER.index('Action')
        idx_comedy = P.FEATURE_ORDER.index('Comedy')
        idx_drama = P.FEATURE_ORDER.index('Drama')

        v3 = bundle['profiles'][3]['vector']
        self.assertEqual(len(v3), 18)
        self.assertAlmostEqual(v3[idx_action], 1.0)
        self.assertAlmostEqual(v3[idx_comedy], 1.0)
        self.assertAlmostEqual(sum(v3), 2.0)  # 未标准化、未按类型总计数归一

        v4 = bundle['profiles'][4]['vector']
        self.assertAlmostEqual(v4[idx_action], 1.0)
        self.assertAlmostEqual(v4[idx_drama], 0.5)
        self.assertAlmostEqual(sum(v4), 1.5)
        # 原始值均 >= 0，确认未做 z-score 标准化（z-score 会出现负值）
        self.assertTrue(all(x >= 0.0 for x in v3 + v4))

    def test_global_split_cut_positions_seed42_reproducible_and_disjoint(self):
        # 测试 N=4727 对应冻结预检人数 3025 / 756 / 946
        uids_4727 = list(range(1, 4728))
        s1 = P.compute_global_split(uids_4727, seed=42)
        s2 = P.compute_global_split(list(reversed(uids_4727)), seed=42)
        self.assertEqual(s1, s2)
        self.assertEqual(len(s1['fit']), 3025)
        self.assertEqual(len(s1['validation']), 756)
        self.assertEqual(len(s1['test']), 946)
        self.assertEqual(s1['cut_fit'], 3025)
        self.assertEqual(s1['cut_val_end'], 3781)

        # 直接核对 Python stdlib random.Random(42).shuffle 一致性
        expected = list(range(1, 4728))
        random.Random(42).shuffle(expected)
        self.assertEqual(s1['fit'], sorted(expected[:3025]))
        self.assertEqual(s1['validation'], sorted(expected[3025:3781]))
        self.assertEqual(s1['test'], sorted(expected[3781:]))

        # 互斥与覆盖检查
        fset, vset, tset = set(s1['fit']), set(s1['validation']), set(s1['test'])
        self.assertFalse(fset & vset)
        self.assertFalse(fset & tset)
        self.assertFalse(vset & tset)
        self.assertEqual(fset | vset | tset, set(uids_4727))

        # 精确切分点边界（N=25 -> 16/4/5）
        s25 = P.compute_global_split(list(range(101, 126)), seed=42)
        self.assertEqual((len(s25['fit']), len(s25['validation']), len(s25['test'])),
                         (16, 4, 5))

    def test_genre_filter_boundary_4_vs_5_and_multi_genre_membership(self):
        t1 = 5000
        movies = [
            (10, 'Act (2000)', ['Action']),
            (11, 'Com (2000)', ['Comedy']),
            (12, 'ActCom (2000)', ['Action', 'Comedy']),
            (13, 'Dra (2000)', ['Drama']),
        ]
        # 构造 10 个基础合格用户：
        # 奇数用户：Action 高分 = 4（应被 Action 过滤掉），Comedy 高分 = 5（进入 Comedy）
        # 偶数用户：Action 高分 = 5 且 Comedy 高分 = 5（同时进入 Action 与 Comedy）
        users = list(range(1, 11))
        ratings = []
        for u in users:
            if u % 2 == 1:
                for i in range(4):
                    ratings.append((u, 10, 5, t1 - i))
                for i in range(5):
                    ratings.append((u, 11, 4, t1 - 10 - i))
                for i in range(11):
                    ratings.append((u, 13, 3, t1 - 30 - i))
            else:
                for i in range(5):
                    ratings.append((u, 12, 5, t1 - i))  # Action|Comedy
                for i in range(15):
                    ratings.append((u, 13, 2, t1 - 20 - i))

        _write_clean_dataset(self.clean_dir, users, movies, ratings)
        P.build_iter4_profile_and_split(
            clean_dir=self.clean_dir, artifact_dir=self.art_dir,
            data_version='test-v1', profile_version='prof-g',
            split_id='split-g', t1=t1)
        bundle = P.load_iter4_profile_and_split(
            profile_version='prof-g', split_id='split-g',
            data_version='test-v1', t1=t1, artifact_dir=self.art_dir)

        act = P.select_genre_splits(bundle, 'Action', min_high_ratings=5)
        com = P.select_genre_splits(bundle, 'Comedy', min_high_ratings=5)

        act_uids = [r['user_id'] for s in ('fit', 'validation', 'test') for r in act[s]]
        com_uids = [r['user_id'] for s in ('fit', 'validation', 'test') for r in com[s]]
        self.assertEqual(sorted(act_uids), [2, 4, 6, 8, 10])
        self.assertEqual(sorted(com_uids), list(range(1, 11)))
        # 同一偶数用户出现在两个类型组，且所在全局划分集合不变
        for s in ('fit', 'validation', 'test'):
            act_s = {r['user_id'] for r in act[s]}
            com_s = {r['user_id'] for r in com[s]}
            self.assertTrue(act_s.issubset(com_s))
            self.assertTrue(act_s.issubset(set(bundle['splits'][s])))

    def test_load_missing_or_version_mismatch_raises_data_unavailable(self):
        with self.assertRaises(P.Iter4DataUnavailableError):
            P.load_iter4_profile_and_split(
                profile_version='nonexistent', split_id='nonexistent',
                artifact_dir=self.art_dir)

        # 构建后检查 data_version / t1 不匹配报错
        t1 = 2000
        movies = [(1, 'A (2000)', ['Action'])]
        ratings = [(1, 1, 5, t1 - i) for i in range(20)]
        _write_clean_dataset(self.clean_dir, [1], movies, ratings)
        P.build_iter4_profile_and_split(
            clean_dir=self.clean_dir, artifact_dir=self.art_dir,
            data_version='v-actual', profile_version='p1',
            split_id='s1', t1=t1)
        with self.assertRaises(P.Iter4DataUnavailableError):
            P.load_iter4_profile_and_split(
                profile_version='p1', split_id='s1',
                data_version='v-wrong', t1=t1, artifact_dir=self.art_dir)
        with self.assertRaises(P.Iter4DataUnavailableError):
            P.load_iter4_profile_and_split(
                profile_version='p1', split_id='s1',
                data_version='v-actual', t1=t1 + 1, artifact_dir=self.art_dir)


if __name__ == '__main__':
    unittest.main()
