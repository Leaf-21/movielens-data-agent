# -*- coding: utf-8 -*-
"""
迭代四 Harness / PTC 骨架单测（成员C，D1）

覆盖：
  · 工具白名单与共享入参 schema；拒绝 genres / 未定义字段 / 非法版本与 t1
  · invokeTool 适配器：注入 experiment_run_id/output_uri、原样返回、轨迹字段、
    同 run 重复类型拒绝、未知工具/非法入参不执行
  · usage 解析与组级汇总：真实字段映射、原始子字段保留、缺失标不可获取不填 0、
    total 回退 input+output 标注
  · 标准模式 mock 端到端：专项 1 次调用、批量 10 次调用、报告落盘与轨迹计数
  · PTC 模式 mock 端到端：TypeScript 程序受控执行、专项 1 次/批量 10 次、
    仅摘要回传模型、完整报告持久化、失败行保留
  · PTC 安全与异常：危险源码拒绝、运行时白名单拒绝、超时终止
  · 四份冻结 Prompt 读取、哈希、渲染与配对逐字一致
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

import _paths  # noqa: F401
from _paths import AGENT_SRC  # noqa: F401

import harness as H  # noqa: E402

HAS_NODE = shutil.which('node') is not None
DATA_VERSION = 'movielens-1m-v2-clean-v1'
PROFILE_VERSION = 'profile-iter4-v1'
SPLIT_ID = 'split-iter4-v1'
T1 = 974862386
MODEL_ID = 'mock-model'
BATCH = list(H.BATCH_GENRES)


def _usage(prompt=100, completion=40, total=140, details=True):
    u = {'prompt_tokens': prompt, 'completion_tokens': completion,
         'total_tokens': total}
    if details:
        u['prompt_tokens_details'] = {'cached_tokens': 20}
        u['completion_tokens_details'] = {'reasoning_tokens': 8}
    return u


def _response(content=None, tool_calls=None, usage=None, resp_id='resp-1',
              model='mock-model'):
    msg = {'role': 'assistant', 'content': content}
    if tool_calls is not None:
        msg['tool_calls'] = tool_calls
    resp = {
        'id': resp_id,
        'model': model,
        'choices': [{'index': 0, 'message': msg,
                     'finish_reason': 'tool_calls' if tool_calls else 'stop'}],
    }
    if usage is not None:
        resp['usage'] = usage
    return resp


def _tool_call(tool_name, args, call_id):
    return {
        'id': call_id,
        'type': 'function',
        'function': {
            'name': tool_name,
            'arguments': json.dumps(args, ensure_ascii=False),
        },
    }


def _args(genre, tool='kmeans'):
    return {
        'genre': genre,
        'data_version': DATA_VERSION,
        'profile_version': PROFILE_VERSION,
        'split_id': SPLIT_ID,
        't1': T1,
    }


def _prompt_config(prompt_text='完成指定单类型工具调用并按要求汇总。'):
    return prompt_text


def _make_registry(base_dir, fail_genres=None):
    mock_set = H.MockToolSet(base_dir=base_dir, fail_genres=fail_genres)
    registry = H.build_default_registry(mock_set.handlers())
    return registry, mock_set


class TestRegistryAndSchema(unittest.TestCase):

    def test_whitelist_and_schemas(self):
        reg = H.build_default_registry()
        self.assertEqual(set(reg.names()), set(H.TOOL_NAMES))
        self.assertTrue(reg.is_allowed('evaluate_pca_for_genre'))
        self.assertTrue(reg.is_allowed('evaluate_kmeans_for_genre'))
        self.assertFalse(reg.is_allowed('rm_rf'))
        with self.assertRaises(H.ToolNotAllowedError):
            reg.validate_input('rm_rf', _args('Action'))
        schemas = reg.openai_tools()
        self.assertEqual(len(schemas), 2)
        for s in schemas:
            fn = s['function']
            self.assertNotIn('genres', fn['parameters']['properties'])
            self.assertNotIn('experiment_run_id', fn['parameters']['properties'])
            self.assertNotIn('output_uri', fn['parameters']['properties'])
            self.assertEqual(set(fn['parameters']['required']),
                             set(H.SHARED_INPUT_FIELDS))

    def test_rejects_invalid_inputs(self):
        reg = H.build_default_registry()
        # genres 多类型
        bad = _args('Action')
        bad.pop('genre')
        bad['genres'] = ['Action', 'Comedy']
        with self.assertRaises(H.ToolInputError) as ctx:
            reg.validate_input('evaluate_kmeans_for_genre', bad)
        self.assertIn('genres', str(ctx.exception))
        # 未知类型 / 多类型列表
        for g in ("Children's", ['Action'], '', None):
            p = _args('Action')
            p['genre'] = g
            with self.assertRaises(H.ToolInputError):
                reg.validate_input('evaluate_kmeans_for_genre', p)
        # 缺少字段
        for field in H.SHARED_INPUT_FIELDS:
            p = _args('Action')
            p.pop(field)
            with self.assertRaises(H.ToolInputError):
                reg.validate_input('evaluate_kmeans_for_genre', p)
        # 未定义字段 / 注入字段不应出现在模型 schema 输入
        p = _args('Action')
        p['experiment_run_id'] = 'x'
        with self.assertRaises(H.ToolInputError):
            reg.validate_input('evaluate_kmeans_for_genre', p)
        p = _args('Action')
        p['output_uri'] = 'x'
        with self.assertRaises(H.ToolInputError):
            reg.validate_input('evaluate_kmeans_for_genre', p)
        # t1 类型/范围
        for t1 in ('974862386', True, 0, -1, 1.5):
            p = _args('Action')
            p['t1'] = t1
            with self.assertRaises(H.ToolInputError):
                reg.validate_input('evaluate_kmeans_for_genre', p)
        # 合法输入仅返回 5 个任务字段
        ok = reg.validate_input('evaluate_pca_for_genre', _args('Action'))
        self.assertEqual(set(ok), set(H.SHARED_INPUT_FIELDS))


class TestAdapter(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='iter4-harness-adapter-')
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_inject_return_and_trajectory(self):
        captured = []
        returned = {'status': 'SUCCESS', 'tool_name':
                    'evaluate_kmeans_for_genre', 'genre': 'Action',
                    'experiment_run_id': 'run-1', 'summary': {'selected_k': 3},
                    'report_uri': 'r', 'detail_uri': 'd', 'error': None}

        def handler(payload):
            captured.append(payload)
            return returned

        reg = H.build_default_registry({
            'evaluate_kmeans_for_genre': handler})
        traj = os.path.join(self.tmp, 'trajectory.jsonl')
        adapter = H.HarnessAdapter(reg, 'run-1', trajectory_path=traj)
        p = _args('Action')
        # 模型若自带注入字段也必须被 Harness 覆盖
        p['experiment_run_id'] = 'evil-run'
        p['output_uri'] = 'evil/path'
        result = adapter.invoke_tool('evaluate_kmeans_for_genre', p)
        self.assertIs(result, returned)
        self.assertEqual(len(captured), 1)
        payload = captured[0]
        self.assertEqual(payload['experiment_run_id'], 'run-1')
        self.assertEqual(
            payload['output_uri'],
            'reports/iter4/run-1/evaluate_kmeans_for_genre/Action')
        self.assertEqual(set(payload), set(H.SHARED_INPUT_FIELDS)
                         | set(H.INJECTED_FIELDS))
        with open(traj, encoding='utf-8') as f:
            lines = [json.loads(x) for x in f if x.strip()]
        self.assertEqual(len(lines), 1)
        rec = lines[0]
        self.assertEqual(rec['call_seq'], 1)
        self.assertEqual(rec['business_call_index'], 1)
        self.assertEqual(rec['tool_name'], 'evaluate_kmeans_for_genre')
        self.assertEqual(rec['genre'], 'Action')
        self.assertEqual(rec['input_summary']['output_uri'],
                         'reports/iter4/run-1/evaluate_kmeans_for_genre/Action')
        self.assertEqual(rec['injected']['experiment_run_id'], 'run-1')
        self.assertEqual(set(rec['overridden_input_fields']),
                         {'experiment_run_id', 'output_uri'})
        self.assertTrue(rec['executed'])
        self.assertEqual(rec['status'], 'SUCCESS')
        self.assertEqual(rec['report_uri'], 'r')
        self.assertEqual(rec['detail_uri'], 'd')
        self.assertIn('started_at', rec)
        self.assertIn('ended_at', rec)
        self.assertGreaterEqual(rec['duration_ms'], 0)

    def test_rejections_and_duplicate(self):
        calls = []

        def handler(payload):
            calls.append(payload)
            return {'status': 'SUCCESS', 'tool_name': payload.get('genre'),
                    'summary': {}, 'error': None}

        reg = H.build_default_registry({
            'evaluate_kmeans_for_genre': handler})
        self.tmp_traj = os.path.join(self.tmp, 'traj.jsonl')
        adapter = H.HarnessAdapter(reg, 'run-2',
                                   trajectory_path=self.tmp_traj)
        # 未知工具
        r = adapter.invoke_tool('not_allowed', _args('Action'))
        self.assertEqual(r['status'], 'INVALID_INPUT')
        self.assertEqual(r['error']['code'], 'TOOL_NOT_ALLOWED')
        self.assertEqual(len(calls), 0)
        # 多类型入参
        bad = _args('Action')
        bad.pop('genre')
        bad['genres'] = ['Action', 'Comedy']
        r = adapter.invoke_tool('evaluate_kmeans_for_genre', bad)
        self.assertEqual(r['status'], 'INVALID_INPUT')
        self.assertEqual(r['error']['code'], 'INVALID_INPUT')
        self.assertEqual(len(calls), 0)
        # 正常一次
        r1 = adapter.invoke_tool('evaluate_kmeans_for_genre', _args('Action'))
        self.assertEqual(r1['status'], 'SUCCESS')
        self.assertEqual(len(calls), 1)
        # 同一 run 内同类型重复：拒绝且不再执行
        r2 = adapter.invoke_tool('evaluate_kmeans_for_genre', _args('Action'))
        self.assertEqual(r2['status'], 'INVALID_INPUT')
        self.assertEqual(r2['error']['code'], 'DUPLICATE_CALL')
        self.assertEqual(len(calls), 1)
        stats = adapter.stats()
        self.assertEqual(stats['attempt_count'], 4)
        self.assertEqual(stats['business_tool_call_count'], 1)
        self.assertEqual(stats['rejected_call_count'], 3)
        with open(self.tmp_traj, encoding='utf-8') as f:
            recs = [json.loads(x) for x in f if x.strip()]
        self.assertEqual([r['executed'] for r in recs],
                         [False, False, True, False])
        self.assertEqual(recs[0]['error']['code'], 'TOOL_NOT_ALLOWED')

    def test_duplicate_allowed_across_distinct_tools_genres(self):
        reg = H.build_default_registry({
            'evaluate_kmeans_for_genre': lambda p: {'status': 'SUCCESS'},
            'evaluate_pca_for_genre': lambda p: {'status': 'SUCCESS'},
        })
        adapter = H.HarnessAdapter(reg, 'run-3')
        self.assertEqual(adapter.invoke_tool(
            'evaluate_kmeans_for_genre', _args('Action'))['status'], 'SUCCESS')
        self.assertEqual(adapter.invoke_tool(
            'evaluate_kmeans_for_genre', _args('Comedy'))['status'], 'SUCCESS')
        self.assertEqual(adapter.invoke_tool(
            'evaluate_pca_for_genre', _args('Action'))['status'], 'SUCCESS')
        self.assertEqual(adapter.stats()['business_tool_call_count'], 3)


class TestUsage(unittest.TestCase):

    def test_extract_full_usage_and_details(self):
        resp = _response(usage=_usage(100, 40, 140), resp_id='chatcmpl-1',
                         model='m-actual')
        rec = H.extract_usage_record(resp, 'E5', 'STANDARD', MODEL_ID)
        self.assertEqual(rec['input_tokens'], 100)
        self.assertEqual(rec['output_tokens'], 40)
        self.assertEqual(rec['total_tokens'], 140)
        self.assertEqual(rec['total_tokens_source'], 'server')
        self.assertEqual(rec['request_id'], 'chatcmpl-1')
        self.assertEqual(rec['usage_status'], 'complete')
        self.assertEqual(rec['missing_fields'], [])
        self.assertEqual(rec['raw_usage']['prompt_tokens_details'],
                         {'cached_tokens': 20})
        self.assertEqual(rec['raw_usage']['completion_tokens_details'],
                         {'reasoning_tokens': 8})
        self.assertEqual(rec['experiment_id'], 'E5')
        self.assertEqual(rec['mode'], 'STANDARD')
        self.assertEqual(rec['model_id'], MODEL_ID)
        self.assertEqual(rec['response_model'], 'm-actual')

    def test_missing_usage_not_zero(self):
        rec = H.extract_usage_record({'id': 'r-1'}, 'E5', 'PTC', MODEL_ID)
        self.assertIsNone(rec['input_tokens'])
        self.assertIsNone(rec['output_tokens'])
        self.assertIsNone(rec['total_tokens'])
        self.assertEqual(rec['total_tokens_source'], '不可获取')
        self.assertEqual(rec['usage_status'], 'unavailable')
        self.assertIn('input_tokens', rec['missing_fields'])
        self.assertIn('output_tokens', rec['missing_fields'])
        self.assertIn('total_tokens', rec['missing_fields'])
        self.assertNotIn('request_id', rec['missing_fields'])
        self.assertEqual(rec['request_id'], 'r-1')
        # 完全无响应也不能填 0
        rec2 = H.extract_usage_record(None, 'E5', 'PTC', MODEL_ID)
        self.assertIsNone(rec2['input_tokens'])
        self.assertEqual(rec2['usage_status'], 'unavailable')
        self.assertIn('request_id', rec2['missing_fields'])

    def test_total_fallback_annotated(self):
        resp = _response(usage={'prompt_tokens': 12, 'completion_tokens': 8})
        rec = H.extract_usage_record(resp, 'E5', 'STANDARD', MODEL_ID)
        self.assertEqual(rec['total_tokens'], 20)
        self.assertEqual(rec['total_tokens_source'], '按 input+output 汇总')
        self.assertEqual(rec['usage_status'], 'complete')
        self.assertEqual(rec['missing_fields'], [])

    def test_group_summary_missing_fields(self):
        records = [
            H.extract_usage_record(_response(usage=_usage(100, 40, 140)),
                                   'E5', 'STANDARD', MODEL_ID),
            H.extract_usage_record(_response(usage=_usage(50, 10, 60)),
                                   'E5', 'STANDARD', MODEL_ID),
        ]
        stats = {'business_tool_call_count': 1, 'attempt_count': 1,
                 'total_tool_duration_ms': 12,
                 'tool_durations_ms': [12], 'status_counts': {'SUCCESS': 1}}
        s = H.summarize_usage(records, tool_stats=stats)
        self.assertEqual(s['model_request_count'], 2)
        self.assertEqual(s['input_tokens_total'], 150)
        self.assertEqual(s['output_tokens_total'], 50)
        self.assertEqual(s['total_tokens_total'], 200)
        self.assertTrue(s['usage_complete'])
        self.assertEqual(s['tool_call_count'], 1)
        self.assertEqual(s['tool_total_duration_ms'], 12)
        # 有请求缺失输出 -> 组汇总不把部分和伪装为完整总量
        records2 = records + [H.extract_usage_record(
            {'id': 'r-missing'}, 'E5', 'STANDARD', MODEL_ID)]
        s2 = H.summarize_usage(records2, tool_stats=stats)
        self.assertIsNone(s2['output_tokens_total'])
        self.assertEqual(s2['missing_request_counts']['output_tokens'], 1)
        self.assertEqual(s2['tokens_status']['output_tokens'], '不可获取')
        self.assertFalse(s2['usage_complete'])
        self.assertIn('output_tokens', s2['unavailable_fields'])


class PromptTests(unittest.TestCase):

    def test_frozen_prompt_hashes_and_render(self):
        for pid, spec in H.PROMPT_SPECS.items():
            text, digest, path = H.load_prompt_template(pid)
            self.assertEqual(digest, spec['template_sha256'], pid)
            self.assertTrue(os.path.isfile(path))
        info = H.render_prompt('P-KM-S', DATA_VERSION, PROFILE_VERSION,
                               SPLIT_ID, T1)
        self.assertEqual(info['prompt_id'], 'P-KM-S')
        self.assertIn(DATA_VERSION, info['rendered_text'])
        self.assertIn(PROFILE_VERSION, info['rendered_text'])
        self.assertIn(SPLIT_ID, info['rendered_text'])
        self.assertIn(str(T1), info['rendered_text'])
        self.assertNotIn('{{', info['rendered_text'])
        self.assertEqual(info['rendered_sha256'],
                         H.prompts.sha256_text(info['rendered_text']))
        # 同一渲染输入逐字一致（配对实验共用）
        info2 = H.render_prompt('P-KM-S', DATA_VERSION, PROFILE_VERSION,
                                SPLIT_ID, T1)
        self.assertEqual(info['rendered_text'], info2['rendered_text'])
        self.assertEqual(info['rendered_sha256'], info2['rendered_sha256'])
        with self.assertRaises(H.PromptIntegrityError):
            H.render_prompt_template('{{OUTPUT_URI}}', 'a', 'b', 'c', 1)


class TestStandardMode(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='iter4-harness-std-')
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_standard_special_one_call(self):
        registry, mock_set = _make_registry(os.path.join(self.tmp, 'mock'))
        calls = []
        seen_messages = []

        def model_call(messages, tools):
            seen_messages.append(messages)
            n = len(calls)
            if n == 0:
                calls.append('r1')
                return _response(tool_calls=[_tool_call(
                    'evaluate_kmeans_for_genre', _args('Action'), 'call-a')],
                    usage=_usage(200, 30, 230), resp_id='std-1')
            calls.append('r2')
            return _response(
                content='专项结果已汇总。',
                usage=_usage(300, 20, 320), resp_id='std-2')

        cfg = {
            'experiment_id': 'E5-mock',
            'mode': 'STANDARD',
            'experiment_run_id': 'std-run-1',
            'model_id': MODEL_ID,
            'model_parameters': {'temperature': 0},
            'prompt_text': _prompt_config(),
            'expected_tool_calls': 1,
        }
        result = H.run_standard_experiment(
            cfg, registry, model_call, os.path.join(self.tmp, 'art'))
        self.assertEqual(result['status'], 'SUCCESS', result.get('error'))
        self.assertEqual(result['final_answer'], '专项结果已汇总。')
        self.assertEqual(result['verification']['actual_tool_call_count'], 1)
        self.assertTrue(result['verification']['tool_call_count_matches'])
        self.assertEqual(result['usage_summary']['model_request_count'], 2)
        self.assertEqual(result['usage_summary']['input_tokens_total'], 500)
        self.assertEqual(result['usage_summary']['output_tokens_total'], 50)
        self.assertEqual(result['usage_summary']['total_tokens_total'], 550)
        self.assertEqual(result['usage_summary']['tool_call_count'], 1)
        self.assertEqual(len(mock_set.calls), 1)
        self.assertEqual(
            mock_set.calls[0]['output_uri'],
            'reports/iter4/std-run-1/evaluate_kmeans_for_genre/Action')
        self.assertEqual(mock_set.calls[0]['experiment_run_id'], 'std-run-1')
        # 第二次模型调用应包含完整工具结果（标准模式）
        second = seen_messages[1]
        self.assertEqual(second[-1]['role'], 'tool')
        tool_payload = json.loads(second[-1]['content'])
        self.assertEqual(tool_payload['status'], 'SUCCESS')
        self.assertEqual(tool_payload['genre'], 'Action')
        self.assertIn('report_uri', tool_payload)
        # 产物落盘
        for key in ('prompt', 'transcript', 'trajectory', 'model_responses',
                    'usage_requests', 'usage_summary'):
            self.assertTrue(os.path.isfile(result['files'][key]), key)
        self.assertTrue(os.path.isfile(result['result_json']))
        with open(result['files']['trajectory'], encoding='utf-8') as f:
            traj = [json.loads(x) for x in f if x.strip()]
        self.assertEqual(len(traj), 1)
        self.assertEqual(traj[0]['call_seq'], 1)
        mock_report = os.path.join(
            self.tmp, 'mock', 'reports', 'iter4', 'std-run-1',
            'evaluate_kmeans_for_genre', 'Action', 'report.json')
        self.assertTrue(os.path.isfile(mock_report))

    def test_standard_batch_ten_calls_parallel(self):
        registry, mock_set = _make_registry(os.path.join(self.tmp, 'mock'))
        seen_messages = []
        calls = []

        def model_call(messages, tools):
            seen_messages.append(messages)
            if not calls:
                calls.append(1)
                tcs = [_tool_call('evaluate_kmeans_for_genre',
                                  _args(g), 'call-%d' % i)
                       for i, g in enumerate(BATCH)]
                return _response(tool_calls=tcs,
                                 usage=_usage(1000, 400, 1400), resp_id='b-1')
            calls.append(2)
            return _response(content='十类型汇总完成。',
                             usage=_usage(1500, 100, 1600), resp_id='b-2')

        cfg = {
            'experiment_id': 'E7-mock',
            'mode': 'STANDARD',
            'experiment_run_id': 'std-batch-run',
            'model_id': MODEL_ID,
            'prompt_text': _prompt_config(),
            'expected_tool_calls': 10,
        }
        result = H.run_standard_experiment(
            cfg, registry, model_call, os.path.join(self.tmp, 'art'))
        self.assertEqual(result['status'], 'SUCCESS', result.get('error'))
        self.assertEqual(result['verification']['actual_tool_call_count'], 10)
        self.assertTrue(result['verification']['tool_call_count_matches'])
        self.assertEqual(len(mock_set.calls), 10)
        self.assertEqual([c['genre'] for c in mock_set.calls], BATCH)
        for c in mock_set.calls:
            self.assertEqual(
                c['output_uri'],
                'reports/iter4/std-batch-run/evaluate_kmeans_for_genre/'
                + c['genre'])
        # 第二次模型请求中应有 10 条 tool 消息（=10 次真实调用结果）
        tool_msgs = [m for m in seen_messages[1] if m.get('role') == 'tool']
        self.assertEqual(len(tool_msgs), 10)
        self.assertEqual(result['usage_summary']['model_request_count'], 2)
        self.assertEqual(result['usage_summary']['input_tokens_total'], 2500)
        self.assertEqual(result['usage_summary']['output_tokens_total'], 500)
        self.assertEqual(result['usage_summary']['tool_call_count'], 10)
        with open(result['files']['trajectory'], encoding='utf-8') as f:
            traj = [json.loads(x) for x in f if x.strip()]
        self.assertEqual([t['genre'] for t in traj], BATCH)
        self.assertEqual([t['business_call_index'] for t in traj],
                         list(range(1, 11)))


@unittest.skipUnless(HAS_NODE, 'Node 不可用，跳过 PTC 执行测试')
class TestPtcMode(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='iter4-harness-ptc-')
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _run_ptc(self, program_text, expected, run_id='ptc-run-1',
                 fail_genres=None, timeout_s=15.0, final_answer='已完成。'):
        registry, mock_set = _make_registry(
            os.path.join(self.tmp, 'mock'), fail_genres=fail_genres)
        seen_messages = []
        calls = []

        def model_call(messages, tools):
            seen_messages.append(messages)
            if not calls:
                calls.append(1)
                return _response(
                    content='```ts\n' + program_text + '\n```',
                    usage=_usage(400, 120, 520), resp_id='ptc-1')
            calls.append(2)
            return _response(content=final_answer,
                             usage=_usage(120, 30, 150), resp_id='ptc-2')

        cfg = {
            'experiment_id': 'E8-mock',
            'mode': 'PTC',
            'experiment_run_id': run_id,
            'model_id': MODEL_ID,
            'ptc_timeout_s': timeout_s,
            'prompt_text': _prompt_config(),
            'expected_tool_calls': expected,
        }
        result = H.run_ptc_experiment(
            cfg, registry, model_call, os.path.join(self.tmp, 'art-' + run_id))
        return result, mock_set, seen_messages

    def test_ptc_special_one_call(self):
        program = """
