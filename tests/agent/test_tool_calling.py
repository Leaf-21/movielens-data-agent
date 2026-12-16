# -*- coding: utf-8 -*-
"""大模型工具调用链路测试（tool_catalog / llm tool client / agent_planner）。

全部使用确定性 fake 模型响应，不访问真实大模型。
"""

import os
import unittest
from unittest import mock

import _paths  # noqa: F401
import analysis_fixture as fx
import tool_planner_fixture

import agent_planner  # noqa: E402
import config  # noqa: E402
import llm  # noqa: E402
import tool_catalog  # noqa: E402
from common import AnalysisError  # noqa: E402


_CLEAN_ENV = ('ML_LLM_PROVIDER', 'ML_LLM_API_KEY', 'ML_LLM_BASE_URL',
              'ML_LLM_MODEL', 'ML_LLM_TIMEOUT', 'ML_LLM_MAX_RETRIES',
              'ML_LLM_TEMPERATURE', 'ML_LLM_DISABLE',
              'ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_BASE_URL',
              'OPENAI_API_KEY')


def _clean_llm_env(**env):
    ctx = mock.patch.dict(os.environ,
                          {k: '' for k in _CLEAN_ENV}, clear=False)
    ctx.start()
    for k in _CLEAN_ENV:
        if not env.get(k):
            os.environ.pop(k, None)
    for k, v in env.items():
        if v:
            os.environ[k] = v
    return ctx


def _fake_response(tool_calls=None, content=None):
    return {
        'content': content,
        'tool_calls': tool_calls or [],
        'finish_reason': 'tool_calls' if tool_calls else 'stop',
        'usage': {'prompt_tokens': 1, 'completion_tokens': 1,
                  'total_tokens': 2},
        'model': 'fake-model',
        'provider': 'fake',
    }


def _tc(tc_id, name, arguments):
    return {'id': tc_id, 'name': name, 'arguments': arguments,
            'arguments_raw': '', 'parse_error': None}


class TestToolCatalog(unittest.TestCase):

    def test_covers_all_registered_analysis_tools(self):
        acfg = config.load_analysis()
        tools = tool_catalog.all_openai_tools(acfg)
        names = sorted(t['function']['name'] for t in tools)
        self.assertEqual(names, sorted([
            'clustering_dbscan', 'clustering_kmeans',
            'classification_cart', 'classification_gnb',
            'dimensionality_reduction_pca', 'dimensionality_reduction_tsne',
            'graph_mining_louvain', 'graph_mining_lpa',
            'link_analysis_pagerank', 'link_analysis_random_walk',
            'recommendation_wide_deep', 'recommendation_kgat',
        ]))
        for t in tools:
            fn = t['function']
            self.assertTrue(fn.get('description'))
            params = fn['parameters']
            self.assertEqual(params['type'], 'object')
            self.assertIsInstance(params['properties'], dict)

    def test_parameter_ranges_from_analysis_json(self):
        kmeans = tool_catalog.tool_input_schema('clustering', 'kmeans')
        k = kmeans['properties']['parameters']['properties']['k']
        self.assertEqual(k['minimum'], 2)
        self.assertEqual(k['maximum'], 30)
        self.assertEqual(k['type'], 'integer')
        self.assertIn('user_ids', kmeans['required'])

        classification = tool_catalog.tool_input_schema(
            'classification', 'gnb')
        self.assertEqual(sorted(classification['required']),
                         ['movie_id', 'user_id'])

        rec = tool_catalog.tool_input_schema('recommendation', 'kgat')
        self.assertIn('user_id', rec['required'])
        self.assertIn('top_k', rec['properties'])

    def test_resolve_tool_rejects_other_category(self):
        acfg = config.load_analysis()
        self.assertEqual(tool_catalog.resolve_tool(
            'clustering', 'clustering_kmeans', acfg), 'kmeans')
        self.assertIsNone(tool_catalog.resolve_tool(
            'clustering', 'classification_gnb', acfg))


