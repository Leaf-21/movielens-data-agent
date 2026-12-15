"""迭代三 链接分析 API 端到端测试（成员C）。

覆盖（任务书 §4 / 接口规范 §5 §6）：
  1. GET  /api/graph/status —— 图谱就绪时返回版本、实体/关系数与校验结论；
  2. POST /api/analysis/link-analysis/tasks —— 真实起服务、真实调度、真实子进程工具，
     轮询到 SUCCESS 并校验信封的公共字段、排名、分数语义与资源开销；
  3. 目标电影不存在 —— 任务失败且错误码为 UNKNOWN_MOVIE（不得给默认排名）；
  4. 请求的图谱版本与登记不一致 —— VERSION_MISMATCH 且 task_id 为空（不造僵尸任务）；
  5. 缺少目标 —— INVALID_REQUEST，同样不建任务；
  6. 图谱未就绪 —— 建任务被拒绝（GRAPH_NOT_READY），与 /api/graph/status 的 NOT_READY 一致。

这组用例用 tests/fixtures/link_analysis_dev 下的**开发用小图**（52 部电影），
只验证链路与状态，不产出任何可用于报告的数值。
"""

import json
import os
import socket
import subprocess
import sys
import time
import unittest
import urllib.error
import urllib.request
import uuid

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
API = os.path.join(REPO_ROOT, 'agent', 'src', 'api.py')
FIXTURES = os.path.join(REPO_ROOT, 'tests', 'fixtures', 'link_analysis_dev')
DEV_CONFIG = os.path.join(FIXTURES, 'analysis-dev.json')

sys.path.insert(0, os.path.join(REPO_ROOT, 'agent', 'src'))


HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
from fake_llm_server import FakeLLMServer  # noqa: E402


def _free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return port


class _Server(object):
    """起一个真实的 api.py 子进程（与生产启动方式一致）。"""

    def __init__(self, config_path):
        self.llm = FakeLLMServer().start()
        self.port = _free_port()
        env = dict(os.environ)
        env['ML_ANALYSIS_CONFIG'] = config_path
        env.pop('ML_LLM_DISABLE', None)
        env['ML_LLM_PROVIDER'] = 'openai'
        env['ML_LLM_API_KEY'] = 'test-key'
        env['ML_LLM_BASE_URL'] = self.llm.base_url
        env['ML_LLM_MODEL'] = 'fake-planner'
        env['PYTHONIOENCODING'] = 'utf-8'
        self.proc = subprocess.Popen(
            [sys.executable, API, '--port', str(self.port)],
            cwd=REPO_ROOT, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        self.base = 'http://127.0.0.1:%d' % self.port

    def wait_ready(self, timeout=30.0):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            if self.proc.poll() is not None:
                out = self.proc.stdout.read().decode('utf-8', 'replace')
                raise AssertionError('API 进程提前退出：\n' + out[-2000:])
            try:
                self.get('/health')
                return True
            except Exception as e:      # 端口还没起来
                last = e
                time.sleep(0.2)
        raise AssertionError('API 未在 %.0fs 内就绪：%r' % (timeout, last))

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=10) as r:
            return json.loads(r.read().decode('utf-8'))

    def post(self, path, body):
        data = json.dumps(body, ensure_ascii=False).encode('utf-8')
        req = urllib.request.Request(
            self.base + path, data=data,
            headers={'Content-Type': 'application/json'}, method='POST')
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode('utf-8'))

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        try:
            self.proc.stdout.close()
        except Exception:
            pass
        self.llm.stop()


