# -*- coding: utf-8 -*-
"""
Agent API 端到端单测。

组合真实组件：TaskStore + PipelineScheduler + HadoopTool + api.Handler，
后端用 fake_hadoop.FakeHadoopServer 替换成员A服务。
覆盖接口规范第 4/6/13/15/18 节的行为约定：
  · 参数校验在 HTTP 200 里回 FAILED + error；
  · 异步任务：创建即 PENDING，轮询到终态；
  · SUCCESS 结果含第 13 节字段；
  · 失败任务写明环节+原因，且部分结果缺失处是 null；
  · 追问接口走大模型主路径（单测环境以 fake 模型响应隔离真实网络）。
夹具数值为测试数据，不代表真实执行结果。
"""

import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

import _paths  # noqa: F401
import api
import hadoop_tool
import llm
from fake_hadoop import FakeHadoop, FakeHadoopServer
from scheduler import PipelineScheduler
from store import TaskStore
from hadoop_tool import HadoopTool


def fake_intent(prompt):
    """测试用确定性模型响应：仅用于隔离真实大模型网络调用。"""
    text = prompt or ''
    do_clean = not ('只评估' in text or '不清洗' in text or 'score-only' in text)
    return {'do_clean': do_clean, 'focus_dimensions': [],
            'data_version': None, 'rule_version': None,
            'confidence': 'high'}