interface Row { genre: string; status: string }
const r = await invokeTool("evaluate_kmeans_for_genre", {
  genre: "Action",
  data_version: "%s",
  profile_version: "%s",
  split_id: "%s",
  t1: %d
});
const row: Row = { genre: r.genre, status: r.status };
console.log(JSON.stringify(row));
""" % (DATA_VERSION, PROFILE_VERSION, SPLIT_ID, T1)
        result, mock_set, seen = self._run_ptc(program, expected=1)
        self.assertEqual(result['status'], 'SUCCESS', result.get('error'))
        self.assertEqual(result['verification']['actual_tool_call_count'], 1)
        self.assertTrue(result['verification']['tool_call_count_matches'])
        self.assertEqual(len(mock_set.calls), 1)
        self.assertEqual(mock_set.calls[0]['genre'], 'Action')
        self.assertEqual(result['ptc_summary'],
                         {'genre': 'Action', 'status': 'SUCCESS'})
        self.assertEqual(result['final_answer'], '已完成。')
        # 第二次模型请求只包含摘要，不包含完整报告/报告引用
        last_msg = seen[1][-1]['content']
        self.assertIn('Action', last_msg)
        self.assertNotIn('report_uri', last_msg)
        self.assertNotIn('detail_uri', last_msg)
        for key in ('prompt', 'ptc_interface', 'program_source', 'ptc_summary',
                    'transcript', 'trajectory', 'usage_requests',
                    'usage_summary', 'execution_events', 'execution_log'):
            self.assertTrue(os.path.isfile(result['files'][key]), key)
        self.assertEqual(result['usage_summary']['model_request_count'], 2)
        self.assertEqual(len(result['verification']['status_counts']), 1)
        self.assertEqual(result['usage_summary']['tool_call_count'], 1)
        with open(result['files']['trajectory'], encoding='utf-8') as f:
            traj = [json.loads(x) for x in f if x.strip()]
        self.assertEqual(len(traj), 1)
        self.assertEqual(traj[0]['call_seq'], 1)
        self.assertEqual(traj[0]['executed'], True)
        self.assertIn('ptc', result['files']['execution_log'])

    def test_ptc_batch_ten_calls_in_order_summary_only(self):
        program = """
