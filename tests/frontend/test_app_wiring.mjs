// 前端接线检查（成员C）：防止「render.js 是顶层 const、window.Render 永远为空」这类接线错
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, '..', '..');
const app = readFileSync(join(ROOT, 'frontend/public/js/app.js'), 'utf8');
const render = readFileSync(join(ROOT, 'frontend/public/js/render.js'), 'utf8');
const html = readFileSync(join(ROOT, 'frontend/public/index.html'), 'utf8');

let passed = 0;
let failed = 0;
function test(name, fn) {
  try {
    fn();
    passed += 1;
    console.log('ok   ' + name);
  } catch (e) {
    failed += 1;
    console.log('FAIL ' + name + ' -> ' + e.message);
  }
}
function assert(cond, msg) {
  if (!cond) throw new Error(msg);
}

test('render.js 用顶层 const 暴露 Render（不是 window.Render）', () => {
  assert(/^const Render = \(function/m.test(render), 'render.js 顶层应声明 const Render');
  assert(!/window\.Render\s*=/.test(render), 'render.js 不应赋值 window.Render');
});

test('app.js 判断 Render 时不能用 window.Render', () => {
  assert(!/window\.Render\s*&&/.test(app), 'app.js 里出现了 window.Render && ...，顶层 const 不会挂在 window 上');
  assert(/typeof Render !== 'undefined'/.test(app), 'app.js 应通过 typeof Render 判断渲染层是否加载');
});

test('index.html 三支脚本都带版本参数（避免缓存旧文件）', () => {
  for (const f of ['js/api.js', 'js/render.js', 'js/app.js']) {
    assert(new RegExp('<script src="' + f.replace('.', '\\.') + '\\?v=').test(html), f + ' 缺少 ?v= 版本参数');
  }
});

test('index.html 的图谱状态卡有折叠按钮与渲染容器', () => {
  assert(html.includes('id="graphStatusToggle"'), '缺少折叠按钮');
  assert(html.includes('id="graphStatusBox"'), '缺少渲染容器');
});

test('推荐入口走真实 API，并带 top_k/排除项/图谱版本', () => {
  assert(!/throw\s*\{[^}]*ALGORITHM_NOT_READY/.test(app), 'app.js 仍硬编码 ALGORITHM_NOT_READY 拒绝');
  assert(app.includes('function buildRecommendationPayload(prompt)'), '缺少推荐请求体构造');
  assert(app.includes("createAnalysisTask('recommendation'"), '推荐未走分析任务接口');
  assert(app.includes('payload.top_k = topK'), '推荐请求体缺少 top_k');
  assert(app.includes('payload.exclude_movie_ids'), '推荐请求体缺少排除电影');
  assert(app.includes('payload.graph_version = gv'), '推荐请求体缺少图谱版本');
  for (const id of ['recommendationFields', 'recTopK', 'recExcludeIds', 'recGraphVersion', 'userIdsLabelText']) {
    assert(html.includes('id="' + id + '"'), 'index.html 缺少 #' + id);
  }
  assert(html.includes('推荐（图谱 · 用户级）'), '推荐入口说明未更新');
  assert(app.includes("classList.toggle('analysis-task', analysis)"), '分析类任务未切换到独占一行布局');
  const css = readFileSync(join(ROOT, 'frontend/public/style.css'), 'utf8');
  assert(css.includes('.composer-fields.analysis-task > label.field:first-child'), '缺少分析类任务布局样式');
  assert(/flex:\s*1 1 100%/.test(css), '分析类任务的任务类型应独占一行');
});

test('对话输入通过统一 chat 接口区分新任务与追问', () => {
  assert(app.includes('AgentApi.chat('), 'continueConversation 未走统一对话入口');
  assert(app.includes("resp.action === 'new_task'"), '未处理对话中识别为新任务');
  assert(app.includes('function activateCreatedTask'), '缺少新任务激活逻辑');
  assert(app.includes('function loadDialog'), '缺少对话历史恢复逻辑');
  assert(app.includes("result.task_type === 'chat'"), '缺少普通对话任务结果渲染');
  assert(app.includes('function collectStructuredParams'), '未读取输入框上半部分参数');
  assert(app.includes('AgentApi.chat(id, q, historyFor(id), extraParams)'),
    '对话请求未附带输入框上半部分参数');
});

console.log('');
console.log('结果：' + passed + ' 通过, ' + failed + ' 失败');
process.exit(failed === 0 ? 0 : 1);
