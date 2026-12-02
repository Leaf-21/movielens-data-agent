/* 迭代三 · 链接分析渲染测试（成员C）
 *
 * 运行：node tests/frontend/test_link_render.mjs
 * 零依赖：Node 内置 assert + 极简 DOM stub。
 *
 * fixture 来源：tests/frontend/fixtures/link_analysis_real.json
 *   由真实 Agent 接口产出（POST /api/analysis/link-analysis/tasks + GET .../result），
 *   任务 task_20261201_0003，引擎为本仓库的 pagerank_tool.py / random_walk_tool.py，
 *   图 = tests/fixtures/link_analysis_dev/dev-graph-v0.json（开发用小图）。
 *   **未改动任何字段名或数值**；因此本文件是"真实字段驱动"的契约测试：
 *   渲染端字段错配会直接失败（与 test_render_contract.mjs 同一思路）。
 *
 * 覆盖点：
 *   1. 排名表：名次/电影ID/标题/类型/分数（6 位小数）/结构证据
 *   2. 指标区：覆盖率、迭代、收敛、Top-k 质量、与度中心性相关、耗时、内存
 *   3. 分数语义：逐字展示接口的 score_semantics（含"不代表电影质量"）
 *   4. 图谱与投影来源：graph_version / projection_version / 投影参数
 *   5. 算法对照：两算法同行展示 + "不能跨算法比较大小"的说明
 *   6. 目标：任务级 {target_movie_id} 与信封级 {kind,seed_ids,description} 两种形状
 *   7. 图谱状态卡：SUCCESS 显示实体/关系/校验；NOT_READY 显示错误码且不显示占位数值
 *   8. HTML 注入转义
 */

import assert from 'node:assert';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const RENDER_SRC = path.resolve(__dirname, '../../frontend/public/js/render.js');
const FIXTURE = path.resolve(__dirname, 'fixtures/link_analysis_real.json');

// ---------- 极简 DOM stub ----------
class El {
  constructor() {
    this.innerHTML = '';
    this.textContent = '';
    this.className = '';
    this.style = {};
    this.classList = {
      _s: new Set(),
      add(c) { this._s.add(c); },
      remove(c) { this._s.delete(c); },
      contains(c) { return this._s.has(c); },
    };
  }
}
const registry = {};
global.document = {
  querySelector(sel) {
    if (!registry[sel]) registry[sel] = new El();
    return registry[sel];
  },
  querySelectorAll() { return []; },
};
function resetDom() { for (const k in registry) delete registry[k]; }

const code = fs.readFileSync(RENDER_SRC, 'utf8');
const factory = new Function(code + '\nreturn Render;');
const Render = factory();

const fixture = JSON.parse(fs.readFileSync(FIXTURE, 'utf8'));

let passed = 0, failed = 0;
function test(name, fn) {
  resetDom();
  try { fn(); passed++; console.log('  PASS  ' + name); }
  catch (e) { failed++; console.error('  FAIL  ' + name + '\n        ' + e.message); }
}

function htmlOf(sel) { return document.querySelector(sel).innerHTML; }

// ---------- 1. 排名表 ----------
test('链接分析：排名表展示名次、ID、标题、分数（6 位小数）与结构证据', () => {
  Render.analysis(fixture);
  const html = htmlOf('#analysisResults');
  assert.ok(html.includes('节点排序'), '缺少节点排序表');
  assert.ok(html.includes('Dev Drama 02'), '缺少真实标题');
  assert.ok(html.includes('0.033395'), '分数应保留 6 位小数，实际未找到 0.033395');
  assert.ok(html.includes('Dev Action 08'), '缺少随机游走结果');
  assert.ok(html.includes('RATED') === false, '排名表不应出现内部关系名');
  // 两算法各自的排序表都要在
  assert.equal((html.match(/节点排序/g) || []).length, 2, '应为两个算法各一张排名表');
});

test('链接分析：结构证据列来自接口 evidence（共同高分用户数），不回算', () => {
  Render.analysis(fixture);
  const html = htmlOf('#analysisResults');
  assert.ok(html.includes('强连接'), '缺少结构证据描述');
  assert.ok(html.includes('38 人'), '应显示接口给出的共同评分用户数');
});

// ---------- 2. 指标区 ----------
test('链接分析：指标区展示覆盖率/迭代/收敛/相关度/耗时/峰值内存', () => {
  Render.analysis(fixture);
  const html = htmlOf('#analysisResults');
  assert.ok(html.includes('评价指标与资源开销'));
  assert.ok(html.includes('幂迭代次数'));
  assert.ok(html.includes('69'), 'PageRank 迭代次数缺失');
  assert.ok(html.includes('100.0%'), '覆盖率应显示为百分比');
  assert.ok(html.includes('与加权度中心性的 Spearman 秩相关'));
  const meas = String(fixture.results[0].resource_usage.measurement).slice(0, 8);
  assert.ok(html.includes(meas), '资源测量口径应原样来自接口');});