class TestAgentApi(unittest.TestCase):

    fail_at = None  # 子类/用例可覆盖

    def setUp(self):
        self._llm_patch = mock.patch.object(
            llm, 'classify_intent', side_effect=fake_intent)
        self._llm_patch.start()
        self.addCleanup(self._llm_patch.stop)
        self.dirs = [tempfile.TemporaryDirectory() for _ in range(3)]
        state_dir, tasks_dir, results_dir = (d.name for d in self.dirs)
        self.srv = FakeHadoopServer(state_dir, fail_at=self.fail_at)
        # 用例可在 setUp 之后改这个 dict 来注入"某环节失败"
        self.opts = FakeHadoop.server_options
        self._orig_state_dir = hadoop_tool.STATE_DIR
        hadoop_tool.STATE_DIR = state_dir

        self.store = TaskStore(tasks_dir)
        self.tool = HadoopTool(base_url=self.srv.base_url, timeout=10)
        self.scheduler = PipelineScheduler(self.store, self.tool,
                                           results_dir=results_dir)
        self.scheduler.start()
        self.httpd = api.make_server(self.store, self.tool, self.scheduler,
                                     '127.0.0.1', 0)
        self.t = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.t.start()
        host, port = self.httpd.server_address[:2]
        self.base = 'http://%s:%d' % (host, port)

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.scheduler.stop()
        hadoop_tool.STATE_DIR = self._orig_state_dir
        self.srv.stop()
        for d in self.dirs:
            d.cleanup()

    # ---------------- 客户端辅助 ----------------

    def _req(self, method, path, body=None):
        data = json.dumps(body, ensure_ascii=False).encode('utf-8') if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode('utf-8'))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode('utf-8'))

    def post_json(self, path, body):
        return self._req('POST', path, body)

    def get_json(self, path):
        return self._req('GET', path)

    def _create(self, prompt='请使用默认规则清洗 MovieLens 1M，评估清洗前后的五个数据质量维度。',
                **kw):
        body = {'prompt': prompt, 'data_version': 'movielens-1m-v2'}
        body.update(kw)
        status, resp = self.post_json('/api/tasks', body)
        self.assertEqual(status, 200)
        return resp

    def _wait_terminal(self, task_id, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            _, rec = self.get_json('/api/tasks/%s' % task_id)
            if rec['status'] in ('SUCCESS', 'FAILED'):
                return rec
            time.sleep(0.03)
        self.fail('任务 %s 超时未到终态（最后状态 %s）' % (task_id, rec))

    # ---------------- 参数校验（第 4/15 节）----------------

    def test_missing_prompt(self):
        st, resp = self.post_json('/api/tasks', {'data_version': 'movielens-1m-v2'})
        self.assertEqual(st, 200)  # 业务失败按约定走 HTTP 200
        self.assertEqual(resp['status'], 'FAILED')
        self.assertEqual(resp['error']['code'], 'INVALID_REQUEST')
        self.assertIn('prompt', resp['error']['message'])

    def test_missing_data_version(self):
        st, resp = self.post_json('/api/tasks', {'prompt': '清洗'})
        self.assertEqual(resp['error']['code'], 'INVALID_REQUEST')

    def test_unregistered_data_version(self):
        resp = self._create(data_version='movielens-99m-v9')
        self.assertEqual(resp['status'], 'FAILED')
        self.assertEqual(resp['error']['code'], 'INVALID_DATA_VERSION')

    def test_unregistered_rule_version(self):
        resp = self._create(rule_version='rule-v99')
        self.assertEqual(resp['error']['code'], 'INVALID_RULE_VERSION')

    def test_bad_score_config(self):
        resp = self._create(score_config={'accurate': 'yes'})
        self.assertEqual(resp['error']['code'], 'INVALID_REQUEST')

    def test_invalid_json_body_is_protocol_error(self):
        req = urllib.request.Request(self.base + '/api/tasks',
                                     data=b'{not json', method='POST',
                                     headers={'Content-Type': 'application/json'})
        try:
            urllib.request.urlopen(req, timeout=10)
            self.fail('应返回 4xx')
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 400)

    # ---------------- 成功链路（第 5/6/13 节）----------------

    def test_full_pipeline_success(self):
        created = self._create()
        self.assertEqual(created['status'], 'PENDING')
        self.assertRegex(created['task_id'], r'^task_\d{8}_\d{4}$')
        self.assertIn('understanding', created)

        rec = self._wait_terminal(created['task_id'])
        self.assertEqual(rec['status'], 'SUCCESS', rec.get('message'))
        self.assertEqual(rec['stage'], 'COMPLETED')
        self.assertIn('94.6000', rec['message'])  # 真实夹具分数出现在完成消息中

        st, result = self.get_json('/api/tasks/%s/result' % created['task_id'])
        self.assertEqual(st, 200)
        self.assertEqual(result['status'], 'SUCCESS')
        self.assertEqual(result['before_score']['accurate'], 99.0)
        self.assertEqual(result['after_score']['accurate'], 100.0)
        self.assertEqual(result['score_change']['accurate'], 1.0)
        self.assertEqual(result['statistics']['isolated_count'], 1)
        self.assertEqual(result['T1_epoch'], 974862386)  # epoch 精确透传
        self.assertTrue(result['problems'])
        self.assertEqual(result['_assembled_by'], 'agent/http-pipeline(成员B)')
        # 报告四段（第 14 节）
        for k in ('method', 'improvements', 'unresolved', 'limitations'):
            self.assertIn(k, result['report'])

    def test_evaluate_only_leaves_after_null(self):
        created = self._create(prompt='只评估数据质量，不清洗')
        rec = self._wait_terminal(created['task_id'])
        self.assertEqual(rec['status'], 'SUCCESS')
        _, result = self.get_json('/api/tasks/%s/result' % created['task_id'])
        self.assertIsNone(result['after_score']['overall'])
        self.assertIsNone(result['statistics']['fixed_count'])
        self.assertEqual(result['data_version'], 'movielens-1m-v2')

    # ---------------- 失败链路（第 6/15/23 节）----------------

    def _run_failing(self):
        created = self._create()
        rec = self._wait_terminal(created['task_id'])
        self.assertEqual(rec['status'], 'FAILED')
        return rec

    def test_failure_reports_stage_and_cause(self):
        self.opts['fail_at'] = 'clean'
        rec = self._run_failing()
        err = rec['error']
        self.assertEqual(err['stage'], 'CLEANING')
        self.assertEqual(err['code'], 'HADOOP_EXECUTION_ERROR')
        self.assertIn('任务失败（环节 CLEANING）', rec['message'])
        self.assertIn('请检查 Hadoop 服务', rec['message'])  # 附指引

        st, resp = self.get_json('/api/tasks/%s/result' % rec['task_id'])
        self.assertEqual(resp['status'], 'FAILED')
        partial = resp['partial_result']  # 已完成环节结果如实保留
        self.assertEqual(partial['before_score']['accurate'], 99.0)
        self.assertIsNone(partial['after_score']['accurate'])  # 未执行=null 而非 0
        self.assertIsNone(partial['statistics']['fixed_count'])

    def test_failure_at_before_has_no_partial(self):
        self.opts['fail_at'] = 'before'
        rec = self._run_failing()
        self.assertEqual(rec['error']['stage'], 'BEFORE_SCORE')
        _, resp = self.get_json('/api/tasks/%s/result' % rec['task_id'])
        self.assertNotIn('partial_result', resp)  # 没有任何真实结果可给

    def test_hadoop_down_fails_cleanly(self):
        # 后端服务不可用 -> 任务 FAILED 且提示连接问题，不产生假结果
        self.srv.stop()
        created = self._create()
        rec = self._wait_terminal(created['task_id'])
        self.assertEqual(rec['status'], 'FAILED')
        self.assertIn('无法连接 Hadoop 服务', rec['error']['message'])

    # ---------------- 查询与追问 ----------------

    def test_unknown_task(self):
        st, resp = self.get_json('/api/tasks/task_19700101_9999')
        self.assertEqual(st, 200)
        self.assertEqual(resp['status'], 'FAILED')
        self.assertIn('任务不存在', resp['error']['message'])

    def test_list_and_health(self):
        created = self._create()
        _, lst = self.get_json('/api/tasks')
        ids = [t['task_id'] for t in lst['tasks']]
        self.assertIn(created['task_id'], ids)
        _, h = self.get_json('/health')
        self.assertEqual(h['service'], 'movielens-agent')
        self.assertFalse(h['llm_enabled'])  # 本环境无 API Key，模板路径

    def test_health_exposes_llm_name(self):
        """前端据此显示「当前接入的大模型」：字段必须在，且未配置时不给名字。"""
        _, h = self.get_json('/health')
        self.assertIn('llm_name', h)
        info = h['llm_name']
        self.assertIn('enabled', info)
        self.assertIn('name', info)
        self.assertIn('provider', info)
        self.assertIn('label', info)
        # 单测环境禁用真实模型（ML_LLM_DISABLE=1，见 _paths.py）：
        # 此时必须 enabled=False 且没有名字，不能让前端显示一个假的模型名。
        self.assertFalse(info['enabled'])
        self.assertIsNone(info['name'])

    def test_ask_endpoint(self):
        created = self._create()
        self._wait_terminal(created['task_id'])
        st, resp = self.post_json('/api/tasks/%s/ask' % created['task_id'],
                                  {'question': '被隔离的记录算修复了吗'})
        self.assertEqual(st, 200)
        # 追问已改为大模型主路径；单测环境禁用真实模型，应如实报「不可用」
        self.assertEqual(resp['source'], 'unavailable')
        self.assertIn('未配置可用的语言模型', resp['answer'])
        # 对话写入任务记录并可通过 GET /dialog 读取（刷新后能恢复）
        st, dialog = self.get_json('/api/tasks/%s/dialog' % created['task_id'])
        self.assertEqual(st, 200)
        self.assertEqual(len(dialog['dialog']), 2)
        self.assertEqual(dialog['dialog'][0]['role'], 'user')
        self.assertEqual(dialog['dialog'][0]['text'], '被隔离的记录算修复了吗')
        self.assertEqual(dialog['dialog'][1]['role'], 'assistant')
        self.assertEqual(dialog['dialog'][1]['source'], 'unavailable')

    def test_ask_uses_persisted_dialog_as_history(self):
        tid = self.store.new_task_id()
        self.store.create(tid, '任务', {'task_type': 'clustering',
                                       'notes': []},
                          task_type='clustering')
        calls = []

        def fake_answer(q, evidence, **kw):
            calls.append({'q': q, 'history': kw.get('history')})
            return '回答：' + q

        with mock.patch.object(llm, 'enabled', return_value=True), \
                mock.patch.object(llm, 'answer_question',
                                  side_effect=fake_answer):
            st1, r1 = self.post_json('/api/tasks/%s/ask' % tid,
                                     {'question': '第一问'})
            st2, r2 = self.post_json('/api/tasks/%s/ask' % tid,
                                     {'question': '第二问'})
        self.assertEqual(st1, 200)
        self.assertEqual(st2, 200)
        self.assertEqual(r1['answer'], '回答：第一问')
        self.assertEqual(r2['answer'], '回答：第二问')
        # 第二次调用时，服务端把第一次的问答作为 history 传给模型
        self.assertEqual(calls[0]['history'], None)
        hist = calls[1]['history']
        self.assertEqual([m['text'] for m in hist],
                         ['第一问', '回答：第一问'])
        _, dialog = self.get_json('/api/tasks/%s/dialog' % tid)
        self.assertEqual([m['role'] for m in dialog['dialog']],
                         ['user', 'assistant', 'user', 'assistant'])

    def test_ask_failed_task_supports_model_conversation(self):
        tid = self.store.new_task_id()
        self.store.create(tid, '对用户 1 聚类',
                          {'task_type': 'clustering', 'notes': ['理解说明']},
                          task_type='clustering')
        self.store.update(
            tid, status='FAILED', stage='CLUSTER_FIT', message='聚类失败',
            set_error=True,
            error={'code': 'ALGORITHM_ERROR', 'message': '样本不足',
                   'stage': 'CLUSTER_FIT'})
        captured = {}

        def fake_answer(q, evidence, **kw):
            captured['question'] = q
            captured['evidence'] = evidence
            return '失败原因：样本不足，可补充用户后重试'

        with mock.patch.object(llm, 'enabled', return_value=True), \
                mock.patch.object(llm, 'answer_question',
                                  side_effect=fake_answer):
            st, resp = self.post_json(
                '/api/tasks/%s/ask' % tid,
                {'question': '为什么失败？'})
        self.assertEqual(st, 200)
        self.assertEqual(resp['source'], 'llm')
        self.assertIn('样本不足', resp['answer'])
        self.assertEqual(captured['question'], '为什么失败？')
        ev = captured['evidence']
        self.assertEqual(ev['status'], 'FAILED')
        self.assertEqual(ev['stage'], 'CLUSTER_FIT')
        self.assertEqual(ev['error']['code'], 'ALGORITHM_ERROR')

    def test_unified_agent_unrelated_input_creates_chat_task(self):
        fake_resp = {
            'content': '你好！我可以帮你做 MovieLens 数据分析。',
            'tool_calls': [],
            'finish_reason': 'stop',
            'usage': {'prompt_tokens': 1, 'completion_tokens': 1,
                      'total_tokens': 2},
            'model': 'fake', 'provider': 'fake',
        }
        with mock.patch.object(llm, 'enabled', return_value=True), \
                mock.patch.object(llm, 'chat_with_tools', return_value=fake_resp):
            status, resp = self.post_json('/api/agent/tasks', {'query': '你好'})
        self.assertEqual(status, 200)
        self.assertEqual(resp['task_type'], 'chat')
        self.assertEqual(resp['status'], 'SUCCESS')
        self.assertEqual(resp['answer'], '你好！我可以帮你做 MovieLens 数据分析。')
        rec = self._wait_terminal(resp['task_id'])
        self.assertEqual(rec['status'], 'SUCCESS')
        _, result = self.get_json('/api/tasks/%s/result' % resp['task_id'])
        self.assertEqual(result['task_type'], 'chat')
        self.assertEqual(result['answer'], '你好！我可以帮你做 MovieLens 数据分析。')
        _, dlg = self.get_json('/api/tasks/%s/dialog' % resp['task_id'])
        self.assertEqual([m['role'] for m in dlg['dialog']],
                         ['user', 'assistant'])
        self.assertEqual(dlg['dialog'][1]['text'],
                         '你好！我可以帮你做 MovieLens 数据分析。')

    def test_agent_chat_new_task_from_new_request(self):
        # 当前选中一个旧的失败任务；输入新的完整需求应识别为新任务
        old_tid = self.store.new_task_id()
        self.store.create(old_tid, '给用户120推荐一部电影',
                          {'task_type': 'recommendation', 'notes': []},
                          task_type='recommendation')
        self.store.update(
            old_tid, status='FAILED', stage='RECOMMENDATION',
            message='推荐失败', set_error=True,
            error={'code': 'INSUFFICIENT_HISTORY', 'message': '历史不足',
                   'stage': 'RECOMMENDATION'})
        fake_resp = {
            'content': None,
            'tool_calls': [{
                'id': 'call_1', 'name': 'cleaning_pipeline',
                'arguments': {'do_clean': False},
                'arguments_raw': '{"do_clean": false}', 'parse_error': None,
            }],
            'finish_reason': 'tool_calls',
            'usage': {'prompt_tokens': 1, 'completion_tokens': 1,
                      'total_tokens': 2},
            'model': 'fake', 'provider': 'fake',
        }
        with mock.patch.object(llm, 'enabled', return_value=True), \
                mock.patch.object(llm, 'classify_chat_action',
                                  return_value={'action': 'new_task',
                                                'reason': '新目标'}):
            with mock.patch.object(llm, 'chat_with_tools',
                                   return_value=fake_resp):
                status, resp = self.post_json(
                    '/api/agent/chat',
                    {'query': '只评估数据质量，不清洗', 'task_id': old_tid})
        self.assertEqual(status, 200)
        self.assertEqual(resp.get('action'), 'new_task')
        self.assertEqual(resp['task_type'], 'cleaning')
        self.assertNotEqual(resp['task_id'], old_tid)
        self.assertEqual(resp['status'], 'PENDING')
        self._wait_terminal(resp['task_id'])

    def test_agent_chat_followup_answers_same_task(self):
        tid = self.store.new_task_id()
        self.store.create(tid, '给用户120推荐一部电影',
                          {'task_type': 'recommendation', 'notes': []},
                          task_type='recommendation')
        self.store.update(
            tid, status='FAILED', stage='RECOMMENDATION',
            message='推荐失败', set_error=True,
            error={'code': 'INSUFFICIENT_HISTORY', 'message': '历史不足',
                   'stage': 'RECOMMENDATION'})
        with mock.patch.object(llm, 'enabled', return_value=True), \
                mock.patch.object(llm, 'classify_chat_action',
                                  return_value={'action': 'followup',
                                                'reason': '追问'}):
            with mock.patch.object(llm, 'answer_question',
                                   return_value='因为训练期评分不足'):
                status, resp = self.post_json(
                    '/api/agent/chat',
                    {'query': '为什么失败？', 'task_id': tid})
        self.assertEqual(status, 200)
        self.assertEqual(resp['action'], 'followup')
        self.assertEqual(resp['task_id'], tid)
        self.assertEqual(resp['source'], 'llm')
        self.assertEqual(resp['answer'], '因为训练期评分不足')
        _, dlg = self.get_json('/api/tasks/%s/dialog' % tid)
        self.assertEqual(len(dlg['dialog']), 2)

    def test_agent_chat_passes_upper_form_params_to_new_task(self):
        old_tid = self.store.new_task_id()
        self.store.create(old_tid, '旧聚类任务',
                          {'task_type': 'clustering', 'notes': []},
                          task_type='clustering')
        fake_plan = {'task_type': 'chat', 'reply': '已创建',
                     'notes': [], 'agent_trace': {}}
        captured = {}
        import agent_planner
        with mock.patch.object(llm, 'enabled', return_value=True), \
                mock.patch.object(llm, 'classify_chat_action') as cls_mock, \
                mock.patch.object(agent_planner, 'plan_unified',
                                  side_effect=lambda req: (captured.update(req),
                                                           fake_plan)[1]):
            status, resp = self.post_json(
                '/api/agent/chat', {
                    'query': '预测用户 1000 是否喜欢电影 1',
                    'task_id': old_tid,
                    'task_type_hint': 'classification',
                    'user_id': 1000, 'movie_id': 1,
                    'algorithm': 'gnb',
                    'profile_version': 'profile-v1',
                })
        self.assertFalse(cls_mock.called,
                         '切换到不同任务类型应直接按新任务处理')
        self.assertEqual(status, 200)
        self.assertEqual(resp['action'], 'new_task')
        self.assertNotEqual(resp['task_id'], old_tid)
        self.assertEqual(captured['task_type_hint'], 'classification')
        self.assertEqual(captured['user_id'], 1000)
        self.assertEqual(captured['movie_id'], 1)
        self.assertEqual(captured['algorithm'], 'gnb')
        self.assertNotIn('task_id', captured)
        self.assertNotIn('history', captured)

    def test_ask_requires_question(self):
        created = self._create()
        st, resp = self.post_json('/api/tasks/%s/ask' % created['task_id'], {})
        self.assertEqual(resp['status'], 'FAILED')
        self.assertIn('question', resp['error']['message'])

    def test_result_before_completion(self):
        # 直接塞一个 PENDING 记录（不过调度），result 接口只回状态不回数值
        tid = self.store.new_task_id()
        self.store.create(tid, 'p', {'do_clean': True, 'data_version': 'movielens-1m-v2',
                                     'rule_version': 'rule-v2', 'notes': []})
        _, resp = self.get_json('/api/tasks/%s/result' % tid)
        self.assertEqual(resp['status'], 'PENDING')
        self.assertNotIn('before_score', resp)
        self.assertIn('_note', resp)

    def test_llm_unavailable_returns_error_without_task(self):
        n0 = len(self.get_json('/api/tasks')[1]['tasks'])
        with mock.patch.object(llm, 'classify_intent', return_value=None), \
                mock.patch.object(llm, 'diagnose',
                                  return_value={'reason': '未配置任何凭据'}):
            status, resp = self.post_json(
                '/api/tasks', {'prompt': '清洗一下', 'data_version': 'movielens-1m-v2'})
        self.assertEqual(status, 200)
        self.assertEqual(resp['status'], 'FAILED')
        self.assertIsNone(resp['task_id'])
        self.assertEqual(resp['error']['code'], 'LLM_UNAVAILABLE')
        self.assertIn('未配置任何凭据', resp['error']['message'])
        n1 = len(self.get_json('/api/tasks')[1]['tasks'])
        self.assertEqual(n1, n0)

    def test_unified_agent_endpoint_routes_cleaning(self):
        fake_resp = {
            'content': None,
            'tool_calls': [{
                'id': 'call_1', 'name': 'cleaning_pipeline',
                'arguments': {'do_clean': False},
                'arguments_raw': '{"do_clean": false}', 'parse_error': None,
            }],
            'finish_reason': 'tool_calls',
            'usage': {'prompt_tokens': 1, 'completion_tokens': 1,
                      'total_tokens': 2},
            'model': 'fake', 'provider': 'fake',
        }
        with mock.patch.object(llm, 'enabled', return_value=True), \
                mock.patch.object(llm, 'chat_with_tools', return_value=fake_resp):
            status, resp = self.post_json(
                '/api/agent/tasks',
                {'query': '只评估数据质量，不清洗'})
        self.assertEqual(status, 200)
        self.assertEqual(resp['status'], 'PENDING')
        self.assertEqual(resp['task_type'], 'cleaning')
        self.assertFalse(resp['do_clean'])
        self.assertEqual(resp['tool_calls'][0]['name'], 'cleaning_pipeline')
        rec = self._wait_terminal(resp['task_id'])
        self.assertEqual(rec['status'], 'SUCCESS', rec.get('message'))
        _, result = self.get_json('/api/tasks/%s/result' % resp['task_id'])
        self.assertIsNone(result['after_score']['overall'])
        self.assertIsNone(result['statistics']['fixed_count'])

    def test_unknown_path_404(self):
        st, resp = self.get_json('/api/nonexistent')
        self.assertEqual(st, 404)


if __name__ == '__main__':
    unittest.main()