class TestLLMToolClient(unittest.TestCase):

    def setUp(self):
        import llm as _llm
        self.llm = _llm
        self.tools = tool_catalog.openai_tools('clustering')

    def test_openai_tools_request_and_response(self):
        ctx = _clean_llm_env(ML_LLM_PROVIDER='openai',
                             ML_LLM_API_KEY='sk-test',
                             ML_LLM_BASE_URL='http://llm.local/v1',
                             ML_LLM_MODEL='m1')
        self.addCleanup(ctx.stop)
        captured = {}

        def fake_post(url, body, headers, timeout):
            captured.update(url=url, body=body, headers=headers)
            return {
                'id': 'resp-1',
                'model': 'm1',
                'choices': [{
                    'message': {
                        'role': 'assistant',
                        'content': None,
                        'tool_calls': [{
                            'id': 'call_a',
                            'type': 'function',
                            'function': {
                                'name': 'clustering_kmeans',
                                'arguments': '{"user_ids":[1,2],"parameters":{"k":3}}',
                            },
                        }],
                    },
                    'finish_reason': 'tool_calls',
                }],
                'usage': {'prompt_tokens': 10, 'completion_tokens': 4,
                          'total_tokens': 14},
            }

        with mock.patch.object(self.llm, '_post_json',
                               side_effect=fake_post):
            res = self.llm.chat_with_tools(
                [{'role': 'system', 'content': 'S'},
                 {'role': 'user', 'content': 'U'}],
                self.tools, max_tokens=512)

        self.assertTrue(captured['url'].endswith('/chat/completions'))
        self.assertEqual(captured['body']['tool_choice'], 'auto')
        self.assertEqual(len(captured['body']['tools']), 2)
        self.assertEqual(captured['body']['messages'][0]['role'], 'system')
        self.assertEqual(res['finish_reason'], 'tool_calls')
        self.assertEqual(res['tool_calls'][0]['name'], 'clustering_kmeans')
        self.assertEqual(res['tool_calls'][0]['arguments'],
                         {'user_ids': [1, 2], 'parameters': {'k': 3}})
        self.assertIsNone(res['tool_calls'][0]['parse_error'])
        self.assertEqual(res['usage']['total_tokens'], 14)

    def test_anthropic_tools_request_and_response(self):
        ctx = _clean_llm_env(ML_LLM_PROVIDER='anthropic',
                             ML_LLM_API_KEY='sk-ant-test',
                             ML_LLM_MODEL='claude-test')
        self.addCleanup(ctx.stop)
        captured = {}

        def fake_post(url, body, headers, timeout):
            captured.update(url=url, body=body, headers=headers)
            return {
                'id': 'msg-1',
                'model': 'claude-test',
                'stop_reason': 'tool_use',
                'content': [
                    {'type': 'text', 'text': '选择聚类工具'},
                    {'type': 'tool_use', 'id': 'toolu_1',
                     'name': 'clustering_kmeans',
                     'input': {'user_ids': [1]}},
                ],
                'usage': {'input_tokens': 12, 'output_tokens': 3},
            }

        with mock.patch.object(self.llm, '_post_json',
                               side_effect=fake_post):
            res = self.llm.chat_with_tools(
                [{'role': 'system', 'content': '系统'},
                 {'role': 'user', 'content': '用户'}],
                self.tools)

        self.assertTrue(captured['url'].endswith('/v1/messages'))
        self.assertEqual(captured['body']['system'], '系统')
        tools_by_name = {t['name']: t for t in captured['body']['tools']}
        self.assertIn('clustering_kmeans', tools_by_name)
        self.assertIn('input_schema',
                      tools_by_name['clustering_kmeans'])
        self.assertEqual(res['content'], '选择聚类工具')
        self.assertEqual(res['tool_calls'][0]['name'], 'clustering_kmeans')
        self.assertEqual(res['tool_calls'][0]['arguments'],
                         {'user_ids': [1]})
        self.assertEqual(res['usage']['prompt_tokens'], 12)
        self.assertEqual(res['usage']['completion_tokens'], 3)

    def test_chat_with_tools_none_when_disabled(self):
        ctx = _clean_llm_env()
        self.addCleanup(ctx.stop)
        self.assertIsNone(self.llm.chat_with_tools(
            [{'role': 'user', 'content': 'x'}], self.tools))

    def test_chat_with_tools_none_on_http_error(self):
        ctx = _clean_llm_env(ML_LLM_PROVIDER='openai',
                             ML_LLM_API_KEY='sk-test')
        self.addCleanup(ctx.stop)
        with mock.patch.object(self.llm, '_post_json',
                               side_effect=RuntimeError('HTTP 500 boom')):
            self.assertIsNone(self.llm.chat_with_tools(
                [{'role': 'user', 'content': 'x'}], self.tools))

    def test_classify_chat_action(self):
        ctx = _clean_llm_env(ML_LLM_PROVIDER='openai',
                             ML_LLM_API_KEY='sk-test')
        self.addCleanup(ctx.stop)
        with mock.patch.object(
                self.llm, '_call',
                return_value='```json\n{"action":"new_task","reason":"换新目标"}\n```'):
            res = self.llm.classify_chat_action(
                '给用户1161推荐一部电影',
                {'task_type': 'recommendation', 'status': 'FAILED'})
        self.assertEqual(res, {'action': 'new_task', 'reason': '换新目标'})

        with mock.patch.object(
                self.llm, '_call',
                return_value='{"action":"followup","reason":"解释失败"}'):
            res2 = self.llm.classify_chat_action(
                '为什么失败', {'task_type': 'recommendation', 'status': 'FAILED'})
        self.assertEqual(res2['action'], 'followup')

        with mock.patch.object(self.llm, '_call', return_value='bad'):
            self.assertIsNone(self.llm.classify_chat_action('随便', {}))


