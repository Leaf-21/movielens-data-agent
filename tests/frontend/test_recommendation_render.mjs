/* 迭代三 · 推荐结果渲染测试（成员C）
 *
 * 运行：node tests/frontend/test_recommendation_render.mjs
 * 零依赖：Node 内置 assert + 极简 DOM stub。
 *
 * fixture 来源：tests/frontend/fixtures/recommendation_task_real.json
 *   真实 Agent 接口产出（POST /api/analysis/recommendation/tasks +
 *   GET /api/tasks/{id}/result），任务 task_20261202_0017，
 *   图谱 graph_version=20261201_002，模型由 train_recommenders.py 在本机训练。
 *   **未改动任何字段名或数值**：渲染端字段错配会直接失败。
 *
 * 覆盖点：
 *   1. 推荐表：目标用户/条数/排名/标题/分数/sigmoid 概率
 *   2. 两种图谱证据：同类型证据、两跳路径证据
 *   3. 分数语义（接口原文）+ “不是真实点击概率”
 *   4. 算法对照：两个模型、模型版本、Top-10 名单重合
 *   5. 结果样例与报告追溯（目标用户、模型版本）
 *   6. 空列表与 HTML 注入
 */

import assert from 'node:assert';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const RENDER_SRC = path.resolve(__dirname, '../../frontend/public/js/render.js');
const FIXTURE = path.resolve(__dirname, 'fixtures/recommendation_task_real.json');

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

// ---------- 1. 推荐表 ----------
test('推荐：表格给出目标用户、推荐条数与排名/分数/概率', () => {
  Render.analysis(fixture);
  const html = htmlOf('#analysisResults');
  assert.ok(html.includes('推荐列表（按模型分数排序）'), '缺少推荐列表标题');
  assert.ok(html.includes('目标用户'), '缺少目标用户');
  assert.ok(html.includes('1208'), '目标用户应为 1208');
  assert.ok(html.includes('15.858204'), '分数应按 logit 6 位小数展示');
  assert.ok(html.includes('1.0000'), 'sigmoid 概率应保留 4 位小数（KGAT 分数饱和到 1）');
  assert.ok(html.includes('0.9633'), 'Wide & Deep 概率应按 4 位小数展示');
  assert.ok(html.includes('Affair to Remember, An (1957)'), '缺少真实推荐标题');
});

test('推荐：两个模型的结果都渲染（KGAT 与 Wide & Deep）', () => {
  Render.analysis(fixture);
  const html = htmlOf('#analysisResults');
  assert.ok(html.includes('KGAT（知识图谱注意力）'), '缺少 KGAT');
  assert.ok(html.includes('Wide &amp; Deep（特征交叉 + 嵌入）') || html.includes('Wide & Deep（特征交叉 + 嵌入）'),
    '缺少 Wide & Deep');
  assert.ok(html.includes('Monty Python and the Holy Grail (1974)'), '缺少 Wide & Deep 的真实推荐');
});

// ---------- 2. 证据 ----------
test('推荐：两跳路径证据按接口 path 原样展示', () => {
  Render.analysis(fixture);
  const html = htmlOf('#analysisResults');
  assert.ok(html.includes('图谱路径证据'), '缺少两跳路径证据标签');
  assert.ok(html.includes('User:1208 → RATED → Movie:2291 → HAS_GENRE → Genre:Romance'),
    '路径应逐段展示，不能只写“有关联”');
});

test('推荐：同类型证据给出共享类型', () => {
  Render.analysis(fixture);
  const html = htmlOf('#analysisResults');
  assert.ok(html.includes('同类型证据'), '缺少同类型证据标签');
  assert.ok(html.includes('Comedy'), '应展示共享类型');
  assert.ok(html.includes('来源 ratings.dat:43946'), '证据来源记录不能被渲染丢掉');
});

