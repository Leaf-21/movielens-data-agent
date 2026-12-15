# -*- coding: utf-8 -*-
"""结果解释单测（大模型主路径，模板已移除）。

团队决定（2026-10-21）：追问的语言表达一律交给大模型，不再用关键词模板。
因此本文件验证的是新契约：

  · 大模型不可用  -> source='unavailable'，文本明确说明不可用，**不伪造答案**
  · 大模型可用    -> source='llm'，且传给模型的证据只含真实结果字段
  · 未完成/已失败 -> source='state'，如实报告状态与失败环节（不消耗模型调用）
  · 分析任务证据  -> assignments 只含本次请求用户、coordinates 只给样例（控体积）
"""

import json
import unittest
from unittest import mock

import _paths  # noqa: F401
import config
import explainer
import result_builder
from fake_hadoop import AFTER_METRICS  # noqa: F401  (夹具来源标记)
from fake_hadoop import AFTER_SCORES, BEFORE_METRICS, BEFORE_SCORES, CLEAN_STATS
from models import PENDING, RUNNING, SUCCESS, FAILED


def _success_record():
    cfg = config.load_rules()
    state = {
        '_state': 'AFTER_DONE',
        'before_metrics': dict(BEFORE_METRICS),
        'before_scores': dict(BEFORE_SCORES),
        'before_details': {},
        'clean_statistics': dict(CLEAN_STATS),
        'after_metrics': {'ratings_total': 999, 'movies_total': 100,
                          'users_total': 60, 'users_u_zip_bad': 0,
                          'movies_m_title_nonascii': 3},
        'after_scores': dict(AFTER_SCORES),
        'after_details': {},
    }
    result = result_builder.build('task_exp1', state, cfg, True)
    result['status'] = SUCCESS
    return {'task_id': 'task_exp1', 'status': SUCCESS, 'stage': 'COMPLETED',
            'message': '', 'prompt': 'p', 'plan': {'notes': []},
            'error': None, 'result': result,
            'created_at': '', 'updated_at': ''}


def _analysis_record(gap=False):
    """最小可用的迭代二分析任务记录（聚类）。"""
    assignments = [{'user_id': 1161, 'cluster_id': 0, 'status': 'SUCCESS',
                    'reliability_low': False, 'distance_to_centroid': 1.234},
                   {'user_id': 1162, 'cluster_id': None,
                    'status': 'NO_TRAIN_HISTORY', 'reliability_low': True,
                    'distance_to_centroid': None}]
    if gap:
        # 造一批"请求用户之外"的归属，用于验证证据裁剪
        assignments += [{'user_id': 9000 + i, 'cluster_id': i % 3,
                         'status': 'SUCCESS'} for i in range(500)]
    result = {
        'task_id': 'task_an1', 'task_type': 'clustering', 'status': SUCCESS,
        'data_version': 'movielens-1m-v2-clean-v1', 'profile_version': 'profile-v1',
        'analysis_version': 'iter2-analysis-v1', 'T1': '2000-11-22',
        'T2': '2000-12-10', 'requested_user_ids': [1161, 1162],
        'result_versions': {'clustering_kmeans': 'res-x'},
        'results': [{
            'algorithm': 'kmeans', 'algorithm_tool': 'clustering_kmeans',
            'model_version': 'mdl-x', 'result_version': 'res-x',
            'parameters': {'k': 6},
            'metrics': {'k_selected': 6, 'silhouette_full': 0.11986815299158346,
                        'davies_bouldin_full': 1.9345, 'n_fit_users': 4783},
            'assignments': assignments,
            'cluster_summaries': [{'cluster_id': 0, 'size': 977,
                                   'avg_rating_mean': 3.7609,
                                   'summary_basis': '群内真实统计'}],
            'coordinates': [{'user_id': 1, 'x': 0.1, 'y': 0.2}] * 120,
            'limitations': ['轮廓系数偏低'],
        }],
    }
    return {'task_id': 'task_an1', 'status': SUCCESS, 'stage': 'COMPLETED',
            'task_type': 'clustering', 'message': '', 'plan': {'notes': []},
            'error': None, 'result': result,
            'created_at': '', 'updated_at': ''}


