# -*- coding: utf-8 -*-
"""迭代四前端 Harness 任务单测：HTTP 创建入口 + 后台执行器（mock 模型/工具）。"""

import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

import _paths  # noqa: F401

import api                 # noqa: E402
import harness_runner      # noqa: E402
import models              # noqa: E402
import scheduler as sched_mod  # noqa: E402
from store import TaskStore    # noqa: E402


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


class TestHarnessTaskApi(unittest.TestCase):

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
            mock.patch.object(api.harness_real_tools, 'describe_real_tool_status',
                              return_value={
                                  'evaluate_pca_for_genre': {'available': True},
                                  'evaluate_kmeans_for_genre': {'available': True},
                              }),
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

    def test_create_standard_and_ptc(self):
        st, resp = _post(self.base, '/api/harness/tasks', {
            'prompt': '请对 Action 执行 PCA 专项评估',
            'execution_mode': 'standard',
        })
        self.assertEqual(st, 200)
        self.assertEqual(resp['task_type'], 'harness')
        self.assertEqual(resp['mode'], 'STANDARD')
        self.assertEqual(resp['status'], 'PENDING')
        self.assertEqual(resp['task_id'] in self.sched.submitted, True)
        rec = self.store.get(resp['task_id'])
        self.assertEqual(rec['task_type'], 'harness')
        self.assertEqual(rec['plan']['mode'], 'STANDARD')
        self.assertEqual(rec['prompt'], '请对 Action 执行 PCA 专项评估')

        st, resp2 = _post(self.base, '/api/harness/tasks', {
            'prompt': '请对 Action 执行 K-means 专项评估',
            'mode': 'ptc',
        })
        self.assertEqual(st, 200)
        self.assertEqual(resp2['mode'], 'PTC')
        rec2 = self.store.get(resp2['task_id'])
        self.assertEqual(rec2['plan']['mode'], 'PTC')
        self.assertIn(resp2['task_id'], self.sched.submitted)

    def test_validation_errors_do_not_create_task(self):
        before = len(self.store.list_summary())
        _, resp = _post(self.base, '/api/harness/tasks',
                        {'prompt': '  ', 'execution_mode': 'standard'})
        self.assertEqual(resp['status'], 'FAILED')
        self.assertEqual(resp['error']['code'], 'INVALID_REQUEST')
        self.assertIsNone(resp['task_id'])
        _, resp2 = _post(self.base, '/api/harness/tasks', {
            'prompt': 'x', 'execution_mode': 'unknown'})
        self.assertEqual(resp2['status'], 'FAILED')
        self.assertEqual(resp2['error']['code'], 'INVALID_REQUEST')
        self.assertEqual(len(self.store.list_summary()), before)

    def test_llm_unavailable_rejected_before_task(self):
        with mock.patch.object(api.llm, 'enabled', return_value=False):
            _, resp = _post(self.base, '/api/harness/tasks', {
                'prompt': 'x', 'execution_mode': 'standard'})
        self.assertEqual(resp['status'], 'FAILED')
        self.assertEqual(resp['error']['code'], 'LLM_UNAVAILABLE')
        self.assertEqual(self.store.list_summary(), [])
        self.assertEqual(self.sched.submitted, [])

    def test_chat_mode_switch_creates_new_harness_task(self):
        old_id = 'task_old_harness'
        self.store.create(old_id, 'old prompt', {
            'task_type': 'harness', 'mode': 'STANDARD', 'prompt': 'old prompt'},
            task_type='harness')
        with mock.patch.object(api.llm, 'classify_chat_action') as cls:
            st, resp = _post(self.base, '/api/agent/chat', {
                'task_id': old_id,
                'query': '请对 Action 执行 K-means 专项评估',
                'task_type_hint': 'harness',
                'execution_mode': 'ptc',
                'history': [],
            })
        self.assertEqual(st, 200)
        self.assertEqual(resp['action'], 'new_task')
        self.assertEqual(resp['task_type'], 'harness')
        self.assertEqual(resp['mode'], 'PTC')
        cls.assert_not_called()
        self.assertIn(resp['task_id'], self.sched.submitted)

    def test_list_summary_exposes_mode(self):
        _post(self.base, '/api/harness/tasks', {
            'prompt': 'x', 'execution_mode': 'ptc'})
        tasks = self.store.list_summary()
        self.assertEqual(tasks[0]['mode'], 'PTC')

    def test_existing_clustering_and_dimred_endpoints_support_modes(self):
        # 原有聚类接口 + execution_mode=ptc → 仍返回 task_type=clustering，
        # 但底层走 Harness PTC 并只暴露 K-means 单类型工具
        st, resp = _post(self.base, '/api/analysis/clustering/tasks', {
            'query': '请对 Action 执行 K-means 专项评估',
            'execution_mode': 'ptc',
        })
        self.assertEqual(st, 200)
        self.assertEqual(resp['task_type'], 'clustering')
        self.assertEqual(resp['mode'], 'PTC')
        rec = self.store.get(resp['task_id'])
        self.assertEqual(rec['task_type'], 'clustering')
        self.assertEqual(rec['plan']['runner'], 'harness')
        self.assertEqual(rec['plan']['tool_hint'], 'evaluate_kmeans_for_genre')
        self.assertIn(resp['task_id'], self.sched.submitted)

        st, resp2 = _post(self.base,
                          '/api/analysis/dimensionality-reduction/tasks', {
                              'query': '请对 Action 执行 PCA 专项评估',
                              'execution_mode': 'standard',
                          })
        self.assertEqual(st, 200)
        self.assertEqual(resp2['task_type'], 'dimensionality_reduction')
        self.assertEqual(resp2['mode'], 'STANDARD')
        rec2 = self.store.get(resp2['task_id'])
        self.assertEqual(rec2['task_type'], 'dimensionality_reduction')
        self.assertEqual(rec2['plan']['runner'], 'harness')
        self.assertEqual(rec2['plan']['tool_hint'], 'evaluate_pca_for_genre')


    def test_auto_route_harness_tool_creates_mode_task(self):
        harness_plan = {
            'task_type': 'dimensionality_reduction',
            'runner': 'harness',
            'tool_hint': 'evaluate_pca_for_genre',
            'prompt': '请对 Action 执行 PCA 专项评估',
            'notes': ['大模型自动识别为迭代四任务'],
            'agent_trace': {'source': 'llm_tool_calls', 'usage': {
                'prompt_tokens': 10, 'completion_tokens': 2, 'total_tokens': 12}},
        }
        with mock.patch.object(api.agent_planner, 'plan_unified',
                               return_value=harness_plan):
            st, resp = _post(self.base, '/api/agent/tasks', {
                'query': '请对 Action 执行 PCA 专项评估',
                'execution_mode': 'ptc',
            })
        self.assertEqual(st, 200)
        self.assertTrue(resp.get('auto_routed'))
        self.assertEqual(resp['task_type'], 'dimensionality_reduction')
        self.assertEqual(resp['mode'], 'PTC')
        rec = self.store.get(resp['task_id'])
        self.assertEqual(rec['task_type'], 'dimensionality_reduction')
        self.assertEqual(rec['plan']['runner'], 'harness')
        self.assertEqual(rec['plan']['tool_hint'], 'evaluate_pca_for_genre')
        self.assertEqual(rec['plan']['mode'], 'PTC')
        self.assertEqual(rec['plan']['planner_trace']['usage']['total_tokens'], 12)


