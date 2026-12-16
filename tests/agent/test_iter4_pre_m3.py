# -*- coding: utf-8 -*-
"""迭代四成员C M3 前任务补充单测：真实执行通道、模型客户端、冻结配置入口。"""

import json
import os
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

import _paths  # noqa: F401

import harness as H  # noqa: E402
from harness import experiment as E  # noqa: E402
import llm  # noqa: E402


def _args(genre='Action'):
    return {
        'genre': genre,
        'data_version': 'movielens-1m-v2-clean-v1',
        'profile_version': 'profile-iter4-v1',
        'split_id': 'split-iter4-v1',
        't1': 974862386,
    }


def _envelope(tool_name, payload, **overrides):
    env = {
        'status': 'SUCCESS',
        'tool_name': tool_name,
        'genre': payload.get('genre'),
        'experiment_run_id': payload.get('experiment_run_id'),
        'data_version': payload.get('data_version'),
        'profile_version': payload.get('profile_version'),
        'split_id': payload.get('split_id'),
        'tool_version': 'real-test-v1',
        'summary': {},
        'report_uri': payload.get('output_uri') + '/report.json',
        'detail_uri': payload.get('output_uri') + '/detail.json',
        'metrics': {},
        'error': None,
    }
    env.update(overrides)
    return env