def _graph_record(n_communities=60):
    """最小可用的迭代三图挖掘任务记录（用于验证追问取证链路）。"""
    communities = []
    for i in range(n_communities):
        communities.append({
            'community_id': i,
            'size': 10 + i,
            'movie_ids': list(range(i * 10, i * 10 + 5)),
            'movie_ids_truncated': 5,
            'genre_distribution': {'Drama': 0.5},
            'representative_movies': [
                {'movie_id': 1, 'title': 'A', 'genres': ['Drama'],
                 'internal_weighted_degree': 99},
                {'movie_id': 2, 'title': 'B', 'genres': ['Comedy'],
                 'internal_weighted_degree': 88},
                {'movie_id': 3, 'title': 'C', 'genres': ['Action'],
                 'internal_weighted_degree': 77},
                {'movie_id': 4, 'title': 'D', 'genres': ['War'],
                 'internal_weighted_degree': 66},
            ],
            'summary': '摘要%d' % i,
            'summary_basis': '代表电影=社区内加权度最高',
            'structure_stats': {'n_members': 10 + i, 'internal_edges': 5},
            'subgraph': {'nodes': [1, 2], 'edges': [], 'truncated': 0},
        })
    envelope = {
        'algorithm_version': 'graph_mining-v1',
        'graph_version': '20261201_002',
        'projection_version': 'mp-1a5ffca0580d',
        'train_only': True,
        'result_version': 'gmres-x',
        'parameters': {'resolution': 1.0},
        'metrics': {'modularity': 0.0816, 'n_communities': n_communities,
                    'n_assigned_movies': 3443, 'largest_community_share': 0.26,
                    'definitions': {'modularity': 'Q 的定义长文本'}},
        'projection_stats': {'n_nodes': 3443, 'n_edges': 1883564},
        'communities': communities,
        'algorithm_source': 'Blondel 2008',
    }
    return {'task_id': 'task_gm1', 'status': SUCCESS, 'stage': 'COMPLETED',
            'task_type': 'graph_mining', 'message': '', 'plan': {'notes': []},
            'error': None, 'created_at': '', 'updated_at': '',
            'result': {'task_type': 'graph_mining', 'results': [envelope]}}


def _recommendation_record():
    """迭代三推荐任务：算法产物嵌在 results[i].result 下（回归夹具）。"""
    payload = {
        'user_id': '1208',
        'user_group': 'g3',
        'recommendations': [{
            'rank': 1,
            'movie_id': '932',
            'title': 'Affair to Remember, An (1957)',
            'score': 15.858205795288086,
            'score_probability': 0.9999998703212923,
            'algorithm': 'kgat',
            'algorithm_version': '1.0.0',
            'evidence': [{
                'evidence_type': 'kg_two_hop_path',
                'source_node': 'User:1208',
                'relation': 'RATED',
                'target_node': 'Movie:2291',
                'source_record': 'ratings.dat:43946',
                'path': ['User:1208', 'RATED', 'Movie:2291',
                         'HAS_GENRE', 'Genre:Romance',
                         'HAS_GENRE', 'Movie:932'],
                'weight': 4,
            }],
        }],
        'score_semantics': '分数是模型原始 logit，不是电影质量分。',
        'limitations': ['score 未经概率校准。'],
    }
    envelope = {
        'algorithm': 'kgat',
        'algorithm_tool': 'recommendation_kgat',
        'algorithm_version': '1.0.0',
        'model_version': 'rm-617c406c0a',
        'result_version': 'rres-2686fb913a5e',
        'parameters': {'epochs': 5},
        'graph_version': '20261201_002',
        'train_only': True,
        'result': payload,
    }
    return {
        'task_id': 'task_rec1', 'status': SUCCESS, 'stage': 'COMPLETED',
        'task_type': 'recommendation', 'message': '',
        'plan': {'task_type': 'recommendation', 'user_id': 1208},
        'error': None, 'created_at': '', 'updated_at': '',
        'result': {
            'task_id': 'task_rec1', 'task_type': 'recommendation',
            'status': SUCCESS, 'data_version': 'movielens-1m-v2-clean-v1',
            'profile_version': 'profile-v1', 'T1': '2000-11-22',
            'T2': '2000-12-10', 'requested_user_ids': [],
            'result_versions': {'recommendation_kgat': 'rres-2686fb913a5e'},
            'results': [envelope],
        },
    }


class TestNoModel(unittest.TestCase):
    """没有配置大模型时的行为：明确不可用，绝不编造。"""

    def setUp(self):
        self._p = mock.patch.object(explainer.llm, 'enabled', return_value=False)
        self._p.start()
        self.addCleanup(self._p.stop)

    def test_returns_unavailable_with_explicit_message(self):
        text, source = explainer.answer(_success_record(), '准确性得分怎么样')
        self.assertEqual(source, 'unavailable')
        self.assertIn('未配置可用的语言模型', text)
        self.assertIn('.env', text)          # 给出修法
        # 不能伪造任何答案性内容
        self.assertNotIn('99.0000', text)

    def test_analysis_task_also_unavailable(self):
        text, source = explainer.answer(_analysis_record(), '群体0有什么特征')
        self.assertEqual(source, 'unavailable')
        self.assertIn('未配置可用的语言模型', text)


