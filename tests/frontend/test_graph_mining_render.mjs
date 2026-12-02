/* 迭代三 · 图挖掘渲染测试（成员C）
 *
 * 运行：node tests/frontend/test_graph_mining_render.mjs
 * 零依赖：Node 内置 assert + 极简 DOM stub。
 *
 * fixture 来源：tests/frontend/fixtures/graph_mining_task_real.json
 *   真实 Agent 接口产出（POST /api/analysis/graph-mining/tasks +
 *   GET /api/tasks/{id}/result），任务 task_20261201_0029，
 *   图谱 graph_version=20261201_001（成员A 的 manifest），
 *   算法来自成员B 的 louvain_tool.py / lpa_tool.py。
 *   **未改动任何字段名或数值**：渲染端字段错配会直接失败。
 *
 * 覆盖点：
 *   1. 社区结构指标：社区数/已归属/最大占比/中位规模/模块度/耗时
 *   2. 最大社区表：成员数、主要类型、内部密度、代表电影
 *   3. 代表电影卡：社区内加权度
 *   4. 指标语义：模块度定义（逐字来自接口 definitions）+ 不代表电影质量
 *   5. 单社区退化警告（LPA 在本图为单社区）
 *   6. 算法对照：同图可比说明 + “退化为单社区”提示
 *   7. 版本不一致时不可比
 *   8. 结果样例（社区代表电影表）
 *   9. 报告：图谱/投影版本追溯与“不含坐标类图表”
 *  10. HTML 注入转义
 */

import assert from 'node:assert';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const RENDER_SRC = path.resolve(__dirname, '../../frontend/public/js/render.js');
const FIXTURE = path.resolve(__dirname, 'fixtures/graph_mining_task_real.json');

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

// ---------- 1. 社区结构指标 ----------
test('图挖掘：社区结构展示社区数、已归属电影、最大社区占比、模块度与耗时', () => {
  Render.analysis(fixture);
  const html = htmlOf('#analysisResults');
  assert.ok(html.includes('社区结构（图划分）'), '缺少社区结构标题');
  assert.ok(html.includes('323'), '缺少真实社区数 323');
  assert.ok(html.includes('3,444'), '缺少已归属电影数 3,444');
  assert.ok(html.includes('42.654%'), '最大社区占比应为 42.654%');
  assert.ok(html.includes('0.081663'), '模块度应按 6 位小数展示');
  assert.ok(html.includes('Louvain'), '缺少算法名');
});

// ---------- 2. 最大社区表 ----------
test('图挖掘：最大社区表给出成员数、主要类型、内部密度与代表电影', () => {
  Render.analysis(fixture);
  const html = htmlOf('#analysisResults');
  assert.ok(html.includes('规模最大的社区'), '缺少社区表标题');
  assert.ok(html.includes('共 323 个'), '表标题应说明社区总数来自接口');
  assert.ok(html.includes('1,469'), '最大社区成员数应为 1,469');
  assert.ok(html.includes('Comedy 34.9%'), '主要类型应来自接口 genre_distribution');
  assert.ok(html.includes('0.4525'), '内部密度应按 4 位小数展示');
  assert.ok(html.includes('Star Wars: Episode V'), '缺少真实代表电影');
  // 回归：社区表必须用固定列宽的 comm-table + 横向滚动容器，
  // 否则长片名会把表格撑出卡片（2026-12-02 浏览器实测）
  assert.ok(html.includes('class="link-table comm-table"'), '社区表缺少 comm-table 类');
  assert.ok(/<colgroup>/.test(html), '社区表缺少 colgroup 列宽定义');
  assert.ok(html.includes('table-scroll'), '社区表应放在 table-scroll 容器内');
  assert.ok(html.includes('class="link-table comm-table"'), '社区表应同时具备 link-table 外观类');
  assert.ok(html.includes('社区摘要'), '接口已有社区 summary，页面不能丢掉');
  assert.ok(html.includes('社区内边 487865 条'), '社区摘要应原样展示接口 summary');
});

// ---------- 3. 代表电影卡 ----------
test('图挖掘：代表电影卡展示社区内加权度', () => {
  Render.analysis(fixture);
  const html = htmlOf('#analysisResults');
  assert.ok(html.includes('代表电影（按社区内加权度）'), '缺少代表电影区');
  assert.ok(html.includes('社区 0'), '缺少社区编号');
  assert.ok(html.includes('#1196'), '缺少电影 ID');
  assert.ok(html.includes('119320.000'), '内部加权度应按 3 位小数展示');
});

// ---------- 4. 指标语义 ----------
test('图挖掘：逐字展示模块度定义与“不代表电影质量”的声明', () => {
  Render.analysis(fixture);
  const html = htmlOf('#analysisResults');
  assert.ok(html.includes('模块度 Q'), '缺少模块度语义');
  assert.ok(html.includes('不代表电影质量'), '必须声明不代表电影质量');
  assert.ok(html.includes('代表电影选取依据'), '应展示 summary_basis');
  assert.ok(html.includes('社区内加权度最高'), 'summary_basis 原文应保留');
});

// ---------- 5. 单社区退化警告 ----------
test('图挖掘：LPA 单社区时给出退化警告而不是当成更好', () => {
  Render.analysis(fixture);
  const html = htmlOf('#analysisResults');
  assert.ok(html.includes('LPA（标签传播）'), '缺少 LPA 分区');
  assert.ok(html.includes('100.00%'), 'LPA 最大社区占比应为 100.00%');
  assert.ok(html.includes('几乎没有社区结构信息'), '缺少单社区退化警告');
  assert.ok(!html.includes('社区数越多越好'), '不应暗示社区越多越好');
});