interface Row { genre: string; status: string; selected_k: number | null }
const genres: string[] = %s;
const rows: Row[] = [];
for (const g of genres) {
  const r = await invokeTool("evaluate_kmeans_for_genre", {
    genre: g,
    data_version: "%s",
    profile_version: "%s",
    split_id: "%s",
    t1: %d
  });
  rows.push({
    genre: r.genre,
    status: r.status,
    selected_k: r.summary && typeof r.summary.selected_k === "number"
      ? r.summary.selected_k : null
  });
}
console.log(JSON.stringify(rows));
""" % (json.dumps(BATCH), DATA_VERSION, PROFILE_VERSION, SPLIT_ID, T1)
        result, mock_set, seen = self._run_ptc(
            program, expected=10, run_id='ptc-batch-run')
        self.assertEqual(result['status'], 'SUCCESS', result.get('error'))
        self.assertEqual(result['verification']['actual_tool_call_count'], 10)
        self.assertTrue(result['verification']['tool_call_count_matches'])
        self.assertEqual([c['genre'] for c in mock_set.calls], BATCH)
        for c in mock_set.calls:
            self.assertEqual(
                c['output_uri'],
                'reports/iter4/ptc-batch-run/evaluate_kmeans_for_genre/'
                + c['genre'])
        summary = result['ptc_summary']
        self.assertIsInstance(summary, list)
        self.assertEqual(len(summary), 10)
        self.assertEqual([r['genre'] for r in summary], BATCH)
        self.assertTrue(all(r['status'] == 'SUCCESS' for r in summary))
        self.assertTrue(all(r['selected_k'] == 3 for r in summary))
        # 仅摘要回传模型：不包含完整报告路径/明细
        second_user = seen[1][-1]['content']
        for forbidden in ('report_uri', 'detail_uri', '"metrics"'):
            self.assertNotIn(forbidden, second_user)
        # 十份完整报告/明细均持久化
        for g in BATCH:
            base = os.path.join(self.tmp, 'mock', 'reports', 'iter4',
                                'ptc-batch-run', 'evaluate_kmeans_for_genre', g)
            self.assertTrue(os.path.isfile(os.path.join(base, 'report.json')), g)
            self.assertTrue(os.path.isfile(os.path.join(base, 'detail.json')), g)
        with open(result['files']['trajectory'], encoding='utf-8') as f:
            traj = [json.loads(x) for x in f if x.strip()]
        self.assertEqual(len(traj), 10)
        self.assertEqual([t['genre'] for t in traj], BATCH)
        self.assertEqual([t['call_seq'] for t in traj], list(range(1, 11)))
        self.assertEqual(result['usage_summary']['model_request_count'], 2)

    def test_ptc_failed_genre_row_preserved(self):
        program = """