class TestAutoPlannerHarnessTools(unittest.TestCase):

    def _resp(self, tool_calls):
        return {'content': None, 'tool_calls': tool_calls,
                'finish_reason': 'tool_calls',
                'usage': {'prompt_tokens': 1, 'completion_tokens': 1,
                          'total_tokens': 2},
                'model': 'fake', 'provider': 'fake'}

    def _tc(self, name, genre='Action'):
        args = {'genre': genre, 'data_version': 'movielens-1m-v2-clean-v1',
                'profile_version': 'profile-iter4-v1',
                'split_id': 'split-iter4-v1', 't1': 974862386}
        return {'id': 'c1', 'name': name, 'arguments': args,
                'arguments_raw': '{}', 'parse_error': None}

    def test_unified_tools_include_iter4_single_genre_tools(self):
        import tool_catalog
        names = [t['function']['name'] for t in tool_catalog.unified_tools()]
        self.assertIn('evaluate_pca_for_genre', names)
        self.assertIn('evaluate_kmeans_for_genre', names)

    def test_auto_planner_routes_harness_tool_to_harness_plan(self):
        import agent_planner
        resp = self._resp([self._tc('evaluate_pca_for_genre')])
        with mock.patch.object(agent_planner.llm, 'enabled', return_value=True), \
                mock.patch.object(agent_planner.llm, 'chat_with_tools',
                                  return_value=resp):
            plan = agent_planner.plan_unified({
                'query': '请使用单类型工具 evaluate_pca_for_genre 对 Action 执行 PCA 评估',
                'execution_mode': 'ptc'})
        self.assertEqual(plan['runner'], 'harness')
        self.assertEqual(plan['task_type'], 'dimensionality_reduction')
        self.assertEqual(plan['tool_hint'], 'evaluate_pca_for_genre')
        self.assertEqual(plan['agent_trace']['tool_calls'][0]['name'],
                         'evaluate_pca_for_genre')

    def test_batch_same_harness_tool_multiple_calls_ok(self):
        import agent_planner
        calls = [self._tc('evaluate_kmeans_for_genre', g)
                 for g in ('Action', 'Comedy')]
        resp = self._resp(calls)
        with mock.patch.object(agent_planner.llm, 'enabled', return_value=True), \
                mock.patch.object(agent_planner.llm, 'chat_with_tools',
                                  return_value=resp):
            plan = agent_planner.plan_unified({
                'query': '请对十种类型执行 K-means 批量评估',
                'execution_mode': 'standard'})
        self.assertEqual(plan['runner'], 'harness')
        self.assertEqual(plan['task_type'], 'clustering')
        self.assertEqual(len(plan['agent_trace']['tool_calls']), 2)

    def test_mixed_harness_and_old_tool_rejected(self):
        import agent_planner
        from common import AnalysisError
        resp = self._resp([
            self._tc('evaluate_pca_for_genre'),
            {'id': 'c2', 'name': 'clustering_kmeans',
             'arguments': {'user_ids': [1]}, 'arguments_raw': '{}',
             'parse_error': None},
        ])
        with mock.patch.object(agent_planner.llm, 'enabled', return_value=True), \
                mock.patch.object(agent_planner.llm, 'chat_with_tools',
                                  return_value=resp):
            with self.assertRaises(AnalysisError) as cm:
                agent_planner.plan_unified({
                    'query': 'PCA 和旧聚类一起做',
                    'execution_mode': 'standard'})
        self.assertEqual(cm.exception.code, 'INVALID_TOOL_CALL')