// ---------- 3. 分数语义 ----------
test('链接分析：分数语义逐字来自接口，且明确"不代表电影质量"', () => {
  Render.analysis(fixture);
  const html = htmlOf('#analysisResults');
  assert.ok(html.includes('分数怎么读'));
  assert.ok(html.includes('不代表电影质量'), '必须保留接口的语义声明');
  assert.ok(html.includes('概率质量'));
});

// ---------- 4. 图谱与投影来源 ----------
test('链接分析：展示图谱版本、投影版本与投影参数（可追溯）', () => {
  Render.analysis(fixture);
  const html = htmlOf('#analysisResults');
  assert.ok(html.includes('图谱与投影来源'));
  assert.ok(html.includes('dev-fixture-v0'), '缺图谱版本');
  assert.ok(html.includes('mp-aeec468d9ce0'), '缺投影版本');
  assert.ok(html.includes('movie-co-rating') || html.includes('Movie'), '缺投影方式/节点类型');
  assert.ok(html.includes('共同评分用户下限'), '缺投影参数');
  assert.ok(html.includes('边语义'), '缺边语义（关系定义）');
  assert.ok(!html.includes('C:\\Users'), '页面不应回显服务器绝对路径');
  assert.ok(html.includes('仅使用训练期'), '必须声明训练期口径');
});

// ---------- 5. 算法对照 ----------
test('链接分析：算法对照表并列两算法，并声明分数不可跨算法比较', () => {
  Render.analysis(fixture);
  const html = htmlOf('#analysisResults');
  assert.ok(html.includes('算法对照'));
  assert.ok(html.includes('PageRank（全局结构重要性）'));
  assert.ok(html.includes('Random Walk with Restart（目标个性化随机游走）'));
  assert.ok(html.includes('不能跨算法比较大小'), '必须声明分数不可跨算法比较');
  assert.ok(html.includes('同一图谱版本与同一投影版本'), '应一致性核对版本');
  assert.ok(html.includes('输入图谱版本：dev-fixture-v0'), '对照区应给出实际输入图谱版本');
  assert.ok(html.includes('算法版本'), '结果区应展示算法版本');
  assert.ok(html.includes('link-analysis-v1'), '算法版本值应来自接口信封');
  // 参数必须逐项列出（damping 与 restart_prob 意义不同，不能只显示一个数）
  assert.ok(html.includes('两种算法的参数'), '缺参数对照表');
  assert.ok(/damping=0\.85/.test(html), '缺 PageRank 的 damping 参数');
  assert.ok(/restart_prob=0\.15/.test(html), '缺 RWR 的 restart_prob 参数');
});

// ---------- 6. 目标两种形状 ----------
test('链接分析：目标区兼容任务级 target_movie_id 与信封级 kind/seed_ids', () => {
  Render.analysis(fixture);
  const html = htmlOf('#analysisResults');
  assert.ok(html.includes('目标电影 1《Dev Action 01》'), '缺信封级目标说明');
  assert.ok(html.includes('种子电影'), '缺种子电影列表');
  assert.ok(html.includes('全局分析（无种子）'), 'PageRank 无目标时应如实说明');
});

// ---------- 7. 开发用小图提示 ----------
test('链接分析：开发用小图的局限必须在页面上可见', () => {
  Render.analysis(fixture);
  const html = htmlOf('#analysisResults');
  assert.ok(html.includes('开发用小图'), '缺 dev_fixture 提示');
  assert.ok(html.includes('不得用于最终展示'), '必须给出使用限制原文');
});

// ---------- 8. 图谱状态卡 ----------
function graphOk() {
  return {
    status: 'SUCCESS',
    graph_version: 'graph-v1',
    dev_fixture: false,
    checked_at: '2026-12-01T12:00:00Z',
    graph: {
      graph_version: 'graph-v1',
      schema_version: 'kg-schema-v1',
      data_version: 'movielens-1m-v2-clean-v1',
      T1: '2000-11-22',
      T2: '2000-12-10',
      train_cutoff: '2000-11-22',
      anomaly_count: 2374,
      coverage: {
        user_coverage_of_users_dat: 0.997517,
        movie_with_train_rating_ratio: 0.935102,
        movie_with_genre_ratio: 1.0,
        profile_ok_user_ratio: 0.793859,
        interaction_density: 0.03190777,
        n_movies_without_train_rating: 252,
        users_without_profile_history: 1168,
      },
      entity_counts: { movie: 3883, user: 6025, genre: 18 },
      relationship_counts: { rated: 996113, has_genre: 70000 },
      validation: {
        passed: true,
        checks: [
          { check: 'referential_integrity', title: '引用完整性', summary: '所有边端点均存在', passed: true },
          { check: 'orphan_nodes', title: '孤立节点', summary: '13 个孤立电影，已记录', passed: true },
          { check: 'time_filter', title: '时间过滤', summary: '仅保留 T1 前评分', passed: true },
        ],
      },
    },
  };
}