def _wait_terminal(server, task_id, timeout=90.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = server.get('/api/tasks/' + task_id)
        status = (last or {}).get('status')
        if status in ('SUCCESS', 'FAILED'):
            return last
        time.sleep(0.3)
    raise AssertionError('任务 %s 未在 %.0fs 内结束，最后状态：%r' % (task_id, timeout, last))


class GraphStatusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = _Server(DEV_CONFIG)
        cls.server.wait_ready()

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()

    def test_status_reports_ready_graph(self):
        st = self.server.get('/api/graph/status')
        self.assertEqual(st['status'], 'SUCCESS')
        self.assertEqual(st['graph_version'], 'dev-fixture-v0')
        graph = st['graph']
        self.assertTrue(graph['validation']['passed'])
        self.assertEqual(graph['entity_counts']['movie'], 52)
        self.assertEqual(graph['train_cutoff'], '2000-11-22')
        # 图谱状态必须能追溯数据版本与 T1/T2；这些值来自唯一规则文件，
        # 不能只在前端写死或从 status.json 猜测。
        self.assertTrue(graph['data_version'])
        self.assertEqual(graph['T1'], '2000-11-22')
        self.assertEqual(graph['T2'], '2000-12-10')
        # 必须明确标出这是开发用小图，防止被当成真实图谱
        self.assertTrue(st['dev_fixture'])


class LinkAnalysisTaskTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = _Server(DEV_CONFIG)
        cls.server.wait_ready()

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()

    def test_create_task_and_result_envelope(self):
        created = self.server.post('/api/analysis/link-analysis/tasks', {
            'target_movie_id': 1, 'top_k': 5,
        })
        self.assertEqual(created['status'], 'PENDING')
        self.assertEqual(created['task_type'], 'link_analysis')
        # 计划层用的是登记算法名（对照运行）；信封里才带工具名 link_analysis_<algo>
        self.assertEqual(sorted(created['algorithms']), ['pagerank', 'random_walk'])

        task = _wait_terminal(self.server, created['task_id'])
        self.assertEqual(task['status'], 'SUCCESS', task.get('error'))
        # 执行状态区必须能展示本次输入图谱版本，而不是只在最终结果里出现。
        self.assertEqual(task.get('graph_version'), 'dev-fixture-v0')

        res = self.server.get('/api/tasks/%s/result' % created['task_id'])
        self.assertEqual(res['task_type'], 'link_analysis')
        self.assertEqual(res['graph_version'], 'dev-fixture-v0')
        self.assertEqual(res['target'], {'target_movie_id': 1})
        self.assertEqual(res['T1'], '2000-11-22')
        results = res['results']
        self.assertEqual(len(results), 2)
        for env in results:
            for key in ('algorithm', 'algorithm_tool', 'model_version',
                        'result_version', 'parameters', 'graph_version',
                        'projection_version', 'data_version', 'code_version',
                        'ranking', 'score_semantics', 'metrics',
                        'resource_usage', 'limitations'):
                self.assertIn(key, env, '%s 缺字段 %s' % (env.get('algorithm'), key))
            self.assertEqual(env['graph_version'], 'dev-fixture-v0')
            self.assertEqual(env['projection_version'], 'mp-aeec468d9ce0')
            self.assertTrue(env['dev_fixture'])
            self.assertEqual(env['ranking'][0]['rank'], 1)
            scores = [r['score'] for r in env['ranking']]
            self.assertEqual(scores, sorted(scores, reverse=True))
            self.assertIn('不代表电影质量', env['score_semantics'])
            self.assertIn('elapsed_ms', env['resource_usage'])

        by_algo = {e['algorithm']: e for e in results}
        self.assertEqual(set(by_algo), {'pagerank', 'random_walk'})
        # 全局 PageRank 的头部不应被种子绑死；RWR 的第一名必须与目标 1 相邻
        rw = by_algo['random_walk']
        self.assertEqual(rw['target']['kind'], 'target_movie_id')
        self.assertTrue(rw['ranking'][0]['evidence'].get('adjacent_to_seed'))
        seed = rw['target']['seed_ids'][0]
        for r in rw['ranking']:
            if r['evidence'].get('adjacent_to_seed'):
                # 相邻证据必须能在 relations 里回查到与种子的那条边
                links = [x['target'] for x in r['evidence']['relations']]
                self.assertIn(seed, links)

    def test_unknown_movie_fails_without_ranking(self):
        created = self.server.post('/api/analysis/link-analysis/tasks', {
            'target_movie_id': 987654,
        })
        self.assertEqual(created['status'], 'PENDING')
        task = _wait_terminal(self.server, created['task_id'])
        self.assertEqual(task['status'], 'FAILED')
        self.assertEqual(task['error']['code'], 'UNKNOWN_MOVIE')
        # 失败任务不产出「默认排名」：只有已完成算法的真实部分结果，
        # 失败的 random_walk 不得出现在 results 里。
        res = self.server.get('/api/tasks/%s/result' % created['task_id'])
        self.assertEqual(res['status'], 'FAILED')
        self.assertEqual(res['error']['code'], 'UNKNOWN_MOVIE')
        self.assertNotIn('ranking', res)
        partial = res.get('partial_result') or {}
        algos = [e['algorithm'] for e in partial.get('results') or []]
        self.assertNotIn('random_walk', algos)
        for env in partial.get('results') or []:
            self.assertTrue(env['ranking'])     # 已完成算法的结果都是真实计算值

    def test_version_mismatch_is_rejected_before_task(self):
        resp = self.server.post('/api/analysis/link-analysis/tasks', {
            'target_movie_id': 1, 'graph_version': 'graph-v1',
        })
        self.assertEqual(resp['status'], 'FAILED')
        self.assertIsNone(resp['task_id'])
        self.assertEqual(resp['error']['code'], 'VERSION_MISMATCH')

    def test_missing_target_is_rejected_before_task(self):
        resp = self.server.post('/api/analysis/link-analysis/tasks', {'top_k': 5})
        self.assertEqual(resp['status'], 'FAILED')
        self.assertIsNone(resp['task_id'])
        self.assertEqual(resp['error']['code'], 'INVALID_REQUEST')


class GraphNotReadyTests(unittest.TestCase):
    """图谱未就绪：状态接口与建任务都必须明确拒绝，且不降级。"""

    @classmethod
    def setUpClass(cls):
        tmp = os.path.join(REPO_ROOT, 'agent', 'runtime', 'tmp-link-analysis',
                           'cfg-' + uuid.uuid4().hex[:8])
        os.makedirs(tmp)
        with open(DEV_CONFIG, encoding='utf-8') as f:
            cfg = json.load(f)
        cfg['graph']['status_file'] = 'tests/fixtures/link_analysis_dev/does-not-exist.json'
        cls.config_path = os.path.join(tmp, 'analysis-notready.json')
        with open(cls.config_path, 'w', encoding='utf-8') as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        cls.tmpdir = tmp
        cls.server = _Server(cls.config_path)
        cls.server.wait_ready()

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()
        try:
            import shutil
            shutil.rmtree(cls.tmpdir, ignore_errors=True)
        except Exception:
            pass

    def test_status_is_not_ready(self):
        st = self.server.get('/api/graph/status')
        self.assertEqual(st['status'], 'NOT_READY')
        self.assertEqual(st['error']['code'], 'GRAPH_NOT_READY')

    def test_task_creation_is_blocked(self):
        resp = self.server.post('/api/analysis/link-analysis/tasks',
                                {'target_movie_id': 1})
        self.assertEqual(resp['status'], 'FAILED')
        self.assertIsNone(resp['task_id'])
        self.assertEqual(resp['error']['code'], 'GRAPH_NOT_READY')


if __name__ == '__main__':
    unittest.main(verbosity=2)