class TestHarnessRunner(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = TaskStore(self.tmp.name)
        self.task_id = 'task_test_harness'
        self.prompt = '请对 Action 执行 PCA 专项评估'
        self.store.create(self.task_id, self.prompt, {
            'task_type': 'harness', 'mode': 'STANDARD',
            'prompt': self.prompt, 'run_id': 'web_' + self.task_id,
            'model_id': 'test-model',
            'model_parameters': {'max_tokens': 8192},
        }, task_type='harness')
        self.results_dir = os.path.join(self.tmp.name, 'results')
        self._repo_patch = mock.patch.object(
            harness_runner, '_REPO_ROOT', self.tmp.name)
        self._repo_patch.start()
        self.addCleanup(self._repo_patch.stop)
        for p in (
            mock.patch.object(harness_runner.real_tools, 'build_real_registry',
                              return_value=object()),
            mock.patch.object(harness_runner.model_client, 'make_model_call',
                              return_value=lambda m, t=None: {}),
        ):
            p.start()
            self.addCleanup(p.stop)

    def _fake_runner(self, mode, tool_status='SUCCESS'):
        def fake(config, registry, model_call, artifact_dir, **kw):
            os.makedirs(artifact_dir, exist_ok=True)
            self.assertEqual(config['prompt_text'], self.prompt)
            with open(os.path.join(artifact_dir, 'trajectory.jsonl'), 'w',
                      encoding='utf-8') as f:
                rec = {
                    'call_seq': 1, 'business_call_index': 1,
                    'tool_name': 'evaluate_pca_for_genre', 'genre': 'Action',
                    'executed': True, 'status': tool_status,
                    'duration_ms': 123, 'report_uri': 'r.json',
                    'detail_uri': 'd.json', 'error': None,
                }
                f.write(json.dumps(rec) + '\n')
            usage = {
                'model_request_count': 2,
                'input_tokens_total': 100,
                'output_tokens_total': 50,
                'total_tokens_total': 150,
                'usage_complete': True,
            }
            with open(os.path.join(artifact_dir, 'usage_requests.jsonl'), 'w',
                      encoding='utf-8') as f:
                f.write(json.dumps({
                    'request_id': 'req-1', 'input_tokens': 40,
                    'output_tokens': 10, 'total_tokens': 50,
                    'response_model': 'test-model'}) + '\n')
            return {
                'status': 'SUCCESS', 'mode': mode,
                'experiment_id': config['experiment_id'],
                'experiment_run_id': config['run_id'],
                'model_id': config['model_id'],
                'model_parameters': config['model_parameters'],
                'final_answer': '工具结果已汇总',
                'usage_summary': usage,
                'verification': {'actual_tool_call_count': 1,
                                 'total_tool_duration_ms': 123},
                'events': [], 'warnings': [], 'files': {}, 'error': None,
            }
        return fake

    def test_standard_run_stores_real_usage_and_tools(self):
        with mock.patch.object(harness_runner.standard,
                               'run_standard_experiment',
                               side_effect=self._fake_runner('STANDARD')):
            harness_runner.run_task(self.store, self.task_id, self.results_dir)
        rec = self.store.get(self.task_id)
        self.assertEqual(rec['status'], models.SUCCESS)
        self.assertEqual(rec['stage'], models.COMPLETED)
        res = rec['result']
        self.assertEqual(res['task_type'], 'harness')
        self.assertEqual(res['mode'], 'STANDARD')
        self.assertEqual(res['usage']['total_tokens_total'], 150)
        self.assertEqual(res['usage_requests'][0]['request_id'], 'req-1')
        self.assertEqual(res['tool_calls'][0]['tool_name'],
                         'evaluate_pca_for_genre')
        self.assertIn('150', rec['message'])

    def test_ptc_run_dispatches_ptc_runner(self):
        self.store._tasks[self.task_id]['plan']['mode'] = 'PTC'
        with mock.patch.object(harness_runner.ptc, 'run_ptc_experiment',
                               side_effect=self._fake_runner('PTC')) as m:
            harness_runner.run_task(self.store, self.task_id, self.results_dir)
        self.assertTrue(m.called)
        rec = self.store.get(self.task_id)
        self.assertEqual(rec['status'], models.SUCCESS)
        self.assertEqual(rec['result']['mode'], 'PTC')

    def test_tool_failure_marks_task_failed(self):
        self.store._tasks[self.task_id]['plan']['mode'] = 'STANDARD'
        with mock.patch.object(harness_runner.standard,
                               'run_standard_experiment',
                               side_effect=self._fake_runner('STANDARD',
                                                             'FAILED')):
            harness_runner.run_task(self.store, self.task_id, self.results_dir)
        rec = self.store.get(self.task_id)
        self.assertEqual(rec['status'], models.FAILED)
        self.assertEqual(rec['error']['code'], 'HARNESS_TOOL_FAILED')

    def test_exception_marks_task_failed(self):
        with mock.patch.object(harness_runner.standard,
                               'run_standard_experiment',
                               side_effect=RuntimeError('boom')):
            harness_runner.run_task(self.store, self.task_id, self.results_dir)
        rec = self.store.get(self.task_id)
        self.assertEqual(rec['status'], models.FAILED)
        self.assertEqual(rec['error']['code'], 'HARNESS_EXECUTION_ERROR')


class TestHarnessSchedulerDispatch(unittest.TestCase):
    def test_harness_goes_to_harness_runner(self):
        recs = {'t1': {'task_id': 't1', 'task_type': 'harness',
                       'status': 'PENDING'}}
        store = _SimpleStore(recs)
        sched = sched_mod.PipelineScheduler(store, tool=None, max_workers=1)
        done = threading.Event()
        with mock.patch.object(
                sched_mod.harness_runner, 'run_task',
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