class TestAgentPlanner(unittest.TestCase):

    def _plan_with_response(self, slug, req, response):
        with mock.patch.object(llm, 'enabled', return_value=True), \
                mock.patch.object(llm, 'chat_with_tools',
                                  return_value=response):
            return agent_planner.plan_analysis(slug, req)

    def test_unavailable_llm_raises_llm_unavailable(self):
        with fx.install():
            with mock.patch.object(llm, 'enabled', return_value=False), \
                    mock.patch.object(llm, 'diagnose',
                                      return_value={'reason': '未配置任何凭据'}):
                with self.assertRaises(AnalysisError) as cm:
                    agent_planner.plan_analysis(
                        'clustering', {'query': '聚类用户 1', 'user_ids': [1]})
            self.assertEqual(cm.exception.code, 'LLM_UNAVAILABLE')
            self.assertIn('未配置任何凭据', cm.exception.message)

    def test_no_tool_call_is_invalid_request(self):
        with fx.install():
            with self.assertRaises(AnalysisError) as cm:
                self._plan_with_response(
                    'clustering', {'query': '聚类一下用户们'},
                    _fake_response(content='请提供用户 ID'))
            self.assertEqual(cm.exception.code, 'INVALID_REQUEST')
            self.assertIn('请提供用户 ID', cm.exception.message)

    def test_unknown_tool_is_invalid_tool_call(self):
        with fx.install():
            with self.assertRaises(AnalysisError) as cm:
                self._plan_with_response(
                    'clustering', {'query': 'x', 'user_ids': [1]},
                    _fake_response([_tc('c1', 'recommendation_kgat',
                                        {'user_id': 1})]))
            self.assertEqual(cm.exception.code, 'INVALID_TOOL_CALL')

    def test_missing_required_args_is_invalid_tool_call(self):
        with fx.install():
            with self.assertRaises(AnalysisError) as cm:
                self._plan_with_response(
                    'clustering', {'query': 'x'},
                    _fake_response([_tc('c1', 'clustering_kmeans', {})]))
            self.assertEqual(cm.exception.code, 'INVALID_TOOL_CALL')

    def test_duplicate_tool_is_rejected(self):
        with fx.install():
            with self.assertRaises(AnalysisError) as cm:
                self._plan_with_response(
                    'clustering', {'query': 'x', 'user_ids': [1]},
                    _fake_response([
                        _tc('c1', 'clustering_kmeans', {'user_ids': [1]}),
                        _tc('c2', 'clustering_kmeans', {'user_ids': [1]}),
                    ]))
            self.assertEqual(cm.exception.code, 'INVALID_TOOL_CALL')

    def test_clustering_dual_tool_calls_merge_into_plan(self):
        with fx.install():
            plan = self._plan_with_response(
                'clustering',
                {'query': '把这几个用户聚类分组', 'user_ids': [1, 4, 7, 8]},
                _fake_response([
                    _tc('c1', 'clustering_dbscan', {'user_ids': [1, 4, 7, 8]}),
                    _tc('c2', 'clustering_kmeans',
                        {'user_ids': [1, 4, 7, 8], 'parameters': {'k': 3}}),
                ]))
            self.assertEqual(plan['task_type'], 'clustering')
            self.assertEqual(plan['algorithms'], ['dbscan', 'kmeans'])
            self.assertEqual(plan['parameters_by_algorithm']['kmeans'],
                             {'k': 3})
            self.assertEqual(plan['user_ids'], [1, 4, 7, 8])
            self.assertIn('对照', plan['notes'])
            trace = plan['agent_trace']
            self.assertEqual(trace['source'], 'llm_tool_calls')
            self.assertEqual([x['name'] for x in trace['tool_calls']],
                             ['clustering_dbscan', 'clustering_kmeans'])
            self.assertEqual(plan['routing_source'], 'llm_tool_calls')

    def test_clustering_single_tool_call(self):
        with fx.install():
            plan = self._plan_with_response(
                'clustering',
                {'query': '用 kmeans 聚类用户 1', 'user_ids': [1]},
                _fake_response([
                    _tc('c1', 'clustering_kmeans',
                        {'user_ids': [1], 'parameters': {'k': 2}}),
                ]))
            self.assertEqual(plan['algorithms'], ['kmeans'])
            self.assertEqual(plan['parameters_by_algorithm']['kmeans'],
                             {'k': 2})
            self.assertEqual(plan['classification_target'], None)
            self.assertIsInstance(plan['notes'], str)

    def test_validation_errors_propagate_through_router(self):
        with fx.install():
            with self.assertRaises(AnalysisError) as cm:
                self._plan_with_response(
                    'clustering', {'query': 'x', 'user_ids': [1]},
                    _fake_response([
                        _tc('c1', 'clustering_kmeans',
                            {'user_ids': [1], 'parameters': {'k': 1}}),
                    ]))
            self.assertEqual(cm.exception.code, 'INVALID_PARAMETER')

            with self.assertRaises(AnalysisError) as cm:
                self._plan_with_response(
                    'clustering', {'query': 'x', 'user_ids': [1],
                                   'data_version': 'bogus'},
                    _fake_response([
                        _tc('c1', 'clustering_kmeans',
                            {'user_ids': [1],
                             'data_version': 'bogus'}),
                    ]))
            self.assertEqual(cm.exception.code, 'VERSION_MISMATCH')

    def test_v3_tool_calls_merge_and_conflict_rejected(self):
        resp = _fake_response([
            _tc('c1', 'link_analysis_pagerank', {'target_movie_id': 1}),
            _tc('c2', 'link_analysis_random_walk', {'target_movie_id': 1}),
        ])
        plan = self._plan_with_response(
            'link-analysis', {'target_movie_id': 1}, resp)
        self.assertEqual(plan['task_type'], 'link_analysis')
        self.assertEqual(sorted(plan['algorithms']),
                         ['pagerank', 'random_walk'])
        self.assertIsInstance(plan['notes'], list)

        bad_resp = _fake_response([
            _tc('c1', 'link_analysis_pagerank', {'target_movie_id': 1}),
            _tc('c2', 'link_analysis_random_walk', {'target_movie_id': 2}),
        ])
        with self.assertRaises(AnalysisError) as cm:
            self._plan_with_response(
                'link-analysis', {'target_movie_id': 1}, bad_resp)
        self.assertEqual(cm.exception.code, 'INVALID_TOOL_CALL')

    def test_recommendation_tool_call(self):
        plan = self._plan_with_response(
            'recommendation', {'user_id': 1, 'top_k': 3},
            _fake_response([
                _tc('c1', 'recommendation_wide_deep',
                    {'user_id': 1, 'top_k': 3}),
            ]))
        self.assertEqual(plan['task_type'], 'recommendation')
        self.assertEqual(plan['algorithms'], ['wide_deep'])
        self.assertEqual(plan['user_id'], 1)
        self.assertEqual(plan['top_k'], 3)

    def test_fake_fixture_roundtrip_messages(self):
        """确认测试夹具能正确还原 planner 发出的结构化请求。"""
        with fx.install():
            messages = agent_planner._build_messages(
                'clustering', {'query': '用 kmeans 给用户 1 聚类',
                               'user_ids': [1]})
            tools = tool_catalog.openai_tools('clustering')
            resp = tool_planner_fixture.tool_planner_response(messages, tools)
            self.assertEqual(len(resp['tool_calls']), 1)
            self.assertEqual(resp['tool_calls'][0]['name'],
                             'clustering_kmeans')