// ---------- 3. 分数语义 ----------
test('推荐：分数语义逐字来自接口，并声明不是真实点击概率', () => {
  Render.analysis(fixture);
  const html = htmlOf('#analysisResults');
  assert.ok(html.includes('raw model logit'), '应展示接口的 score 含义');
  assert.ok(html.includes('未校准'), '应说明概率未校准');
  assert.ok(html.includes('不是用户真实点击概率'), '必须声明不是真实点击概率');
  assert.ok(html.includes('不同算法的 logit 尺度不可直接比较'), '必须声明尺度不可比');
});

// ---------- 4. 算法对照 ----------
test('推荐：算法对照给出模型版本与 Top-10 名单重合数', () => {
  Render.analysis(fixture);
  const html = htmlOf('#analysisResults');
  assert.ok(html.includes('算法对照'), '缺少算法对照');
  assert.ok(html.includes('模型版本'), '缺少模型版本列');
  assert.ok(html.includes('rm-'), '模型版本应来自接口');
  assert.ok(html.includes('Top-10 名单重合'), '缺少名单重合说明');
  assert.ok(/Top-10 名单重合：<b>0<\/b> \/ 10/.test(html), '两个模型 Top-10 应完全不重合');
  assert.ok(html.includes('不代表推荐更准'), '重合数不能被解释为准确率');
  assert.ok(html.includes('算法参数'), '推荐对照也应列出参数');
  assert.ok(html.includes('输入图谱版本：20261201_002'), '推荐对照应给出输入图谱版本');
  assert.ok(html.includes('12,635'), '推荐对照应列出执行信封耗时');
  assert.ok(html.includes('接口未返回离线准确率'), '没有离线准确率时必须如实说明');
});

// ---------- 5. 样例与报告 ----------
test('推荐：结果样例列出前 10 条与证据条数', () => {
  Render.analysis(fixture);
  const sample = htmlOf('#analysisSample');
  assert.ok(sample.includes('推荐样例'), '缺少推荐样例');
  assert.ok(sample.includes('证据条数'), '样例应给出证据条数');
  assert.ok(sample.includes('rres-'), '样例应带结果版本');
});

test('推荐：报告追溯目标用户与模型版本', () => {
  Render.analysis(fixture);
  const report = htmlOf('#analysisReport');
  assert.ok(report.includes('推荐目标用户'), '报告缺少目标用户');
  assert.ok(report.includes('算法信封中的模型版本'), '报告缺少模型版本');
  assert.ok(report.includes('20261201_002'), '报告应带图谱版本');
  assert.ok(report.includes('结果生成时间'), '报告应带结果生成时间');
});

test('推荐：只选一个算法时不渲染“算法对照”', () => {
  const one = JSON.parse(JSON.stringify(fixture));
  one.results = [one.results[0]];
  Render.analysis(one);
  assert.ok(!htmlOf('#analysisResults').includes('算法对照'), '单算法没有对照，不应伪造表格');
});

// ---------- 6. 边界 ----------
test('推荐：接口没返回列表时只提示，不编造', () => {
  const empty = JSON.parse(JSON.stringify(fixture));
  empty.results[0].result.recommendations = [];
  Render.analysis(empty);
  const html = htmlOf('#analysisResults');
  assert.ok(html.includes('接口未返回推荐列表'), '空列表应有明确提示');
});

test('推荐：标题里的 HTML 被转义', () => {
  const evil = JSON.parse(JSON.stringify(fixture));
  evil.results[0].result.recommendations[0].title = '<img src=x onerror=alert(1)>';
  Render.analysis(evil);
  const html = htmlOf('#analysisResults');
  assert.ok(html.includes('&lt;img'), '应转义 <');
  assert.ok(!html.includes('<img src=x'), '不得注入原始标签');
});

test('状态：推荐任务有自己的阶段名（生成推荐）', () => {
  Render.status({ task_id: 't3', task_type: 'recommendation', status: 'RUNNING', stage: 'RECOMMENDATION' });
  const chips = htmlOf('#stageBox');
  assert.ok(chips.includes('生成推荐'), '推荐任务应显示“生成推荐”阶段');
  assert.ok(!chips.includes('社区发现'), '推荐任务不应出现图挖掘阶段');
});

console.log(`\n结果：${passed} 通过, ${failed} 失败`);
if (failed) process.exit(1);
