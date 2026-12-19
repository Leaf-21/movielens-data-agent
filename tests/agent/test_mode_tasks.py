# -*- coding: utf-8 -*-
"""通用标准/PTC 模式支持所有迭代任务的单测（mock 模型/工具，不访问网络）。"""

import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

import _paths  # noqa: F401

import api  # noqa: E402
import mode_runner  # noqa: E402
import models  # noqa: E402
import scheduler as sched_mod  # noqa: E402
from common import AnalysisError  # noqa: E402
from store import TaskStore  # noqa: E402


def _post(base, path, body):
    data = json.dumps(body, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(base + path, data=data, method='POST',
                                 headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode('utf-8'))


class _FakeScheduler(object):
    def __init__(self):
        self.submitted = []

    def submit(self, task_id):
        self.submitted.append(task_id)


class TestLegacyModeApi(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = TaskStore(self.tmp.name)
        self.sched = _FakeScheduler()
        patches = [
            mock.patch.object(api.llm, 'enabled', return_value=True),
            mock.patch.object(api.llm, 'display_name', return_value={
                'enabled': True, 'name': 'test-model',
                'model': 'test-model', 'provider': 'openai',
                'label': 'OpenAI'}),
            mock.patch.object(api.harness_model_client, 'default_model_id',
                              return_value='test-model'),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.httpd = api.make_server(self.store, None, self.sched,
                                     '127.0.0.1', 0)
        self.th = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.th.start()
        host, port = self.httpd.server_address[:2]
        self.base = 'http://%s:%d' % (host, port)

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def test_classification_ptc_creates_generic_mode_task(self):
        st, resp = _post(self.base, '/api/analysis/classification/tasks', {
            'query': '预测用户 1 对电影 1193 是否高分',
            'user_ids': [1],
            'movie_id': 1193,
            'data_version': 'movielens-1m-v2-clean-v1',
            'execution_mode': 'ptc',
        })
        self.assertEqual(st, 200)
        self.assertEqual(resp['status'], models.PENDING)
        self.assertEqual(resp['task_type'], 'classification')
        self.assertEqual(resp['mode'], 'PTC')
        rec = self.store.get(resp['task_id'])
        self.assertEqual(rec['plan']['runner'], 'mode')
        self.assertEqual(rec['plan']['mode'], 'PTC')
        self.assertEqual(rec['task_type'], 'classification')
        self.assertEqual(rec['plan']['tools_available'],
                         ['classification_cart', 'classification_gnb'])
        self.assertEqual(rec['plan']['request_context']['user_id'], 1)
        self.assertIn(resp['task_id'], self.sched.submitted)

    def test_classification_standard_uses_plan_analysis_with_mode(self):
        plan = {
            'task_type': 'classification', 'algorithms': ['gnb'],
            'user_ids': [1], 'notes': ['标准模式规划'],
            'agent_trace': {'source': 'llm_tool_calls',
                            'usage': {'prompt_tokens': 10,
                                      'completion_tokens': 2,
                                      'total_tokens': 12},
                            'tool_calls': []},
        }
        with mock.patch.object(api.agent_planner, 'plan_analysis',
                               return_value=plan) as m:
            st, resp = _post(self.base, '/api/analysis/classification/tasks', {
                'query': '预测用户 1 对电影 1193 是否高分',
                'user_ids': [1], 'movie_id': 1193,
                'execution_mode': 'standard',
            })
        self.assertEqual(st, 200)
        self.assertEqual(resp['mode'], 'STANDARD')
        self.assertTrue(m.called)
        rec = self.store.get(resp['task_id'])
        self.assertIsNone(rec['plan'].get('runner'))
        self.assertEqual(rec['plan']['mode'], 'STANDARD')

    def test_clustering_iter2_ptc_not_routed_to_iter4_harness(self):
        st, resp = _post(self.base, '/api/analysis/clustering/tasks', {
            'query': '对用户 1161 和 1162 做 K-means 聚类',
            'user_ids': [1161, 1162],
            'data_version': 'movielens-1m-v2-clean-v1',
            'execution_mode': 'ptc',
            'analysis_engine': 'iter2',
        })
        self.assertEqual(st, 200)
        rec = self.store.get(resp['task_id'])
        self.assertEqual(rec['plan']['runner'], 'mode')
        self.assertIsNone(rec['plan'].get('tool_hint'))
        self.assertEqual(rec['plan']['analysis_engine'], 'iter2')
        self.assertEqual(rec['plan']['tools_available'],
                         ['clustering_dbscan', 'clustering_kmeans'])

    def test_clustering_iter2_standard_not_routed_to_iter4_harness(self):
        plan = {'task_type': 'clustering', 'algorithms': ['kmeans'],
                'user_ids': [1161], 'notes': ['iter2']}
        with mock.patch.object(api.agent_planner, 'plan_analysis',
                               return_value=plan):
            st, resp = _post(self.base, '/api/analysis/clustering/tasks', {
                'query': '对用户 1161 做 K-means 聚类',
                'user_ids': [1161],
                'execution_mode': 'standard',
                'analysis_engine': 'iter2',
            })
        self.assertEqual(st, 200)
        rec = self.store.get(resp['task_id'])
        self.assertIsNone(rec['plan'].get('runner'))
        self.assertEqual(rec['plan']['analysis_engine'], 'iter2')
        self.assertEqual(rec['plan']['mode'], 'STANDARD')

    def test_clustering_iter4_still_uses_iter4_harness(self):
        with mock.patch.object(
                api.harness_real_tools, 'describe_real_tool_status',
                return_value={'evaluate_kmeans_for_genre':
                              {'available': True}}):
            st, resp = _post(self.base, '/api/analysis/clustering/tasks', {
                'query': '对 Action 执行 K-means 单类型评估',
                'execution_mode': 'ptc',
                'analysis_engine': 'iter4',
            })
        self.assertEqual(st, 200)
        rec = self.store.get(resp['task_id'])
        self.assertEqual(rec['plan']['runner'], 'harness')
        self.assertEqual(rec['plan']['tool_hint'],
                         'evaluate_kmeans_for_genre')

    def test_v3_recommendation_ptc_checks_graph_and_creates_mode_task(self):
        gst = {'graph_version': 'g1', 'schema_version': 's1',
               'train_cutoff': 'T1', 'entity_counts': {},
               'relationship_counts': {}}
        with mock.patch.object(api.graph_state, 'check',
                               return_value=gst):
            st, resp = _post(self.base, '/api/analysis/recommendation/tasks', {
                'query': '给用户 1208 推荐 5 部电影',
                'user_id': 1208, 'top_k': 5,
                'execution_mode': 'ptc',
            })
        self.assertEqual(st, 200)
        self.assertEqual(resp['task_type'], 'recommendation')
        self.assertEqual(resp['mode'], 'PTC')
        rec = self.store.get(resp['task_id'])
        self.assertEqual(rec['plan']['runner'], 'mode')
        self.assertEqual(rec['plan']['request_context']['user_id'], 1208)

    def test_cleaning_ptc_and_standard(self):
        st, resp = _post(self.base, '/api/tasks', {
            'prompt': '请清洗 MovieLens 数据并评估五维质量',
            'data_version': 'movielens-1m-v2',
            'rule_version': 'default',
            'execution_mode': 'ptc',
        })
        self.assertEqual(st, 200)
        self.assertEqual(resp['mode'], 'PTC')
        rec = self.store.get(resp['task_id'])
        self.assertEqual(rec['plan']['runner'], 'mode')
        self.assertEqual(rec['task_type'], 'cleaning')

        plan = {'do_clean': True, 'focus_dimensions': [],
                'data_version': 'movielens-1m-v2',
                'rule_version': 'default', 'score_config': None,
                'notes': ['标准清洗'], 'llm_used': True}
        with mock.patch.object(api.req_parser, 'build_plan',
                               return_value=plan):
            st, resp2 = _post(self.base, '/api/tasks', {
                'prompt': '请清洗 MovieLens 数据',
                'data_version': 'movielens-1m-v2',
                'rule_version': 'default',
                'execution_mode': 'standard',
            })
        self.assertEqual(st, 200)
        rec2 = self.store.get(resp2['task_id'])
        self.assertEqual(rec2['plan']['mode'], 'STANDARD')
        self.assertIsNone(rec2['plan'].get('runner'))

    def test_auto_route_old_category_ptc_creates_mode_task(self):
        plan = {
            'task_type': 'classification', 'algorithms': ['gnb'],
            'user_ids': [1], 'notes': ['自动路由'],
            'agent_trace': {'source': 'llm_tool_calls',
                            'usage': {'prompt_tokens': 5,
                                      'completion_tokens': 1,
                                      'total_tokens': 6}},
        }
        with mock.patch.object(api.agent_planner, 'plan_unified',
                               return_value=plan):
            st, resp = _post(self.base, '/api/agent/tasks', {
                'query': '预测用户 1 对电影 1193 是否高分',
                'execution_mode': 'ptc',
            })
        self.assertEqual(st, 200)
        self.assertTrue(resp.get('auto_routed'))
        self.assertEqual(resp['mode'], 'PTC')
        rec = self.store.get(resp['task_id'])
        self.assertEqual(rec['plan']['runner'], 'mode')
        self.assertEqual(rec['plan']['task_type'], 'classification')

    def test_list_summary_returns_full_prompt(self):
        long_prompt = '请对这段很长的历史任务输入保留完整内容。' * 12
        self.store.create(
            'task_long_prompt', long_prompt,
            {'task_type': 'cleaning'}, task_type='cleaning')
        row = [r for r in self.store.list_summary()
               if r['task_id'] == 'task_long_prompt'][0]
        self.assertTrue(row['prompt'].endswith('…'))
        self.assertEqual(row['prompt_full'], long_prompt)

    def test_chat_structured_params_include_mode_and_engine(self):
        plan = {'task_type': 'clustering', 'algorithms': ['kmeans'],
                'user_ids': [1161], 'notes': ['新任务']}
        with mock.patch.object(api.agent_planner, 'plan_unified',
                               return_value=plan):
            st, resp = _post(self.base, '/api/agent/chat', {
                'query': '对用户 1161 做 K-means 聚类',
                'task_type_hint': 'clustering',
                'analysis_engine': 'iter2',
                'execution_mode': 'standard',
                'user_ids': [1161],
            })
        self.assertEqual(st, 200)
        self.assertEqual(resp.get('action'), 'new_task')
        self.assertEqual(resp['mode'], 'STANDARD')
        rec = self.store.get(resp['task_id'])
        self.assertEqual(rec['plan']['analysis_engine'], 'iter2')
        self.assertEqual(rec['plan']['mode'], 'STANDARD')


class TestModeRunnerPtc(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = TaskStore(os.path.join(self.tmp.name, 'tasks'))
        self.task_id = 'task_mode_ptc_1'
        self.prompt = '对用户 1161、1162 做 K-means 聚类'
        self.store.create(
            self.task_id, self.prompt, {
                'task_type': 'clustering',
                'runner': 'mode',
                'mode': 'PTC',
                'prompt': self.prompt,
                'run_id': 'web_' + self.task_id,
                'model_id': 'test-model',
                'model_parameters': {'max_tokens': 8192},
                'request_context': {
                    'user_ids': [1161, 1162],
                    'data_version': 'movielens-1m-v2-clean-v1',
                    'profile_version': 'profile-v1',
                },
                'notes': ['PTC 测试'],
            }, task_type='clustering')
        self.results_dir = os.path.join(self.tmp.name, 'results')
        self._repo_patch = mock.patch.object(
            mode_runner, '_REPO_ROOT', self.tmp.name)
        self._repo_patch.start()
        self.addCleanup(self._repo_patch.stop)

    def _fake_env(self):
        return {
            'status': 'SUCCESS',
            'algorithm': 'kmeans',
            'algorithm_tool': 'clustering_kmeans',
            'model_version': 'mdl-test',
            'result_version': 'res-test',
            'parameters': {},
            'data_version': 'movielens-1m-v2-clean-v1',
            'profile_version': 'profile-v1',
            'T1': '2000-11-22', 'T2': '2000-12-10',
            'code_version': 'test', 'created_at': '2026-01-01T00:00:00Z',
            'fit_scope': {},
            'metrics': {'silhouette_score': 0.5},
            'assignments': [], 'cluster_summaries': [],
            'limitations': [], 'algorithm_source': 'test', 'elapsed_ms': 1,
        }

    def _fake_model(self, calls, async_execute=True):
        def cb(messages, tools=None):
            calls.append({'tools': tools, 'messages': messages})
            if len(calls) == 1:
                program = (
                    'const r = await invokeTool("clustering_kmeans", '
                    '{user_ids:[1161,1162], '
                    'data_version:"movielens-1m-v2-clean-v1", '
                    'profile_version:"profile-v1"});\n'
                    'console.log(JSON.stringify({status:r.status, '
                    'metrics:r.metrics}));\n')
                return {
                    'id': 'resp-1', 'model': 'test-model',
                    'choices': [{'message': {'role': 'assistant',
                                             'content': '```ts\n' + program + '```'},
                                 'finish_reason': 'stop'}],
                    'usage': {'prompt_tokens': 100,
                              'completion_tokens': 40,
                              'total_tokens': 140},
                }
            return {
                'id': 'resp-2', 'model': 'test-model',
                'choices': [{'message': {'role': 'assistant',
                                         'content': 'PTC 工具返回聚类指标 0.5'},
                             'finish_reason': 'stop'}],
                'usage': {'prompt_tokens': 30,
                          'completion_tokens': 20,
                          'total_tokens': 50},
            }
        return cb

    def test_ptc_calls_legacy_tool_and_records_usage(self):
        calls = []
        tool_calls = []
        plan = {
            'task_type': 'clustering', 'algorithms': ['kmeans'],
            'parameters_by_algorithm': {'kmeans': {}},
            'data_version': 'movielens-1m-v2-clean-v1',
            'profile_version': 'profile-v1',
            'user_ids': [1161, 1162], 'notes': [],
        }

        def fake_run_tool(entry, algo, task_id, payload, log_lines,
                          category='clustering'):
            tool_calls.append({'algo': algo, 'payload': payload,
                               'category': category})
            return self._fake_env()

        with mock.patch.object(mode_runner.model_client, 'make_model_call',
                               return_value=self._fake_model(calls)), \
                mock.patch.object(mode_runner.analysis_runner,
                                  '_profile_stage'), \
                mock.patch.object(mode_runner.analysis_runner,
                                  '_run_tool_subprocess',
                                  side_effect=fake_run_tool), \
                mock.patch.object(mode_runner.agent_planner, '_single_plan',
                                  return_value=plan):
            mode_runner.run_task(self.store, self.task_id, self.results_dir)

        rec = self.store.get(self.task_id)
        self.assertEqual(rec['status'], models.SUCCESS)
        res = rec['result']
        self.assertEqual(res['runner'], 'harness')
        self.assertEqual(res['mode'], 'PTC')
        self.assertEqual(res['task_type'], 'clustering')
        self.assertEqual(res['status'], 'SUCCESS')
        self.assertEqual(len(res['results']), 1)
        self.assertEqual(res['results'][0]['metrics']['silhouette_score'], 0.5)
        self.assertEqual(res['usage']['total_tokens_total'], 190)
        self.assertEqual(res['usage']['model_request_count'], 2)
        self.assertEqual(res['usage']['tool_call_count'], 1)
        self.assertEqual(res['tool_calls'][0]['tool_name'], 'clustering_kmeans')
        self.assertEqual(res['tool_calls'][0]['status'], 'SUCCESS')
        self.assertIn('PTC 工具返回聚类指标', res['answer'])
        self.assertEqual(tool_calls[0]['algo'], 'kmeans')
        self.assertEqual(tool_calls[0]['payload']['user_ids'], [1161, 1162])
        self.assertEqual(len(calls), 2)

    def test_ptc_tool_failure_marks_task_failed(self):
        calls = []
        plan = {
            'task_type': 'clustering', 'algorithms': ['kmeans'],
            'parameters_by_algorithm': {'kmeans': {}},
            'data_version': 'movielens-1m-v2-clean-v1',
            'profile_version': 'profile-v1',
            'user_ids': [1161, 1162], 'notes': [],
        }
        with mock.patch.object(mode_runner.model_client, 'make_model_call',
                               return_value=self._fake_model(calls)), \
                mock.patch.object(mode_runner.analysis_runner,
                                  '_profile_stage'), \
                mock.patch.object(
                    mode_runner.analysis_runner, '_run_tool_subprocess',
                    side_effect=AnalysisError('ALGORITHM_ERROR', 'boom')), \
                mock.patch.object(mode_runner.agent_planner, '_single_plan',
                                  return_value=plan):
            mode_runner.run_task(self.store, self.task_id, self.results_dir)
        rec = self.store.get(self.task_id)
        self.assertEqual(rec['status'], models.FAILED)
        self.assertEqual(rec['error']['code'], 'MODE_TOOL_FAILED')
        self.assertEqual(rec['result']['results'], [])
        self.assertEqual(rec['result']['tool_calls'][0]['status'], 'FAILED')

    def test_missing_required_input_maps_to_invalid_request(self):
        tid = 'task_mode_ptc_missing'
        self.store.create(tid, '预测用户是否会给某部电影打高分', {
            'task_type': 'classification', 'runner': 'mode', 'mode': 'PTC',
            'prompt': '预测用户是否会给某部电影打高分',
            'run_id': 'web_' + tid, 'model_id': 'test-model',
            'model_parameters': {'max_tokens': 8192},
            'request_context': {
                'data_version': 'movielens-1m-v2-clean-v1',
                'profile_version': 'profile-v1', 'user_id': None,
                'movie_id': 1, 'algorithm': 'cart',
            },
            'notes': ['missing input'],
        }, task_type='classification')
        calls = []

        def model_cb(messages, tools=None):
            calls.append(1)
            if len(calls) == 1:
                program = (
                    'console.log(JSON.stringify({status:"error", '
                    'missing_fields:["user_id"], '
                    'message:"缺少有效 user_id"}));\n')
                return {
                    'id': 'r1', 'model': 'test-model',
                    'choices': [{'message': {'role': 'assistant',
                                             'content': '```ts\n' + program + '```'},
                                 'finish_reason': 'stop'}],
                    'usage': {'prompt_tokens': 10, 'completion_tokens': 5,
                              'total_tokens': 15},
                }
            return {
                'id': 'r2', 'model': 'test-model',
                'choices': [{'message': {'role': 'assistant',
                                         'content': '缺少 user_id'},
                             'finish_reason': 'stop'}],
                'usage': {'prompt_tokens': 5, 'completion_tokens': 2,
                          'total_tokens': 7},
            }

        with mock.patch.object(mode_runner.model_client, 'make_model_call',
                               return_value=model_cb):
            mode_runner.run_task(self.store, tid, self.results_dir)
        rec = self.store.get(tid)
        self.assertEqual(rec['status'], models.FAILED)
        self.assertEqual(rec['error']['code'], 'INVALID_REQUEST')
        self.assertIn('user_id', rec['error']['message'])
        self.assertEqual(rec['result']['tool_calls'], [])

    def test_analysis_adapter_defaults_missing_envelope_status_to_success(self):
        adapter = mode_runner.LegacyToolAdapter('clustering', 'task_x', {})
        plan = {
            'task_type': 'clustering', 'algorithms': ['kmeans'],
            'parameters_by_algorithm': {'kmeans': {}},
            'data_version': 'movielens-1m-v2-clean-v1',
            'profile_version': 'profile-v1',
            'user_ids': [1161], 'notes': [],
        }
        env = {'algorithm': 'kmeans', 'metrics': {'silhouette_score': 0.5}}
        with mock.patch.object(mode_runner.agent_planner, '_single_plan',
                               return_value=plan), \
                mock.patch.object(mode_runner.analysis_runner,
                                  '_profile_stage'), \
                mock.patch.object(mode_runner.analysis_runner,
                                  '_run_tool_subprocess',
                                  return_value=env):
            res = adapter.invoke_tool('clustering_kmeans', {
                'user_ids': [1161],
                'data_version': 'movielens-1m-v2-clean-v1',
                'profile_version': 'profile-v1',
            })
        self.assertEqual(res['status'], 'SUCCESS')
        self.assertEqual(adapter.records[0]['status'], 'SUCCESS')
        self.assertEqual(adapter.full_results[0]['status'], 'SUCCESS')
        self.assertEqual(
            adapter.full_results[0]['metrics']['silhouette_score'], 0.5)

    def test_classification_adapter_derives_user_id_from_user_ids(self):
        adapter = mode_runner.LegacyToolAdapter(
            'classification', 'task_cls_1', {'user_ids': [7]})
        merged = adapter._merge_context_args(
            {'movie_id': 1}, {'user_id': {}, 'movie_id': {}})
        self.assertEqual(merged['user_id'], 7)
        self.assertEqual(merged['movie_id'], 1)

    def test_ptc_static_validation_ignores_strings_but_checks_template_expr(self):
        from harness import ptc as ptc_mod
        # 字符串/注释里出现 http/fs/process 字样不应误杀（生成程序可能判断 URL）
        safe = (
            'type JsonValue = { node: unknown; [key: string]: JsonValue };\n'
            'const q = { url: "http://example.com/artifact" };\n'
            '// fetch("http://example.com") looked up in result only\n'
            'const label = `see https://example.com for ${q.url}`;\n'
            'console.log(JSON.stringify({ ok: true }));\n')
        self.assertTrue(ptc_mod.validate_ts_source(safe))
        # 真正可执行代码 / 模板表达式中的危险能力仍必须拒绝
        for bad in (
                'const u = `x${fetch("http://a")}`;',
                'const s = "ok"; process.exit(1);',
                'const f = "x"; fs.readFileSync("/etc/passwd");',
                'const x = "http://a"; import("node:fs");'):
            with self.assertRaises(ptc_mod.PtcValidationError):
                ptc_mod.validate_ts_source(bad)

    def test_ptc_summary_falls_back_to_console_log_when_default_empty(self):
        from harness import ptc as ptc_mod
        logs = [{'level': 'log', 'text': '{"status":"SUCCESS","n":2}'}]
        self.assertEqual(
            ptc_mod._extract_program_summary({}, logs),
            {'status': 'SUCCESS', 'n': 2})
        self.assertEqual(ptc_mod._extract_program_summary({'x': 1}, logs),
                         {'x': 1})

    def test_cleaning_adapter_invokes_cleaning_tool(self):
        adapter = mode_runner.LegacyToolAdapter(
            'cleaning', 'task_clean_1',
            {'data_version': 'movielens-1m-v2',
             'rule_version': 'default', 'score_config': None})
        fake_result = {'status': 'SUCCESS', 'before_score': {'overall': 0.8},
                       'statistics': {'before_count': 1}}
        with mock.patch.object(mode_runner, '_run_cleaning_tool',
                               return_value=fake_result) as m:
            out = adapter.invoke_tool(
                'cleaning_pipeline', {'do_clean': False})
        self.assertEqual(out['status'], 'SUCCESS')
        self.assertTrue(m.called)
        args = m.call_args[0][1]
        self.assertEqual(args['data_version'], 'movielens-1m-v2')
        self.assertEqual(args['rule_version'], 'default')
        self.assertFalse(args['do_clean'])
        self.assertEqual(adapter.full_results[0]['status'], 'SUCCESS')
        self.assertEqual(adapter.stats()['business_tool_call_count'], 1)


class TestModeSchedulerDispatch(unittest.TestCase):
    def test_mode_runner_dispatched_even_for_cleaning(self):
        recs = {'t1': {'task_id': 't1', 'task_type': 'cleaning',
                       'status': 'PENDING',
                       'plan': {'runner': 'mode', 'mode': 'PTC'}}}
        store = _SimpleStore(recs)
        sched = sched_mod.PipelineScheduler(store, tool=None, max_workers=1)
        done = threading.Event()
        with mock.patch.object(
                sched_mod.mode_runner, 'run_task',
                side_effect=lambda st, tid, rd: done.set()) as m:
            sched.submit('t1')
            self.assertTrue(done.wait(3))
        self.assertTrue(m.called)
        sched.stop()


class _SimpleStore(object):
    def __init__(self, recs):
        self._r = recs

    def get(self, task_id):
        return self._r.get(task_id)

    def update(self, task_id, **kw):
        self._r[task_id].update(kw)
        return self._r[task_id]


if __name__ == '__main__':
    unittest.main()