// ---------- 6. 算法对照 ----------
test('图挖掘：算法对照表说明同图可比并标注退化为单社区', () => {
  Render.analysis(fixture);
  const html = htmlOf('#analysisResults');
  assert.ok(html.includes('算法对照'), '缺少算法对照');
  assert.ok(html.includes('同一图谱版本与同一投影版本'), '应说明同一图谱/投影版本');
  assert.ok(html.includes('退化为单社区'), 'LPA 应被标注为单社区退化');
  assert.ok(html.includes('算法参数'), '对照表应包含算法参数');
  assert.ok(html.includes('输入图谱版本：20261201_001'), '对照表应显式给出输入图谱版本');
  assert.ok(html.includes('实际差异'), '对照应给出真实差异摘要');
  assert.ok(html.includes('社区数相差'), '差异应来自两算法实际指标');
  assert.ok(html.includes('0.000000'), 'LPA 模块度 0 应如实展示');
});

// ---------- 7. 版本不一致不可比 ----------
test('图挖掘：两算法投影版本不同时明确标注“不可直接比较”', () => {
  const cloned = JSON.parse(JSON.stringify(fixture));
  cloned.results[1].projection_version = 'mp-different';
  Render.analysis(cloned);
  const html = htmlOf('#analysisResults');
  assert.ok(html.includes('不可直接比较'), '版本不同时必须提示不可比');
});

// ---------- 8. 结果样例 ----------
test('图挖掘：结果样例给出社区代表电影表', () => {
  Render.analysis(fixture);
  const sample = htmlOf('#analysisSample');
  assert.ok(sample.includes('代表电影（前 5 部，共 1,469 部）'), '样例表标题应含社区规模');
  assert.ok(sample.includes('社区内加权度'), '样例列应含内部加权度');
  assert.ok(sample.includes('Star Wars: Episode V'), '样例应含真实电影');
});

// ---------- 9. 报告 ----------
test('图挖掘：报告追溯图谱/投影版本并说明不含坐标类图表', () => {
  Render.analysis(fixture);
  const report = htmlOf('#analysisReport');
  assert.ok(report.includes('20261201_001'), '报告应含图谱版本');
  assert.ok(report.includes('算法信封中的投影版本'), '任务级缺投影版本时应从信封补齐');
  assert.ok(report.includes('页面不含坐标类散点图'), '应如实说明图表情况');
  assert.ok(report.includes('代表性子图'), '报告应说明画了代表性子图');
});

// ---------- 10. 转义 ----------
test('图挖掘：社区标题与电影标题中的 HTML 被转义', () => {
  const cloned = JSON.parse(JSON.stringify(fixture));
  const top = cloned.results[0].communities
    .slice().sort((a, b) => b.size - a.size)[0];
  top.representative_movies[0].title = '<img src=x onerror=alert(1)>';
  Render.analysis(cloned);
  const html = htmlOf('#analysisResults');
  assert.ok(html.includes('&lt;img src=x onerror=alert(1)&gt;'), '标题应被转义');
  assert.ok(!html.includes('<img src=x'), '不得输出原始 HTML');
});



// ---------- 11. 代表性子图 ----------
test('图挖掘：最大社区画出代表性子图并标注截断', () => {
  Render.analysis(fixture);
  const html = htmlOf('#analysisResults');
  assert.ok(html.includes('代表性子图（最大社区）'), '应有子图标题');
  assert.ok(html.includes('<svg class="comm-graph"'), '应输出 SVG 容器');
  assert.ok((html.match(/<circle /g) || []).length > 10, '节点数应大于 10');
  assert.ok((html.match(/<line /g) || []).length > 10, '边数应大于 10');
  assert.ok(html.includes('这不是完整社区图'), '必须说明子图是截断后的代表性子图');
});

// ---------- 12. 迭代三阶段条 ----------
test('状态：图挖掘任务用迭代三阶段条，不显示迭代二的画像/评分阶段', () => {
  Render.status({ task_id: 't1', task_type: 'graph_mining', status: 'RUNNING', stage: 'COMMUNITY_DETECTION' });
  const chips = htmlOf('#stageBox');
  assert.ok(chips.includes('图谱检查'), '应显示“图谱检查”');
  assert.ok(chips.includes('社区发现'), '应显示“社区发现”');
  assert.ok(chips.includes('发布结果'), '应显示“发布结果”');
  assert.ok(!chips.includes('构建用户画像'), '不应出现迭代二的画像阶段');
  assert.ok(!chips.includes('清洗前评分'), '不应出现迭代二的评分阶段');
  assert.ok(/class="stage-chip active">社区发现/.test(chips), '当前阶段应高亮“社区发现”');
  const meta = htmlOf('#metaGrid');
  assert.ok(meta.includes('社区发现'), '元信息里的当前阶段应是中文');
});

// ---------- 13. 已运行时长 ----------
test('状态：运行中显示已运行时长，避免看起来像卡死', () => {
  Render.status(
    { task_id: 't2', task_type: 'link_analysis', status: 'RUNNING', stage: 'LINK_ANALYSIS' },
    Date.now() - 95000);
  const meta = htmlOf('#metaGrid');
  assert.ok(meta.includes('已运行'), '应有已运行时长');
  assert.ok(meta.includes('1 分 35 秒'), '95 秒应显示为 1 分 35 秒');
  const chips = htmlOf('#stageBox');
  assert.ok(chips.includes('链接分析'), '链接分析任务应有自己的阶段名');
  assert.ok(!chips.includes('社区发现'), '链接分析不应出现社区发现阶段');
});

console.log(`\n结果：${passed} 通过, ${failed} 失败`);
if (failed) process.exit(1);