class TestModelPath(unittest.TestCase):
    """配置了大模型时：答案完全由模型给出，证据只含真实字段。"""

    def setUp(self):
        self._p = mock.patch.object(explainer.llm, 'enabled', return_value=True)
        self._p.start()
        self.addCleanup(self._p.stop)

    def test_answer_comes_from_model(self):
        with mock.patch.object(explainer.llm, 'answer_question',
                               return_value='模型给的回答') as m:
            text, source = explainer.answer(_success_record(), '总体情况如何')
        self.assertEqual(source, 'llm')
        self.assertEqual(text, '模型给的回答')
        self.assertTrue(m.called)

    def test_llm_failure_reports_unavailable_not_fake_answer(self):
        with mock.patch.object(explainer.llm, 'answer_question', return_value=None):
            text, source = explainer.answer(_success_record(), '随便问')
        self.assertEqual(source, 'unavailable')
        self.assertIn('调用语言模型失败', text)

    def test_clean_evidence_carries_real_numbers(self):
        captured = {}

        def fake(q, ev, **kw):
            captured['ev'] = ev
            return 'ok'

        with mock.patch.object(explainer.llm, 'answer_question', side_effect=fake):
            explainer.answer(_success_record(), '得分')
        ev = captured['ev']
        self.assertEqual(ev['before_score'], BEFORE_SCORES)
        self.assertEqual(ev['after_score'], AFTER_SCORES)
        self.assertIn('statistics', ev)
        # 证据里不得凭空出现真实数据集量级数字
        self.assertNotIn('1010132', json.dumps(ev, ensure_ascii=False))

    def test_analysis_evidence_trims_assignments_to_requested_users(self):
        captured = {}

        def fake(q, ev, **kw):
            captured['ev'] = ev
            return 'ok'

        with mock.patch.object(explainer.llm, 'answer_question', side_effect=fake):
            explainer.answer(_analysis_record(gap=True), '用户1161属于哪个群体')
        algo = captured['ev']['algorithms'][0]
        ids = {a['user_id'] for a in algo['assignments']}
        self.assertEqual(ids, {1161, 1162})   # 只保留请求用户
        self.assertNotIn(9000, ids)

    def test_analysis_evidence_without_requested_users_keeps_sample(self):
        """没有请求用户时不能把全量归属塞进 prompt，保留前 50 条并标注总数。"""
        captured = {}
        rec = _analysis_record(gap=True)
        rec['result']['requested_user_ids'] = []

        def fake(q, ev, **kw):
            captured['ev'] = ev
            return 'ok'

        with mock.patch.object(explainer.llm, 'answer_question',
                               side_effect=fake):
            explainer.answer(rec, '整体情况')
        algo = captured['ev']['algorithms'][0]
        self.assertEqual(len(algo['assignments']), 50)
        self.assertEqual(algo['assignments_truncated'], 452)


    def test_analysis_evidence_coordinates_sampled(self):
        captured = {}

        def fake(q, ev, **kw):
            captured['ev'] = ev
            return 'ok'

        with mock.patch.object(explainer.llm, 'answer_question', side_effect=fake):
            explainer.answer(_analysis_record(), '坐标怎么样')
        algo = captured['ev']['algorithms'][0]
        self.assertEqual(algo['coordinates_count'], 120)
        self.assertEqual(len(algo['coordinates_sample']), 5)
        self.assertNotIn('coordinates', algo)   # 全量坐标不进证据

    def test_analysis_evidence_keeps_key_metrics(self):
        captured = {}

        def fake(q, ev, **kw):
            captured['ev'] = ev
            return 'ok'

        with mock.patch.object(explainer.llm, 'answer_question', side_effect=fake):
            explainer.answer(_analysis_record(), '指标')
        algo = captured['ev']['algorithms'][0]
        self.assertEqual(algo['metrics']['silhouette_full'],
                         0.11986815299158346)
        self.assertEqual(algo['metrics']['n_fit_users'], 4783)
        self.assertEqual(algo['cluster_summaries'][0]['summary_basis'],
                         '群内真实统计')
        # 证据瘦身：metrics 里的说明性长文本不进 prompt（否则 prompt 过大、响应变慢）
        for prose in ('definition', 'k_selection_rule'):
            self.assertNotIn(prose, algo['metrics'])

    def test_graph_mining_evidence_keeps_versions_and_trims_communities(self):
        """迭代三图挖掘结果可追问：版本字段保留，社区按上限裁剪并标注总数。"""
        captured = {}

        def fake(q, ev, **kw):
            captured['ev'] = ev
            return 'ok'

        with mock.patch.object(explainer.llm, 'answer_question', side_effect=fake):
            explainer.answer(_graph_record(), '最大的社区是哪个')
        ev = captured['ev']
        self.assertEqual(ev['task_type'], 'graph_mining')
        algo = ev['algorithms'][0]
        self.assertEqual(algo['graph_version'], '20261201_002')
        self.assertEqual(algo['projection_version'], 'mp-1a5ffca0580d')
        self.assertTrue(algo['train_only'])
        self.assertEqual(algo['communities_total'], 60)
        self.assertEqual(len(algo['communities']), explainer._MAX_COMMUNITIES)
        self.assertEqual(algo['communities_truncated'], 50)
        # 子图与说明性长文本不进 prompt
        self.assertNotIn('subgraph', algo['communities'][0])
        self.assertNotIn('definition', algo['metrics'])
        # 代表电影按 _MAX_REP_MOVIES 裁剪并给出原始数量
        self.assertEqual(len(algo['communities'][0]['representative_movies']),
                         explainer._MAX_REP_MOVIES)
        self.assertEqual(
            algo['communities'][0]['representative_movies_total'], 4)


    def test_recommendation_nested_payload_reaches_evidence(self):
        """追问必须读到本次任务的推荐结果，而不是只看到外层空字段。"""
        captured = {}

        def fake(q, ev, **kw):
            captured['ev'] = ev
            return 'ok'

        with mock.patch.object(explainer.llm, 'answer_question',
                               side_effect=fake):
            explainer.answer(_recommendation_record(),
                             '为什么第一名会被推荐？请引用图谱证据说明。')
        ev = captured['ev']
        self.assertEqual(ev['task_type'], 'recommendation')
        self.assertEqual(ev['requested_user_ids'], ['1208'])
        algo = ev['algorithms'][0]
        self.assertEqual(algo['user_id'], '1208')
        self.assertEqual(algo['recommendations_total'], 1)
        rec = algo['recommendations'][0]
        self.assertEqual(rec['rank'], 1)
        self.assertEqual(rec['movie_id'], '932')
        self.assertEqual(rec['evidence'][0]['source_record'],
                         'ratings.dat:43946')
        self.assertEqual(rec['evidence'][0]['path'][0], 'User:1208')
        # 每条推荐重复的 parameters 不进入 prompt
        self.assertNotIn('parameters', rec)

    def test_failed_task_conversation_uses_model_with_error_evidence(self):
        captured = {}

        def fake(q, ev, **kw):
            captured['ev'] = ev
            return '模型解释失败原因'

        rec = {'task_id': 't_fail', 'task_type': 'clustering',
               'status': FAILED, 'stage': 'CLUSTER_FIT',
               'message': '聚类失败', 'prompt': '对用户 1 聚类',
               'plan': {'task_type': 'clustering', 'notes': ['模型选择 kmeans']},
               'error': {'code': 'ALGORITHM_ERROR', 'message': '样本不足',
                         'stage': 'CLUSTER_FIT'},
               'result': None, 'created_at': '', 'updated_at': ''}
        with mock.patch.object(explainer.llm, 'answer_question',
                               side_effect=fake) as m:
            text, source = explainer.answer(rec, '为什么失败？怎么处理？')
        self.assertTrue(m.called)
        self.assertEqual(source, 'llm')
        self.assertEqual(text, '模型解释失败原因')
        ev = captured['ev']
        self.assertEqual(ev['status'], FAILED)
        self.assertEqual(ev['stage'], 'CLUSTER_FIT')
        self.assertEqual(ev['error']['code'], 'ALGORITHM_ERROR')
        self.assertIn('样本不足', ev['error']['message'])
        self.assertIn('failure_guidance', ev)

    def test_failed_task_with_partial_result_includes_evidence(self):
        captured = {}
        base = _success_record()
        rec = dict(base, status=FAILED,
                   error={'code': 'QUALITY_SCORE_ERROR',
                          'message': '清洗后评分失败', 'stage': 'AFTER_SCORE'})

        def fake(q, ev, **kw):
            captured['ev'] = ev
            return '部分结果仍然有效'

        with mock.patch.object(explainer.llm, 'answer_question',
                               side_effect=fake):
            text, source = explainer.answer(rec, '哪些结果还有效？')
        self.assertEqual(source, 'llm')
        self.assertIn('partial_result', captured['ev'])
        self.assertEqual(captured['ev']['partial_result']['before_score'],
                         BEFORE_SCORES)

    def test_running_and_pending_conversation_uses_model(self):
        for status, stage in ((RUNNING, 'CLUSTER_FIT'), (PENDING, None)):
            with self.subTest(status=status):
                captured = {}

                def fake(q, ev, **kw):
                    captured['ev'] = ev
                    return '当前状态回答'

                rec = {'task_id': 't', 'task_type': 'clustering',
                       'status': status, 'stage': stage,
                       'message': '执行中', 'plan': {'notes': ['理解']},
                       'error': None, 'result': None,
                       'created_at': '', 'updated_at': ''}
                with mock.patch.object(explainer.llm, 'answer_question',
                                       side_effect=fake) as m:
                    text, source = explainer.answer(rec, '现在到哪一步了？')
                self.assertTrue(m.called)
                self.assertEqual(source, 'llm')
                self.assertEqual(text, '当前状态回答')
                self.assertEqual(captured['ev']['status'], status)
                self.assertEqual(captured['ev']['stage'], stage)