class TestRealToolChannel(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _write_module(self, name, source):
        path = os.path.join(self.tmp.name, name)
        with open(path, 'w', encoding='utf-8') as f:
            f.write(textwrap.dedent(source))
        return path

    def test_module_handler_injects_and_validates_envelope(self):
        src = '''
import json
def run_pca(payload):
    return {
        'status': 'SUCCESS',
        'tool_name': 'evaluate_pca_for_genre',
        'genre': payload['genre'],
        'experiment_run_id': payload['experiment_run_id'],
        'data_version': payload['data_version'],
        'profile_version': payload['profile_version'],
        'split_id': payload['split_id'],
        'tool_version': 'pca-real-v1',
        'summary': {'selected_dimension': 10},
        'report_uri': payload['output_uri'] + '/report.json',
        'detail_uri': payload['output_uri'] + '/detail.json',
        'metrics': {'candidate_count': 6},
        'error': None,
    }
'''
        path = self._write_module('real_pca_tool.py', src)
        registry = H.build_real_registry(
            {'evaluate_pca_for_genre': '%s:run_pca' % path},
            auto_discover=False)
        adapter = H.HarnessAdapter(registry, 'pre-m3-run')
        res = adapter.invoke_tool('evaluate_pca_for_genre', _args('Action'))
        self.assertEqual(res['status'], 'SUCCESS')
        self.assertEqual(res['genre'], 'Action')
        self.assertEqual(res['experiment_run_id'], 'pre-m3-run')
        self.assertEqual(res['summary']['selected_dimension'], 10)
        rec = adapter.records[-1]
        self.assertTrue(rec['executed'])
        self.assertEqual(
            rec['input_summary']['output_uri'],
            'reports/iter4/pre-m3-run/evaluate_pca_for_genre/Action')

    def test_kwargs_function_signature_supported(self):
        src = '''
def run_kmeans_genre_evaluation(genre, data_version, profile_version,
                                split_id, t1, output_dir):
    assert t1 == 974862386
    return {
        'status': 'SUCCESS',
        'tool_name': 'evaluate_kmeans_for_genre',
        'genre': genre,
        'experiment_run_id': 'kw-run',
        'data_version': data_version,
        'profile_version': profile_version,
        'split_id': split_id,
        'tool_version': 'km-real-v1',
        'summary': {'selected_k': 4},
        'report_uri': output_dir + '/report.json',
        'detail_uri': output_dir + '/detail.json',
        'metrics': {},
        'error': None,
    }
'''
        path = self._write_module('kw_kmeans_tool.py', src)
        registry = H.build_real_registry(
            {'evaluate_kmeans_for_genre':
             '%s:run_kmeans_genre_evaluation' % path},
            auto_discover=False)
        adapter = H.HarnessAdapter(registry, 'kw-run')
        res = adapter.invoke_tool('evaluate_kmeans_for_genre', _args('Action'))
        self.assertEqual(res['status'], 'SUCCESS')
        self.assertEqual(res['summary']['selected_k'], 4)

    def test_contract_violation_returns_failed_not_success(self):
        src = '''
def bad(payload):
    return {'status': 'SUCCESS', 'tool_name': 'evaluate_pca_for_genre'}
'''
        path = self._write_module('bad_tool.py', src)
        registry = H.build_real_registry(
            {'evaluate_pca_for_genre': '%s:bad' % path},
            auto_discover=False)
        adapter = H.HarnessAdapter(registry, 'bad-run')
        res = adapter.invoke_tool('evaluate_pca_for_genre', _args('Action'))
        self.assertEqual(res['status'], 'FAILED')
        self.assertEqual(res['error']['code'], 'INVALID_TOOL_RESULT')

    def test_subprocess_command_channel(self):
        script = self._write_module('stdin_tool.py', '''
import json, sys
payload = json.load(sys.stdin)
out = {
    'status': 'SUCCESS',
    'tool_name': 'evaluate_pca_for_genre',
    'genre': payload['genre'],
    'experiment_run_id': payload['experiment_run_id'],
    'data_version': payload['data_version'],
    'profile_version': payload['profile_version'],
    'split_id': payload['split_id'],
    'tool_version': 'cli-real-v1',
    'summary': {'source': 'stdin'},
    'report_uri': payload['output_uri'] + '/report.json',
    'detail_uri': payload['output_uri'] + '/detail.json',
    'metrics': {},
    'error': None,
}
print(json.dumps(out))
''')
        registry = H.build_real_registry(
            {'evaluate_pca_for_genre': {
                'command': [sys.executable, script], 'timeout_s': 30}},
            auto_discover=False)
        adapter = H.HarnessAdapter(registry, 'cli-run')
        res = adapter.invoke_tool('evaluate_pca_for_genre', _args('Action'))
        self.assertEqual(res['status'], 'SUCCESS')
        self.assertEqual(res['summary']['source'], 'stdin')

    def test_missing_real_tool_reports_not_implemented(self):
        registry = H.build_real_registry(
            {}, repo_root_path=self.tmp.name, auto_discover=True)
        adapter = H.HarnessAdapter(registry, 'none-run')
        res = adapter.invoke_tool('evaluate_pca_for_genre', _args('Action'))
        self.assertEqual(res['status'], 'FAILED')
        self.assertEqual(res['error']['code'], 'TOOL_NOT_IMPLEMENTED')
        self.assertFalse(adapter.records[-1]['executed'])


class TestModelClient(unittest.TestCase):

    def test_make_model_call_forwards_params_and_returns_openai_shape(self):
        norm = {
            'content': None,
            'tool_calls': [{
                'id': 'call_1', 'name': 'evaluate_pca_for_genre',
                'arguments': _args('Action'), 'arguments_raw': '',
                'parse_error': None,
            }],
            'finish_reason': 'tool_calls',
            'usage': {'prompt_tokens': 12, 'completion_tokens': 3,
                      'total_tokens': 15, 'raw': {'total_tokens': 15}},
            'model': 'm-test', 'provider': 'openai',
            'raw': {'id': 'resp-x', 'model': 'm-test'},
        }
        captured = {}

        def fake_chat(messages, tools=None, max_tokens=2048, temperature=None):
            captured.update(messages=messages, tools=tools,
                            max_tokens=max_tokens, temperature=temperature)
            return norm

        with mock.patch.object(llm, 'enabled', return_value=True), \
                mock.patch.object(llm, 'chat_with_tools', side_effect=fake_chat):
            call = H.make_model_call({'model_parameters': {
                'temperature': 0.2, 'max_tokens': 512}})
            resp = call([{'role': 'user', 'content': 'hi'}], [{'type': 'function'}])
        self.assertEqual(captured['max_tokens'], 512)
        self.assertEqual(captured['temperature'], 0.2)
        self.assertEqual(resp['id'], 'resp-x')
        self.assertEqual(resp['model'], 'm-test')
        msg = resp['choices'][0]['message']
        self.assertEqual(resp['choices'][0]['finish_reason'], 'tool_calls')
        self.assertEqual(msg['tool_calls'][0]['id'], 'call_1')
        self.assertEqual(msg['tool_calls'][0]['function']['name'],
                         'evaluate_pca_for_genre')
        self.assertEqual(json.loads(
            msg['tool_calls'][0]['function']['arguments'])['genre'], 'Action')
        self.assertEqual(resp['usage']['total_tokens'], 15)

    def test_openai_raw_response_preserved(self):
        raw = {
            'id': 'chatcmpl-1', 'model': 'qwen',
            'choices': [{'index': 0, 'message': {
                'role': 'assistant', 'content': 'ok',
                'tool_calls': [{'id': 't1', 'type': 'function',
                                'function': {'name': 'x',
                                             'arguments': '{}'}}]},
                'finish_reason': 'tool_calls'}],
            'usage': {'prompt_tokens': 10, 'completion_tokens': 2,
                      'total_tokens': 12},
        }
        with mock.patch.object(llm, 'enabled', return_value=True), \
                mock.patch.object(llm, 'chat_with_tools', return_value={
                    'content': None, 'tool_calls': [],
                    'usage': {'raw': raw['usage']},
                    'model': 'qwen', 'provider': 'openai', 'raw': raw}):
            call = H.make_model_call()
            resp = call([{'role': 'user', 'content': 'hi'}], None)
        self.assertIs(resp, raw)

    def test_disabled_model_raises(self):
        with mock.patch.object(llm, 'enabled', return_value=False), \
                mock.patch.object(llm, 'diagnose',
                                  return_value={'reason': '未配置任何凭据'}):
            call = H.make_model_call()
            with self.assertRaises(RuntimeError) as cm:
                call([{'role': 'user', 'content': 'hi'}], None)
        self.assertIn('未配置任何凭据', str(cm.exception))


class TestExperimentConfig(unittest.TestCase):

    def test_frozen_prompts_and_pairs(self):
        frozen = H.load_frozen_config()
        checks = H.verify_frozen_prompt_hashes(frozen)
        self.assertEqual(len(checks), 4)
        for c in checks:
            self.assertTrue(c['exists'], c)
            self.assertTrue(c['matches'], c)
        self.assertEqual(H.pair_experiments(frozen),
                         [('E1', 'E2'), ('E3', 'E4'),
                          ('E5', 'E6'), ('E7', 'E8')])

    def test_build_and_validate_pair_configs(self):
        frozen = H.load_frozen_config()
        e1 = H.build_experiment_config(
            frozen, 'E1', run_id='run-e1',
            model_id='m-test', model_parameters={'temperature': 0})
        e2 = H.build_experiment_config(
            frozen, 'E2', run_id='run-e2',
            model_id='m-test', model_parameters={'temperature': 0})
        self.assertEqual(e1['mode'], 'STANDARD')
        self.assertEqual(e2['mode'], 'PTC')
        self.assertEqual(e1['prompt_id'], 'P-PCA-S')
        self.assertEqual(e1['expected_tool_calls'], 1)
        self.assertEqual(e1['genres'], ['Action'])
        self.assertEqual(e1['prompt_values'], {
            'data_version': 'movielens-1m-v2-clean-v1',
            'profile_version': 'profile-iter4-v1',
            'split_id': 'split-iter4-v1',
            't1': 974862386,
        })
        check = E.validate_pair_configs(e1, e2)
        self.assertTrue(check['consistent'], check)
        e3 = H.build_experiment_config(
            frozen, 'E3', run_id='run-e3', model_id='m-other')
        self.assertFalse(E.validate_pair_configs(e1, e3)['consistent'])

    def test_run_experiment_dispatches_by_mode(self):
        frozen = H.load_frozen_config()
        cfg = H.build_experiment_config(
            frozen, 'E2', run_id='dispatch-run', model_id='m')
        with mock.patch.object(E, 'run_ptc_experiment',
                               return_value={'dispatched': 'ptc'}) as ptc:
            out = H.run_experiment(
                frozen, 'E2', 'dispatch-run', registry=None,
                model_call=lambda m, t: {}, artifact_dir='/tmp/art')
        self.assertEqual(out, {'dispatched': 'ptc'})
        self.assertTrue(ptc.called)
        self.assertEqual(ptc.call_args[0][0]['mode'], 'PTC')
        self.assertEqual(ptc.call_args[0][0]['run_id'], 'dispatch-run')

    def test_verification_checks_tool_and_genre_contract(self):
        tmp = tempfile.mkdtemp(prefix='iter4-verify-')
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, True))
        registry = H.build_default_registry(H.build_mock_handlers(tmp))
        adapter = H.HarnessAdapter(registry, 'verify-run')
        for genre in H.BATCH_GENRES:
            adapter.invoke_tool('evaluate_kmeans_for_genre', _args(genre))
        from harness.common import tool_call_verification
        ok = tool_call_verification(
            adapter, 10, expected_tool_name='evaluate_kmeans_for_genre',
            expected_genres=list(H.BATCH_GENRES), require_genre_order=True)
        self.assertTrue(ok['all_checks_passed'], ok)
        bad = tool_call_verification(
            adapter, 10, expected_tool_name='evaluate_pca_for_genre',
            expected_genres=list(H.BATCH_GENRES), require_genre_order=True)
        self.assertFalse(bad['all_checks_passed'])


if __name__ == '__main__':
    unittest.main()