test('图谱状态：就绪时显示版本、实体/关系数、校验通过项', () => {
  Render.graphStatus(graphOk());
  const html = htmlOf('#graphStatusBox');
  assert.ok(html.includes('图谱就绪'));
  assert.ok(html.includes('graph-v1'));
  assert.ok(html.includes('kg-schema-v1'));
  assert.ok(html.includes('3,883'), '实体数应千分位显示');
  assert.ok(html.includes('996,113'), '关系数缺失');
  assert.ok(html.includes('3/3 项通过'));
  assert.ok(html.includes('movielens-1m-v2-clean-v1'), '数据版本应来自规则/接口');
  assert.ok(html.includes('2000-12-10'), 'T2 应展示');
  assert.ok(html.includes('2,374'), '异常条目数应展示');
  assert.ok(html.includes('99.75%'), '用户覆盖率应展示');
  assert.ok(html.includes('93.51%'), '有训练评分电影比例应展示');
  assert.ok(html.includes('0.031908'), '交互密度应按 6 位小数展示');
  assert.ok(html.includes('所有边端点均存在'), '校验项摘要应展示');
  assert.ok(html.includes('引用完整性'), '校验项标题应优先于内部 check 名');
  assert.ok(!html.includes('图谱未就绪'));
});

test('图谱状态：未就绪时显示错误码与原因，且不显示任何占位数值', () => {
  Render.graphStatus({
    status: 'NOT_READY',
    graph_version: 'graph-v1',
    error: { code: 'GRAPH_NOT_READY', message: '知识图谱尚未构建完成', stage: 'GRAPH_CHECK' },
  });
  const html = htmlOf('#graphStatusBox');
  assert.ok(html.includes('图谱未就绪'));
  assert.ok(html.includes('GRAPH_NOT_READY'));
  assert.ok(html.includes('知识图谱尚未构建完成'));
  assert.ok(html.includes('三类入口已禁用'));
  assert.ok(!html.includes('图谱就绪</span>'), '未就绪时不得出现就绪标记');
});

test('图谱状态：接口失败（如网络错误）时也不伪造内容', () => {
  Render.graphStatus({ status: 'UNKNOWN', error: { code: 'NETWORK_ERROR', message: '无法连接 Agent 服务' } });
  const html = htmlOf('#graphStatusBox');
  assert.ok(html.includes('图谱未就绪'));
  assert.ok(html.includes('NETWORK_ERROR'));
});

// ---------- 9. 转义 ----------
test('链接分析：标题中的 HTML 被转义（XSS 防护）', () => {
  const evil = JSON.parse(JSON.stringify(fixture));
  evil.results[0].ranking[0].title = '<img src=x onerror=alert(1)>';
  Render.analysis(evil);
  const html = htmlOf('#analysisResults');
  assert.ok(!html.includes('<img src=x'), '标题未被转义');
  assert.ok(html.includes('&lt;img'), '应转义为实体');
});

// ---------- 10. 报告区 ----------
test('链接分析：报告区带版本与追溯信息（任务 ID/图谱/投影）', () => {
  Render.analysis(fixture);
  const html = htmlOf('#analysisReport');
  assert.ok(html.includes('版本与追溯信息'));
  assert.ok(html.includes(fixture.task_id));
  assert.ok(html.includes('图谱版本'));
  assert.ok(html.includes('la-'), '缺模型版本');
  assert.ok(html.includes('lares-'), '缺结果版本');
  assert.ok(html.includes('结果生成时间'), '报告应带结果生成时间');
  assert.ok(html.includes('2026-12-01T13:04:32Z'), '结果生成时间应来自接口');
  assert.ok(html.includes('数据来源'), '报告应显式给出来源');
  assert.ok(html.includes('MovieLens 1M'), '数据来源名称应可见');
});

console.log('\n结果：' + passed + ' 通过, ' + failed + ' 失败');
process.exit(failed ? 1 : 0);