const genres: string[] = %s;
const rows: any[] = [];
for (const g of genres) {
  const r = await invokeTool("evaluate_kmeans_for_genre", {
    genre: g,
    data_version: "%s",
    profile_version: "%s",
    split_id: "%s",
    t1: %d
  });
  rows.push({ genre: g, status: r.status,
              error: r.error ? r.error.message : null });
}
console.log(JSON.stringify(rows));
""" % (json.dumps(BATCH), DATA_VERSION, PROFILE_VERSION, SPLIT_ID, T1)
        result, mock_set, _ = self._run_ptc(
            program, expected=10, run_id='ptc-fail-row',
            fail_genres={'Comedy'})
        self.assertEqual(result['status'], 'SUCCESS', result.get('error'))
        self.assertEqual(result['verification']['actual_tool_call_count'], 10)
        rows = result['ptc_summary']
        self.assertEqual(len(rows), 10)
        by_genre = {r['genre']: r for r in rows}
        self.assertEqual(by_genre['Comedy']['status'], 'DATA_UNAVAILABLE')
        self.assertTrue(by_genre['Comedy']['error'])
        self.assertEqual(by_genre['Action']['status'], 'SUCCESS')
        with open(result['files']['trajectory'], encoding='utf-8') as f:
            traj = [json.loads(x) for x in f if x.strip()]
        comedy = [t for t in traj if t['genre'] == 'Comedy'][0]
        self.assertEqual(comedy['status'], 'DATA_UNAVAILABLE')
        self.assertEqual(comedy['executed'], True)

    def test_ptc_rejects_dangerous_source_and_runtime_whitelist(self):
        # 1) 静态拒绝 import/fs
        bad = 'import fs from "node:fs";\nconsole.log(String(fs.readFileSync("/etc/hostname")));\n'
        result, mock_set, _ = self._run_ptc(bad, expected=0,
                                            run_id='ptc-bad-src')
        self.assertEqual(result['status'], 'FAILED')
        self.assertEqual(result['error']['code'], 'PTC_SOURCE_REJECTED')
        self.assertEqual(len(mock_set.calls), 0)
        self.assertEqual(result['verification']['actual_tool_call_count'], 0)
        self.assertTrue(os.path.isfile(result['files']['execution_log']))
        self.assertFalse(os.path.exists(os.path.join(
            os.path.dirname(result['files']['execution_log']),
            'sandbox', 'report.json')))
        # 2) 运行时白名单：invokeTool 调用未知工具被拒绝且不执行
        program = """