class TestStateRecords(unittest.TestCase):
    """未完成 / 已失败：如实报告状态，不消耗模型调用。"""

    def test_failed_record_explains_stage_and_guidance(self):
        rec = {'task_id': 't', 'status': FAILED, 'stage': 'CLEANING',
               'message': '失败', 'plan': {}, 'created_at': '', 'updated_at': '',
               'error': {'code': 'HADOOP_EXECUTION_ERROR',
                         'message': '模拟：清洗作业执行失败', 'stage': 'CLEANING'},
               'result': None}
        text, source = explainer.answer(rec, '现在怎么样了')
        self.assertEqual(source, 'state')
        self.assertIn('FAILED', text)
        self.assertIn('CLEANING', text)
        self.assertIn('清洗作业执行失败', text)
        self.assertIn('检查 Hadoop 服务', text)

    def test_failed_with_partial_result(self):
        base = _success_record()
        rec = dict(base, status=FAILED,
                   error={'code': 'QUALITY_SCORE_ERROR',
                          'message': '清洗后评分失败', 'stage': 'AFTER_SCORE'})
        text, source = explainer.answer(rec, '发生了什么')
        self.assertEqual(source, 'state')
        self.assertIn('真实结果仍然有效', text)
        self.assertIn('null，不代表 0', text)

    def test_failed_does_not_call_model(self):
        rec = {'task_id': 't', 'status': FAILED, 'stage': 'CLEANING',
               'message': '失败', 'plan': {}, 'error': {'code': 'INTERNAL_ERROR',
                                                        'message': 'x'},
               'result': None, 'created_at': '', 'updated_at': ''}
        with mock.patch.object(explainer.llm, 'answer_question') as m:
            explainer.answer(rec, '为什么失败')
        self.assertFalse(m.called)

    def test_running_record(self):
        rec = {'task_id': 't', 'status': RUNNING, 'stage': 'CLEANING',
               'message': '', 'plan': {'notes': ['将执行清洗']}, 'error': None,
               'result': None, 'created_at': '', 'updated_at': ''}
        text, source = explainer.answer(rec, '得分多少')
        self.assertEqual(source, 'state')
        self.assertIn('尚未完成', text)
        self.assertIn('CLEANING', text)

    def test_pending_record(self):
        rec = {'task_id': 't', 'status': PENDING, 'stage': None,
               'message': '', 'plan': {}, 'error': None, 'result': None,
               'created_at': '', 'updated_at': ''}
        text, source = explainer.answer(rec, '得分多少')
        self.assertEqual(source, 'state')
        self.assertIn('排队中', text)


class TestSummarize(unittest.TestCase):
    """summarize 仍保留：失败任务的部分结果说明要用它（事实陈述，非模板答案）。"""

    def test_summarize_no_cleaning_shows_null_note(self):
        cfg = config.load_rules()
        state = {'before_metrics': dict(BEFORE_METRICS),
                 'before_scores': dict(BEFORE_SCORES), 'before_details': {}}
        result = result_builder.build('task_s', state, cfg, False)
        joined = '\n'.join(explainer.summarize(result))
        self.assertIn('未执行清洗', joined)
        self.assertIn('原始数据总量', joined)


if __name__ == '__main__':
    unittest.main()