class TestUnifiedPlanner(unittest.TestCase):
    """统一自然语言入口：模型识别任务类别并跨类别选择工具。"""

    def _run(self, req):
        with fx.install():
            with mock.patch.object(llm, 'enabled', return_value=True), \
                    mock.patch.object(
                        llm, 'chat_with_tools',
                        side_effect=lambda messages, tools=None, max_tokens=2048:
                            tool_planner_fixture.tool_planner_response(
                                messages, tools)):
                return agent_planner.plan_unified(req)

    def test_natural_language_routes_to_cleaning(self):
        plan = self._run({'query': '请评估数据质量，不清洗，重点看完整性和重复问题'})
        self.assertEqual(plan['task_type'], 'cleaning')
        self.assertFalse(plan['do_clean'])
        self.assertEqual(plan['focus_dimensions'], ['complete', 'unique'])
        self.assertEqual(plan['routing_source'], 'llm_tool_calls')
        self.assertEqual(
            plan['agent_trace']['tool_calls'][0]['name'], 'cleaning_pipeline')
        self.assertIsInstance(plan['notes'], list)

    def test_natural_language_routes_to_clustering(self):
        plan = self._run({'query': '请对用户 1 和用户 4 做聚类分析'})
        self.assertEqual(plan['task_type'], 'clustering')
        self.assertEqual(plan['algorithms'], ['dbscan', 'kmeans'])
        self.assertEqual(plan['user_ids'], [1, 4])
        self.assertEqual(
            [tc['name'] for tc in plan['agent_trace']['tool_calls']],
            ['clustering_dbscan', 'clustering_kmeans'])

    def test_mixed_categories_rejected(self):
        resp = _fake_response([
            _tc('c1', 'clustering_kmeans', {'user_ids': [1]}),
            _tc('c2', 'classification_gnb',
                {'user_id': 1, 'movie_id': 1}),
        ])
        with mock.patch.object(llm, 'enabled', return_value=True), \
                mock.patch.object(llm, 'chat_with_tools', return_value=resp):
            with self.assertRaises(AnalysisError) as cm:
                agent_planner.plan_unified(
                    {'query': '聚类并预测分类', 'user_ids': [1],
                     'user_id': 1, 'movie_id': 1})
        self.assertEqual(cm.exception.code, 'INVALID_TOOL_CALL')
        self.assertIn('多个任务类别', cm.exception.message)

    def test_missing_query_invalid(self):
        with fx.install():
            with self.assertRaises(AnalysisError) as cm:
                agent_planner.plan_unified({})
        self.assertEqual(cm.exception.code, 'INVALID_REQUEST')

    def test_unified_unrelated_input_becomes_chat_plan(self):
        resp = _fake_response(content='你好！我可以帮你做数据分析。')
        with fx.install():
            with mock.patch.object(llm, 'enabled', return_value=True), \
                    mock.patch.object(llm, 'chat_with_tools', return_value=resp):
                plan = agent_planner.plan_unified({'query': '你好'})
        self.assertEqual(plan['task_type'], 'chat')
        self.assertIn('你好', plan['reply'])
        self.assertEqual(plan['agent_trace']['tool_calls'], [])

    def test_task_type_hint_restricts_tools_and_uses_form_fields(self):
        captured = {}

        def fake_chat(messages, tools=None, max_tokens=2048):
            captured['tools'] = [t['function']['name'] for t in tools or []]
            captured['messages'] = messages
            return tool_planner_fixture.tool_planner_response(messages, tools)

        with fx.install():
            with mock.patch.object(llm, 'enabled', return_value=True), \
                    mock.patch.object(llm, 'chat_with_tools',
                                      side_effect=fake_chat):
                plan = agent_planner.plan_unified({
                    'query': '对用户 1 和用户 4 做聚类',
                    'task_type_hint': 'clustering',
                    'user_ids': [1, 4],
                    'algorithm': 'kmeans',
                    'parameters': {'k': 2},
                })
        self.assertEqual(sorted(captured['tools']),
                         ['clustering_dbscan', 'clustering_kmeans'])
        self.assertIn('"user_ids"', captured['messages'][1]['content'])
        self.assertIn('"algorithm"', captured['messages'][1]['content'])
        self.assertEqual(plan['task_type'], 'clustering')
        self.assertEqual(plan['algorithms'], ['kmeans'])
        self.assertEqual(plan['user_ids'], [1, 4])
        self.assertEqual(plan['parameters_by_algorithm']['kmeans'], {'k': 2})

    def test_unified_llm_unavailable(self):
        with fx.install():
            with mock.patch.object(llm, 'enabled', return_value=False), \
                    mock.patch.object(llm, 'diagnose',
                                      return_value={'reason': '未配置任何凭据'}):
                with self.assertRaises(AnalysisError) as cm:
                    agent_planner.plan_unified({'query': '聚类用户 1'})
        self.assertEqual(cm.exception.code, 'LLM_UNAVAILABLE')


if __name__ == '__main__':
    unittest.main()