const r = await invokeTool("delete_everything", { genre: "Action" });
console.log(JSON.stringify({ status: r.status,
  error_code: r.error ? r.error.code : null }));
"""
        result2, _, _ = self._run_ptc(program, expected=0,
                                      run_id='ptc-bad-tool')
        self.assertEqual(result2['status'], 'SUCCESS', result2.get('error'))
        self.assertEqual(result2['ptc_summary']['status'], 'INVALID_INPUT')
        self.assertEqual(result2['ptc_summary']['error_code'],
                         'TOOL_NOT_ALLOWED')
        self.assertEqual(result2['verification']['actual_tool_call_count'], 0)
        self.assertEqual(
            result2['verification']['tool_attempt_count'], 1)
        self.assertEqual(
            result2['verification']['rejected_call_count'], 1)
        # 3) 静态校验覆盖更多危险能力
        for src in ('const x = process.env;', 'fetch("http://example.com")',
                    'const fs = require("fs");', 'eval("1+1")',
                    'const f = new Function("return 1");',
                    'import("node:fs")'):
            with self.assertRaises(H.PtcValidationError):
                H.validate_ts_source(src)

    def test_ptc_timeout_kills_and_reports_failure(self):
        program = 'await new Promise((resolve) => setTimeout(resolve, 5000));\nconsole.log("late");\n'
        result, mock_set, _ = self._run_ptc(
            program, expected=0, run_id='ptc-timeout', timeout_s=0.7)
        self.assertEqual(result['status'], 'FAILED')
        self.assertEqual(result['error']['code'], 'PTC_TIMEOUT')
        self.assertTrue(result['execution']['timed_out'])
        self.assertEqual(len(mock_set.calls), 0)
        self.assertEqual(result['verification']['actual_tool_call_count'], 0)
        self.assertFalse(result['final_answer'])


class TestMockToolsAreMarked(unittest.TestCase):

    def test_mock_results_labeled(self):
        tmp = tempfile.mkdtemp(prefix='iter4-mock-label-')
        self.addCleanup(shutil.rmtree, tmp, True)
        reg, mock_set = _make_registry(tmp)
        adapter = H.HarnessAdapter(reg, 'mock-label-run')
        res = adapter.invoke_tool('evaluate_pca_for_genre', _args('Action'))
        self.assertTrue(res['summary']['mock'])
        self.assertTrue(any('MOCK' in w for w in res['warnings']))


if __name__ == '__main__':
    unittest.main()
