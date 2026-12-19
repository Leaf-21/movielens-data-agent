/* MovieLens 数据治理 Agent —— 渲染层（成员C）
 *
 * 只负责把接口返回的 JSON 转成 DOM，不做任何计算/编造。
 * 所有数值均来自接口；缺失值（null/undefined）统一显示为 "—"，
 * 不显示 0，以免把"未执行"误呈现为"得分为 0"。
 */

const Render = (function () {
  'use strict';

  const DIMS = [
    { key: 'accurate', cn: '准确性', en: 'Accurate' },
    { key: 'complete', cn: '完整性', en: 'Complete' },
    { key: 'unique', cn: '唯一性', en: 'Unique' },
    { key: 'up_to_date', cn: '时效性', en: 'Up-to-date' },
    { key: 'consistent', cn: '一致性', en: 'Consistent' }
  ];

  const STATUS_CN = {
    PENDING: '排队中', RUNNING: '运行中', SUCCESS: '已完成', FAILED: '失败'
  };

  const STAGES = [
    { key: 'PARSE_REQUEST', cn: '解析需求' },
    { key: 'PROFILE_BUILD', cn: '构建用户画像' },
    { key: 'CLUSTER_FIT', cn: '运行分析算法' },
    { key: 'BEFORE_SCORE', cn: '清洗前评分' },
    { key: 'CLEANING', cn: '数据清洗' },
    { key: 'AFTER_SCORE', cn: '清洗后评分' },
    { key: 'GENERATE_REPORT', cn: '生成报告' },
    { key: 'COMPLETED', cn: '完成' }
  ];

  // 迭代三的三类任务不经过画像/清洗评分，阶段条与迭代二不同。
  // 图谱检查发生在建任务之前，所以运行中看到它时一定是"已完成"。
  const STAGES_V3_COMMON = [
    { key: 'PARSE_REQUEST', cn: '解析需求' },
    { key: 'GRAPH_CHECK', cn: '图谱检查' }
  ];
  const STAGES_V3 = {
    harness: [
      { key: 'PARSE_REQUEST', cn: '解析需求' },
      { key: 'HARNESS_RUN', cn: '执行 Harness 任务' },
      { key: 'COMPLETED', cn: '完成' }
    ],
    link_analysis: STAGES_V3_COMMON.concat([
      { key: 'LINK_ANALYSIS', cn: '链接分析' },
      { key: 'RESULT_PUBLISH', cn: '发布结果' },
      { key: 'COMPLETED', cn: '完成' }
    ]),
    graph_mining: STAGES_V3_COMMON.concat([
      { key: 'COMMUNITY_DETECTION', cn: '社区发现' },
      { key: 'RESULT_PUBLISH', cn: '发布结果' },
      { key: 'COMPLETED', cn: '完成' }
    ]),
    recommendation: STAGES_V3_COMMON.concat([
      { key: 'RECOMMENDATION', cn: '生成推荐' },
      { key: 'RESULT_PUBLISH', cn: '发布结果' },
      { key: 'COMPLETED', cn: '完成' }
    ])
  };

  // 未知任务类型回落到迭代二的阶段条，保持既有行为。
  function stagesFor(taskType) {
    return STAGES_V3[taskType] || STAGES;
  }


  const ACTION_CN = { fix: '修复', dedupe: '去重', isolate: '隔离', keep: '保留' };
  const SEV_CN = { high: '高', medium: '中', low: '低', info: '提示' };

  function harnessModeLabel(mode) {
    const m = String(mode || '').toUpperCase();
    if (m === 'PTC') return 'PTC 模式（PTC）';
    if (m === 'STANDARD') return '标准模式（STANDARD）';
    return mode || '—';
  }

  function $(sel, root) { return (root || document).querySelector(sel); }

  function num(v) {
    if (v === null || v === undefined || v === '') return '—';
    if (typeof v === 'number') {
      return Number.isInteger(v) ? v.toLocaleString('en-US') : v.toFixed(2);
    }
    return String(v);
  }

  function raw(v) { return (v === null || v === undefined) ? '—' : v; }

  // ---------- 分析结果格式化（成员C，依据成员B联调说明 §5） ----------
  // 数值格式化：不做任何推算，只改变呈现精度；缺失值仍显示 "—"
  function fixed(v, digits) {
    if (typeof v !== 'number' || !Number.isFinite(v)) return '—';
    return v.toFixed(digits === undefined ? 2 : digits);
  }

  function pct(v, digits) {
    if (typeof v !== 'number' || !Number.isFinite(v)) return '—';
    return (v * 100).toFixed(digits === undefined ? 1 : digits) + '%';
  }

  function intNum(v) {
    if (typeof v !== 'number' || !Number.isFinite(v)) return '—';
    return Math.round(v).toLocaleString('en-US');
  }

  // 标签中文化：聚类 assignments[].status（联调说明 §5 枚举）
  const ASSIGN_STATUS_CN = {
    SUCCESS: '正常归属',
    ASSIGNED_FROM_FITTED_CENTROIDS: '样本外投影（基于拟合质心）',
    INSUFFICIENT_HISTORY: '历史不足',
    NO_TRAIN_HISTORY: '训练期无记录',
    UNASSIGNED_BY_DENSITY: '密度噪声点'
  };

  // 分类评价指标中文化（键名来自真实分类信封 results[i].metrics）
  const CLASS_METRIC_CN = [
    ['threshold', '决策阈值', '验证期选定的正类判定阈值'],
    ['valid_roc_auc', '验证期 ROC-AUC', 'T1 < ts <= T2 上的 ROC-AUC'],
    ['valid_pr_auc', '验证期 PR-AUC', 'T1 < ts <= T2 上的 PR-AUC'],
    ['test_roc_auc', '测试期 ROC-AUC', 'ts > T2 上的 ROC-AUC（方案冻结后计算）'],
    ['test_pr_auc', '测试期 PR-AUC', 'ts > T2 上的 PR-AUC（方案冻结后计算）']
  ];

  // 聚类 metrics 里的标量键中文化（键名来自真实聚类信封 metrics）
  const CLUSTER_METRIC_CN = [
    ['silhouette_full', '全量轮廓系数', 4],
    ['davies_bouldin_full', '全量 Davies-Bouldin 指数', 4],
    ['sse_full', '全量簇内平方误差和 SSE', 2],
    ['k_selected', '选定簇数 k', 0],
    ['n_fit_users', '拟合用户数', 0],
    ['n_non_fit_reference', '非拟合参考用户数', 0],
    ['eps_used', 'DBSCAN eps', 4],
    ['eps_method', 'eps 选择方法', null],
    ['noise_ratio', '噪声点占比', 4]
  ];

  // 键值网格（用于指标；null 明确标"不适用"，绝不补 0）
  function kvGrid(items) {
    return `<div class="meta-grid">${items.map(([k, v, hint]) =>
      `<div class="meta-item"><div class="k">${esc(k)}</div>
       <div class="v">${esc(v === null || v === undefined || v === '' ? '不适用' : v)}</div>
       ${hint ? `<div class="k hint">${esc(hint)}</div>` : ''}</div>`
    ).join('')}</div>`;
  }

  function esc(s) {
    return String(s === null || s === undefined ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  // ---------- 状态区 ----------
  function status(resp, startedAt) {
    const badge = $('#statusBadge');
    badge.textContent = STATUS_CN[resp.status] || resp.status;
    badge.className = 'badge ' + (resp.status || 'PENDING');
    $('#statusMsg').textContent = resp.message || '';

    // 迭代四 Harness 与通用 PTC 任务使用 HARNESS_RUN 阶段条；
    // 旧任务标准模式仍按其原有阶段条显示。
    const useHarnessStages = resp.task_type === 'harness'
      || String(resp.mode || '').toUpperCase() === 'PTC'
      || (resp.mode && (resp.analysis_engine === 'iter4'
        || (!resp.analysis_engine && (resp.task_type === 'clustering'
          || resp.task_type === 'dimensionality_reduction'))));
    const stages = useHarnessStages ? STAGES_V3.harness : stagesFor(resp.task_type);
    const box = $('#stageBox');
    const cur = resp.stage;
    const curIdx = stages.findIndex(s => s.key === cur);
    box.innerHTML = stages.map((s, i) => {
      let cls = 'stage-chip';
      if (resp.status === 'SUCCESS') cls += ' done';
      else if (curIdx >= 0) {
        if (i < curIdx) cls += ' done';
        else if (i === curIdx) cls += ' active';
      }
      return `<span class="${cls}">${esc(s.cn)}</span>`;
    }).join('');

    // 任务元信息
    const meta = $('#metaGrid');
    const items = [
      ['任务 ID', raw(resp.task_id)],
      ['任务类型', raw(resp.task_type)],
      ['状态', STATUS_CN[resp.status] || raw(resp.status)],
      ['当前阶段', cur ? (stages.find(s => s.key === cur) || {}).cn || cur : '—']
    ];
    if (resp.mode) {
      items.splice(2, 0, ['执行模式', harnessModeLabel(resp.mode)]);
    }
    if (resp.graph_version) {
      items.push(['输入图谱版本', raw(resp.graph_version)]);
    }
    if (resp.queue_position !== undefined && resp.queue_position !== null) {
      items.push(['队列位置', raw(resp.queue_position)]);
    }
    // 运行中显示已用时长：这个页面的任务动辄几十秒到几分钟，
    // 没有计时时用户无法判断是"在算"还是"卡死"。
    if (resp.status === 'RUNNING' && startedAt) {
      const secs = Math.max(0, Math.round((Date.now() - startedAt) / 1000));
      items.push(['已运行', secs >= 60
        ? `${Math.floor(secs / 60)} 分 ${secs % 60} 秒`
        : `${secs} 秒`]);
    }
    meta.innerHTML = items.map(([k, v]) =>
      `<div class="meta-item"><div class="k">${esc(k)}</div><div class="v">${esc(v)}</div></div>`
    ).join('');

    // 失败原因必须原样展示（错误码 + 信息 + 阶段），不能只留一个红色状态徽标
    const errBox = $('#statusError');
    if (errBox) {
      const err = resp.error;
      if (resp.status === 'FAILED' && err) {
        errBox.classList.remove('hidden');
        errBox.innerHTML = '<b>' + esc(err.code || 'FAILED') + '</b>：'
          + esc(err.message || '任务执行失败')
          + (err.stage ? '<span class="sub">（阶段：' + esc(err.stage) + '）</span>' : '');
      } else {
        errBox.classList.add('hidden');
        errBox.innerHTML = '';
      }
    }
  }

  // ---------- 五维评分表 ----------
  function scores(result) {
    const before = result.before_score || {};
    const after = result.after_score || {};
    const change = result.score_change || {};
    const tbody = $('#scoreBody');

    tbody.innerHTML = DIMS.map(d => {
      const b = before[d.key];
      const a = after[d.key];
      let delta = change[d.key];
      if (delta === undefined || delta === null) {
        if (typeof b === 'number' && typeof a === 'number') delta = a - b;
        else delta = null;
      }
      let dcls = 'flat', dtext = '—';
      if (typeof delta === 'number') {
        dcls = delta > 0.0001 ? 'up' : (delta < -0.0001 ? 'down' : 'flat');
        dtext = (delta > 0 ? '+' : '') + delta.toFixed(4);
      }
      const barPct = typeof a === 'number' ? Math.max(0, Math.min(100, a)) : 0;
      return `<tr>
        <td><span class="dim-name">${d.en}</span><span class="cn">${d.cn}</span></td>
        <td>${num(b)}</td>
        <td>${num(a)}</td>
        <td class="delta ${dcls}">${esc(dtext)}</td>
        <td style="width:22%"><div class="bar-wrap"><div class="bar" style="width:${barPct}%"></div></div></td>
      </tr>`;
    }).join('');

    // 综合分（若接口提供）
    const overallRow = $('#overallRow');
    const ob = before.overall, oa = after.overall;
    if (typeof ob === 'number' || typeof oa === 'number') {
      const oc = (typeof ob === 'number' && typeof oa === 'number') ? oa - ob : null;
      let dcls = 'flat', dtext = '—';
      if (oc !== null) {
        dcls = oc > 0.0001 ? 'up' : (oc < -0.0001 ? 'down' : 'flat');
        dtext = (oc > 0 ? '+' : '') + oc.toFixed(4);
      }
      overallRow.classList.remove('hidden');
      $('#overallBody').innerHTML = `<tr class="overall-row">
        <td>综合分（加权）</td><td>${num(ob)}</td><td>${num(oa)}</td>
        <td class="delta ${dcls}">${esc(dtext)}</td><td></td></tr>`;
    } else {
      overallRow.classList.add('hidden');
    }

    // 方法/权重/时间边界
    const w = result.weights || (result.report && result.report.method && result.report.method.weights) || {};
    $('#methodNote').innerHTML = result.report && result.report.method && result.report.method.summary
      ? `<b>评价方法：</b>${esc(result.report.method.summary)}<br>
         <b>权重：</b>${DIMS.map(d => d.cn + ' ' + (w[d.key] !== undefined ? w[d.key] : '—')).join(' · ')}`
      : '';
  }

  // ---------- 元信息（版本 / T1T2） ----------
  function versions(result) {
    const items = [
      ['数据版本', raw(result.data_version)],
      ['规则版本', raw(result.rule_version)],
      ['Time T1（训练期截止）', raw(result.T1)],
      ['Time T2（验证期截止）', raw(result.T2)]
    ];
    if (result.split_rule) items.push(['切分规则', raw(result.split_rule)]);
    $('#versionGrid').innerHTML = items.map(([k, v]) =>
      `<div class="meta-item"><div class="k">${esc(k)}</div><div class="v">${esc(v)}</div></div>`
    ).join('');
  }

  // ---------- 清洗统计 ----------
  function statistics(result) {
    const s = result.statistics || {};
    const items = [
      ['原始数据量', s.before_count],
      ['清洗后数据量', s.after_count],
      ['修复', s.fixed_count],
      ['去重', s.deduplicated_count],
      ['隔离', s.isolated_count]
    ];
    if (s.conflict_key_count !== undefined) {
      items.push(['未解决冲突主键', s.conflict_key_count]);
    }
    $('#statGrid').innerHTML = items.map(([k, v]) =>
      `<div class="stat"><div class="k">${esc(k)}</div><div class="v">${esc(num(v))}</div></div>`
    ).join('');

    // 分表统计（若接口提供 per_table）
    const pt = s.per_table;
    const ptBox = $('#perTableBox');
    if (pt && typeof pt === 'object') {
      const rows = Object.keys(pt).map(tbl => {
        const r = pt[tbl] || {};
        return `<tr><td>${esc(tbl)}</td>
          <td>${esc(num(r.input))}</td>
          <td>${esc(num(r.after))}</td>
          <td>${esc(num(r.fixed))}</td>
          <td>${esc(num(r.deduped))}</td>
          <td>${esc(num(r.isolated))}</td></tr>`;
      }).join('');
      ptBox.classList.remove('hidden');
      $('#perTableBody').innerHTML = rows;
    } else {
      ptBox.classList.add('hidden');
    }
  }

  // ---------- 问题与处置 ----------
  function problems(result) {
    const list = result.problems || [];
    const box = $('#problemBox');
    if (!list.length) {
      box.innerHTML = '<p style="color:var(--muted);font-size:13px">本次结果未返回问题明细。</p>';
    } else {
      box.innerHTML = list.map(p => `
        <div class="problem">
          <div class="head">
            <span class="tag ${esc(p.action)}">${esc(ACTION_CN[p.action] || p.action)}</span>
            <span class="tag sev-${esc(p.severity)}">严重度 ${esc(SEV_CN[p.severity] || p.severity)}</span>
            <span>${esc(p.subject)}</span>
            <span style="color:var(--muted);font-weight:400">× ${esc(num(p.count))}</span>
          </div>
          <div class="reason">${esc(p.reason)}</div>
        </div>`).join('');
    }

    // 未解决问题（单独强调）
    const un = result.unresolved_problems || [];
    const unBox = $('#unresolvedBox');
    const unCount = $('#unresolvedCount');
    unCount.textContent = String(un.length);
    if (!un.length) {
      unBox.innerHTML = '<p style="color:var(--muted);font-size:13px">接口未返回未解决问题列表。</p>';
    } else {
      unBox.innerHTML = un.map(p => `
        <div class="problem" style="border-left-color:var(--warn)">
          <div class="head">
            <span class="tag ${esc(p.action)}">${esc(ACTION_CN[p.action] || p.action)}</span>
            <span>${esc(p.subject)}</span>
            <span style="color:var(--muted);font-weight:400">× ${esc(num(p.count))}</span>
          </div>
          <div class="reason">${esc(p.reason)}</div>
        </div>`).join('');
    }
  }

  // ---------- 评估报告 ----------
  function report(result) {
    const r = result.report || {};
    const box = $('#reportBox');

    let html = '';

    if (r.improvements && r.improvements.length) {
      html += '<h3>改善项（清洗前后变化）</h3><ul>';
      html += r.improvements.map(x =>
        `<li><span class="topic">${esc(x.dimension_cn || x.dimension)}</span>：${esc(x.description)}</li>`
      ).join('');
      html += '</ul>';
    }

    if (r.unresolved && r.unresolved.length) {
      html += '<h3>未解决问题</h3><ul>';
      html += r.unresolved.map(x =>
        `<li><span class="topic">${esc(x.subject)}</span>：${esc(x.disposition || x.reason || '')}</li>`
      ).join('');
      html += '</ul>';
    }

    if (r.limitations && r.limitations.length) {
      html += '<h3>评价局限（哪些情况无法验证）</h3><ul>';
      html += r.limitations.map(x =>
        `<li><span class="topic">${esc(x.topic)}</span>：${esc(x.detail || '')}</li>`
      ).join('');
      html += '</ul>';
    }

    box.innerHTML = html || '<p style="color:var(--muted);font-size:13px">接口未返回评估报告。</p>';
  }

  // ---------- 数据样例 ----------
  function sample(result) {
    // 样例来自 result.sample（若成员B/ A 提供）；否则明确标注不可得，绝不编造
    const box = $('#sampleBox');
    const s = result.sample || result.clean_sample;
    if (!s || (Array.isArray(s) && !s.length)) {
      box.innerHTML = '<p style="color:var(--muted);font-size:13px">本次接口未返回清洗后数据样例。清洗后数据可在 Hadoop 输出目录查看。</p>';
      return;
    }
    // 支持 [{table, columns, rows}]
    if (Array.isArray(s) && s.length && s[0].columns) {
      box.innerHTML = s.map(block => `
        <div style="margin-bottom:12px">
          <div style="font-size:12px;color:var(--muted);margin:6px 0">${esc(block.table || '')}</div>
          <table class="sample-table">
            <thead><tr>${block.columns.map(c => `<th>${esc(c)}</th>`).join('')}</tr></thead>
            <tbody>${(block.rows || []).map(r =>
              `<tr>${r.map(c => `<td class="mono">${esc(c)}</td>`).join('')}</tr>`).join('')}</tbody>
          </table>
        </div>`).join('');
      return;
    }
    box.innerHTML = '<p style="color:var(--muted);font-size:13px">样例数据格式未识别。</p>';
  }

  function display(value) {
    if (value === null || value === undefined || value === '') return '—';
    return typeof value === 'object' ? JSON.stringify(value) : String(value);
  }

    function analysis(result) {
      const meta = [
        ['任务类型', result.task_type],
        ['数据版本', result.data_version],
        ['画像版本', result.profile_version],
        ['T1（训练期截止）', result.T1],
        ['T2（验证期截止）', result.T2],
        ['任务状态', result.status]
      ];
      // 仅在接口给出时才展示的附加元信息（不编造）
      if (result.analysis_version) meta.push(['分析口径版本', result.analysis_version]);
      if (result.graph_version) meta.push(['图谱版本', result.graph_version]);
      if (result.projection_version) meta.push(['投影版本', result.projection_version]);
      if (result.requested_user_ids && result.requested_user_ids.length) {
        meta.push(['本次覆盖用户数', result.requested_user_ids.length]);
      }
      $('#analysisMeta').innerHTML = meta.map(([k, v]) =>
        `<div class="meta-item"><div class="k">${esc(k)}</div><div class="v">${esc(display(v))}</div></div>`
      ).join('');

      const entries = normalizeEntries(result);
      if (!entries.length) {
        $('#analysisResults').innerHTML =
          '<p class="sub">任务没有返回已完成的算法结果；请检查任务状态和失败原因。</p>';
        $('#analysisSample').innerHTML = '';
        $('#analysisReport').innerHTML = '';
        return;
      }
      $('#analysisResults').innerHTML = entries.map((entry, index) =>
        analysisEntry(entry, index, result.task_type, result)
      ).join('') + (result.task_type === 'link_analysis'
        ? renderLinkComparison(entries)
        : (result.task_type === 'graph_mining'
          ? renderGraphMiningComparison(entries)
          : (result.task_type === 'recommendation'
            ? renderRecommendationComparison(entries) : '')));

      // 结果获取（需求第 8 项）：样例 + 报告 + 图表说明
      $('#analysisSample').innerHTML = analysisSample(result, entries);
      $('#analysisReport').innerHTML = analysisReport(result, entries);
    }

    // 兼容两种真实信封层级：
    //   ① 任务级：results[] 为算法信封，信封内 predictions 为预测列表
    //      （聚类/降维任务级信封、成员B联调说明 §5）
    //   ② 算法级：results[] 本身就是预测列表，算法字段在顶层
    //      （docs/迭代二/交付/分类结果样例.json）
    // 判断依据是结构本身，不做字段名猜测；两种情况都不改数值。
    function normalizeEntries(result) {
      const list = Array.isArray(result.results) ? result.results : [];
      if (!list.length) return [];
      const looksPrediction = p => p && typeof p === 'object' &&
        ('predicted_class' in p || 'positive_probability' in p || 'decision_score' in p);
      const isAlgorithmLevel = list.every(looksPrediction);
      if (isAlgorithmLevel) {
        const envelope = {};
        Object.keys(result).forEach(k => { if (k !== 'results') envelope[k] = result[k]; });
        envelope.results = null;           // 占位，下面重建
        envelope.predictions = list;       // 预测列表挂在信封上
        // 用第一个预测补齐算法级字段（多为同名同值字段）
        const p0 = list[0];
        ['algorithm_name', 'algorithm', 'algorithm_tool', 'model_version',
         'result_version', 'parameters', 'limitations', 'created_at'].forEach(k => {
          if (envelope[k] === undefined && p0[k] !== undefined) envelope[k] = p0[k];
        });
        envelope.results = list;
        return [envelope];
      }
      return list;
    }

    // 预测列表：兼容 predictions（任务级信封）与 results（算法级信封）
    function predictionsOf(entry) {
      if (Array.isArray(entry.predictions)) return entry.predictions;
      if (Array.isArray(entry.results)) return entry.results;
      return [];
    }

  // 数据切分方式（需求第 6 项；口径原文依据《迭代二数据与实验规范 §二》）
  function splitBanner(entry, task) {
    const split = entry.split_version || task.split_version || 'split-v1';
    const feat = entry.feature_version || task.feature_version || 'profile-v1';
    const data = entry.data_version || task.data_version;
    const rule = entry.cleaning_rule_version || task.cleaning_rule_version;
    const t1 = entry.T1 !== undefined ? entry.T1 : task.T1;
    const t2 = entry.T2 !== undefined ? entry.T2 : task.T2;
    // 分类/降维信封里的 T1/T2 是 epoch，任务级是日期字符串；两者都如实展示
    const t1Text = typeof t1 === 'number' ? `${t1}（epoch 秒）` : (t1 || '—');
    const t2Text = typeof t2 === 'number' ? `${t2}（epoch 秒）` : (t2 || '—');
    const items = [
      ['数据切分版本', split],
      ['训练集', `Timestamp <= T1（T1 = ${t1Text}）`],
      ['验证集', `T1 < Timestamp <= T2（T2 = ${t2Text}）`],
      ['测试集', 'Timestamp > T2'],
      ['特征/画像版本', feat]
    ];
    if (rule) items.push(['清洗规则版本', rule]);
    items.push(['数据版本', data]);
    return `<div class="split-banner">
      <div class="split-title">数据切分方式（口径：训练期拟合 / 验证期选参 / 测试期最终评价）</div>
      <div class="meta-grid">${items.map(([k, v]) =>
        `<div class="meta-item"><div class="k">${esc(k)}</div><div class="v">${esc(display(v))}</div></div>`
      ).join('')}</div></div>`;
  }

    function analysisEntry(entry, index, taskType, task) {
    // 标题优先级：algorithm_name → algorithm → algorithm_tool（工具名放最后，避免只显示内部名）
    const title = entry.algorithm_name || entry.algorithm || entry.algorithm_tool
      || `算法 ${index + 1}`;
    let html = `<article class="analysis-entry">
      <h3>${esc(title)}</h3>
      <div class="meta-grid analysis-entry-meta">
        <div class="meta-item"><div class="k">算法</div><div class="v">${esc(display(entry.algorithm))}</div></div>
        <div class="meta-item"><div class="k">算法工具</div><div class="v">${esc(display(entry.algorithm_tool))}</div></div>
        ${entry.algorithm_version ? `<div class="meta-item"><div class="k">算法版本</div><div class="v">${esc(display(entry.algorithm_version))}</div></div>` : ''}
        <div class="meta-item"><div class="k">模型版本</div><div class="v">${esc(display(entry.model_version))}</div></div>
        <div class="meta-item"><div class="k">结果版本</div><div class="v">${esc(display(entry.result_version))}</div></div>
        <div class="meta-item"><div class="k">算法参数</div><div class="v">${esc(display(entry.parameters))}</div></div>
      </div>`;
    if (taskType === 'link_analysis') {
      // 链接分析没有"用户画像"输入，不用画像/特征切分横幅：
      // 训练期口径由图谱来源区（train_only / T1）说明，避免误导成画像版本
      html += renderLinkAnalysis(entry);
      html += renderLimitations(entry.limitations);
      html += '</article>';
      return html;
    }

    if (taskType === 'graph_mining') {
      // 图挖掘输入是图谱/投影，与用户画像无关：不显示画像/特征切分横幅
      html += renderGraphMining(entry);
      html += renderLimitations(entry.limitations);
      html += '</article>';
      return html;
    }

    html += splitBanner(entry, task || {});

    if (taskType === 'recommendation') {
      // 推荐输入是用户画像 + 图谱，没有"聚类/降维"那类矩阵结果
      html += renderRecommendation(entry);
    } else if (taskType === 'dimensionality_reduction') {
      html += renderDimensionalityReduction(entry);
    } else if (taskType === 'clustering') {
      html += renderClustering(entry);
    } else if (taskType === 'classification') {
      html += renderClassification(entry);
    }
    html += renderLimitations(entry.limitations);
    html += '</article>';
    return html;
  }

  function renderDimensionalityReduction(entry) {
    const info = entry.information_retention || {};
    const usage = entry.resource_usage || {};
    const retention = [
      ['指标', info.metric],
      ['信息保留值', info.top2_cumulative !== undefined
        ? info.top2_cumulative : info.knn_agreement],
      ['指标定义', info.definition],
      ['原始维数', entry.original_dimensions],
      ['降维维数', entry.reduced_dimensions],
      ['运行时间 (ms)', usage.elapsed_ms],
      ['峰值 Python 分配 (bytes)', usage.peak_alloc_bytes],
      ['内存测量方法', usage.memory_method]
    ];
    let html = `<h4>降维与资源指标</h4><div class="meta-grid">${retention.map(([k, v]) =>
      `<div class="meta-item"><div class="k">${esc(k)}</div><div class="v">${esc(display(v))}</div></div>`
    ).join('')}</div>`;
        html += renderScatter(entry);
    html += renderLoadings(entry.axis_meaning);
    html += renderClusteringComparison(entry.clustering_comparison);
    return html;
  }

  // 主成分载荷表：PCA 轴含义的唯一可解释依据（数据规范 §五.6）
  function renderLoadings(axisMeaning) {
    const loadings = axisMeaning && Array.isArray(axisMeaning.loadings)
      ? axisMeaning.loadings : [];
    if (!loadings.length) return '';
    return `<h4>主成分载荷（轴含义依据）
      <span class="sub">（主成分是原始特征的线性组合，"意义"只能由载荷解释，不能靠图形猜测）</span></h4>
      <div class="loading-grid">${loadings.map(pc => `
        <div class="loading-card">
          <div class="loading-head"><b>${esc(display(pc.component))}</b>
            <span class="sub">解释方差比 ${esc(pct(pc.explained_variance_ratio, 2))}</span></div>
          <table class="score metric-table"><thead><tr><th>特征</th><th>载荷</th></tr></thead>
          <tbody>${(pc.top_features || []).map(f => `<tr>
            <td class="mono">${esc(display(f.feature))}</td>
            <td class="mono ${f.loading < 0 ? 'delta down' : ''}">${esc(fixed(f.loading, 4))}</td>
          </tr>`).join('')}</tbody></table>
        </div>`).join('')}</div>`;
  }

  function renderScatter(entry) {
    const coords = (entry.coordinates || []).filter(c =>
      typeof c.x === 'number' && Number.isFinite(c.x) &&
      typeof c.y === 'number' && Number.isFinite(c.y));
    if (!coords.length) {
      return '<h4>二维坐标</h4><p class="sub">当前没有可绘制的有效坐标。</p>';
    }
    const width = 620, height = 340, pad = 36;
    const xs = coords.map(c => c.x), ys = coords.map(c => c.y);
    const minX = Math.min(...xs), maxX = Math.max(...xs);
    const minY = Math.min(...ys), maxY = Math.max(...ys);
    const xScale = x => pad + (maxX === minX ? 0.5 : (x - minX) / (maxX - minX))
      * (width - 2 * pad);
    const yScale = y => height - pad - (maxY === minY ? 0.5 : (y - minY) / (maxY - minY))
      * (height - 2 * pad);
    const points = coords.map(c => {
      const fit = c.is_fit_user !== false;
      const color = fit ? '#38bdf8' : '#fbbf24';
      return `<circle cx="${xScale(c.x).toFixed(2)}" cy="${yScale(c.y).toFixed(2)}"
        r="4.5" fill="${color}"><title>${esc(`用户 ${c.user_id} · ${c.status}`)}</title></circle>`;
    }).join('');
    const axis = entry.axis_meaning || {};
    return `<h4>二维坐标可视化</h4>
      <div class="scatter-legend"><span><i class="fit-dot"></i>拟合用户</span>
      <span><i class="projected-dot"></i>样本外投影</span>
      <span>有效坐标 ${coords.length} / ${esc(display((entry.coordinates || []).length))}</span></div>
      <svg class="scatter-plot" viewBox="0 0 ${width} ${height}" role="img"
        aria-label="${esc(`${axis.x || 'x'} / ${axis.y || 'y'} 降维散点图`)}">
        <line x1="${pad}" y1="${height - pad}" x2="${width - pad}" y2="${height - pad}" />
        <line x1="${pad}" y1="${pad}" x2="${pad}" y2="${height - pad}" />
        ${points}
        <text x="${width / 2}" y="${height - 6}">${esc(axis.x || 'x')}</text>
        <text x="8" y="${height / 2}" transform="rotate(-90 8 ${height / 2})">${esc(axis.y || 'y')}</text>
      </svg>`;
  }

  function renderClusteringComparison(comparison) {
    if (!comparison || typeof comparison !== 'object') {
      return '<h4>降维前后聚类对照</h4><p class="sub">接口未返回聚类对照结果。</p>';
    }
    return `<h4>降维前后聚类对照</h4>${Object.entries(comparison).map(([name, c]) => {
      const before = c.before || {};
      const after = c.after || {};
      const metricNames = new Set([...Object.keys(before.metrics || {}),
                                    ...Object.keys(after.metrics || {})]);
      if (!metricNames.size) {
        for (const k of ['silhouette', 'davies_bouldin', 'sse', 'n_clusters', 'noise_ratio']) {
          if (before[k] !== undefined || after[k] !== undefined) metricNames.add(k);
        }
      }
      const rows = [...metricNames].map(k => `<tr><td>${esc(k)}</td>
        <td>${esc(display((before.metrics || before)[k]))}</td>
        <td>${esc(display((after.metrics || after)[k]))}</td></tr>`).join('');
      return `<div class="comparison-block"><b>${esc(c.algorithm || name)}</b>
        <span class="sub">参数：${esc(display(c.parameters))}</span>
        <table class="score"><thead><tr><th>指标</th><th>降维前</th><th>降维后</th></tr></thead>
        <tbody>${rows || '<tr><td colspan="3">无可用指标</td></tr>'}</tbody></table>
        <p class="sub">${esc(display(c.comparability_note))}</p></div>`;
    }).join('')}`;
  }

    function renderClassification(entry) {
      const predictions = predictionsOf(entry);
      const target = entry.target || {};

    // 每条预测只渲染自己的 metrics / limitations（不再回落到 entry.metrics 的原始 JSON）
    const cards = predictions.map((p, i) => {
      const user = p.user_id !== undefined ? p.user_id : target.user_id;
      const movie = p.movie_id !== undefined ? p.movie_id : target.movie_id;
      const m = p.metrics || {};
      const metricRows = CLASS_METRIC_CN.map(([key, cn, hint]) => {
        const v = m[key];
        return `<tr><td>${esc(cn)}</td>
          <td class="mono">${esc(v === null || v === undefined ? '不适用' : v)}</td>
          <td class="sub">${esc(hint)}</td></tr>`;
      }).join('');
      // 记录 metrics 里未登记的新键，如实展示，避免静默丢弃
      const extra = Object.keys(m).filter(k => !CLASS_METRIC_CN.some(([kk]) => kk === k));
      const extraRows = extra.map(k => `<tr><td>${esc(k)}</td>
        <td class="mono">${esc(display(m[k]))}</td><td class="sub">接口附加指标</td></tr>`).join('');

      const prob = p.positive_probability;
      return `<div class="pred-card">
        <div class="pred-head">
          <b>${esc(p.algorithm || entry.algorithm_name || entry.algorithm || `预测 ${i + 1}`)}</b>
          <span class="tag keep">${esc(p.predicted_class === undefined ? '—' : p.predicted_class)}</span>
          <span class="sub">目标用户 ${esc(display(user))} · 电影 ${esc(display(movie))}</span>
        </div>
        <div class="meta-grid">
          <div class="meta-item"><div class="k">正类概率（未校准）</div>
            <div class="v">${esc(display(prob))}</div></div>
          <div class="meta-item"><div class="k">决策分数</div>
            <div class="v">${esc(display(p.decision_score))}</div></div>
          <div class="meta-item"><div class="k">决策阈值</div>
            <div class="v">${esc(display(m.threshold))}</div></div>
          <div class="meta-item"><div class="k">模型版本</div>
            <div class="v">${esc(display(p.model_version || entry.model_version))}</div></div>
        </div>
        ${typeof prob === 'number'
          ? '<p class="sub warn-line">注意：该概率未经校准，不能当作真实概率直接展示；仅用于同一模型内的相对比较。</p>'
          : ''}
        <h4>评价指标</h4>
        <table class="score metric-table"><thead><tr>
          <th>指标</th><th>值</th><th>说明</th></tr></thead>
          <tbody>${metricRows}${extraRows}</tbody></table>
        ${Array.isArray(p.limitations) && p.limitations.length
          ? `<h4>本预测适用限制</h4><ul class="lim-list">${
              p.limitations.map(x => `<li>${esc(display(x))}</li>`).join('')}</ul>`
          : ''}
        ${p.features_used ? `<details class="fold"><summary>预测使用的特征（如实透传）</summary>
          <pre class="fold-pre">${esc(JSON.stringify(p.features_used, null, 2))}</pre></details>` : ''}
      </div>`;
    }).join('');

    return `<h4>分类预测</h4>${cards || '<p class="sub">接口未返回预测结果。</p>'}`;
  }

    function renderClustering(entry) {
    let html = '<h4>聚类指标</h4>' + renderClusterMetrics(entry.metrics);
    html += renderAssignments(entry.assignments || []);
    html += renderClusterSummaries(entry.cluster_summaries || []);
    return html;
  }

  // 聚类指标：标量键中文化 + null 明确"不适用" + k 选择表折叠展示
  function renderClusterMetrics(metrics) {
    const m = metrics || {};
    if (!Object.keys(m).length) return '<p class="sub">接口未返回聚类指标。</p>';

    const known = new Set();
    const items = [];
    CLUSTER_METRIC_CN.forEach(([key, cn, digits]) => {
      if (m[key] === undefined) return;
      known.add(key);
      let v;
      if (typeof m[key] === 'number' && digits !== null) {
        v = digits === 0 ? String(m[key]) : fixed(m[key], digits);
      } else {
        v = display(m[key]);
      }
      // 指标为 null → 不适用（联调说明 §5 渲染红线：不能补 0）
      items.push([cn, m[key] === null ? null : v]);
    });
        Object.keys(m).forEach(key => {
      if (known.has(key)) return;
      const v = m[key];
      // k_selection_rule 已在候选 k 表标题里完整展示，这里不再重复
      if (key === 'k_selection_rule') return;
      if (v === null || typeof v !== 'object') {
        items.push([key, v === null ? null : display(v)]);
      }
    });

    let html = kvGrid(items);

    // 各簇全量轮廓系数（对象形式，单独小表）
    if (m.silhouette_per_cluster_full && typeof m.silhouette_per_cluster_full === 'object') {
      html += `<div class="sub" style="margin-top:10px">各群体全量轮廓系数（负数表示该簇内样本更接近其他簇）</div>
        <table class="score metric-table"><thead><tr><th>群体</th><th>轮廓系数</th></tr></thead>
        <tbody>${Object.entries(m.silhouette_per_cluster_full).map(([k, v]) =>
          `<tr><td>群体 ${esc(k)}</td><td class="mono">${esc(fixed(v, 4))}</td></tr>`
        ).join('')}</tbody></table>`;
    }

    // 候选 k 选择表
    if (Array.isArray(m.k_selection_table) && m.k_selection_table.length) {
            html += `<details class="fold"><summary>候选 k 的实测指标（k 选择依据）
        ${m.k_selection_rule ? `<span class="sub">：${esc(m.k_selection_rule)}</span>` : ''}</summary>
        <table class="score metric-table"><thead><tr>
          <th>k</th><th>抽样轮廓系数</th><th>DBI</th><th>SSE</th><th>迭代</th><th>收敛</th>
        </tr></thead><tbody>${m.k_selection_table.map(r => `<tr>
          <td>${esc(display(r.k))}</td>
          <td class="mono">${esc(fixed(r.silhouette_sampled, 4))}</td>
          <td class="mono">${esc(fixed(r.davies_bouldin, 4))}</td>
          <td class="mono">${esc(fixed(r.sse, 2))}</td>
          <td class="mono">${esc(display(r.iterations))}</td>
          <td>${r.converged === true ? '是' : (r.converged === false ? '否' : '—')}</td>
        </tr>`).join('')}</tbody></table></details>`;
    }

    // 指标定义（联调说明 §5 要求：每个指标带 definition）
    if (m.definition && typeof m.definition === 'object') {
      html += `<details class="fold"><summary>指标定义与适用条件</summary><ul class="lim-list">${
        Object.entries(m.definition).map(([k, v]) =>
          `<li><b>${esc(k)}</b>：${esc(display(v))}</li>`).join('')}</ul></details>`;
    }
    return html;
  }

  // 用户群体归属：按 status 判定，未归属用户单列
  function renderAssignments(assignments) {
    const assigned = [];
    const unassigned = [];
    assignments.forEach(a => {
      const status = a.status || '';
      const isUnassigned = a.cluster_id === null || a.cluster_id === undefined ||
        (status && status !== 'SUCCESS' && status !== 'ASSIGNED_FROM_FITTED_CENTROIDS') ||
        a.is_noise === true || status === 'UNASSIGNED_BY_DENSITY';
      (isUnassigned ? unassigned : assigned).push(a);
    });

    const rows = assigned.map(a => `<tr>
      <td>${esc(display(a.user_id))}</td>
      <td>${esc(display(a.cluster_id))}</td>
      <td>${esc(display(ASSIGN_STATUS_CN[a.status] || a.status))}</td>
      <td class="mono">${esc(fixed(a.distance_to_centroid, 4))}</td>
      <td>${a.reliability_low === true ? '<span class="tag sev-medium">可靠性低</span>' : ''}</td>
    </tr>`).join('');

    const unRows = unassigned.map(a => `<tr>
      <td>${esc(display(a.user_id))}</td>
      <td>${esc(display(ASSIGN_STATUS_CN[a.status] || a.status))}</td>
      <td>${a.reliability_low === true ? '<span class="tag sev-medium">可靠性低</span>' : ''}</td>
      <td class="sub">${esc(display(a.note))}</td>
    </tr>`).join('');

    const assignedIds = new Set(assigned.map(a => a.user_id));
    const noiseCount = unassigned.filter(a => a.status === 'UNASSIGNED_BY_DENSITY' ||
      a.is_noise === true).length;

    let html = `<h4>用户群体归属
      <span class="sub">（已归属 ${assigned.length} 人${unassigned.length ? ` · 未归属 ${unassigned.length} 人` : ''}${noiseCount ? ` · 其中噪声点 ${noiseCount}` : ''}）</span></h4>`;
    html += `<div class="table-scroll"><table class="score"><thead><tr>
      <th>用户</th><th>群体</th><th>归属状态</th><th>到质心距离</th><th>标记</th>
      </tr></thead><tbody>${rows || `<tr><td colspan="5">接口未返回已归属用户</td></tr>`}</tbody></table></div>`;

    if (unassigned.length) {
      html += `<h4 class="warn-line">未归属用户（历史不足 / 无训练记录 / 噪声点，不计入任何群体结论）</h4>
        <div class="table-scroll"><table class="score"><thead><tr>
        <th>用户</th><th>未归属原因</th><th>标记</th><th>说明（原文）</th>
        </tr></thead><tbody>${unRows}</tbody></table></div>`;
    } else if (!assignedIds.size) {
      html += '<p class="sub">接口未返回用户归属。</p>';
    }
    return html;
  }

  // 群体摘要：用真实统计字段拼装 + 代表性作品 + 口径原文
  function renderClusterSummaries(summaries) {
    if (!summaries.length) {
      return '<h4>群体摘要</h4><p class="sub">接口未返回群体摘要。</p>';
    }
    const cards = summaries.map(c => {
      const size = c.size !== undefined ? c.size : c.n_users;
      const stats = [
        ['平均评分', fixed(c.avg_rating_mean)],
        ['人均评分数', fixed(c.n_ratings_mean, 1)],
        ['高分占比', pct(c.high_share_mean)],
        ['活跃跨度（天）', fixed(c.active_span_days_mean, 1)]
      ];
      const genres = Array.isArray(c.top_genre_shares) && c.top_genre_shares.length
        ? `<div class="chips">${c.top_genre_shares.map(g =>
            `<span class="chip">${esc(g.genre)} ${esc(pct(g.v))}</span>`).join('')}</div>`
        : '<span class="sub">接口未返回类型占比</span>';
            const movies = Array.isArray(c.representative_movies) && c.representative_movies.length
        ? `<ul class="rep-list">${c.representative_movies.map(mv => {
            // 真实数据里 title 已含年份（如 "... (1977)"），避免重复追加
            const title = String(mv.title === undefined || mv.title === null ? '—' : mv.title);
            const hasYear = mv.year !== undefined && mv.year !== null &&
              title.includes(String(mv.year));
            return `<li>${esc(title)}${mv.year && !hasYear ? `（${esc(mv.year)}）` : ''}
             ${mv.high_raters_in_cluster !== undefined
               ? `：群内评分≥4 者 ${esc(intNum(mv.high_raters_in_cluster))} 人` : ''}</li>`;
          }).join('')}</ul>`
        : '<span class="sub">接口未返回代表性作品</span>';

      return `<div class="cluster-card">
        <div class="cluster-head"><b>群体 ${esc(display(c.cluster_id))}</b>
          <span class="sub">${esc(intNum(size))} 人</span></div>
        <div class="stat-grid cluster-stats">${stats.map(([k, v]) =>
          `<div class="stat"><div class="k">${esc(k)}</div><div class="v small">${esc(v)}</div></div>`
        ).join('')}</div>
        <div class="cluster-sub">主要类型 Top${Array.isArray(c.top_genre_shares) ? c.top_genre_shares.length : 0}</div>
        ${genres}
        <div class="cluster-sub">代表性作品（按群内评分≥4 人数排序）</div>
        ${movies}
        ${c.summary_basis ? `<div class="basis">口径（原文）：${esc(c.summary_basis)}</div>` : ''}
      </div>`;
    }).join('');

    return `<h4>群体摘要（群体解释）</h4><div class="cluster-cards">${cards}</div>
      <p class="sub">说明：以上为群体内真实统计，属"观测到的群体偏好"，不推断用户动机；
      不同算法的簇号互不相通，不能按编号对齐或比较大小。</p>`;
  }

  // ---------- 链接分析（成员C，依据迭代三接口规范 §6） ----------
  // 展示原则：
  //   1. 排名、分数、指标、开销全部原样来自接口，不重算、不补零；
  //   2. 分数语义由接口的 score_semantics 给出，页面不自行解释成"质量/偏好"；
  //   3. 两种算法的分数不跨算法比较大小（归一化口径不同），只做排名与指标对照。
  const LINK_ALGORITHM_CN = {
    pagerank: 'PageRank（全局结构重要性）',
    random_walk: 'Random Walk with Restart（目标个性化随机游走）'
  };

  const LINK_METRIC_CN = [
    ['n_nodes', '参与计算的电影节点数'],
    ['n_edges', '投影边数（无向，按对计一次）'],
    ['coverage', '分数非零节点占比'],
    ['iterations', '幂迭代次数'],
    ['converged', '是否收敛'],
    ['l1_residual', '收敛残差（L1）'],
    ['top_k_mass', 'Top-k 分数质量占比'],
    ['score_entropy_normalized', '分数分布归一化熵'],
    ['spearman_vs_weighted_degree', '与加权度中心性的 Spearman 秩相关']
  ];

  function linkAlgorithmLabel(name) {
    return LINK_ALGORITHM_CN[name] || name || '—';
  }

  // 图谱状态卡：GET /api/graph/status
  // 未就绪时如实显示失败校验项，并说明"三类入口已禁用"，不显示任何占位数值。
  function graphStatus(payload) {
    const box = $('#graphStatusBox');
    if (!box) return;
    const p = payload || {};
    const g = p.graph || {};
    const ok = p.status === 'SUCCESS';
    const ents = g.entity_counts || {};
    const rels = g.relationship_counts || {};
    const checks = (g.validation && Array.isArray(g.validation.checks))
      ? g.validation.checks : [];
    const passed = checks.filter(c => c.passed === true).length;
    const entityText = [
      ['电影', ents.movie], ['用户', ents.user], ['类型', ents.genre]
    ].filter(([, v]) => v !== undefined && v !== null)
      .map(([k, v]) => `${k} ${intNum(v)}`).join(' / ') || '—';
    const relText = [
      ['RATED', rels.rated || rels.has_rated || rels.RATED],
      ['HAS_GENRE', rels.has_genre || rels.HAS_GENRE]
    ].filter(([, v]) => v !== undefined && v !== null)
      .map(([k, v]) => `${k} ${intNum(v)}`).join(' / ') || '—';

    const provCheck = checks.find(function(c) { return (c.check || '') === 'provenance'; });
    const provExpected = (provCheck && provCheck.details && provCheck.details.expected) || {};
    const datasetVersion = g.data_version || g.dataset_version
      || provExpected.dataset_version;
    const cov = g.coverage || {};
    const items = [
      ['图谱版本', p.graph_version || g.graph_version],
      ['数据版本', datasetVersion],
      ['schema 版本', p.schema_version || g.schema_version],
      ['登记图谱版本', p.registered_graph_version],
      ['T1（训练截止）', g.T1 || g.train_cutoff],
      ['T2（验证截止）', g.T2],
      ['实体数', entityText],
      ['关系数', relText],
      ['异常条目数', intNum(g.anomaly_count)],
      ['用户覆盖率', pct(cov.user_coverage_of_users_dat, 2)],
      ['有训练评分电影', pct(cov.movie_with_train_rating_ratio, 2)],
      ['有类型电影', pct(cov.movie_with_genre_ratio, 2)],
      ['画像可用用户', pct(cov.profile_ok_user_ratio, 2)],
      ['交互密度', fixed(cov.interaction_density, 6)],
      ['无训练评分电影', intNum(cov.n_movies_without_train_rating)],
      ['无画像历史用户', intNum(cov.users_without_profile_history)],
      ['校验状态', checks.length ? passed + '/' + checks.length + ' 项通过' : '—'],
      ['检查时间', p.checked_at]
    ].filter(function(pair) {
      return pair[1] !== undefined && pair[1] !== null && pair[1] !== ''
        && pair[1] !== '—';
    });

    let html = `<div class="gs-card ${ok ? 'ok' : 'bad'}">
      <div class="gs-head">
        <span class="gs-badge ${ok ? 'ok' : 'bad'}">${ok ? '图谱就绪' : '图谱未就绪'}</span>
        <span class="gs-title">知识图谱状态${g.dev_fixture || p.dev_fixture ? ' · 开发用小图' : ''}</span>
      </div>`;
    html += `<div class="meta-grid">${items.map(([k, v]) =>
      `<div class="meta-item"><div class="k">${esc(k)}</div><div class="v">${esc(display(v))}</div></div>`
    ).join('')}</div>`;

    if (!ok) {
      const err = p.error || {};
      html += `<div class="gs-error">
        <b>${esc(err.code || 'GRAPH_NOT_READY')}</b>：${esc(err.message || '图谱尚未通过校验')}
        ${err.stage ? `<span class="sub">（阶段：${esc(err.stage)}）</span>` : ''}
        <div class="sub" style="margin-top:6px">推荐、图挖掘、链接分析三类入口已禁用；请先完成图谱构建与校验，本页不显示任何替代数据。</div>
      </div>`;
    }

    if (checks.length) {
      const checkItems = checks.map(function(c) {
        const title = c.title || c.name || c.check || '检查项';
        const summary = c.summary || (typeof c.detail === 'string' ? c.detail : '');
        return '<li class="' + (c.passed ? 'pass' : 'fail') + '">' + esc(title)
          + '：' + (c.passed ? '通过' : '未通过')
          + (summary ? ' <span class="sub">' + esc(display(summary)) + '</span>' : '')
          + '</li>';
      }).join('');
      html += '<details class="gs-checks"><summary>校验项（' + passed + '/' + checks.length
        + '）</summary><ul>' + checkItems + '</ul></details>';
    }
    html += '</div>';
    box.innerHTML = html;
  }

  // 单条排名行：证据列只放接口给出的关系（共同高分用户数），不回算
  function linkEvidenceText(r) {
    const ev = r.evidence || {};
    if (ev.is_seed === true) return '种子节点';
    const rels = Array.isArray(ev.relations) ? ev.relations : [];
    const parts = [];
    if (ev.adjacent_to_seed === true) parts.push('与种子直接相邻');
    if (rels.length) {
      const top = rels.slice(0, 2).map(x =>
        `${display(x.target)}（${intNum(x.shared_users)} 人）`).join('、');
      parts.push(`强连接：${top}`);
    }
    return parts.length ? parts.join('；') : '无直接连接（间接关联）';
  }

  function renderLinkRanking(entry) {
    const rows = entry.ranking || [];
    if (!rows.length) return '<p class="sub">接口未返回排名结果。</p>';
    const shown = rows.length;
    return `<h4>节点排序（Top ${intNum(shown)}）<span class="sub">（分数 = 随机游走停留概率质量；仅反映图结构位置）</span></h4>
      <div class="table-scroll"><table class="sample-table link-table">
        <thead><tr><th>排名</th><th>电影 ID</th><th>标题</th><th>类型</th>
          <th>分数</th><th>结构证据</th></tr></thead>
        <tbody>${rows.map(r => `<tr>
          <td class="mono">${esc(intNum(r.rank))}</td>
          <td class="mono">${esc(display(r.node_id))}</td>
          <td>${esc(display(r.title))}</td>
          <td class="sub">${esc((r.genres || []).join(' / ') || '—')}</td>
          <td class="mono">${esc(fixed(r.score, 6))}</td>
          <td class="sub">${esc(linkEvidenceText(r))}</td>
        </tr>`).join('')}</tbody>
      </table></div>`;
  }

  function renderLinkMetrics(entry) {
    const m = entry.metrics || {};
    const items = LINK_METRIC_CN
      .filter(([k]) => m[k] !== undefined && m[k] !== null)
      .map(([k, cn]) => [cn, k === 'coverage' || k === 'top_k_mass' || k === 'score_entropy_normalized'
        ? pct(m[k], 2) : (k === 'converged' ? (m[k] ? '是' : '否') : m[k])]);
    const usage = entry.resource_usage || {};
    if (usage.elapsed_ms !== undefined) items.push(['运行时间 (ms)', intNum(usage.elapsed_ms)]);
    if (usage.peak_memory_kb !== undefined) {
      items.push(['峰值内存 (KB)', fixed(usage.peak_memory_kb, 1)]);
    }
    if (usage.measurement) items.push(['内存测量方法', usage.measurement]);
    return `<h4>评价指标与资源开销</h4><div class="meta-grid">${items.map(([k, v]) =>
      `<div class="meta-item"><div class="k">${esc(k)}</div><div class="v">${esc(display(v))}</div></div>`
    ).join('')}</div>`;
  }

  // 分数语义：逐字展示接口的 score_semantics，页面不另写"质量/偏好"类措辞
  function renderLinkSemantics(entry) {
    if (!entry.score_semantics) return '';
    return `<div class="semantics-box"><b>分数怎么读：</b>${esc(display(entry.score_semantics))}</div>`;
  }

  function renderLinkGraphInfo(entry) {
    const src = entry.graph_source || {};
    const spec = entry.projection_spec || {};
    const ps = entry.projection_stats || {};
    const items = [
      ['图谱版本', entry.graph_version],
      ['投影版本', entry.projection_version],
      ['投影方式', spec.kind || spec.node_type],
      ['共同评分用户下限', spec.min_shared_users],
      ['高分阈值', spec.min_rating],
      ['边权含义', spec.weight],
      ['边语义', spec.edge_semantics],
      ['时间窗口', spec.time_window],
      ['投影节点数', ps.n_nodes || ps.nodes],
      ['投影边数', ps.n_edges || ps.edges],
      ['孤立节点数', ps.isolated_count]
    ].filter(([, v]) => v !== undefined && v !== null && v !== '');
    let html = `<h4>图谱与投影来源</h4><div class="meta-grid">${items.map(([k, v]) =>
      `<div class="meta-item"><div class="k">${esc(k)}</div><div class="v">${esc(display(v))}</div></div>`
    ).join('')}</div>`;
    if (src.type) {
      // 只显示来源类型与文件名，不回显服务器绝对路径
      const base = src.path ? String(src.path).split(/[\\/]/).pop() : '';
      html += `<p class="sub">数据来源：${esc(src.type)}${base ? ` · ${esc(base)}` : ''}` +
        `${entry.train_only ? ' · 仅使用训练期（Timestamp ≤ T1）关系' : ''}</p>`;
    }
    return html;
  }

  // 目标：电影 / 用户 / 主题（主题即 Topic-Sensitive 形式）
  // 兼容两种真实形状：任务级 target={target_movie_id:1}；
  // 信封级 target={kind:'target_movie_id', seed_ids:[...], n_seeds, description}
  const LINK_TARGET_KIND_CN = {
    target_movie_id: '目标电影', movie: '目标电影',
    target_user_id: '目标用户', user: '目标用户',
    topic: '主题（电影类型）'
  };

  function renderLinkTarget(entry) {
    const t = entry.target;
    if (!t) {
      return '<p class="sub">全局分析（无种子）：PageRank 不使用目标，所有节点被同等对待。</p>';
    }
    const mid = t.movie_id !== undefined ? t.movie_id : t.target_movie_id;
    const uid = t.user_id !== undefined ? t.user_id : t.target_user_id;
    const kind = t.kind || (mid !== undefined ? 'movie'
      : (uid !== undefined ? 'user' : 'topic'));
    const items = [
      ['目标类型', LINK_TARGET_KIND_CN[kind] || kind],
      ['目标电影', mid],
      ['目标用户', uid],
      ['主题（类型）', t.topic],
      ['种子数量', t.n_seeds !== undefined ? t.n_seeds
        : (Array.isArray(t.seed_ids) ? t.seed_ids.length : undefined)],
      ['种子电影', Array.isArray(t.seed_ids) ? t.seed_ids.join(', ') : undefined],
      ['目标说明', t.description]
    ].filter(([, v]) => v !== undefined && v !== null && v !== '');
    return `<h4>分析目标</h4><div class="meta-grid">${items.map(([k, v]) =>
      `<div class="meta-item"><div class="k">${esc(k)}</div><div class="v">${esc(display(v))}</div></div>`
    ).join('')}</div>`;
  }

  // 算法对照：同一张图、同一投影版本下，两种算法的排名与指标差异
  function renderLinkComparison(entries) {
    if (entries.length < 2) return '';
    const top = a => (a.ranking && a.ranking[0]) || {};
    const topIds = a => new Set((a.ranking || []).slice(0, 5).map(r => r.node_id));
    const sets = entries.map(topIds);
    const shared = sets.length >= 2
      ? [...sets[0]].filter(id => sets.slice(1).every(s => s.has(id))).length : null;
    const rows = entries.map(e => {
      const m = e.metrics || {};
      const u = e.resource_usage || {};
      return `<tr>
        <td>${esc(linkAlgorithmLabel(e.algorithm))}</td>
        <td class="mono">${esc(display(top(e).node_id))} ${esc(display(top(e).title))}</td>
        <td class="mono">${esc(fixed(top(e).score, 6))}</td>
        <td class="mono">${esc(intNum(m.iterations))}</td>
        <td>${m.converged === true ? '是' : (m.converged === false ? '否' : '—')}</td>
        <td class="mono">${esc(pct(m.coverage, 1))}</td>
        <td class="mono">${esc(pct(m.top_k_mass, 1))}</td>
        <td class="mono">${esc(fixed(m.spearman_vs_weighted_degree, 3))}</td>
        <td class="mono">${esc(intNum(u.elapsed_ms))}</td>
      </tr>`;
    }).join('');
    const gv = entries.map(e => e.graph_version).filter(Boolean);
    const pv = entries.map(e => e.projection_version).filter(Boolean);
    const sameGraph = gv.length === entries.length && new Set(gv).size === 1
      && pv.length === entries.length && new Set(pv).size === 1;
    // 参数逐项列出：同名参数意义不同（damping 与 restart_prob 互为补数），不能合并成一行
    const PARAM_ORDER = ['damping', 'restart_prob', 'max_iter', 'tol', 'top_k',
      'seed_weighting', 'include_seed', 'stability_trials'];
    const paramRows = entries.map(e => {
      const p = e.parameters || {};
      const parts = PARAM_ORDER
        .filter(k => p[k] !== undefined && p[k] !== null)
        .map(k => `${k}=${typeof p[k] === 'boolean' ? (p[k] ? 'true' : 'false') : p[k]}`);
      return `<tr><td>${esc(linkAlgorithmLabel(e.algorithm))}</td>
        <td class="mono sub">${esc(parts.join(' · ') || '—')}</td></tr>`;
    }).join('');
    return `<h4>算法对照（同一图谱 / 同一投影版本）</h4>
      <p class="sub">输入图谱版本：${esc(gv.join(' / ') || '—')}；投影版本：${esc(pv.join(' / ') || '—')}。</p>
      <div class="table-scroll"><table class="score metric-table">
        <thead><tr><th>算法</th><th>第 1 名</th><th>第 1 名分数</th><th>迭代次数</th>
          <th>收敛</th><th>覆盖率</th><th>Top-k 质量</th><th>与度中心性相关</th><th>耗时 (ms)</th></tr></thead>
        <tbody>${rows}</tbody></table></div>
      <h4>两种算法的参数<span class="sub">（来自接口 params，未做换算）</span></h4>
      <div class="table-scroll"><table class="score metric-table">
        <thead><tr><th>算法</th><th>参数</th></tr></thead><tbody>${paramRows}</tbody></table></div>
      <p class="sub">两算法使用${sameGraph ? '同一图谱版本与同一投影版本' : '不同版本（异常，见上方错误）'}；` +
      `Top-5 交集 ${shared === null ? '—' : shared} 个节点${shared !== null ? '（由接口返回的排名计算）' : ''}。` +
      `两种算法的分数归一化口径不同，<b>不能跨算法比较大小</b>，只能比较各自的排序与指标。</p>`;
  }

  function renderLinkAnalysis(entry) {
    let html = renderLinkTarget(entry);
    html += renderLinkRanking(entry);
    html += renderLinkMetrics(entry);
    html += renderLinkSemantics(entry);
    html += renderLinkGraphInfo(entry);
    return html;
  }

  // ---------- 图挖掘（成员B 的信封，成员C 渲染，迭代三 §5） ----------
  const GM_ALGORITHM_CN = {
    louvain: 'Louvain（模块度优化）',
    lpa: 'LPA（标签传播）'
  };

  function gmAlgorithmLabel(name) {
    return GM_ALGORITHM_CN[name] || name || '—';
  }

  function gmGenreTop(community, n) {
    const dist = (community && community.genre_distribution) || [];
    return dist.slice(0, n || 3)
      .map(g => `${g.genre} ${pct(g.share, 1)}`).join('、') || '—';
  }

  function gmRepTitles(community, n) {
    const reps = (community && community.representative_movies) || [];
    return reps.slice(0, n || 3)
      .map(m => `${esc(m.title || ('电影 ' + m.movie_id))}（#${esc(m.movie_id)}）`)
      .join('<br>') || '—';
  }

  function gmTopCommunities(entry, limit) {
    return (entry.communities || []).slice()
      .sort((a, b) => (b.size || 0) - (a.size || 0))
      .slice(0, limit || 8);
  }

  function renderCommunitySummaries(entry, limit) {
    const communities = gmTopCommunities(entry, limit || 3);
    if (!communities.length) return '';
    const items = communities.map(function(c) {
      return '<li><b>社区 ' + esc(display(c.community_id)) + '</b>'
        + '<span class="sub">（' + esc(intNum(c.size)) + ' 部电影）</span>'
        + '<div>' + esc(display(c.summary)) + '</div>'
        + (c.summary_basis ? '<div class="sub">' + esc(c.summary_basis) + '</div>' : '')
        + '</li>';
    }).join('');
    return '<h4>社区摘要 <span class="sub">（按成员数取前 ' + communities.length + ' 个）</span></h4>'
      + '<ul class="summary-list">' + items + '</ul>'
      + '<p class="sub">摘要文字由接口返回，页面只做转义与排版；完整社区见上方表格与结果 JSON。</p>';
  }

  function renderCommunityTable(entry, limit) {
    const all = entry.communities || [];
    const communities = gmTopCommunities(entry, limit || 8);
    if (!communities.length) return '';
    const rows = communities.map(c => {
      const st = c.structure_stats || {};
      return `<tr>
        <td>${esc(display(c.community_id))}</td>
        <td>${esc(intNum(c.size))}</td>
        <td>${gmGenreTop(c, 3)}</td>
        <td>${esc(fixed(st.internal_density, 4))}</td>
        <td>${gmRepTitles(c, 3)}</td>
      </tr>`;
    }).join('');
    return `<h4>规模最大的社区 <span class="sub">（共 ${esc(intNum(all.length))} 个；按成员数降序显示前 ${communities.length} 个）</span></h4>
      <div class="table-scroll"><table class="link-table comm-table">
        <colgroup><col class="ct-id"><col class="ct-size"><col class="ct-genre"><col class="ct-density"><col class="ct-movies"></colgroup>
        <thead><tr><th>社区</th><th>成员数</th><th>主要类型 Top3</th><th>内部密度</th><th>代表电影（社区内加权度最高）</th></tr></thead>
        <tbody>${rows}</tbody>
      </table></div>`;
  }

  function renderCommunityReps(entry, topN) {
    const communities = gmTopCommunities(entry, topN || 3);
    if (!communities.length) return '';
    const cards = communities.map(c => {
      const reps = (c.representative_movies || []).slice(0, 5);
      if (!reps.length) return '';
      return `<div class="comm-card">
        <div class="comm-head"><b>社区 ${esc(display(c.community_id))}</b>
          <span class="sub">${esc(intNum(c.size))} 部电影 · ${gmGenreTop(c, 2)}</span></div>
        <ul>${reps.map(m => `<li>${esc(m.title || ('电影 ' + m.movie_id))}
          <span class="sub">#${esc(m.movie_id)} · 内部加权度 ${esc(fixed(m.internal_weighted_degree, 3))}</span></li>`).join('')}</ul>
      </div>`;
    }).join('');
    if (!cards) return '';
    return `<h4>代表电影（按社区内加权度）</h4><div class="comm-grid">${cards}</div>`;
  }

  // 代表性子图：成员B 的图挖掘结果在 communities[i].subgraph 里给出社区内部边
  // （节点与边都可能被截断，nodes_total / truncated 已由工具标注）。这里用
  // 确定性的圆周布局画出来：点大小 = 子图内度数，边宽 = 共同用户数。
  // 只画最大社区，且明确标注这是"截断后的代表性子图"，不冒充完整社区图。
  function renderCommunitySubgraph(entry, limitNodes) {
    const c = gmTopCommunities(entry, 1)[0];
    if (!c) return '';
    const sg = c.subgraph || {};
    const all = sg.nodes || [];
    const ids = all.slice(0, limitNodes || 48);
    if (ids.length < 2) return '';
    const pos = {};
    ids.forEach((id, i) => {
      const a = (Math.PI * 2 * i) / ids.length - Math.PI / 2;
      pos[id] = { x: 160 + 108 * Math.cos(a), y: 128 + 100 * Math.sin(a) };
    });
    const edges = (sg.edges || []).filter(e => pos[e.source] && pos[e.target]);
    if (!edges.length) return '';
    const degree = {};
    ids.forEach(id => { degree[id] = 0; });
    edges.forEach(e => { degree[e.source] = (degree[e.source] || 0) + 1; degree[e.target] = (degree[e.target] || 0) + 1; });
    const maxW = edges.reduce((mx, e) => Math.max(mx, Number(e.weight) || 0), 0) || 1;
    const maxD = Math.max.apply(null, ids.map(id => degree[id])) || 1;
    const edgeHtml = edges.map(e => {
      const a = pos[e.source], b = pos[e.target];
      const w = (0.25 + 1.75 * ((Number(e.weight) || 0) / maxW)).toFixed(2);
      return '<line x1="' + a.x.toFixed(1) + '" y1="' + a.y.toFixed(1) +
        '" x2="' + b.x.toFixed(1) + '" y2="' + b.y.toFixed(1) +
        '" stroke-width="' + w + '"></line>';
    }).join('');
    const nodeHtml = ids.map(id => {
      const p = pos[id];
      const r = (2.5 + 4.5 * (degree[id] / maxD)).toFixed(2);
      const label = '电影 ' + id + ' · 子图内度数 ' + degree[id];
      return '<circle cx="' + p.x.toFixed(1) + '" cy="' + p.y.toFixed(1) +
        '" r="' + r + '"><title>' + esc(label) + '</title></circle>';
    }).join('');
    const shownEdges = edges.length;
    const note = (sg.truncated || all.length > ids.length)
      ? '节点按接口返回截断：显示 ' + ids.length + ' / ' + esc(intNum(sg.nodes_total || all.length)) +
        ' 部；边只列社区内部边（' + shownEdges + ' 条）。这不是完整社区图，只用于观察局部连接形态。'
      : '显示 ' + ids.length + ' 个节点、' + shownEdges + ' 条社区内部边。';
    return '<h4>代表性子图（最大社区）</h4>' +
      '<svg class="comm-graph" viewBox="0 0 320 260" role="img" aria-label="最大社区的代表性子图">' +
      '<g class="edges">' + edgeHtml + '</g><g class="nodes">' + nodeHtml + '</g></svg>' +
      '<p class="sub">' + note + '</p>';
  }

  function renderGraphMiningSemantics(entry) {
    const m = entry.metrics || {};
    const defs = m.definitions || {};
    const largest = m.largest_community_share;
    const warn = (typeof largest === 'number' && largest >= 0.9)
      ? `<p class="sub"><b>注意：</b>最大社区占 ${pct(largest, 2)}，划分已接近单社区——该结果几乎没有社区结构信息。</p>`
      : '';
    const basis = ((entry.communities || [])[0] || {}).summary_basis;
    return `<div class="semantics-box">
      <p><b>模块度 Q：</b>${esc(display(defs.modularity))}；本结果 Q = ${esc(fixed(m.modularity, 6))}。</p>
      <p><b>指标语义：</b>${esc(display(defs.note || '以上仅描述图划分的结构质量，不代表电影质量、流行度或用户偏好'))}。</p>
      ${basis ? `<p><b>代表电影选取依据：</b>${esc(basis)}。</p>` : ''}
    </div>${warn}`;
  }

  function renderGraphMining(entry) {
    const m = entry.metrics || {};
    const stats = [
      ['社区数', intNum(m.n_communities)],
      ['已归属电影数', intNum(m.n_assigned_movies)],
      ['最大社区占比', pct(m.largest_community_share, 3)],
      ['中位社区规模', intNum(m.median_community_size)],
      ['模块度 Q', fixed(m.modularity, 6)],
      ['运行时间 (ms)', intNum(entry.elapsed_ms)]
    ];
    let html = `<h4>社区结构（图划分）</h4>
      <div class="meta-grid">${stats.map(([k, v]) =>
        `<div class="meta-item"><div class="k">${esc(k)}</div><div class="v">${esc(display(v))}</div></div>`
      ).join('')}</div>
      <p class="sub">社区是"共同高分共现"网络里连接较密的子群，只描述图结构，不等于影片类型分类，也不代表电影质量或用户偏好。</p>`;
    html += renderCommunityTable(entry, 8);
    html += renderCommunitySummaries(entry, 3);
    html += renderCommunityReps(entry, 3);
    html += renderCommunitySubgraph(entry, 48);
    html += renderGraphMiningSemantics(entry);
    return html;
  }

  function renderGraphMiningComparison(entries) {
    const list = (entries || []).filter(Boolean);
    if (list.length < 2) return '';
    const graphVersions = [...new Set(list.map(function(e) { return e.graph_version; }).filter(Boolean))];
    const projectionVersions = [...new Set(list.map(function(e) { return e.projection_version; }).filter(Boolean))];
    const sameGraph = new Set(list.map(function(e) {
      return e.graph_version + '|' + e.projection_version;
    })).size === 1;
    const rows = list.map(function(e) {
      const m = e.metrics || {};
      const share = m.largest_community_share;
      return '<tr>'
        + '<td>' + esc(gmAlgorithmLabel(e.algorithm)) + '</td>'
        + '<td class="sub">' + esc(entryParamsBrief(e)) + '</td>'
        + '<td>' + esc(intNum(m.n_communities)) + '</td>'
        + '<td>' + esc(pct(share, 2)) + '</td>'
        + '<td>' + esc(fixed(m.modularity, 6)) + '</td>'
        + '<td>' + esc(intNum(e.elapsed_ms)) + '</td>'
        + '<td>' + ((typeof share === 'number' && share >= 0.9)
          ? '<b>退化为单社区</b>：几乎没有划分信息'
          : '—') + '</td>'
        + '</tr>';
    }).join('');
    const a = list[0].metrics || {};
    const b = list[1].metrics || {};
    const diffBits = [];
    if (typeof a.n_communities === 'number' && typeof b.n_communities === 'number') {
      diffBits.push('社区数相差 ' + intNum(Math.abs(a.n_communities - b.n_communities)));
    }
    if (typeof a.largest_community_share === 'number'
        && typeof b.largest_community_share === 'number') {
      diffBits.push('最大社区占比相差 '
        + pct(Math.abs(a.largest_community_share - b.largest_community_share), 2));
    }
    return '<article class="analysis-entry"><h3>算法对照</h3>'
      + '<p class="sub">输入图谱版本：' + esc(graphVersions.join(' / ') || '—')
      + '；投影版本：' + esc(projectionVersions.join(' / ') || '—') + '。'
      + (sameGraph
        ? '两算法使用同一图谱版本与同一投影版本，可比。'
        : '两算法的图谱/投影版本不同，不可直接比较。')
      + '</p>'
      + '<div class="table-scroll"><table class="link-table">'
      + '<thead><tr><th>算法</th><th>算法参数</th><th>社区数</th>'
      + '<th>最大社区占比</th><th>模块度 Q</th><th>耗时 (ms)</th><th>结论提示</th></tr></thead>'
      + '<tbody>' + rows + '</tbody></table></div>'
      + (diffBits.length
        ? '<p class="sub"><b>实际差异：</b>' + esc(diffBits.join('；'))
          + '。模块度只衡量划分与图结构的吻合程度；社区数多不等于划分更细更有意义，需结合最大社区占比看是否退化。</p>'
        : '')
      + '</article>';
  }

  // ---------- 推荐结果（成员A 的两个模型；这里只重排接口返回值） ----------
  const REC_ALGORITHM_CN = {
    wide_deep: 'Wide & Deep（特征交叉 + 嵌入）',
    kgat: 'KGAT（知识图谱注意力）'
  };
  const REC_EVIDENCE_CN = {
    genre_match: '同类型证据',
    kg_two_hop_path: '图谱路径证据'
  };

  function recAlgorithmLabel(name) {
    return REC_ALGORITHM_CN[name] || name || '—';
  }

  // 证据只有两种结构（knowledge_graph/query.py）：
  //   genre_match      : 用户高分看过的同类型影片（User -RATED-> Movie）
  //   kg_two_hop_path  : User -RATED-> Movie -HAS_GENRE-> Genre <-HAS_GENRE- 目标
  // 两种都原样展示节点与评分，不做任何改写或推断
  function recEvidenceText(ev) {
    if (!ev || typeof ev !== 'object') return '—';
    const kind = (REC_EVIDENCE_CN[ev.evidence_type] || ev.evidence_type || '证据')
      + (ev.source_record ? '（来源 ' + esc(display(ev.source_record)) + '）' : '');
    if (ev.evidence_type === 'kg_two_hop_path') {
      const path = Array.isArray(ev.path) ? ev.path.join(' → ') : '';
      return `${kind}：<span class="mono">${esc(path || ev.source_node + ' → ' + ev.target_node)}</span>（评分 ${esc(display(ev.weight))}）`;
    }
    return `${kind}：用户看过 <span class="mono">${esc(display(ev.target_node))}</span>（评分 ${esc(display(ev.weight))}），共享类型 <b>${esc(display(ev.via_genre))}</b>`;
  }

  function renderRecommendation(entry) {
    const res = entry.result || {};
    const recs = Array.isArray(res.recommendations) ? res.recommendations : [];
    if (!recs.length) return '<p class="sub">接口未返回推荐列表。</p>';
    const head = [
      ['目标用户', res.user_id],
      ['用户分组（画像派生）', res.user_group],
      ['推荐条数', recs.length]
    ].filter(([, v]) => v !== undefined && v !== null && v !== '');
    const rows = recs.map(r => `<tr>
        <td>${esc(display(r.rank))}</td>
        <td class="mono">${esc(display(r.movie_id))}</td>
        <td>${esc(display(r.title))}</td>
        <td class="mono">${esc(fixed(r.score, 6))}</td>
        <td class="mono">${esc(fixed(r.score_probability, 4))}</td>
        <td class="sub">${(Array.isArray(r.evidence) ? r.evidence : []).map(recEvidenceText).join('<br>') || '—'}</td>
      </tr>`).join('');
    return `${kvGrid(head)}
      <h4>推荐列表（按模型分数排序）</h4>
      <div class="table-scroll"><table class="link-table">
        <thead><tr><th>排名</th><th>电影 ID</th><th>标题</th><th>分数（logit）</th><th>sigmoid 概率（未校准）</th><th>图谱证据（训练期）</th></tr></thead>
        <tbody>${rows}</tbody>
      </table></div>
      <div class="semantics-box">${esc((res.score_semantics || {}).score || '')}
        ${(res.score_semantics || {}).score_probability ? '；' + esc(res.score_semantics.score_probability) : ''}
      </div>
      <p class="sub">分数是模型原始 logit，只用于同算法内排序；sigmoid 概率受负采样比例影响、未经校准，<b>不是用户真实点击概率</b>；不同算法的 logit 尺度不可直接比较大小。</p>`;
  }

  function entryParamsBrief(entry) {
    const p = (entry.algorithm_details && entry.algorithm_details.parameters)
      || entry.parameters || {};
    const keys = Object.keys(p).sort();
    if (!keys.length) return '—';
    return keys.map(function(k) { return k + '=' + JSON.stringify(p[k]); }).join(' · ');
  }

  function renderRecommendationComparison(entries) {
    const list = (entries || []).filter(Boolean);
    if (list.length < 2) return '';
    const graphVersions = [...new Set(list.map(function(e) { return e.graph_version; }).filter(Boolean))];
    const sameGraph = list.every(function(e) {
      return e.graph_version && e.graph_version === list[0].graph_version;
    });
    function recsOf(entry) {
      return ((entry.result || {}).recommendations) || [];
    }
    const topSets = list.map(function(e) {
      return new Set(recsOf(e).map(function(r) { return String(r.movie_id); }));
    });
    const denom = Math.max.apply(null, topSets.map(function(s) { return s.size; }).concat([0]));
    const overlap = denom
      ? [...topSets[0]].filter(function(id) {
          return topSets.slice(1).every(function(s) { return s.has(id); });
        }).length
      : null;
    const overlapRate = (overlap === null || !denom) ? '—' : pct(overlap / denom, 1);
    const rows = list.map(function(entry) {
      const recs = recsOf(entry);
      const first = recs[0] || {};
      const ev = (first.evidence || [])[0] || {};
      const wall = (entry._execution || {}).wall_ms;
      return '<tr>'
        + '<td>' + esc(recAlgorithmLabel(entry.algorithm)) + '</td>'
        + '<td class="sub">' + esc(entryParamsBrief(entry)) + '</td>'
        + '<td class="mono">' + esc(display(entry.model_version)) + '</td>'
        + '<td class="mono">' + esc(display(first.movie_id)) + '</td>'
        + '<td>' + esc(display(first.title)) + '</td>'
        + '<td class="mono">' + esc(fixed(first.score, 6)) + '</td>'
        + '<td>' + esc(ev.evidence_type || '—') + '</td>'
        + '<td class="mono">' + esc(display(entry.result_version)) + '</td>'
        + '<td class="mono">' + esc(intNum(wall)) + '</td>'
        + '</tr>';
    }).join('');
    return '<article class="analysis-entry"><h3>算法对照</h3>'
      + '<p class="sub">输入图谱版本：' + esc(graphVersions.join(' / ') || '—') + '。'
      + (sameGraph
        ? '两个模型使用同一图谱版本，Top-10 名单可直接比较；分数尺度不同，只比较名单与证据，不比较分数大小。'
        : '两模型使用的图谱版本不同，名单不可直接比较。')
      + '</p>'
      + '<div class="table-scroll"><table class="link-table">'
      + '<thead><tr><th>算法</th><th>算法参数</th><th>模型版本</th>'
      + '<th>Top-1 电影 ID</th><th>Top-1 标题</th><th>Top-1 分数（logit）</th>'
      + '<th>Top-1 证据类型</th><th>结果版本</th><th>耗时 (ms)</th></tr></thead>'
      + '<tbody>' + rows + '</tbody></table></div>'
      + (overlap === null ? '' : '<p class="sub">Top-10 名单重合：<b>' + esc(overlap) + '</b> / '
          + esc(denom) + ' 部（' + esc(overlapRate) + '）；重合高说明两个模型在该用户上判断一致，不代表推荐更准。</p>')
      + '<p class="sub">接口未返回离线准确率/召回率，本表不比较模型准确率；耗时来自算法执行信封 wall_ms，不是精确 CPU/内存计量。</p>'
      + '</article>';
  }

    function renderLimitations(limitations) {
    if (!limitations || !limitations.length) return '';
    return `<h4>结果局限</h4><ul class="lim-list">${limitations.map(item =>
      `<li>${esc(typeof item === 'object' ? display(item.detail || item.message || item) : item)}</li>`
    ).join('')}</ul>`;
  }

  // ---------- 分析任务的结果获取（需求第 8 项） ----------
  // 只重排接口已返回的真实数据，不新增/推算任何数值
  function analysisSample(result, entries) {
    const blocks = [];
    if (result.task_type === 'recommendation') {
      entries.forEach(entry => {
        const recs = ((entry.result || {}).recommendations) || [];
        blocks.push({
          table: `推荐样例 · ${recAlgorithmLabel(entry.algorithm)}（取前 ${Math.min(10, recs.length)} 条）`,
          columns: ['排名', '电影 ID', '标题', '分数（logit）', '概率（未校准）', '证据条数', '结果版本'],
          rows: recs.slice(0, 10).map(r => [
            display(r.rank), display(r.movie_id), display(r.title),
            fixed(r.score, 6), fixed(r.score_probability, 4),
            String((r.evidence || []).length), display(entry.result_version)
          ])
        });
      });
    }
        if (result.task_type === 'classification') {
      entries.forEach(entry => {
        predictionsOf(entry).forEach(p => {
          blocks.push({
            table: `预测样例 · ${p.algorithm || entry.algorithm || ''}`,
            columns: ['用户', '电影', '预测类别', '正类概率（未校准）', '决策分数',
                      '决策阈值', '模型版本'],
            rows: [[
              display(p.user_id !== undefined ? p.user_id : (entry.target || {}).user_id),
              display(p.movie_id !== undefined ? p.movie_id : (entry.target || {}).movie_id),
              display(p.predicted_class),
              display(p.positive_probability),
              display(p.decision_score),
              display((p.metrics || {}).threshold),
              display(p.model_version || entry.model_version)
            ]]
          });
        });
      });
    } else if (result.task_type === 'clustering') {
      entries.forEach(entry => {
        (entry.cluster_summaries || []).forEach(c => {
          blocks.push({
            table: `群体 ${c.cluster_id} 成员样例（前 5 位，共 ${display(c.size)} 人）`
              + ` · ${entry.algorithm || ''}`,
            columns: ['用户', '群体', '归属状态', '到质心距离', '可靠性低'],
            rows: (entry.assignments || [])
              .filter(a => a.cluster_id === c.cluster_id)
              .slice(0, 5)
              .map(a => [display(a.user_id), display(a.cluster_id),
                         ASSIGN_STATUS_CN[a.status] || display(a.status),
                         fixed(a.distance_to_centroid, 4),
                         a.reliability_low === true ? '是' : '否'])
          });
        });
      });
    } else if (result.task_type === 'link_analysis') {
      entries.forEach(entry => {
        blocks.push({
          table: `排名前 10（共 ${(entry.ranking || []).length} 条）· ${linkAlgorithmLabel(entry.algorithm)}`,
          columns: ['排名', '电影 ID', '标题', '类型', '分数', '结果版本'],
          rows: (entry.ranking || []).slice(0, 10).map(r => [
            display(r.rank), display(r.node_id), display(r.title),
            (r.genres || []).join('/') || '—',
            fixed(r.score, 8), display(entry.result_version)
          ])
        });
      });
    } else if (result.task_type === 'graph_mining') {
      entries.forEach(entry => {
        gmTopCommunities(entry, 3).forEach(c => {
          blocks.push({
            table: `社区 ${display(c.community_id)} 代表电影（前 5 部，共 ${intNum(c.size)} 部）`
              + ` · ${gmAlgorithmLabel(entry.algorithm)}`,
            columns: ['电影 ID', '标题', '主要类型', '社区内加权度', '结果版本'],
            rows: (c.representative_movies || []).slice(0, 5).map(m => [
              display(m.movie_id), display(m.title),
              (m.genres || []).join('/') || '—',
              fixed(m.internal_weighted_degree, 3), display(entry.result_version)
            ])
          });
        });
      });
    } else if (result.task_type === 'dimensionality_reduction') {
      entries.forEach(entry => {
        blocks.push({
          table: `降维坐标样例（前 10 位，共 ${(entry.coordinates || []).length} 个坐标）`
            + ` · ${entry.algorithm || ''}`,
          columns: ['用户', 'x（第1主成分）', 'y（第2主成分）', '状态', '拟合用户'],
          rows: (entry.coordinates || []).slice(0, 10).map(c => [
            display(c.user_id), fixed(c.x, 4), fixed(c.y, 4),
            display(c.status), c.is_fit_user === true ? '是' : (c.is_fit_user === false ? '否' : '—')
          ])
        });
      });
    }

    if (!blocks.length) {
      return '<p class="sub">本次接口未返回可用于样例展示的记录。</p>';
    }
    return blocks.map(block => `
      <div style="margin-bottom:12px">
        <div style="font-size:12px;color:var(--muted);margin:6px 0">${esc(block.table)}</div>
        <div class="table-scroll"><table class="sample-table">
          <thead><tr>${block.columns.map(c => `<th>${esc(c)}</th>`).join('')}</tr></thead>
          <tbody>${block.rows.map(r =>
            `<tr>${r.map(c => `<td class="mono">${esc(c)}</td>`).join('')}</tr>`).join('')}</tbody>
        </table></div>
      </div>`).join('');
  }

  function analysisReport(result, entries) {
    // 结果接口没有单独的 source 字段；显式列出数据来源，数据版本仍单独保留。
    // 仅当接口给出 data_source/source 时才用接口值，否则用项目数据集名 + 版本标识。
    const dataSource = result.data_source || result.source
      || (result.data_version ? 'MovieLens 1M（' + result.data_version + '）' : undefined);
    const versionRows = [
      ['任务 ID', result.task_id],
      ['分析口径版本', result.analysis_version],
      ['数据来源', dataSource],
      ['数据版本', result.data_version],
      ['画像版本', result.profile_version],
      ['图谱版本', result.graph_version],
      ['投影版本', result.projection_version],
      ['代码版本', result.code_version],
      ['结果生成时间', result.created_at],
      ['T1', result.T1],
      ['T2', result.T2]
    ].filter(([, v]) => v !== undefined && v !== null && v !== '');

    let html = '<h4>版本与追溯信息</h4>' + kvGrid(versionRows);

    // 图谱/投影版本若只在算法信封里出现（任务级缺省），也要如实展示
    if (result.task_type === 'recommendation') {
      const users = entries.map(e => (e.result || {}).user_id).filter(Boolean);
      const models = entries.map(e => e.model_version).filter(Boolean);
      if (users.length) html += kvGrid([['推荐目标用户', users.join(' / ')]]);
      if (models.length) html += kvGrid([['算法信封中的模型版本', models.join(' / ')]]);
    }

    if (result.task_type === 'link_analysis' || result.task_type === 'graph_mining') {
      const envGv = entries.map(e => e.graph_version).filter(Boolean);
      const envPv = entries.map(e => e.projection_version).filter(Boolean);
      const extra = [];
      if (!result.graph_version && envGv.length) extra.push(['算法信封中的图谱版本', envGv.join(' / ')]);
      if (!result.projection_version && envPv.length) extra.push(['算法信封中的投影版本', envPv.join(' / ')]);
      if (extra.length) html += kvGrid(extra);
      if (result.task_type === 'link_analysis') {
        const targets = entries.map(e => e.target).filter(Boolean);
        if (targets.length) {
          html += '<h4>分析目标</h4>' + kvGrid([
            ['目标电影', targets[0].movie_id],
            ['目标用户', targets[0].user_id],
            ['主题', targets[0].topic],
            ['种子数量', Array.isArray(targets[0].seed_ids) ? targets[0].seed_ids.length : undefined]
          ].filter(([, v]) => v !== undefined && v !== null && v !== ''));
        }
      }
    }

    html += '<h4>已产出结果列表</h4><div class="table-scroll"><table class="score metric-table">'
      + '<thead><tr><th>算法</th><th>工具</th><th>模型版本</th><th>结果版本</th><th>说明</th></tr></thead><tbody>'
      + entries.map(e => `<tr>
          <td>${esc(display(e.algorithm_name || e.algorithm))}</td>
          <td class="mono">${esc(display(e.algorithm_tool))}</td>
          <td class="mono">${esc(display(e.model_version))}</td>
          <td class="mono">${esc(display(e.result_version))}</td>
          <td class="sub">${esc(display(e.algorithm_source))}</td>
        </tr>`).join('')
      + '</tbody></table></div>';

    // 必要的图表：本页二维图仅降维任务有；如实说明而非占位
    html += `<h4>必要图表</h4><ul class="lim-list"><li>${
      result.task_type === 'dimensionality_reduction'
        ? '二维坐标图：见上方「二维坐标可视化」（含图例、样本范围与轴含义）；主成分载荷表见「主成分载荷」。'
        : (result.task_type === 'link_analysis'
          ? '链接分析不含坐标类图表：上方「节点排序」表给出排名与分数，「算法对照」表给出两算法在同一图谱版本下的指标差异；页面未生成任何示意性图形。'
          : (result.task_type === 'graph_mining'
            ? '图挖掘的图表：上方「规模最大的社区」表、「代表电影」与「代表性子图」给出社区结构与局部连接形态（子图节点/边按接口返回截断），「算法对照」表给出两种划分算法在同一图谱版本下的模块度与最大社区占比；页面不含坐标类散点图。'
            : (result.task_type === 'recommendation'
              ? '推荐的"图表"是上方推荐列表与"算法对照"表：每条推荐都带训练期图谱证据（同类型影片或两跳路径），页面不含坐标类散点图，也不绘制用户-电影二部图。'
              : '本类任务的接口结果中不含坐标类图表数据；页面未生成任何示意性图形。')))
    }</li></ul>`;

    if (result._note) html += `<p class="sub warn-line">${esc(result._note)}</p>`;

    html += '<h4>导出</h4><p class="sub">如需完整结果 JSON，可通过 '
      + `<span class="mono">GET /api/tasks/${esc(display(result.task_id))}/result</span> 获取（本页所有数值均来自该接口）。</p>`;

    return html;
  }

  // ---------- 轻量 Markdown 渲染（模型回答中的表格/标题/列表/代码） ----------
  function mdInline(s) {
    let out = esc(s);
    out = out.replace(/`([^`]+)`/g, '<code>$1</code>');
    out = out.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
    out = out.replace(/__([^_]+)__/g, '<strong>$1</strong>');
    out = out.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>');
    return out;
  }

  function mdRow(line) {
    let s = String(line || '').trim();
    if (s.startsWith('|')) s = s.slice(1);
    if (s.endsWith('|')) s = s.slice(0, -1);
    return s.split('|').map(x => x.trim());
  }

  function mdIsSeparator(line) {
    const cells = mdRow(line);
    return cells.length > 0 && cells.every(c => /^:?-{2,}:?$/.test(c));
  }

  function mdToHtml(text) {
    const lines = String(text || '').replace(/\r\n?/g, '\n').split('\n');
    const out = [];
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      if (!line.trim()) { i++; continue; }
      if (/^\s*```/.test(line)) {
        const code = [];
        i++;
        while (i < lines.length && !/^\s*```/.test(lines[i])) {
          code.push(lines[i]); i++;
        }
        if (i < lines.length) i++;
        out.push('<pre class="md-code"><code>' + esc(code.join('\n')) + '</code></pre>');
        continue;
      }
      if (line.includes('|') && i + 1 < lines.length && mdIsSeparator(lines[i + 1])) {
        const headers = mdRow(line);
        const seps = mdRow(lines[i + 1]);
        const aligns = seps.map(c => (c.startsWith(':') && c.endsWith(':')) ? 'center'
          : (c.endsWith(':') ? 'right' : 'left'));
        i += 2;
        const rows = [];
        while (i < lines.length && lines[i].trim() && lines[i].includes('|')) {
          rows.push(mdRow(lines[i])); i++;
        }
        let html = '<div class="table-scroll"><table class="score metric-table md-table"><thead><tr>';
        html += headers.map((h, idx) =>
          `<th style="text-align:${aligns[idx] || 'left'}">${mdInline(h)}</th>`).join('');
        html += '</tr></thead><tbody>';
        html += rows.map(r => '<tr>' + headers.map((h, idx) =>
          `<td style="text-align:${aligns[idx] || 'left'}">${mdInline(r[idx] || '')}</td>`).join('') + '</tr>').join('');
        html += '</tbody></table></div>';
        out.push(html);
        continue;
      }
      const h = line.match(/^(#{1,4})\s+(.*)$/);
      if (h) {
        const lvl = Math.min(5, h[1].length + 2);
        out.push(`<h${lvl}>${mdInline(h[2])}</h${lvl}>`);
        i++; continue;
      }
      if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { out.push('<hr>'); i++; continue; }
      if (/^\s*[-*+]\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
          items.push(lines[i].replace(/^\s*[-*+]\s+/, '')); i++;
        }
        out.push('<ul>' + items.map(x => '<li>' + mdInline(x) + '</li>').join('') + '</ul>');
        continue;
      }
      if (/^\s*\d+\.\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
          items.push(lines[i].replace(/^\s*\d+\.\s+/, '')); i++;
        }
        out.push('<ol>' + items.map(x => '<li>' + mdInline(x) + '</li>').join('') + '</ol>');
        continue;
      }
      if (/^\s*>\s?/.test(line)) {
        const arr = [];
        while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
          arr.push(lines[i].replace(/^\s*>\s?/, '')); i++;
        }
        out.push('<blockquote>' + arr.map(mdInline).join('<br>') + '</blockquote>');
        continue;
      }
      const para = [line];
      i++;
      while (i < lines.length && lines[i].trim()
             && !/^(#{1,4}\s|\s*[-*+]\s+|\s*\d+\.\s+|\s*```|\s*>)/.test(lines[i])
             && !(lines[i].includes('|') && i + 1 < lines.length && mdIsSeparator(lines[i + 1]))) {
        para.push(lines[i]); i++;
      }
      out.push('<p>' + para.map(mdInline).join('<br>') + '</p>');
    }
    return out.join('');
  }

  // ---------- 迭代四 Harness 任务结果（标准 / PTC） ----------
  function harness(result) {
    const mode = result.mode || '';
    const usage = result.usage || result.usage_summary || {};
    const verification = result.verification || {};
    const toolCalls = Array.isArray(result.tool_calls) ? result.tool_calls : [];
    const tok = (v) => {
      if (v === null || v === undefined || v === '') return '不可获取';
      if (typeof v === 'number' && Number.isFinite(v)) return v.toLocaleString('en-US');
      return String(v);
    };
    const badge = $('#harnessModeBadge');
    if (badge) badge.textContent = harnessModeLabel(mode);
    const toolCount = (verification.actual_tool_call_count !== undefined &&
                       verification.actual_tool_call_count !== null)
      ? verification.actual_tool_call_count
      : toolCalls.filter(t => t.executed).length;
    const items = [
      ['任务 ID', raw(result.task_id)],
      ['所选任务', raw(result.task_type)],
      ['执行模式', harnessModeLabel(mode)],
      ['模型', raw(result.model_id)],
      ['模型请求次数', tok(usage.model_request_count)],
      ['实际工具调用次数', toolCount],
      ['输入 Token', tok(usage.input_tokens_total)],
      ['输出 Token', tok(usage.output_tokens_total)],
      ['总 Token', tok(usage.total_tokens_total)],
      ['工具总耗时 (ms)', raw(verification.total_tool_duration_ms)],
      ['任务状态', raw(result.status)]
    ];
    const meta = $('#harnessMeta');
    if (meta) {
      meta.innerHTML = items.map(([k, v]) =>
        `<div class="meta-item"><div class="k">${esc(k)}</div><div class="v">${esc(v)}</div></div>`
      ).join('');
    }

    const usageBox = $('#harnessUsage');
    if (usageBox) {
      let html = '<div class="analysis-entry"><h3>Token 消耗汇总</h3>' + kvGrid([
        ['输入 Token', tok(usage.input_tokens_total), '来自服务端真实 usage'],
        ['输出 Token', tok(usage.output_tokens_total), 'PTC 程序生成 Token 已计入输出，不重复加计'],
        ['总 Token', tok(usage.total_tokens_total), '服务端给定值'],
        ['模型请求次数', tok(usage.model_request_count)]
      ]) + '<p class="sub">缺失字段明确显示「不可获取」，不估算、不填 0。</p></div>';
      const rt = result.routing_trace || null;
      const rtu = rt && rt.usage ? rt.usage : null;
      if (rtu) {
        const rIn = rtu.prompt_tokens !== undefined ? rtu.prompt_tokens : rtu.input_tokens;
        const rOut = rtu.completion_tokens !== undefined ? rtu.completion_tokens : rtu.output_tokens;
        const rTot = rtu.total_tokens;
        html += '<div class="analysis-entry"><h3>自动路由规划调用</h3>'
          + `<p class="sub">模型 ${esc(raw(rt.model))}：输入 ${esc(tok(rIn))} / 输出 ${esc(tok(rOut))} / 总 ${esc(tok(rTot))} tokens`
          + '（用于自动识别任务类别，不计入下方 Harness 执行 Token；执行 Token 仅统计标准/PTC 执行阶段模型请求）。</p></div>';
      }
      const reqs = Array.isArray(result.usage_requests) ? result.usage_requests : [];
      if (reqs.length) {
        html += '<div class="analysis-entry"><h3>逐请求 Token 明细</h3>'
          + '<div class="table-scroll"><table class="score metric-table"><thead><tr>'
          + '<th>#</th><th>模型 / 请求 ID</th><th>输入 Token</th><th>输出 Token</th><th>总 Token</th>'
          + '</tr></thead><tbody>'
          + reqs.map((r, i) => `<tr>
              <td>${esc(raw(r.request_index || i + 1))}</td>
              <td class="mono">${esc(raw(r.response_model || r.model_id))}<br>
                <span class="sub">${esc(raw(r.request_id))}</span></td>
              <td>${esc(tok(r.input_tokens))}</td>
              <td>${esc(tok(r.output_tokens))}</td>
              <td>${esc(tok(r.total_tokens))}</td>
            </tr>`).join('')
          + '</tbody></table></div></div>';
      }
      usageBox.innerHTML = html;
    }

    const toolsBox = $('#harnessTools');
    if (toolsBox) {
      if (toolCalls.length) {
        toolsBox.innerHTML = '<div class="analysis-entry"><h3>实际工具调用明细</h3>'
          + '<div class="table-scroll"><table class="score metric-table"><thead><tr>'
          + '<th>#</th><th>工具</th><th>类型 / 算法</th><th>状态</th><th>耗时 (ms)</th><th>报告 / 明细</th>'
          + '</tr></thead><tbody>'
          + toolCalls.map((t, i) => `<tr>
              <td>${esc(raw(t.call_seq || i + 1))}</td>
              <td class="mono">${esc(raw(t.tool_name))}</td>
              <td>${esc(raw(t.algorithm || t.genre))}</td>
              <td>${esc(raw(t.status || (t.executed ? undefined : '未执行')))}</td>
              <td>${esc(raw(t.duration_ms))}</td>
              <td class="mono">${esc(raw(t.report_uri))}<br><span class="sub">${esc(raw(t.detail_uri))}</span></td>
            </tr>`).join('')
          + '</tbody></table></div></div>';
      } else {
        toolsBox.innerHTML = '<div class="analysis-entry"><h3>实际工具调用明细</h3>'
          + '<p class="sub">本次运行未调用业务工具。</p></div>';
      }
    }

    const ansBox = $('#harnessAnswer');
    if (ansBox) {
      const text = result.answer || result.final_answer || '';
      ansBox.innerHTML = text
        ? `<div class="md-body">${mdToHtml(text)}</div>`
        : '<p class="sub">模型没有返回最终回答。</p>';
    }
  }

  return { status, scores, versions, statistics, problems, report, sample, analysis,
           harness, graphStatus, DIMS };
})();
