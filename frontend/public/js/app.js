/* MovieLens 数据治理 Agent —— 前端主控（成员C）
 *
 * 交互流程（对应迭代一需求第 5/6 节）：
 *   用户输入自然语言 → 创建任务 → 轮询状态 → 拉取结果 → 渲染 → 支持追问。
 *
 * 关键约束：
 *   - 一次提示发起完整任务，前端不触发任何中间步骤（需求第 5 节）。
 *   - 任务未完成时不显示任何数值（接口规范第 2.2 / 13.3 节）。
 *   - 失败时展示 failed 环节与原因，不显示占位结果。
 */

(function () {
  'use strict';

  let currentTaskId = null;
  let pollTimer = null;
  // 新任务创建请求发出后、后端返回 task_id 前的乐观任务状态：
  // 立即在队列与主区展示「创建中」，避免等待规划期间仍显示上一个任务。
  let creatingTask = false;
  let optimisticTaskId = null;

  // 并行任务：TaskStore 维护前端已知的全部任务及其轮询计时器。
  // 每个任务各自轮询，互不阻塞；切换查看只换"当前展示的任务"。
  const tasks = new Map();        // task_id -> { id, title, type, status, stage, ... }
  let availableAlgorithms = {};   // 来自 /health 的各任务类别可用算法（真源：analysis.json）
  let algorithmParams = {};       // 各算法可调参数定义（范围 + 默认值）
  // 知识图谱状态（GET /api/graph/status）：null = 尚未取得；
  // 未就绪时三类分析入口禁用，且不显示任何替代数据。
  let graphStatus = null;
  const paramValues = {};         // 用户在图形化控件里填的值：algo -> {key: value}
  const taskTimers = new Map();   // task_id -> timeout handle
  const taskStartedAt = new Map();  // task_id -> 提交时间（显示“已运行”用）
  // 每个任务各自的对话记录：task_id -> [{who, text, source}]
  // 切换任务时按这份记录重绘对话区，历史不会丢；后端也会持久化。
  const dialogs = new Map();
  const dialogLoaded = new Set();
  const CURRENT_TASK_KEY = 'ml-current-task';

  function rememberCurrentTask(id) {
    try {
      if (id) localStorage.setItem(CURRENT_TASK_KEY, id);
      else localStorage.removeItem(CURRENT_TASK_KEY);
    } catch (_) { /* 忽略存储异常 */ }
  }

  const $ = s => document.querySelector(s);
  const show = el => el.classList.remove('hidden');
  const hide = el => el.classList.add('hidden');

    // 各任务类型切换时的默认示例提示词
  //
  // ⚠️ 措辞约束：后端 router.CATEGORY_KEYWORDS 按关键词判定任务类别，
  //    一旦一条 query 同时命中多个类别，Agent 会以
  //    "查询同时涉及多个分析类别 … 请拆分提交" 直接拒绝（多类别保护）。
  //    因此每种类型的默认词里**只能出现本类别的关键词**：
  //      · 聚类词：聚类/分群/群体/簇/kmeans/dbscan…
  //      · 降维词：降维/主成分/坐标/二维/投影/可视化/pca/tsne…
  //      · 分类词：分类/预测/高分/是否会喜欢…
  //    例如降维默认词不能写"降维前后聚类结果的变化"——"聚类"会被判成跨类别。
  const DEFAULT_PROMPT = {
    auto:
      '请评估数据质量并清洗数据，说明清洗前后五个维度的变化。',
    cleaning:
      '请使用默认规则清洗 MovieLens 1M，评估清洗前后的 Accurate、Complete、Unique、' +
      'Up-to-date、Consistent 五个维度，并说明处理了哪些问题、还有哪些问题无法解决。',
    // 迭代二原有用户级分析默认词
    clustering: '对用户做聚类分析，说明分成几个群体以及每个群体的特征。',
    // 特意不出现"聚类"：只保留降维关键词（主成分/二维/投影）
    dimensionality_reduction:
      '对用户画像做 PCA 主成分分析，把用户投影到二维坐标并画出散点图，' +
      '说明主成分保留了多少信息。',
    classification: '预测用户是否会给某部电影打高分，并说明依据。',
    // 链接分析（迭代三）：只出现链接分析的词，避免被 router 判成跨类别
    link_analysis:
      '请用 PageRank 和带重启的随机游走两种链接分析算法，找出与电影 1 在图上结构最相关的电影，' +
      '给出排名、分数和两种算法的对照。',
    // 图挖掘（迭代三）：只出现社区划分的词，避免被判成聚类
    graph_mining:
      '请对知识图谱做社区划分，用 Louvain 和 LPA 两种算法对照，说明划分结果与模块度差异。',
    recommendation:
      '请给用户 1208 推荐 10 部电影，并给出推荐理由与图谱证据。'
  };

  // 迭代四单类型 PCA / K-means 评估默认 Prompt（选择「迭代四」功能时使用）
  const DEFAULT_PROMPT_ITER4 = {
    clustering:
      '请使用单类型工具 evaluate_kmeans_for_genre 对 Action 类型偏好用户执行 K-means 专项评估，' +
      '并汇总工具返回的 status、三组人数、选定 K 与测试指标。',
    dimensionality_reduction:
      '请使用单类型工具 evaluate_pca_for_genre 对 Action 类型偏好用户执行 PCA 专项评估，' +
      '并汇总工具返回的 status、三组人数、选定维数与测试指标。'
  };

  // 输入区必填/可选说明：字段本身已有默认值时，不把“可选”说成“必填”
  const TASK_REQUIREMENTS = {
    auto: '直接描述需求即可（可包含用户 ID、电影 ID、算法或参数）；Agent 会自动识别任务类别并选择工具。',
    cleaning: '必填：自然语言问题；数据版本、规则版本可选（已有默认值）。',
    classification: '必填：用户 ID + 电影 ID；算法与参数、数据版本可选。',
    clustering: '必填：至少一个用户 ID；算法与参数、数据版本可选。',
    dimensionality_reduction: '必填：至少一个用户 ID；算法与参数、画像版本可选。',
    link_analysis: '必填：目标类型 + 对应目标（电影/用户/主题）；top_k、图谱版本可选；算法留空 = 对照全部登记算法。',
    graph_mining: '必填：无（不填目标即全图挖掘）；目标电影/社区、图谱版本可选；算法留空 = 对照全部登记算法。',
    recommendation: '必填：目标用户 ID（仅一个）；top_k、排除电影、图谱版本可选；算法留空 = 对照全部登记模型。'
  };

  // 各任务类型可一键运行的默认参数（取自真实可跑通的拟合用户与已登记算法）
  // 降维 user_ids 留空 = 使用 profile-v1 全部拟合用户（已验证可跑通）；
  // 聚类 user_ids 必填，这里给一组真实存在且有训练期历史的拟合用户。
  const DEFAULT_ANALYSIS = {
    clustering: {
      userIds: '1161, 1162, 1163, 1164, 1166, 1167, 1168, 1169, 1170, 1171',
      algorithm: 'kmeans',
      parameters: ''
    },
    dimensionality_reduction: {
      userIds: '',
      algorithm: 'pca',
      parameters: ''
    },
    classification: {
      userIds: '',
      algorithm: '',
      parameters: '',
      movieId: '1'
    },
    // 链接分析：默认"目标电影 1"，两种算法都跑（对照）；参数留空即用登记默认值
    link_analysis: {
      userIds: '',
      algorithm: '',
      parameters: '',
      targetMovie: '1',
      topK: '10'
    },
    // 图挖掘：默认两种算法对照，无目标（全图划分）
    graph_mining: {
      userIds: '',
      algorithm: '',
      parameters: '',
      targetMovie: '',
      targetCommunity: ''
    },
    recommendation: {
      userIds: '1208',
      algorithm: '',
      parameters: '',
      topK: '10',
      exclude: '',
      graphVersion: ''
    }
  };

  // 任务类别的展示名（侧栏导航、标题、示例芯片共用同一份）
  const TASK_LABELS = {
    auto: '智能识别（自动路由）',
    cleaning: '数据清洗与质量评估',
    classification: '评分分类预测',
    clustering: '用户聚类',
    dimensionality_reduction: '用户画像降维',
    link_analysis: '链接分析',
    graph_mining: '图挖掘',
    recommendation: '推荐'
  };

  const TASK_SUBS = {
    auto: '用一句话描述需求，Agent 自动识别任务类别并调用对应工具',
    cleaning: 'Hadoop 执行清洗，并按五维给出清洗前后的质量对比',
    classification: '预测用户是否会给某部电影打高分，并说明依据',
    clustering: '按训练期观影偏好把用户划分成若干群体',
    dimensionality_reduction: '把 27 维画像压到二维并画出散点图',
    link_analysis: '在图谱投影上比较 PageRank 与带重启随机游走的节点排序与分数',
    graph_mining: '把图谱投影划分成社区，比较 Louvain 与 LPA 的模块度与退化情况',
    recommendation: '基于训练期行为与已训练检查点推荐电影，并给出图谱证据'
  };

  // 类目图标（内联 SVG，避免任何外部依赖）
  const TASK_ICONS = {
    auto: '<path d="M12 3v3M12 18v3M3 12h3M18 12h3"/><circle cx="12" cy="12" r="4"/>',
    cleaning: '<path d="M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14"/><path d="M10 11v5M14 11v5"/>',
    classification: '<path d="M3 3v18h18"/><path d="m7 14 4-4 4 4 5-6"/>',
    clustering: '<circle cx="7" cy="7" r="2.4"/><circle cx="17" cy="7" r="2.4"/><circle cx="7" cy="17" r="2.4"/><circle cx="17" cy="17" r="2.4"/>',
    dimensionality_reduction: '<path d="M4 20V4M4 20h16"/><circle cx="9" cy="14" r="1.6"/><circle cx="14" cy="9" r="1.6"/><circle cx="18" cy="15" r="1.6"/>',
    link_analysis: '<circle cx="6" cy="6" r="2.2"/><circle cx="18" cy="7" r="2.2"/><circle cx="7" cy="18" r="2.2"/><circle cx="17" cy="17" r="2.2"/><path d="M8.2 6.3 15.8 6.9M7 8.2l.6 7.6M17.4 9.2l-.9 5.6M9.2 17.8 14.8 17.2"/>',
    graph_mining: '<circle cx="7" cy="7" r="2.2"/><circle cx="16" cy="6" r="2.2"/><circle cx="6" cy="16" r="2.2"/><circle cx="17" cy="17" r="2.2"/><path d="M9 7.4 13.9 6.5M6.6 9 6.2 13.8M8.2 15.4 14.9 16.4M15.6 8.2 16.6 14.8"/>',
    recommendation: '<path d="m12 3 2.6 5.6 6.1.8-4.5 4.2 1.2 6-5.4-3-5.4 3 1.2-6-4.5-4.2 6.1-.8z"/>'
  };

  // 前端异常兜底：把错误直接写到图谱状态卡里，避免"卡片空白且无提示"
  window.addEventListener('error', function (e) {
    var box = document.getElementById('graphStatusBox');
    if (box) {
      box.innerHTML = '<div style="color:#a12626;font-size:12.5px;line-height:1.6">'
        + '前端脚本报错：' + String((e && e.message) || e) + '<br>'
        + '（文件：' + String((e && e.filename) || '?') + ' 行 ' + String((e && e.lineno) || '?') + '）</div>';
    }
  });
  window.addEventListener('unhandledrejection', function (e) {
    var box = document.getElementById('graphStatusBox');
    if (box && /正在读取图谱状态/.test(box.innerHTML || '')) {
      box.innerHTML = '<div style="color:#a12626;font-size:12.5px">请求图谱状态失败：'
        + String((e && e.reason && (e.reason.message || e.reason)) || '未知错误') + '</div>';
    }
  });

  // ---------- 初始化 ----------
  document.addEventListener('DOMContentLoaded', () => {
    initTheme();
    buildCategoryNav();

    // 默认示例提示，用户可直接点"开始执行"
    $('#prompt').value = DEFAULT_PROMPT[$('#taskType').value] || DEFAULT_PROMPT.auto;

    $('#submitBtn').addEventListener('click', onPrimaryClick);
    $('#taskType').addEventListener('change', () => updateTaskFields(false));
    const engineSel = $('#analysisEngine');
    if (engineSel) engineSel.addEventListener('change', () => updateTaskFields(false));
    // 链接分析：目标类型切换时只显示对应的一个输入框
    const linkKind = $('#linkTargetKind');
    if (linkKind) linkKind.addEventListener('change', updateLinkTargetFields);
    loadGraphStatus();

    // 输入框：Enter 发送、Shift+Enter 换行；随内容自动增高
    const ta = $('#prompt');
    ta.addEventListener('input', () => {
      autoGrow(ta);
      syncEngineFromPrompt();
      syncPrimaryButton();
    });
    ta.addEventListener('keydown', e => {
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        // 有当前任务时，主输入框 Enter 优先作为该任务的追问，
        // 无论任务处于 PENDING/RUNNING/SUCCESS/FAILED；
        // 没有当前任务时才提交新任务。终止任务仍通过按钮点击触发。
        if (creatingTask) return;
        if (currentTaskId && ta.value.trim()) {
          continueConversation();
          return;
        }
        if (!isBusy()) onPrimaryClick();
      }
    });
    autoGrow(ta);

    // 示例填充：填完自动聚焦，省一次点击
    document.querySelectorAll('[data-fill]').forEach(a => {
      a.addEventListener('click', () => {
        ta.value = a.dataset.fill;
        autoGrow(ta);
        ta.focus();
        closeSidebar();
      });
    });

    // 空状态里的类别芯片
    document.querySelectorAll('[data-task]').forEach(btn => {
      btn.addEventListener('click', () => {
        $('#taskType').value = btn.dataset.task;
        updateTaskFields(false);
        ta.focus();
      });
    });

    // 主题 / 侧栏 / 新建任务
    $('#themeToggle').addEventListener('click', toggleTheme);
    initComposerToggle();
    $('#paramReset').addEventListener('click', () => {
      const algo = ($('#analysisAlgorithm') || {}).value || '';
      delete paramValues[algo];              // 清空用户改动，回到后端默认值
      renderParamFields();
    });
    $('#menuBtn').addEventListener('click', openSidebar);
    $('#sidebarToggle').addEventListener('click', closeSidebar);
    $('#sidebarScrim').addEventListener('click', closeSidebar);
    $('#newTaskBtn').addEventListener('click', resetWorkspace);
    document.addEventListener('keydown', e => {
      if (e.key === 'Escape') closeSidebar();
    });

    // 服务健康检查
    checkHealth();
    updateTaskFields(true);

    // 恢复左侧任务列表（页面刷新后仍能看到进行中/历史任务），
    // 并恢复刷新前正在查看的任务及其对话。
    refreshTaskList().then(() => {
      let saved = null;
      try { saved = localStorage.getItem(CURRENT_TASK_KEY); } catch (_) {}
      if (saved && tasks.has(saved)) switchToTask(saved);
    });

    // 右侧 Token 面板：默认展开，显示当前任务与各任务实际 Token 使用
    const shellEl = document.querySelector('.app-shell');
    if (shellEl) shellEl.classList.add('with-files');
    initTokenPanel();

    // 知识图谱状态卡：可折叠；展开时若内容为空则重新拉一次
    const gsToggle = $('#graphStatusToggle');
    if (gsToggle) {
      gsToggle.addEventListener('click', function () {
        const panel = $('#graphStatusPanel');
        if (!panel) return;
        const collapsed = panel.classList.toggle('collapsed');
        gsToggle.textContent = collapsed ? '展开' : '收起';
        gsToggle.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
        if (!collapsed) {
          const box = $('#graphStatusBox');
          if (box && !String(box.innerHTML || '').trim()) loadGraphStatus();
        }
      });
    }
  });

  // ---------- 输入区折叠 ----------
  //
  // 只收起"选项面板"（任务类型/字段/参数/解析提示），输入框本身
  // 始终可见 —— 收起后仍能直接打字发送，符合"减少干扰但不减功能"。
  // 状态记在 localStorage，刷新后保持用户的偏好。
  const COMPOSER_KEY = 'ml-composer-collapsed';

  function initComposerToggle() {
    const btn = $('#composerToggle');
    if (!btn) return;
    let collapsed = false;
    try { collapsed = localStorage.getItem(COMPOSER_KEY) === '1'; } catch (_) {}
    applyComposerCollapsed(collapsed);
    btn.addEventListener('click', () => {
      const now = !$('.composer').classList.contains('collapsed');
      applyComposerCollapsed(now);
      try { localStorage.setItem(COMPOSER_KEY, now ? '1' : '0'); } catch (_) {}
      // 收起后把焦点还给输入框，省一次点击
      if (now) $('#prompt').focus();
    });
  }

  function applyComposerCollapsed(collapsed) {
    const box = $('.composer');
    const btn = $('#composerToggle');
    if (box) box.classList.toggle('collapsed', !!collapsed);
    if (btn) {
      btn.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
      btn.title = collapsed ? '展开选项面板' : '收起选项面板';
      btn.setAttribute('aria-label', btn.title);
      const up = btn.querySelector('.icon-collapse');
      const down = btn.querySelector('.icon-expand');
      if (up) up.classList.toggle('hidden', !!collapsed);
      if (down) down.classList.toggle('hidden', !collapsed);
    }
  }

  // ---------- 主题 ----------
  function initTheme() {
    let saved = null;
    try { saved = localStorage.getItem('ml-theme'); } catch (_) { /* 隐私模式 */ }
    const prefersLight = window.matchMedia
      && window.matchMedia('(prefers-color-scheme: light)').matches;
    document.documentElement.setAttribute(
      'data-theme', saved || (prefersLight ? 'light' : 'dark'));
  }

  function toggleTheme() {
    const cur = document.documentElement.getAttribute('data-theme');
    const next = cur === 'light' ? 'dark' : 'light';
    document.documentElement.setAttribute('data-theme', next);
    try { localStorage.setItem('ml-theme', next); } catch (_) { /* 忽略 */ }
  }

  // ---------- 侧栏 ----------
  function buildCategoryNav() {
    const nav = $('#categoryNav');
    if (!nav) return;
    nav.innerHTML = Object.keys(TASK_LABELS).map(k => `
      <button type="button" class="nav-item" data-nav="${k}">
        <span class="nav-ico"><svg viewBox="0 0 24 24" width="15" height="15" fill="none"
          stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
          ${TASK_ICONS[k] || ''}</svg></span>
        <span class="nav-txt">${TASK_LABELS[k]}</span>
      </button>`).join('');
    nav.querySelectorAll('[data-nav]').forEach(btn => {
      btn.addEventListener('click', () => {
        $('#taskType').value = btn.dataset.nav;
        updateTaskFields(false);
        closeSidebar();
        $('#prompt').focus();
      });
    });
  }

  function syncNavActive() {
    const cur = $('#taskType').value;
    document.querySelectorAll('[data-nav]').forEach(b => {
      b.classList.toggle('active', b.dataset.nav === cur);
    });
  }

  function openSidebar() { $('#sidebar').classList.add('open'); }
  function closeSidebar() { $('#sidebar').classList.remove('open'); }

  // 输入框自动增高：先归零再按内容撑开，最多到 CSS 的 max-height
  function autoGrow(el) {
    el.style.height = 'auto';
    el.style.height = Math.min(el.scrollHeight, 168) + 'px';
  }

  function updateTaskFields(isInit) {
    // 读取当前类别；若 select 尚未就绪（或被意外清空），回退到清洗，
    // 避免标题出现"任务"这种无信息占位。
    const taskType = $('#taskType').value || 'auto';
    const auto = taskType === 'auto';
    // 聚类 / 降维同时保留迭代二原功能与迭代四单类型评估：
    // 「分析功能」选择 iter2 时显示原迭代二表单；选择 iter4 时只输入 Prompt
    // 并按顶部执行模式（标准 / PTC）走迭代四 Harness。
    const engineTask = taskType === 'clustering' || taskType === 'dimensionality_reduction';
    const engine = ($('#analysisEngine') && $('#analysisEngine').value) || 'iter2';
    const harnessTask = engineTask && engine === 'iter4';
    const analysis = taskType !== 'cleaning' && !auto && !harnessTask;
    const link = taskType === 'link_analysis';
    const gm = taskType === 'graph_mining';
    const rec = taskType === 'recommendation';
    const engineBox = $('#engineFields');
    if (engineBox) engineBox.classList.toggle('hidden', !engineTask);
    $('#analysisFields').classList.toggle('hidden', !analysis);
    $('#cleaningFields').classList.toggle('hidden', auto || analysis || harnessTask);
    $('#linkFields').classList.toggle('hidden', !link);
    $('#graphMiningFields').classList.toggle('hidden', !gm);
    $('#recommendationFields').classList.toggle('hidden', !rec);
    // 分析类任务的任务类型独占一行，避免与右侧算法字段底对齐后左上角留白
    $('#composerFields').classList.toggle('analysis-task', analysis);
    // 链接分析/图挖掘没有"用户画像"输入：隐藏用户 ID 与画像版本，避免误填后被后端忽略
    $('#userIdsField').classList.toggle('hidden', link || gm);
    const uidLabel = $('#userIdsLabelText');
    if (uidLabel) {
      uidLabel.textContent = rec
        ? '目标用户 ID（推荐必填，仅填一个）'
        : (taskType === 'classification'
          ? '用户 ID（分类必填，仅填一个）' : '用户 ID（逗号分隔）');
    }
    const uidInput = $('#analysisUserIds');
    if (uidInput) uidInput.placeholder = rec
      ? '例如：1208'
      : (taskType === 'classification' ? '例如：1' : '例如：1000, 2000');
    $('#profileVersionField').classList.toggle('hidden', link || gm || rec);
    const movieField = $('#analysisMovieId').closest('label');
    movieField.classList.toggle('hidden', taskType !== 'classification');
    const req = $('#taskRequirements');
    if (req) {
      if (harnessTask) {
        req.textContent = taskType === 'clustering'
          ? '必填：K-means 单类型实验 Prompt（可粘贴 Action 或十类型批量 Prompt）；顶部执行模式选择「标准模式」或「PTC 模式」。'
          : '必填：PCA 单类型实验 Prompt（可粘贴 Action 或十类型批量 Prompt）；顶部执行模式选择「标准模式」或「PTC 模式」。';
      } else {
        req.textContent = (TASK_REQUIREMENTS[taskType] || '')
          + '；顶部执行模式选择「标准模式」或「PTC 模式」。';
      }
    }

    // 顶栏标题 / 副标题 / 类型徽标 跟随当前类别
    const title = $('#pageTitle');
    const sub = $('#pageSub');
    const hint = $('#taskTypeHint');
    if (title) title.textContent = TASK_LABELS[taskType] || '任务';
    if (sub) {
      if (harnessTask) {
        sub.textContent = taskType === 'clustering'
          ? '迭代四单类型 K-means 评估：可选择标准模式或 PTC 模式执行并查看实际 Token 消耗'
          : '迭代四单类型 PCA 评估：可选择标准模式或 PTC 模式执行并查看实际 Token 消耗';
      } else {
        sub.textContent = TASK_SUBS[taskType] || '';
      }
    }
    if (hint) hint.textContent = taskType === 'dimensionality_reduction'
      ? 'dim_reduction' : taskType;
    syncNavActive();
    refreshAlgorithmOptions();

    // 提示词：仅当为空或仍是某个默认提示词时替换，避免覆盖用户手写内容
    const cur = $('#prompt').value.trim();
    const isDefaultOrEmpty = !cur ||
      Object.values(DEFAULT_PROMPT).some(t => t === cur) ||
      Object.values(DEFAULT_PROMPT_ITER4).some(t => t === cur);

    if (analysis) {
      const d = DEFAULT_ANALYSIS[taskType] || {};
      if (isDefaultOrEmpty && DEFAULT_PROMPT[taskType]) {
        $('#prompt').value = DEFAULT_PROMPT[taskType];
      }
      // 用户 ID / 参数：按任务类型填默认值，切换过去即可直接运行。
      // 算法下拉框由 refreshAlgorithmOptions() 统一填充（含默认值），
      // 这里不再单独赋值，否则会覆盖下拉框刚设好的选中项。
      $('#analysisUserIds').value = d.userIds || '';
      if (rec) {
        if ($('#recTopK')) $('#recTopK').value = d.topK || '10';
        if ($('#recExcludeIds')) $('#recExcludeIds').value = d.exclude || '';
        if ($('#recGraphVersion')) $('#recGraphVersion').value = d.graphVersion || '';
      }
      renderParamFields();
      if (taskType === 'classification') {
        $('#analysisMovieId').value = d.movieId || '';
      }
      if (link) {
        if (!isInit && d.targetMovie) $('#linkTargetMovie').value = d.targetMovie;
        if (!isInit && d.topK) $('#linkTopK').value = d.topK;
        updateLinkTargetFields();
      }
      if (gm) {
        if (!isInit) {
          $('#gmTargetMovie').value = d.targetMovie || '';
          $('#gmTargetCommunity').value = d.targetCommunity || '';
        }
      }
    } else if (auto) {
      if (isDefaultOrEmpty && DEFAULT_PROMPT.auto) {
        $('#prompt').value = DEFAULT_PROMPT.auto;
      }
    } else if (harnessTask) {
      if (isDefaultOrEmpty && DEFAULT_PROMPT_ITER4[taskType]) {
        $('#prompt').value = DEFAULT_PROMPT_ITER4[taskType];
      }
    } else if (!isInit) {
      // 从分析类型切回清洗：恢复清洗默认提示词
      if (isDefaultOrEmpty) $('#prompt').value = DEFAULT_PROMPT.cleaning;
    }
  }

  // 链接分析：按"目标类型"只显示一个目标输入（电影/用户/主题三选一）
  function updateLinkTargetFields() {
    const kind = ($('#linkTargetKind') || {}).value || 'movie';
    $('#linkMovieField').classList.toggle('hidden', kind !== 'movie');
    $('#linkUserField').classList.toggle('hidden', kind !== 'user');
    $('#linkTopicField').classList.toggle('hidden', kind !== 'topic');
  }

  // 知识图谱状态：成功/未就绪都如实渲染；未就绪时禁用三类分析入口
  async function loadGraphStatus() {
    const boxEl = $('#graphStatusBox');
    if (boxEl && !String(boxEl.innerHTML || '').trim()) {
      boxEl.innerHTML = '<div style="font-size:12.5px;color:#888">正在读取图谱状态…</div>';
    }
    try {
      graphStatus = await AgentApi.graphStatus();
    } catch (err) {
      graphStatus = { status: 'UNKNOWN', error: err };
    }
    if (typeof Render !== 'undefined' && Render.graphStatus) {
      Render.graphStatus(graphStatus);
      // 渲染函数在但没写进任何内容 → 多半是浏览器缓存了旧 render.js
      if (boxEl && /正在读取图谱状态/.test(String(boxEl.innerHTML || ''))) {
        boxEl.innerHTML = '<div style="font-size:12.5px;color:#a12626">'
          + '图谱状态未渲染：浏览器可能缓存了旧版 render.js，请按 Ctrl+F5 强制刷新。</div>';
      }
    } else if (boxEl) {
      boxEl.innerHTML = '<div style="font-size:12.5px;color:#a12626">'
        + '没有找到 Render.graphStatus：render.js 可能还是旧版本，请按 Ctrl+F5 强制刷新。</div>';
    }
    const panel = $('#graphStatusPanel');
    if (panel) show(panel);
    syncGraphReadiness();
  }

  // 未就绪 → 链接分析/图挖掘（及其它迭代三类别）不可提交：入口禁用 + 说明原因。
  // 不影响清洗/聚类/降维/分类（它们不依赖图谱）。
  const GRAPH_TASK_TYPES = [
    ['link_analysis', '链接分析（图谱）'],
    ['graph_mining', '图挖掘（图谱）'],
    ['recommendation', '推荐（图谱 · 用户级）']
  ];

  function syncGraphReadiness() {
    const ready = graphStatus && graphStatus.status === 'SUCCESS';
    GRAPH_TASK_TYPES.forEach(([value, label]) => {
      const option = document.querySelector(`#taskType option[value="${value}"]`);
      if (!option) return;
      option.disabled = !ready;
      option.textContent = ready ? label : label.replace('（图谱', '（图谱未就绪');
    });
    if (!ready && GRAPH_TASK_TYPES.some(([v]) => v === $('#taskType').value)) {
      $('#taskType').value = 'cleaning';
      updateTaskFields(false);
    }
    syncPrimaryButton();
  }

  // 链接分析请求体（字段名与接口规范 §6 一致）
  function buildLinkPayload(prompt) {
    const kind = $('#linkTargetKind').value;
    const payload = {
      query: prompt,
      data_version: $('#analysisDataVersion').value.trim(),
      execution_mode: ($('#executionMode') && $('#executionMode').value) || 'standard'
    };
    const rawParameters = ($('#analysisParameters').textContent || '').trim();
    if (rawParameters && rawParameters !== '{}') {
      const params = JSON.parse(rawParameters);
      if (!params || Array.isArray(params) || typeof params !== 'object') {
        throw new Error('算法参数格式错误');
      }
      payload.parameters = params;
    }
    const algo = $('#analysisAlgorithm').value.trim();
    if (algo) payload.algorithm = algo;
    const gv = $('#linkGraphVersion').value.trim();
    if (gv) payload.graph_version = gv;
    const topK = Number($('#linkTopK').value);
    if (topK) payload.top_k = topK;

    if (kind === 'movie') {
      const v = $('#linkTargetMovie').value.trim();
      if (!v) throw new Error('请填写目标电影 ID');
      payload.target_movie_id = Number(v);
    } else if (kind === 'user') {
      const v = $('#linkTargetUser').value.trim();
      if (!v) throw new Error('请填写目标用户 ID');
      payload.target_user_id = Number(v);
    } else {
      const v = $('#linkTopic').value.trim();
      if (!v) throw new Error('请填写主题（电影类型），例如 Action');
      payload.topic = v;
    }
    return payload;
  }

  // 推荐请求体（字段名与 router_v3.plan_recommendation 一致）：
  // user_id 必填整数；top_k 默认 10；不填 algorithm 时执行器跑全部登记算法做对照
  function buildRecommendationPayload(prompt) {
    const payload = {
      query: prompt,
      data_version: $('#analysisDataVersion').value.trim(),
      execution_mode: ($('#executionMode') && $('#executionMode').value) || 'standard'
    };
    const rawIds = $('#analysisUserIds').value.trim();
    const first = rawIds.split(/[,\s]+/).filter(Boolean)[0];
    if (!first) throw new Error('请填写目标用户 ID（推荐必须指定一个用户）');
    const uid = Number(first);
    if (!Number.isInteger(uid) || uid <= 0) throw new Error('目标用户 ID 必须是正整数');
    payload.user_id = uid;

    let topK = 10;
    const rawTopK = ($('#recTopK') && $('#recTopK').value.trim()) || '';
    if (rawTopK) {
      topK = Number(rawTopK);
      if (!Number.isInteger(topK) || topK < 1 || topK > 100) {
        throw new Error('推荐数量 top_k 必须是 1..100 的整数');
      }
    }
    payload.top_k = topK;

    const rawExclude = ($('#recExcludeIds') && $('#recExcludeIds').value.trim()) || '';
    if (rawExclude) {
      const ids = rawExclude.split(/[,\s]+/).filter(Boolean).map(Number);
      if (ids.some(id => !Number.isInteger(id) || id <= 0)) {
        throw new Error('排除电影 ID 必须是正整数，用逗号分隔');
      }
      payload.exclude_movie_ids = Array.from(new Set(ids));
    }

    const gv = ($('#recGraphVersion') && $('#recGraphVersion').value.trim()) || '';
    if (gv) payload.graph_version = gv;

    const rawParameters = ($('#analysisParameters').textContent || '').trim();
    if (rawParameters && rawParameters !== '{}') {
      const params = JSON.parse(rawParameters);
      if (!params || Array.isArray(params) || typeof params !== 'object') {
        throw new Error('算法参数格式错误');
      }
      payload.parameters = params;
    }
    const algo = $('#analysisAlgorithm').value.trim();
    if (algo) payload.algorithm = algo;
    return payload;
  }

  // 图挖掘请求体（字段名与 router_v3.plan_graph_mining 一致）
  function buildGraphMiningPayload(prompt) {
    const payload = {
      query: prompt,
      data_version: $('#analysisDataVersion').value.trim(),
      execution_mode: ($('#executionMode') && $('#executionMode').value) || 'standard'
    };
    const rawParameters = ($('#analysisParameters').textContent || '').trim();
    if (rawParameters && rawParameters !== '{}') {
      const params = JSON.parse(rawParameters);
      if (!params || Array.isArray(params) || typeof params !== 'object') {
        throw new Error('算法参数格式错误');
      }
      payload.parameters = params;
    }
    const algo = $('#analysisAlgorithm').value.trim();
    if (algo) payload.algorithm = algo;
    const gv = $('#gmGraphVersion').value.trim();
    if (gv) payload.graph_version = gv;

    const movie = $('#gmTargetMovie').value.trim();
    if (movie) {
      const id = Number(movie);
      if (!Number.isInteger(id)) throw new Error('目标电影 ID 必须是整数');
      payload.target_movie_id = id;
    }
    const community = $('#gmTargetCommunity').value.trim();
    if (community) {
      const cid = Number(community);
      if (!Number.isInteger(cid)) throw new Error('目标社区 ID 必须是整数');
      payload.target_community_id = cid;
    }
    return payload;
  }

  // 读取输入框上半部分当前设定的任务类型与参数，用于对话续聊/新任务请求。
  // 只读取当前选中任务类型对应的字段，避免隐藏字段的旧值污染新请求。
  function collectStructuredParams(taskType, promptOverride) {
    const type = taskType || ($('#taskType') && $('#taskType').value) || 'auto';
    const val = id => {
      const el = document.getElementById(id);
      return el ? String(el.value || '').trim() : '';
    };
    if (!type) return {};
    if (type === 'auto') {
      return { execution_mode: val('executionMode') || 'standard' };
    }
    const intOrRaw = (raw) => {
      if (!raw) return null;
      const n = Number(raw);
      return Number.isFinite(n) ? n : raw;
    };
    let parameters = {};
    const rawParameters = ($('#analysisParameters') && $('#analysisParameters').textContent || '').trim();
    if (rawParameters && rawParameters !== '{}') {
      parameters = JSON.parse(rawParameters);
      if (!parameters || Array.isArray(parameters) || typeof parameters !== 'object') {
        throw new Error('算法参数格式错误');
      }
    }
    const out = {
      task_type_hint: type,
      execution_mode: val('executionMode') || 'standard'
    };
    if (type === 'clustering' || type === 'dimensionality_reduction') {
      out.analysis_engine = val('analysisEngine') || 'iter2';
    }

    if ((type === 'clustering' || type === 'dimensionality_reduction')
        && (val('analysisEngine') || 'iter2') === 'iter4') {
      // 迭代四：使用所选标准 / PTC 模式执行单类型工具
      out.task_type_hint = type;
      return out;
    }
    // 迭代二：继续走下方原有用户级分析参数采集

    if (type === 'cleaning') {
      out.data_version = val('dataVersion') || 'movielens-1m-v2';
      out.rule_version = val('ruleVersion') || 'default';
      return out;
    }

    if (type === 'link_analysis') {
      out.data_version = val('analysisDataVersion') || 'movielens-1m-v2-clean-v1';
      if (Object.keys(parameters).length) out.parameters = parameters;
      const algo = val('analysisAlgorithm');
      if (algo) out.algorithm = algo;
      const gv = val('linkGraphVersion');
      if (gv) out.graph_version = gv;
      const topK = val('linkTopK');
      if (topK) {
        const n = Number(topK);
        if (Number.isInteger(n)) out.top_k = n;
      }
      const kind = ($('#linkTargetKind') && $('#linkTargetKind').value) || 'movie';
      if (kind === 'movie') {
        const v = val('linkTargetMovie');
        if (v) out.target_movie_id = intOrRaw(v);
      } else if (kind === 'user') {
        const v = val('linkTargetUser');
        if (v) out.target_user_id = intOrRaw(v);
      } else {
        const v = val('linkTopic');
        if (v) out.topic = v;
      }
      return out;
    }

    if (type === 'graph_mining') {
      out.data_version = val('analysisDataVersion') || 'movielens-1m-v2-clean-v1';
      if (Object.keys(parameters).length) out.parameters = parameters;
      const algo = val('analysisAlgorithm');
      if (algo) out.algorithm = algo;
      const gv = val('gmGraphVersion');
      if (gv) out.graph_version = gv;
      const movie = val('gmTargetMovie');
      if (movie) out.target_movie_id = intOrRaw(movie);
      const community = val('gmTargetCommunity');
      if (community) out.target_community_id = intOrRaw(community);
      return out;
    }

    if (type === 'recommendation') {
      out.data_version = val('analysisDataVersion') || 'movielens-1m-v2-clean-v1';
      const rawIds = val('analysisUserIds');
      const first = rawIds.split(/[,\s]+/).filter(Boolean)[0];
      if (first) out.user_id = intOrRaw(first);
      const topK = val('recTopK');
      if (topK) {
        const n = Number(topK);
        if (Number.isInteger(n)) out.top_k = n;
      }
      const excludeRaw = val('recExcludeIds');
      if (excludeRaw) {
        const ids = excludeRaw.split(/[,\s]+/).filter(Boolean)
          .map(x => Number(x)).filter(n => Number.isInteger(n) && n > 0);
        if (ids.length) out.exclude_movie_ids = Array.from(new Set(ids));
      }
      const gv = val('recGraphVersion');
      if (gv) out.graph_version = gv;
      if (Object.keys(parameters).length) out.parameters = parameters;
      const algo = val('analysisAlgorithm');
      if (algo) out.algorithm = algo;
      return out;
    }

    // clustering / classification / dimensionality_reduction 通用分析字段
    out.data_version = val('analysisDataVersion') || 'movielens-1m-v2-clean-v1';
    out.profile_version = val('profileVersion') || 'profile-v1';
    const rawIds = val('analysisUserIds');
    const userIds = rawIds.split(/[,\s]+/).filter(Boolean)
      .map(x => Number(x)).filter(n => Number.isInteger(n) && n > 0);
    out.user_ids = userIds.length ? userIds : null;
    if (type === 'classification') {
      out.user_id = userIds.length ? userIds[0] : null;
    }
    if (Object.keys(parameters).length) out.parameters = parameters;
    const algo = val('analysisAlgorithm');
    if (algo) out.algorithm = algo;
    const movieId = val('analysisMovieId');
    if (movieId) out.movie_id = intOrRaw(movieId);
    return out;
  }

  // 按当前任务类别，用后端登记的算法列表填充下拉框。
  //  Algorithm 名来自 /health.analysis.available_algorithms（与工具注册同源），
  //  不在这里硬编码。若 health 还没回来，先按内置默认表填充，
  //  等 health 返回后再用真实登记值覆盖。

  // 按当前算法渲染图形化参数控件。
  // 参数定义来自 /health.analysis.algorithm_params（与后端校验同源），
  // 每个参数按其 [min,max] 范围生成 number 输入 + 文字说明，
  // 并在下方同步显示将要提交的 JSON，做到"所见即所提交"。
  function renderParamFields() {
    const box = $('#paramFields');
    const jsonEl = $('#analysisParameters');
    if (!box) return;
    const algo = ($('#analysisAlgorithm') || {}).value || '';
    const spec = algorithmParams[algo] || {};
    const keys = Object.keys(spec);

    if (!keys.length) {
      box.innerHTML = '<div class="param-empty">该算法无可调参数，使用默认配置即可。</div>';
      if (jsonEl) jsonEl.textContent = '{}';
      return;
    }

    // 初始化/修正该算法的用户值：默认取后端给的 default，再夹到范围内
    if (!paramValues[algo]) paramValues[algo] = {};
    const vals = paramValues[algo];
    for (const k of keys) {
      const { range, default: def } = spec[k];
      if (vals[k] === undefined) vals[k] = def !== null && def !== undefined ? def : range[0];
    }

    box.innerHTML = keys.map(k => {
      const { range, default: def } = spec[k];
      const [min, max] = range;
      const isInt = Number.isInteger(min) && Number.isInteger(max) &&
                    (def === null || def === undefined || Number.isInteger(def));
      const step = isInt ? '1' : 'any';
      const hint = def !== null && def !== undefined
        ? ('默认 ' + def + ' · 范围 ' + min + ' ~ ' + max)
        : ('范围 ' + min + ' ~ ' + max);
      return '<label class="param-field">' +
        '<span class="param-name">' + escapeHtml(k) + '</span>' +
        '<input type="number" data-param="' + escapeHtml(k) + '" ' +
          'min="' + min + '" max="' + max + '" step="' + step + '" ' +
          'value="' + escapeHtml(String(vals[k])) + '">' +
        '<span class="param-hint">' + escapeHtml(hint) + '</span>' +
        '</label>';
    }).join('');

    box.querySelectorAll('input[data-param]').forEach(inp => {
      inp.addEventListener('input', () => {
        vals[inp.dataset.param] = inp.value === '' ? null : Number(inp.value);
        syncParamJson();
      });
    });
    syncParamJson();
  }

  // 把当前参数序列化到只读 JSON 预览（提交时直接读取它）
  function syncParamJson() {
    const jsonEl = $('#analysisParameters');
    if (!jsonEl) return;
    const algo = ($('#analysisAlgorithm') || {}).value || '';
    const spec = algorithmParams[algo] || {};
    const vals = paramValues[algo] || {};
    const out = {};
    for (const k of Object.keys(spec)) {
      if (vals[k] !== null && vals[k] !== undefined) out[k] = vals[k];
    }
    jsonEl.textContent = JSON.stringify(out);
  }

  const FALLBACK_ALGORITHMS = {
    clustering: ['kmeans', 'dbscan'],
    classification: ['gnb', 'cart'],
    dimensionality_reduction: ['pca', 'tsne'],
    graph_mining: ['louvain', 'lpa'],
    link_analysis: ['pagerank', 'random_walk']
  };

  function refreshAlgorithmOptions() {
    const sel = $('#analysisAlgorithm');
    if (!sel) return;
    const taskType = $('#taskType').value || 'cleaning';
    const list = availableAlgorithms[taskType] || FALLBACK_ALGORITHMS[taskType] || [];
    const prev = sel.value;
    // 迭代三类别需要"算法对照"（需求第 7 项）：保留一个空值选项 = 不指定算法，
    // 由后端按登记顺序跑全部算法做对照。推荐也有两个登记模型，必须能选到该选项；
    // 其余类别不提供。
    const allowAll = taskType === 'link_analysis' || taskType === 'graph_mining'
      || taskType === 'recommendation';
    sel.innerHTML = (allowAll
      ? '<option value="">对照：全部登记算法</option>' : '')
      + list.map(a => `<option value="${a}">${a}</option>`).join('');
    // 尽量保留用户之前的选择；若该算法在新类别下不可用，回退到该类别默认算法，
    // 再退到列表第一项（保证一定有选中值，不会出现空选择）。
    const d = DEFAULT_ANALYSIS[taskType] || {};
    const want = prev && (list.includes(prev) || (allowAll && prev === ''))
      ? prev : (d.algorithm || (allowAll ? '' : ''));
    sel.value = (want === '' && allowAll) ? ''
      : (list.includes(want) ? want : (list[0] || ''));
    renderParamFields();   // 算法变了，参数控件跟着变
  }

  // 展示「当前接入的大模型」。名字完全来自后端 /health 的真实配置，
  // 未接入时显示"未接入"，不猜、不填默认模型名。
  function renderLlmState(h) {
    const el = $('#llmState');
    const dot = $('#llmDot');
    if (!el) return;
    const info = (h && h.llm_name) || null;
    const name = info && info.name;
    if (name) {
      const label = info.label && info.label !== info.provider
        ? `${info.label}` : (info.provider || '');
      el.textContent = label ? `${name} · ${label}` : `${name}`;
      if (dot) dot.className = 'dot dot-llm ok';
      // 标签本身可能已带括号（如 "Ollama（本地）"），这里用破折号避免嵌套
      el.title = `当前接入的大模型：${name}`
        + (label ? ` — 服务商 ${label}` : '')
        + '\n用于识别请求、调用分析工具与解释分析结果。';
    } else {
      el.textContent = '大模型 未接入';
      if (dot) dot.className = 'dot dot-llm';
      el.title = (h && h.llm && h.llm.reason)
        ? `未接入大模型：${h.llm.reason}\n分析与清洗任务需要大模型识别自然语言并调用工具，未接入时会返回 LLM_UNAVAILABLE。`
        : '未配置大模型，分析与清洗任务会返回 LLM_UNAVAILABLE（不自动回退关键词规则）。';
    }
  }

  async function checkHealth() {
    const dot = $('#serviceDot');
    try {
      const h = await AgentApi.health();
      $('#serviceState').textContent = 'Agent 在线';
      $('#serviceState').title = `规则版本 ${h.rule_version || '—'} · Hadoop ${h.hadoop_url || '—'}`;
      if (dot) dot.className = 'dot ok';
      // 缓存后端登记的可用算法，刷新下拉框（图形化选择，不手写）
      const aa = (h.analysis && h.analysis.available_algorithms) || null;
      if (aa) { availableAlgorithms = aa; refreshAlgorithmOptions(); }
      const ap = (h.analysis && h.analysis.algorithm_params) || null;
      if (ap) { algorithmParams = ap; renderParamFields(); }
      renderLlmState(h);
      // 服务在线后刷新图谱状态（图谱未就绪时禁用链接分析入口）
      loadGraphStatus();
    } catch (e) {
      $('#serviceState').textContent = 'Agent 离线';
      $('#serviceState').title = e.message || '';
      if (dot) dot.className = 'dot bad';
      renderLlmState(null);
    }
  }

  // 乐观创建任务：后端请求可能因模型规划耗时数秒，先在队列和主区占位。
  function beginOptimisticTask(prompt, taskType) {
    const tempId = 'creating_' + Date.now() + '_'
      + Math.random().toString(36).slice(2, 7);
    const modeRaw = ($('#executionMode') && $('#executionMode').value) || 'standard';
    const mode = String(modeRaw).toLowerCase() === 'ptc' ? 'PTC' : 'STANDARD';
    const engine = (taskType === 'clustering' || taskType === 'dimensionality_reduction')
      ? (($('#analysisEngine') && $('#analysisEngine').value) || 'iter2') : null;
    creatingTask = true;
    optimisticTaskId = tempId;
    currentTaskId = tempId;
    dialogs.set(tempId, []);
    dialogLoaded.add(tempId);
    renderDialog(tempId);
    taskStartedAt.set(tempId, Date.now());
    tasks.set(tempId, {
      id: tempId,
      title: prompt,
      prompt: prompt,
      type: taskType,
      mode: mode,
      engine: engine,
      status: 'PENDING',
      stage: 'PARSE_REQUEST',
      creating: true,
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      lastActive: Date.now()
    });
    renderTaskList();
    updateTaskCount();
    renderTokenPanel();
    hide($('#taskPanel'));
    hide($('#resultPanel'));
    hide($('#analysisResultPanel'));
    hide($('#harnessResultPanel'));
    hide($('#errorBox'));
    show($('#statusPanel'));
    show($('#chatPanel'));
    Render.status({
      task_id: null,
      task_type: taskType,
      mode: mode,
      analysis_engine: engine,
      status: 'PENDING',
      stage: 'PARSE_REQUEST',
      message: '正在创建任务（模型解析需求、选择工具）…'
    }, taskStartedAt.get(tempId));
    syncPrimaryButton();
    return tempId;
  }

  function discardOptimisticTask(tempId) {
    creatingTask = false;
    optimisticTaskId = null;
    if (tempId) {
      tasks.delete(tempId);
      dialogs.delete(tempId);
      dialogLoaded.delete(tempId);
      taskStartedAt.delete(tempId);
    }
    if (currentTaskId === tempId) {
      currentTaskId = null;
      rememberCurrentTask(null);
      resetPanels();
      hide($('#statusPanel'));
      hide($('#taskPanel'));
      hide($('#userMsgRow'));
      hide($('#understandingBox'));
      show($('#emptyState'));
    }
    renderTaskList();
    updateTaskCount();
    renderTokenPanel();
    syncPrimaryButton();
  }

  // 迭代四冻结 Prompt 明确写出单类型工具名时，若当前仍是默认的迭代二功能，
  // 自动切到迭代四功能，避免把迭代四实验 Prompt 发给旧用户级工具集合。
  // 只识别精确注册工具名（不做自然语言关键词路由）。
  function syncEngineFromPrompt() {
    const taskType = ($('#taskType') && $('#taskType').value) || '';
    if (taskType !== 'clustering' && taskType !== 'dimensionality_reduction') return;
    const sel = $('#analysisEngine');
    if (!sel) return;
    const text = ($('#prompt') && $('#prompt').value) || '';
    const hasIter4Tool = (taskType === 'clustering'
        && /\bevaluate_kmeans_for_genre\b/.test(text))
      || (taskType === 'dimensionality_reduction'
        && /\bevaluate_pca_for_genre\b/.test(text));
    if (hasIter4Tool && sel.value !== 'iter4') {
      sel.value = 'iter4';
      updateTaskFields(false);
    }
  }

  // ---------- 提交任务 ----------
  async function submit() {
    if (creatingTask) return;
    syncEngineFromPrompt();
    const prompt = $('#prompt').value.trim();
    if (!prompt) { alert('请输入自然语言需求'); return; }

    const taskType = $('#taskType').value;

    resetPanels();

    // 把用户这句话作为一条消息流进对话区，并收起空状态
    const userRow = $('#userMsgRow');
    if (userRow) {
      $('#userMsgText').textContent = prompt;
      show(userRow);
    }
    hide($('#emptyState'));

    // 按钮状态由"当前任务是否在运行"驱动（isBusy），不在提交瞬间切换，
    // 否则多任务并行时按钮会立刻变回"开始执行"。
    hide($('#taskPanel'));
    hide($('#resultPanel'));
    hide($('#analysisResultPanel'));
    hide($('#harnessResultPanel'));
    show($('#statusPanel'));
    show($('#chatPanel'));
    scrollToBottom();

    let optimisticId = null;
    try {
      // 在第一个 await 之前建立乐观任务：队列立刻出现新任务，
      // 中间页面显示「正在创建任务」而不是上一个任务的状态/结果。
      optimisticId = beginOptimisticTask(prompt, taskType);
      let created;
      if (taskType === 'auto') {
        // 统一自然语言入口：模型识别需求属于哪个任务类别并调用对应工具；
        // 同时携带执行模式，迭代四任务按所选标准/PTC 模式执行。
        created = await AgentApi.createAgentTask({
          query: prompt,
          execution_mode: ($('#executionMode') && $('#executionMode').value) || 'standard'
        });
      } else if (taskType === 'cleaning') {
        created = await AgentApi.createTask({
          prompt: prompt,
          data_version: $('#dataVersion').value.trim() || 'movielens-1m-v2',
          rule_version: $('#ruleVersion').value.trim() || 'default',
          execution_mode: ($('#executionMode') && $('#executionMode').value) || 'standard'
        });
      } else if (taskType === 'link_analysis') {
        // 图谱未就绪时不允许提交：给出明确原因，不建"注定失败"的任务
        if (graphStatus && graphStatus.status !== 'SUCCESS') {
          const ge = graphStatus.error || {};
          throw { code: ge.code || 'GRAPH_NOT_READY',
                  message: '知识图谱未就绪：' + (ge.message || '请先完成图谱构建与校验'),
                  stage: ge.stage || 'GRAPH_CHECK' };
        }
        created = await AgentApi.createAnalysisTask('link-analysis', buildLinkPayload(prompt));
      } else if (taskType === 'graph_mining') {
        if (graphStatus && graphStatus.status !== 'SUCCESS') {
          const ge = graphStatus.error || {};
          throw { code: ge.code || 'GRAPH_NOT_READY',
                  message: '知识图谱未就绪：' + (ge.message || '请先完成图谱构建与校验'),
                  stage: ge.stage || 'GRAPH_CHECK' };
        }
        created = await AgentApi.createAnalysisTask('graph-mining', buildGraphMiningPayload(prompt));
      } else if (taskType === 'recommendation') {
        // 推荐与前两类一样先查图谱：模型产物缺失时由执行器返回 ALGORITHM_NOT_READY，
        // 前端不预判模型是否存在（避免把"没训练"写成"没实现"）。
        if (graphStatus && graphStatus.status !== 'SUCCESS') {
          const ge = graphStatus.error || {};
          throw { code: ge.code || 'GRAPH_NOT_READY',
                  message: '知识图谱未就绪：' + (ge.message || '请先完成图谱构建与校验'),
                  stage: ge.stage || 'GRAPH_CHECK' };
        }
        created = await AgentApi.createAnalysisTask('recommendation',
          buildRecommendationPayload(prompt));
      } else {
        const rawIds = $('#analysisUserIds').value.trim();
        const userIds = rawIds ? rawIds.split(/[,\s]+/).filter(Boolean) : [];
        // 参数来自图形化控件（只读 JSON 预览），不再让用户手写 JSON。
        let parameters = {};
        const rawParameters = ($('#analysisParameters').textContent || '').trim();
        if (rawParameters) {
          parameters = JSON.parse(rawParameters);
          if (!parameters || Array.isArray(parameters) || typeof parameters !== 'object') {
            throw new Error('算法参数格式错误');
          }
        }
        const payload = {
          query: prompt,
          data_version: $('#analysisDataVersion').value.trim(),
          profile_version: $('#profileVersion').value.trim() || 'profile-v1',
          user_ids: userIds.length ? userIds : null,
          parameters
        };
        if (taskType === 'classification') {
          // 分类工具 schema 使用单数 user_id；前端同时保留 user_ids 兼容旧字段。
          const uid = userIds.length ? Number(userIds[0]) : null;
          payload.user_id = Number.isInteger(uid) && uid > 0 ? uid : null;
        }
        const algorithm = $('#analysisAlgorithm').value.trim();
        if (algorithm) payload.algorithm = algorithm;
        const movieId = $('#analysisMovieId').value.trim();
        if (movieId) payload.movie_id = movieId;
        const engine = ($('#analysisEngine') && $('#analysisEngine').value) || 'iter2';
        payload.execution_mode =
          ($('#executionMode') && $('#executionMode').value) || 'standard';
        if (taskType === 'clustering' || taskType === 'dimensionality_reduction') {
          // 聚类/降维同时支持迭代二旧工具与迭代四单类型工具，
          // analysis_engine 决定后端走哪套工具，标准/PTC 模式对两者都生效。
          payload.analysis_engine = engine;
        }
        created = await AgentApi.createAnalysisTask(
          taskType === 'dimensionality_reduction'
            ? 'dimensionality-reduction' : taskType,
          payload);
      }
      activateCreatedTask(created, prompt, taskType, optimisticId);
    } catch (err) {
      if (optimisticId) discardOptimisticTask(optimisticId);
      showError(err);
      finishSubmit();
    }
  }

  // 新任务创建成功后的统一激活逻辑（首次提交与对话中识别为新任务共用）
  function activateCreatedTask(created, prompt, fallbackType, optimisticId) {
    const oid = optimisticId || optimisticTaskId;
    if (oid) {
      tasks.delete(oid);
      dialogs.delete(oid);
      dialogLoaded.delete(oid);
      taskStartedAt.delete(oid);
    }
    creatingTask = false;
    optimisticTaskId = null;
    resetPanels();
    hide($('#emptyState'));
    hide($('#taskPanel'));
    hide($('#resultPanel'));
    hide($('#analysisResultPanel'));
    hide($('#harnessResultPanel'));
    hide($('#errorBox'));
    show($('#statusPanel'));
    show($('#chatPanel'));

    const userRow = $('#userMsgRow');
    if (userRow) {
      $('#userMsgText').textContent = prompt;
      show(userRow);
    }
    const ta = $('#prompt');
    ta.value = '';
    autoGrow(ta);

    currentTaskId = created.task_id;
    // 新任务从空对话开始（每个任务的对话相互独立）
    dialogs.set(created.task_id, []);
    dialogLoaded.add(created.task_id);
    renderDialog(created.task_id);
    rememberCurrentTask(created.task_id);
    upsertTask({
      id: created.task_id,
      title: prompt,
      prompt: prompt,
      type: created.task_type || fallbackType,
      mode: created.mode || null,
      engine: created.analysis_engine || null,
      status: created.status || 'PENDING',
      stage: created.stage || null,
      created_at: new Date().toISOString(),
      lastActive: Date.now()
    });
    show($('#taskPanel'));
    taskStartedAt.set(created.task_id, Date.now());
    Render.status({ task_id: created.task_id, task_type: created.task_type,
      mode: created.mode, status: created.status, message: created.message },
      taskStartedAt.get(created.task_id));

    // 展示 Agent 对需求的解析说明（接口附加字段，可缺省）
    const uBox = $('#understandingBox');
    const u = created.understanding;
    let uItems = null;
    if (Array.isArray(u)) {
      uItems = u.filter(x => x !== null && x !== undefined && x !== '');
    } else if (typeof u === 'string' && u.trim()) {
      uItems = [u.trim()];
    }
    const toolCalls = Array.isArray(created.tool_calls) ? created.tool_calls : [];
    let uHtml = '';
    if (uItems && uItems.length) {
      uHtml += '<b>Agent 需求解析：</b><ul style="margin:6px 0 0;padding-left:20px">' +
        uItems.map(t => `<li>${escapeHtml(t)}</li>`).join('') + '</ul>';
    }
    if (toolCalls.length) {
      const items = toolCalls.map(tc => {
        let argsText = '';
        try {
          argsText = JSON.stringify(tc.arguments || {});
        } catch (_) {
          argsText = String(tc.arguments || '');
        }
        if (argsText.length > 240) argsText = argsText.slice(0, 240) + '…';
        return `<code>${escapeHtml(tc.name || 'tool')}</code>` +
          (argsText && argsText !== '{}'
            ? `<span style="opacity:.75"> ${escapeHtml(argsText)}</span>` : '');
      });
      uHtml += '<b style="display:block;margin-top:8px">Agent 调用工具：</b>' +
        '<ul style="margin:6px 0 0;padding-left:20px">' +
        items.map(t => `<li>${t}</li>`).join('') + '</ul>';
    }
    if (uHtml) {
      uBox.innerHTML = uHtml;
      show(uBox);
    } else {
      hide(uBox);
    }

    syncPrimaryButton();
    pollTask(created.task_id);
  }

  // ---------- 轮询（每个任务一条独立轮询） ----------
  //
  // 关键点：轮询是**按任务**的，不是全局一条。多个任务并行时各自推进，
  // 任一任务完成只更新它自己，不会打断其它任务的状态刷新。
  // background=true 表示它当前不在主区显示，只更新左侧列表。
  function pollTask(taskId, opts) {
    const background = !!(opts && opts.background);
    if (taskTimers.has(taskId)) clearTimeout(taskTimers.get(taskId));
    let ticks = 0;
    const MAX_TICKS = 900; // 单任务上限 ~15 分钟

    const tick = async () => {
      ticks++;
      try {
        const st = await AgentApi.getStatus(taskId);
        upsertTask({
          id: taskId,
          status: st.status,
          stage: st.stage,
          type: st.task_type,
          mode: st.mode || null,
          engine: st.analysis_engine || (tasks.get(taskId) || {}).engine || null,
          error_code: (st.error && st.error.code) || null
        });

        // 只有"当前正在看这个任务"时才更新主区
        if (!background && taskId === currentTaskId) {
          Render.status(st, taskStartedAt.get(taskId));
        }

        if (st.status === 'SUCCESS') {
          taskTimers.delete(taskId);
          if (!background && taskId === currentTaskId) {
            await loadResult(taskId);
            finishSubmit();
          }
          return;
        }
        if (st.status === 'FAILED') {
          taskTimers.delete(taskId);
          if (!background && taskId === currentTaskId) {
            showError(st.error || { code: 'FAILED', message: st.message, stage: st.stage });
            try {
              const r = await AgentApi.getResult(taskId);
              if (r.partial_result) renderPartial(r.partial_result);
            } catch (_) { /* 忽略 */ }
            show($('#chatPanel'));
            finishSubmit();
          }
          return;
        }
        if (ticks >= MAX_TICKS) {
          taskTimers.delete(taskId);
          if (!background && taskId === currentTaskId) {
            showError({ code: 'TIMEOUT', message: '前端等待超时，任务仍在后台执行',
                        stage: st.stage });
            finishSubmit();
          }
          return;
        }
        taskTimers.set(taskId, setTimeout(tick, 1200));
      } catch (err) {
        taskTimers.delete(taskId);
        if (!background && taskId === currentTaskId) {
          showError(err);
          finishSubmit();
        }
      }
    };
    tick();
  }

  // 停止某个任务的轮询
  function stopTaskPolling(taskId) {
    if (taskTimers.has(taskId)) {
      clearTimeout(taskTimers.get(taskId));
      taskTimers.delete(taskId);
    }
  }

  // 兼容旧调用：停止全部轮询
  function stopPolling() {
    taskTimers.forEach(h => clearTimeout(h));
    taskTimers.clear();
  }

  // ---------- 加载并渲染结果 ----------
  async function loadResult(taskId) {
    const result = await AgentApi.getResult(taskId);
    if (result.status !== 'SUCCESS') {
      // 理论上不会走到这里（状态已 SUCCESS），保守处理
      showError({ code: 'NO_RESULT', message: result.message || '结果不可得', stage: result.stage });
      return;
    }
    renderFull(result);
  }

  function renderFull(result) {
    rememberTaskUsage(result);
    renderTokenPanel();
    if (result.task_type === 'chat') {
      const tid = result.task_id || currentTaskId;
      const answer = result.answer || '';
      const prompt = result.prompt || '';
      if (tid) {
        if (!dialogs.has(tid)) dialogs.set(tid, []);
        dialogLoaded.add(tid);
        const rows = dialogs.get(tid);
        if (!rows.length && prompt) pushDialog(tid, 'user', prompt, null);
        if (answer && !rows.some(m => m.who === 'agent' && m.text === answer)) {
          pushDialog(tid, 'agent', answer, 'llm');
        }
        renderDialog(tid);
      }
      hide($('#resultPanel'));
      hide($('#analysisResultPanel'));
      hide($('#harnessResultPanel'));
      hide($('#errorBox'));
      show($('#statusPanel'));
      show($('#chatPanel'));
      if (tid) {
        Render.status({
          task_id: tid, task_type: 'chat',
          status: result.status || 'SUCCESS',
          stage: 'COMPLETED', message: '对话回复已生成'
        }, taskStartedAt.get(tid));
      }
      return;
    }
    if (result.runner === 'harness') {
      Render.harness(result);
      show($('#harnessResultPanel'));
      hide($('#errorBox'));
      show($('#chatPanel'));
      // 旧任务类别（迭代一/二/三）的 PTC 结果同时保留原有详细结果面板
      if (Array.isArray(result.results) && result.results.length
          && result.task_type !== 'harness') {
        Render.analysis(result);
        show($('#analysisResultPanel'));
        hide($('#resultPanel'));
      } else if (result.task_type === 'cleaning'
                 && (result.before_score || result.cleaning_result)) {
        Render.scores(result);
        Render.versions(result);
        Render.statistics(result);
        Render.problems(result);
        Render.report(result);
        Render.sample(result);
        show($('#resultPanel'));
        hide($('#analysisResultPanel'));
      } else {
        hide($('#resultPanel'));
        hide($('#analysisResultPanel'));
      }
      if (result.task_id && result.task_id === currentTaskId) {
        Render.status({
          task_id: result.task_id, task_type: result.task_type || 'harness',
          mode: result.mode, status: result.status || 'SUCCESS',
          stage: 'COMPLETED',
          message: result.status === 'SUCCESS'
            ? ((String(result.mode || '').toUpperCase() === 'PTC' ? 'PTC' : '标准') + ' 模式任务完成')
            : (result.message || '任务结束')
        }, taskStartedAt.get(result.task_id));
      }
      return;
    }
    if (result.task_type && result.task_type !== 'cleaning') {
      Render.analysis(result);
      hide($('#resultPanel'));
      hide($('#harnessResultPanel'));
      show($('#analysisResultPanel'));
      hide($('#errorBox'));
      show($('#chatPanel'));
      if (result.task_id && result.task_id === currentTaskId) {
        Render.status({
          task_id: result.task_id, task_type: result.task_type,
          mode: result.mode, status: result.status || 'SUCCESS',
          stage: 'COMPLETED', message: result.message || '任务完成'
        }, taskStartedAt.get(result.task_id));
      }
      return;
    }
    hide($('#harnessResultPanel'));
    Render.scores(result);
    Render.versions(result);
    Render.statistics(result);
    Render.problems(result);
    Render.report(result);
    Render.sample(result);

    if (result._note) {
      $('#resultNote').textContent = result._note;
      show($('#resultNote'));
    } else {
      hide($('#resultNote'));
    }

    hide($('#errorBox'));
    show($('#resultPanel'));
    show($('#chatPanel'));
    if (result.task_id && result.task_id === currentTaskId) {
      Render.status({
        task_id: result.task_id, task_type: 'cleaning',
        mode: result.mode, status: result.status || 'SUCCESS',
        stage: 'COMPLETED', message: result.message || '任务完成'
      }, taskStartedAt.get(result.task_id));
    }
  }

  function renderPartial(partial) {
    rememberTaskUsage(partial);
    renderTokenPanel();
    if (partial.runner === 'harness') {
      Render.harness(partial);
      show($('#harnessResultPanel'));
      if (Array.isArray(partial.results) && partial.results.length
          && partial.task_type !== 'harness') {
        Render.analysis(partial);
        show($('#analysisResultPanel'));
      } else {
        hide($('#analysisResultPanel'));
      }
      return;
    }
    if (partial.task_type && partial.task_type !== 'cleaning') {
      Render.analysis(partial);
      hide($('#harnessResultPanel'));
      show($('#analysisResultPanel'));
      return;
    }
    // 失败时的部分结果：只渲染已完成环节的真实数值
    if (partial.before_score) {
      Render.scores({ before_score: partial.before_score, after_score: {}, score_change: {} });
      show($('#resultPanel'));
      $('#resultPanel').scrollIntoView({ behavior: 'smooth' });
    }
  }

  // 对话记录写入（追问与对话统一走原输入框，不再有独立追问输入行）
  function pushDialog(taskId, who, text, source) {
    if (!taskId) return;
    if (!dialogs.has(taskId)) dialogs.set(taskId, []);
    dialogs.get(taskId).push({ who, text, source: source || null });
  }

  // 取出该任务此前的问答，转成后端要的 {role, text} 形状。
  // 只保留最近若干条，避免把整段对话都塞进请求。
  const HISTORY_LIMIT = 8;
  function historyFor(taskId) {
    const rows = dialogs.get(taskId) || [];
    return rows.slice(-HISTORY_LIMIT).map(m => ({
      role: m.who === 'user' ? 'user' : 'assistant',
      text: m.text
    }));
  }

  // 按任务重绘整个对话区
  function renderDialog(taskId) {
    const log = $('#chatLog');
    if (!log) return;
    log.innerHTML = '';
    const rows = dialogs.get(taskId) || [];
    rows.forEach(m => appendMsg(m.who, m.text, m.source));
  }

  // 从服务端加载某任务已持久化的对话（页面刷新/切换任务时恢复）
  async function loadDialog(taskId) {
    if (!taskId || dialogLoaded.has(taskId)) return;
    try {
      const resp = await AgentApi.getDialog(taskId);
      const rows = (resp && resp.dialog) || [];
      dialogs.set(taskId, rows.map(m => ({
        who: m.role === 'user' ? 'user' : 'agent',
        text: m.text || '',
        source: m.source || null
      })));
      dialogLoaded.add(taskId);
      if (taskId === currentTaskId) {
        renderDialog(taskId);
        if ((dialogs.get(taskId) || []).length) show($('#chatPanel'));
      }
    } catch (e) {
      // 旧服务/读取失败时保持空对话，不阻塞任务查看
    }
  }

  function appendMsg(who, text, source, isError) {
    const log = $('#chatLog');
    const div = document.createElement('div');
    div.className = 'msg ' + who;
    const whoLabel = who === 'user' ? '我' : 'Agent';
    const src = source ? `<div class="src">来源：${escapeHtml(source)}</div>` : '';
    div.innerHTML = `<div class="who">${whoLabel}</div>
      <div class="bubble"${isError ? ' style="border-color:#7f1d1d"' : ''}>${escapeHtml(text)}</div>${src}`;
    log.appendChild(div);
    // 对话已并入主消息流，滚动的是整页而不是内嵌容器
    scrollToBottom();
  }

  // ---------- 辅助 ----------
  function showError(err) {
    const box = $('#errorBox');
    const stage = err.stage ? `（环节：${err.stage}）` : '';
    box.innerHTML = `<b>任务失败</b>${escapeHtml(stage)}<br>
      <span class="code">${escapeHtml(err.code || 'UNKNOWN')}</span>：
      ${escapeHtml(err.message || '未知错误')}
      ${err.detail ? `<details style="margin-top:6px"><summary>详细信息</summary><pre style="white-space:pre-wrap;font-size:11px">${escapeHtml(err.detail)}</pre></details>` : ''}`;
    show(box);
  }

  // 按钮双态：
  //   · 空闲 -> "开始执行"（提交新任务）
  //   · 有任务在跑 -> "终止任务"（点击终止当前查看的任务）
  // 注意：按钮**不禁用**，否则无法点击终止。图标与文案只切显隐。
  function setSubmitting(busy) {
    const btn = $('#submitBtn');
    if (!btn) return;
    const label = btn.querySelector('.send-label');
    const spin = btn.querySelector('.spinner');
    const send = btn.querySelector('.icon-send');
    const stop = btn.querySelector('.icon-stop');
    const ta = $('#prompt');
    const hasText = !!(ta && ta.value.trim());

    // 创建任务请求进行中：显示创建等待态，防止重复提交或把占位任务当真实任务对话
    if (creatingTask) {
      btn.classList.remove('stop-mode', 'chat-mode');
      btn.disabled = true;
      btn.setAttribute('aria-label', '创建中');
      if (label) label.textContent = '创建中…';
      if (send) send.classList.add('hidden');
      if (stop) stop.classList.add('hidden');
      if (spin) spin.classList.remove('hidden');
      return;
    }

    // 对话请求进行中：显示等待态并暂时禁用按钮，防止重复提交
    if (isChatting()) {
      btn.classList.remove('stop-mode', 'chat-mode');
      btn.disabled = true;
      btn.setAttribute('aria-label', '对话中');
      if (label) label.textContent = '对话中…';
      if (send) send.classList.add('hidden');
      if (stop) stop.classList.add('hidden');
      if (spin) spin.classList.remove('hidden');
      return;
    }

    // 按钮状态：
    //   · 任务在跑且输入框为空 -> 终止任务
    //   · 任务在跑但输入框有文字 / 终态任务 -> 发送对话（走 /ask）
    //   · 没有当前任务 -> 开始执行（创建新任务）
    const stopMode = busy && !hasText;
    const chatMode = (busy && hasText) || (!busy && canContinue());
    btn.classList.toggle('stop-mode', stopMode);
    btn.classList.toggle('chat-mode', chatMode);
    btn.disabled = false;                       // 关键：保持可点击
    const text = stopMode ? '终止任务' : (chatMode ? '发送对话' : '开始执行');
    btn.setAttribute('aria-label', text);
    if (label) label.textContent = text;
    if (send) send.classList.toggle('hidden', stopMode);
    if (stop) stop.classList.toggle('hidden', !stopMode);
    // 终止态不显示转圈（转圈表示正在提交，会与"可点击终止"矛盾）
    if (spin) spin.classList.add('hidden');
  }

  function finishSubmit() {
    syncPrimaryButton();
    checkHealth();
  }

  // 按钮点击总入口：按当前状态决定「发送对话 / 终止 / 新建任务」
  function onPrimaryClick() {
    if (creatingTask) return;
    const hasText = $('#prompt').value.trim().length > 0;
    if (isBusy()) {
      if (hasText) { continueConversation(); return; }
      terminateCurrent();
      return;
    }
    if (currentTaskId) { continueConversation(); return; }
    submit();
  }

  // 当前查看的任务是否已经可以对话（所有状态都支持对话）
  function canContinue() {
    return !!currentTaskId && !creatingTask;
  }

  // 标记某任务是否正在对话中（用于左侧任务列表显示"进行中"并置顶）
  function touchTask(taskId) {
    const t = tasks.get(taskId);
    if (t) t.lastActive = Date.now();
  }

  function setTaskChatting(taskId, chatting, touchLast = true) {
    const t = tasks.get(taskId);
    if (!t) return;
    t.chatting = !!chatting;
    if (chatting) {
      t.chatting_since = Date.now();
    } else {
      delete t.chatting_since;
    }
    // 有新对话的任务移到单一任务队列最上方
    if (chatting || touchLast) t.lastActive = Date.now();
    renderTaskList();
    updateTaskCount();
    syncPrimaryButton();
  }

  function isChatting() {
    const t = currentTaskId ? tasks.get(currentTaskId) : null;
    return !!(t && t.chatting);
  }

  // 同一任务内继续对话：走 /ask，绝不新建任务
  async function continueConversation() {
    if (creatingTask) return;
    const ta = $('#prompt');
    const q = ta.value.trim();
    if (!q) return;
    const id = currentTaskId;
    if (!id) return;
    if (isChatting()) return;
    let extraParams = {};
    try {
      extraParams = collectStructuredParams($('#taskType').value, q);
    } catch (err) {
      showError({ code: 'INVALID_PARAMETER', message: err.message || String(err), stage: null });
      return;
    }
    show($('#chatPanel'));

    appendMsg('user', q, null);
    pushDialog(id, 'user', q, null);
    ta.value = '';
    autoGrow(ta);
    setTaskChatting(id, true);
    let switched = false;
    try {
      // 带上该任务此前几轮问答，让"那第二个呢？"这类指代能接上；
      // 同时把输入框上半部分的任务类型/参数一并传给后端（用于新任务）。
      const resp = await AgentApi.chat(id, q, historyFor(id), extraParams);
      if (resp && resp.action === 'new_task') {
        // 新任务：撤销旧任务对话里的临时 user 消息，并切换到新任务
        const oldRows = dialogs.get(id) || [];
        if (oldRows.length) {
          const last = oldRows[oldRows.length - 1];
          if (last.who === 'user' && last.text === q) oldRows.pop();
        }
        setTaskChatting(id, false, false);
        switched = true;
        activateCreatedTask(resp, q, $('#taskType').value || 'auto');
        return;
      }
      pushDialog(id, 'agent', resp.answer, resp.source);
      if (currentTaskId === id) appendMsg('agent', resp.answer, resp.source);
    } catch (err) {
      const msg = '追问失败：' + (err.message || '未知错误');
      pushDialog(id, 'agent', msg, null);
      if (currentTaskId === id) appendMsg('agent', msg, null, true);
    } finally {
      if (!switched) setTaskChatting(id, false);
      syncPrimaryButton();
    }
  }

  function isBusy() {
    if (creatingTask) return true;
    return !!(currentTaskId && ACTIVE.has((tasks.get(currentTaskId) || {}).status));
  }

  // 终止当前查看的任务
  async function terminateCurrent() {
    const id = currentTaskId;
    if (!id || creatingTask) return;
    const btn = $('#submitBtn');
    if (btn) btn.disabled = true;                // 防重复点击
    try {
      await AgentApi.cancel(id);
      upsertTask({ id, status: 'FAILED', stage: null,
                   error_code: 'TASK_CANCELLED' });
      stopTaskPolling(id);
      showError({ code: 'TASK_CANCELLED',
                  message: '任务已被你终止', stage: null });
    } catch (e) {
      showError(e);
    } finally {
      if (btn) btn.disabled = false;
      syncPrimaryButton();
    }
  }

  function resetPanels() {
    // 注意：这里清的是 DOM，不是对话记录。
    // 各任务的对话历史保存在 dialogs 里，切换任务时由 renderDialog 重绘。
    $('#chatLog').innerHTML = '';
    hide($('#errorBox'));
    hide($('#resultNote'));
    hide($('#analysisResultPanel'));
    hide($('#harnessResultPanel'));
  }

  // 「新建任务」：清空上一轮结果，回到空状态
  function resetWorkspace() {
    stopPolling();
    currentTaskId = null;
    rememberCurrentTask(null);
    resetPanels();
    renderTokenPanel();
    hide($('#resultPanel'));
    hide($('#statusPanel'));
    hide($('#taskPanel'));
    hide($('#chatPanel'));
    hide($('#userMsgRow'));
    hide($('#understandingBox'));
    show($('#emptyState'));
    setSubmitting(false);
    closeSidebar();
    const ta = $('#prompt');
    ta.value = DEFAULT_PROMPT[$('#taskType').value] || '';
    autoGrow(ta);
    ta.focus();
    $('#stream').scrollTop = 0;
  }

  function scrollToBottom() {
    const s = $('#stream');
    if (s) s.scrollTop = s.scrollHeight;
  }

  // ==================== 右侧 Token 面板 ====================

  function initTokenPanel() {
    const panel = $('#filePanel');
    if (!panel) return;
    const closeBtn = $('#fpClose');
    if (closeBtn) closeBtn.addEventListener('click', function () { toggleFilePanel(false); });
    const refreshBtn = $('#fpRefresh');
    if (refreshBtn) refreshBtn.addEventListener('click', function () {
      refreshTaskList().then(renderTokenPanel);
    });
    const fab = $('#fpOpen');
    if (fab) fab.addEventListener('click', function () { toggleFilePanel(true); });
    renderTokenPanel();
  }

  // 面板开合：收起时主区可用宽度变大，同时留一个浮动按钮恢复
  function toggleFilePanel(show) {
    const panel = $('#filePanel');
    const shell = document.querySelector('.app-shell');
    const fab = $('#fpOpen');
    if (!panel) return;
    panel.classList.toggle('collapsed', !show);
    if (shell) shell.classList.toggle('with-files', !!show);
    if (fab) fab.classList.toggle('hidden', !!show);
  }

  function fmtTokens(v) {
    if (v === null || v === undefined || v === '') return '不可获取';
    if (typeof v === 'number' && Number.isFinite(v)) return v.toLocaleString('en-US');
    return String(v);
  }

  function tokenUsageFromResult(result) {
    if (!result) return null;
    const u = result.usage || result.usage_summary || null;
    if (!u || typeof u !== 'object') return null;
    return {
      input_tokens_total: u.input_tokens_total,
      output_tokens_total: u.output_tokens_total,
      total_tokens_total: u.total_tokens_total,
      model_request_count: u.model_request_count,
      tool_call_count: u.tool_call_count,
      usage_complete: u.usage_complete,
      tokens_status: u.tokens_status || null
    };
  }

  function rememberTaskUsage(result) {
    if (!result || !result.task_id) return;
    const t = tasks.get(result.task_id);
    if (!t) return;
    const usage = tokenUsageFromResult(result);
    if (usage) t.usage = usage;
    const rt = result.routing_trace || null;
    if (rt && rt.usage) {
      const u = rt.usage;
      t.routing_usage = {
        input_tokens: u.prompt_tokens !== undefined ? u.prompt_tokens : u.input_tokens,
        output_tokens: u.completion_tokens !== undefined ? u.completion_tokens : u.output_tokens,
        total_tokens: u.total_tokens,
        model: rt.model || null
      };
    }
    if (result.mode) t.mode = result.mode;
    if (result.analysis_engine) t.engine = result.analysis_engine;
    if (result.task_type) t.type = result.task_type;
  }

  function renderTokenPanel() {
    renderCurrentToken();
    renderTokenTaskList();
  }

  function renderCurrentToken() {
    const box = $('#tokenCurrent');
    const nameEl = $('#tokenTaskName');
    const modeEl = $('#tokenTaskMode');
    if (!box) return;
    if (!currentTaskId) {
      if (nameEl) nameEl.textContent = '当前任务';
      if (modeEl) modeEl.textContent = '';
      box.innerHTML = '<span class="fp-hint">选择任务后查看实际 Token 使用情况</span>';
      return;
    }
    const t = tasks.get(currentTaskId) || {};
    const usage = t.usage || null;
    if (nameEl) nameEl.textContent = t.prompt || t.title || t.id || '当前任务';
    if (modeEl) modeEl.textContent = t.mode
      ? (String(t.mode).toUpperCase() === 'PTC' ? 'PTC' : 'STANDARD') : '';
    if (!usage) {
      const running = ACTIVE.has(t.status) || t.chatting;
      box.innerHTML = `<span class="fp-hint">${running
        ? '任务执行中，完成后显示实际 Token 消耗'
        : '该任务没有可用的 Token 统计（旧版分析任务或尚未完成）'}</span>`;
      return;
    }
    const cells = [
      ['输入 Token', usage.input_tokens_total],
      ['输出 Token', usage.output_tokens_total],
      ['总 Token', usage.total_tokens_total],
      ['模型请求', usage.model_request_count],
      ['工具调用', usage.tool_call_count]
    ];
    let html = '<div class="token-cards">' + cells.map(([k, v]) =>
      `<div class="token-card"><div class="token-k">${escapeHtml(k)}</div>`
      + `<div class="token-v">${escapeHtml(fmtTokens(v))}</div></div>`
    ).join('') + '</div>';
    if (t.routing_usage) {
      html += '<div class="token-routing"><div class="token-k">自动路由规划 Token</div>'
        + '<div class="token-routing-v">输入 '
        + escapeHtml(fmtTokens(t.routing_usage.input_tokens)) + ' / 输出 '
        + escapeHtml(fmtTokens(t.routing_usage.output_tokens)) + ' / 总 '
        + escapeHtml(fmtTokens(t.routing_usage.total_tokens)) + '</div></div>';
    }
    html += `<div class="token-foot">任务 ${escapeHtml(t.id || '')}`
      + `${t.mode ? ' · ' + escapeHtml(String(t.mode).toUpperCase() === 'PTC' ? 'PTC 模式' : '标准模式') : ''}</div>`;
    box.innerHTML = html;
  }

  function renderTokenTaskList() {
    const box = $('#tokenTaskList');
    if (!box) return;
    const list = [...tasks.values()].sort((a, b) => {
      const at = Date.parse(a.updated_at || a.created_at || '') || 0;
      const bt = Date.parse(b.updated_at || b.created_at || '') || 0;
      return bt - at;
    });
    if (!list.length) {
      box.innerHTML = '<div class="fp-empty">暂无任务</div>';
      return;
    }
    box.innerHTML = list.map(t => {
      const u = t.usage;
      const total = u ? fmtTokens(u.total_tokens_total) : '—';
      const active = t.id === currentTaskId ? ' active' : '';
      const modeTxt = t.mode
        ? (String(t.mode).toUpperCase() === 'PTC' ? 'PTC' : 'STANDARD') : '';
      return `<button type="button" class="token-row${active}" data-token-task="${escapeHtml(t.id)}">
        <span class="token-row-title">${escapeHtml(t.prompt || t.title || t.id)}</span>
        <span class="token-row-meta">
          <span>${escapeHtml(modeTxt)}</span>
          <span class="token-row-total">${escapeHtml(total)}</span>
        </span>
      </button>`;
    }).join('');
    box.querySelectorAll('[data-token-task]').forEach(el => {
      el.addEventListener('click', () => switchToTask(el.dataset.tokenTask));
    });
  }

  // ==================== 并行任务列表 ====================


  const ACTIVE = new Set(['PENDING', 'RUNNING', 'NOT_READY']);

  // 阶段名 -> 中文（与后端 models.STAGE_MESSAGES 同源语义，仅用于列表紧凑显示）
  const STAGE_CN = {
    PARSE_REQUEST: '解析需求',
    BEFORE_SCORE: '清洗前评分',
    CLEANING: '清洗中',
    AFTER_SCORE: '清洗后评分',
    GENERATE_REPORT: '生成报告',
    COMPLETED: '已完成',
    GRAPH_CHECK: '图谱检查',
    PROJECTION: '构建投影',
    COMMUNITY_DETECTION: '社区发现',
    LINK_ANALYSIS: '链接分析',
    RESULT_PUBLISH: '发布结果',
    PROFILE_BUILD: '构建画像',
    CLUSTER_FIT: '聚类拟合',
    FEATURE_BUILD: '特征构建',
    TRAIN: '训练模型',
    PREDICT: '预测',
    DR_FIT: '降维拟合',
    HARNESS_RUN: '执行 Harness 任务'
  };

  function stageText(stage) {
    if (!stage) return '等待中';
    return STAGE_CN[stage] || stage;
  }

  // 把一条任务记录写进内存表并触发一次列表重绘
  function upsertTask(rec) {
    const id = rec.task_id || rec.id;
    if (!id) return;
    const prev = tasks.get(id) || {};
    tasks.set(id, Object.assign({}, prev, rec, { id }));
    renderTaskList();
    updateTaskCount();
    syncPrimaryButton();
    renderTokenPanel();
  }

  // 按钮态跟随"当前查看的任务是否在运行"
  function syncPrimaryButton() {
    setSubmitting(isBusy());
    updateComposerHint();
  }

  // 输入框占位提示随状态变化，明确"这句话会新建任务还是对话"
  function updateComposerHint() {
    const ta = $('#prompt');
    if (!ta) return;
    if (creatingTask) {
      ta.placeholder = '正在创建任务…';
    } else if (isChatting()) {
      ta.placeholder = 'Agent 正在回复对话…';
    } else if (isBusy()) {
      ta.placeholder = '任务执行中… 输入问题后按 Enter 发送对话；清空输入后点击按钮可终止任务';
    } else if (canContinue()) {
      ta.placeholder = '继续对话…（Enter 发送，Shift+Enter 换行）';
    } else {
      ta.placeholder = '描述你的需求…（Enter 发送，Shift+Enter 换行）';
    }
  }

  function updateTaskCount() {
    const el = $('#taskCount');
    if (!el) return;
    const all = tasks.size;
    const busy = [...tasks.values()].filter(
      t => ACTIVE.has(t.status) || t.chatting).length;
    el.textContent = busy ? (busy + ' / ' + all) : String(all);
    el.classList.toggle('busy', busy > 0);
    el.title = busy
      ? (busy + ' 个进行中，共 ' + all + ' 个任务')
      : ('共 ' + all + ' 个任务');
  }

  function renderTaskList() {
    const box = $('#taskList');
    const empty = $('#taskEmpty');
    if (!box) return;

    const list = [...tasks.values()].sort((a, b) => {
      const ac = a.chatting ? 1 : 0;
      const bc = b.chatting ? 1 : 0;
      if (ac !== bc) return bc - ac;
      const at = a.lastActive || a.chatting_since
        || Date.parse(a.created_at || '') || 0;
      const bt = b.lastActive || b.chatting_since
        || Date.parse(b.created_at || '') || 0;
      return bt - at;
    });
    if (!list.length) {
      box.innerHTML = '';
      if (empty) show(empty);
      return;
    }
    if (empty) hide(empty);

    // 单一任务队列：所有任务都在同一列表；
    // 有新对话的任务置顶，其余按最近活跃时间倒序。
    box.innerHTML = list.map(taskItemHtml).join('');

    box.querySelectorAll('[data-task-id]').forEach(el => {
      el.addEventListener('click', () => switchToTask(el.dataset.taskId));
    });
  }

  function taskItemHtml(t) {
    const active = t.id === currentTaskId;
    const chatting = !!t.chatting;
    const isCreating = !!t.creating;
    const isRunning = chatting || isCreating || ACTIVE.has(t.status);
    const cls = 'task-item'
      + (active ? ' active' : '')
      + (isRunning ? ' is-running' : '')
      + (chatting ? ' is-chatting' : '')
      + (isCreating ? ' is-creating' : '')
      + (t.status === 'FAILED' ? ' is-failed' : '');
    const fullInput = t.prompt || t.title || '';
    const title = escapeHtml(t.title || t.prompt || t.id);
    const dotStatus = chatting ? 'RUNNING'
      : (isCreating ? 'PENDING' : (t.status || 'PENDING'));
    const stage = chatting
      ? '进行中'
      : (isCreating ? '创建中'
        : (t.status === 'FAILED'
          ? ('失败' + (t.error_code ? ' · ' + t.error_code : ''))
          : stageText(t.stage)));
    return `<button type="button" class="${cls}" data-task-id="${escapeHtml(t.id)}" title="${escapeHtml(fullInput)}">
      <span class="task-top">
        <span class="task-dot ${escapeHtml(dotStatus)}"></span>
        <span class="task-title">${title}</span>
      </span>
      <span class="task-meta">
        <span class="task-stage">${escapeHtml(stage)}${t.mode ? ' · ' + (String(t.mode).toUpperCase() === 'PTC' ? 'PTC' : 'STANDARD') : ''}</span>
      </span>
    </button>`;
  }

  // 从服务端拉一次全量列表（页面刷新后恢复左侧任务区）
  async function refreshTaskList() {
    try {
      const res = await AgentApi.listTasks();
      const rows = (res && res.tasks) || [];
      rows.forEach(r => {
        tasks.set(r.task_id, Object.assign({}, tasks.get(r.task_id) || {}, {
          id: r.task_id,
          title: r.prompt || r.task_id,
          prompt: r.prompt_full || r.prompt || r.task_id,
          type: r.task_type,
          mode: r.mode || null,
          engine: r.analysis_engine || (tasks.get(r.task_id) || {}).engine || null,
          status: r.status,
          stage: r.stage,
          error_code: r.error_code,
          usage: r.usage || (tasks.get(r.task_id) || {}).usage || null,
          routing_usage: r.routing_usage || (tasks.get(r.task_id) || {}).routing_usage || null,
          created_at: r.created_at,
          updated_at: r.updated_at,
          lastActive: Date.parse(r.updated_at || r.created_at) || 0
        }));
      });
      renderTaskList();
      updateTaskCount();
      renderTokenPanel();
      // 仍在进行的任务，恢复它们的独立轮询
      rows.forEach(r => {
        if (ACTIVE.has(r.status) && !taskTimers.has(r.task_id)) {
          pollTask(r.task_id, { background: r.task_id !== currentTaskId });
        }
      });
    } catch (e) { /* 服务未就绪时静默，健康检查会报告 */ }
  }

  // 切换左侧任务：只换当前查看的对象，不影响其它任务继续运行
  async function switchToTask(taskId) {
    if (!taskId) return;
    const target = tasks.get(taskId);
    if (target && target.creating) return;
    currentTaskId = taskId;
    rememberCurrentTask(taskId);
    renderTaskList();
    renderTokenPanel();
    syncPrimaryButton();   // 切换到运行中的任务 -> 按钮变"终止任务"
    closeSidebar();

    const t = tasks.get(taskId) || {};
    // 切换任务时同步输入框上半部分的任务类型与字段可见性，
    // 避免沿用上一个任务的类型参数造成后续对话/新任务读取错误。
    const typeSelect = $('#taskType');
    if (typeSelect) {
      const draft = $('#prompt').value;
      const opt = document.querySelector(
        `#taskType option[value="${t.type || 'auto'}"]`);
      typeSelect.value = opt ? (t.type || 'auto') : 'auto';
      const engineSel = $('#analysisEngine');
      if (engineSel && (t.type === 'clustering' || t.type === 'dimensionality_reduction')) {
        const eng = t.engine || (t.mode ? 'iter4' : 'iter2');
        engineSel.value = eng === 'iter4' ? 'iter4' : 'iter2';
      }
      updateTaskFields(true);
      const modeSel = $('#executionMode');
      if (modeSel && (t.type === 'harness' || t.mode)) {
        modeSel.value = String(t.mode || 'STANDARD').toLowerCase() === 'ptc' ? 'ptc' : 'standard';
      }
      $('#prompt').value = draft;
      autoGrow($('#prompt'));
    }
    showTurnForTask(t);
    hide($('#errorBox'));

    // 恢复该任务的对话历史（优先读取后端持久化记录）
    await loadDialog(taskId);
    renderDialog(taskId);
    if ((dialogs.get(taskId) || []).length) show($('#chatPanel'));

    // 已完成的任务直接拉结果渲染；进行中的继续轮询
    if (t.status === 'SUCCESS') {
      try {
        const result = await AgentApi.getResult(taskId);
        if (result.status === 'SUCCESS') {
          renderFull(result);
          show($('#chatPanel'));
        } else {
          showError({ code: 'NO_RESULT', message: result.message || '结果不可得',
                      stage: result.stage });
        }
      } catch (err) { showError(err); }
    } else if (t.status === 'FAILED') {
      try {
        const st = await AgentApi.getStatus(taskId);
        showError(st.error || { code: 'FAILED', message: st.message, stage: st.stage });
      } catch (err) { showError(err); }
    } else {
      pollTask(taskId);
    }
  }

  // 把某任务的输入与面板状态呈现在主区
  function showTurnForTask(t) {
    hide($('#emptyState'));
    hide($('#resultPanel'));
    hide($('#analysisResultPanel'));
    hide($('#harnessResultPanel'));
    hide($('#errorBox'));
    show($('#chatPanel'));

    const row = $('#userMsgRow');
    const fullInput = t.prompt || t.title || '';
    if (row && fullInput) {
      $('#userMsgText').textContent = fullInput;
      show(row);
    }
    show($('#statusPanel'));
    Render.status({
      task_id: t.id,
      task_type: t.type,
      mode: t.mode || null,
      status: t.status || 'PENDING',
      stage: t.stage,
      message: t.status === 'RUNNING'
        ? ('正在' + stageText(t.stage)) : (t.status === 'PENDING' ? '排队中' : '')
    });
  }

  function escapeHtml(s) {
    return String(s === null || s === undefined ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }
})();