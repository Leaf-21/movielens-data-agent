# 成员C 迭代三交付说明：链接分析与前端

- 交付人：成员C
- 日期：2026-12-02（补推荐接入与双算法对照）
- 对应任务书：`docs/迭代三/分工/成员C_链接分析与前端任务书.md`
- 对应需求：链接分析两种算法、前端 8 个功能区、系统测试与演示

## 一、结论先说

| 交付项 | 状态 | 说明 |
| --- | --- | --- |
| 两种链接分析工具 | 已完成 | `PageRank` + `Random Walk with Restart`，纯标准库，封装为可独立调用工具 |
| Agent 接入（注册/路由/执行/接口） | 已完成并打通 | 从 HTTP 到子进程工具到结果回传全链路可跑；改动清单见第五节，需成员B review |
| 前端：图谱状态区 | 已完成 | 读 `GET /api/graph/status`，就绪/未就绪/接口失败三态；未就绪时禁用三类入口 |
| 前端：链接分析区 | 已完成 | 目标、排名、分数语义、指标、图谱与投影来源、局限 |
| 前端：算法对照区 | 已完成 | 两算法并列 + Top-5 交集 + 明确"不能跨算法比较大小" |
| 前端：推荐区 / 图挖掘区 | 均已完成 | 图挖掘区展示真实 Louvain/LPA 结果；推荐区展示 Wide & Deep / KGAT 的真实推荐、图谱证据与算法对照（模型由 `train_recommenders.py` 在本机训练，`.pt` 按仓库策略不入库） |
| 前端：输入区与执行状态 | 已扩展 | 新增链接分析、图挖掘两种任务类型与各自的目标字段、top_k、图谱版本；推荐支持目标用户、top_k、排除电影与图谱版本；未就绪时一并禁用 |
| 测试 | 已完成 | Python 109 用例 + Node 70 用例，全部通过（详见第七节） |
| 实验记录 | 已完成（真实图谱） | `reports/iteration3/链接分析实验记录-成员C.md`，数值来自真实图谱；含三种种子入口（电影/用户/主题）与 `restart_prob` 敏感性 |
| 真实图谱数值 | 已完成 | 本机用成员A 的 `graph_build.py` 重建 `20261201_001`（与 A 的 manifest 计数逐项一致），工具从 `RATED` 边现算协评投影 |
| 联调记录与演示流程 | 已补 | `docs/迭代三/交付/成员C_联调记录与演示流程.md` |

**仍属演示级待办**：浏览器手工 NOT_READY 演练与推荐/图挖掘/链接分析三类任务同版本的手工端到端演示。推荐、图挖掘、链接分析三条自动化链路均已跑通；本机已装 PyTorch 2.14.1+cpu 并训练出 `wide_deep.pt`（944 KB）/ `kgat.pt`（3.06 MB），`.pt` 按仓库策略不入库，换机器需重跑 `train_recommenders.py`。自动化测试在 WSL 下为 590 用例 0 失败；历史 Windows 沙箱的 `--only agent` 失败不适用于本环境。

真实数值的获取方式已落在代码里：`la_core.graph_from_kg()` 直接读
`data/graphs/<版本>/{nodes,edges}.jsonl` 的 `RATED` 边现算电影-电影协评投影
（`min_rating=4`、`timestamp<=T1`、`min_shared_users` 与 `weighting` 可调），
命令行加 `--kg-dir` 即可，不需要改代码、也不依赖成员B 的投影构建器。

跨模块阻塞已在本仓库工作区修好（需成员B review）：`graph_state.py` 改为
"`status.json` 与 `data/graphs/<版本>/manifest.json` 双源"，接受 `SUCCESS`/`PUBLISHED`；
`analysis.json` 的 `graph_version` 对齐到 `20261201_001`。真实图谱上已验证
`GET /api/graph/status` 返回 `SUCCESS`，链接分析与图挖掘任务都能建成功并跑完。
改动清单与验证方式见本文件第五、七节。

## 二、两种算法与选型依据

任务书要求在“随机游走、PageRank、Topic-Sensitive PageRank、基于 GNN 的链接分析”中任选两种，
且必须能在同一张图/同一投影版本上运行、能对“目标电影/目标用户/主题”给出结果。

选题：**PageRank（全局） + Random Walk with Restart（目标个性化）**

| 候选 | 是否采用 | 理由 |
| --- | --- | --- |
| PageRank | 采用 | 全局结构重要性基线；幂迭代实现简单、可解释、可给收敛与稳定性指标；课程导论 p22 主题图出现 PageRank |
| Random Walk with Restart | 采用 | 天然支持三类种子（目标电影 / 目标用户训练期高分电影 / 类型主题），与“个性化推荐/关联分析”的场景一致；主题种子形式即 Topic-Sensitive PageRank 的一般化 |
| Topic-Sensitive PageRank | 不单列 | 其“按主题偏置随机游走”的语义已由 RWR 的主题种子模式覆盖；单列会与原算法高度重复，无法形成有效对照 |
| 基于 GNN 的链接分析 | 不采用 | 无训练标签、无 GPU/torch 环境（仓库约定纯标准库、离线可复现），且节点嵌入类方法的“分数”难以逐条追溯到关系证据，不满足本任务“可回查证据链”的要求 |

**算法来源登记**：`analysis.json` 中 `algorithm_source` 直接引用论文的章节号，
`status` 为“已核对（文献）”——PageRank 引 Brin & Page (1998) §2.2/§4，
RWR 引 Tong, Faloutsos & Pan (2006) §2–§3，主题种子形式引 Haveliwala (2002) §3。
课程讲义目录中没有链接分析专章，因此**不登记讲义页码**，也不在报告里写“待补页码”。

两种算法的关系：RWR 在 `restart_prob → 0`（重启概率趋 0 时退化为纯随机游走）与
`restart_prob → 1` 之间连续调节“全局 vs 局部”，PageRank 可看作均匀重启的特例。
因此两者是同一内核 `power_iteration()` 的两种参数化，保证“同一张图、同一套数值口径”。

## 三、工具契约

工具名：`link_analysis_pagerank`、`link_analysis_random_walk`

### 3.1 调用方式

```bash
# 调度器调用（与迭代二工具一致：-I 隔离 + --request/--output）
python -I agent/tools/link_analysis/pagerank_tool.py --request req.json --output out.json
python -I agent/tools/link_analysis/random_walk_tool.py --request req.json --output out.json

# 人工排查（直接指定投影文件）
python agent/tools/link_analysis/random_walk_tool.py \
  --projection tests/fixtures/link_analysis_dev/dev-graph-v0.json \
  --target-movie 1 --top-k 10 --output agent/runtime/rw.json
```

退出码：`0` 成功（stdout 一行 `{"status":"SUCCESS","result_version":...,"output":...,"elapsed_ms":...}`）；
`2` 语义失败（stdout 一行 `{"status":"FAILED","error":{...}}`，不写输出文件）。

### 3.2 输入

| 字段 | 说明 |
| --- | --- |
| `projection_path` | 可选，投影 JSON 路径（开发/导出工件用） |
| `target_movie_id` / `target_user_id` / `topic` | 三选一；PageRank 可无目标，RWR 必须有且仅有一个 |
| `top_k` | 返回条数，1..100 |
| `parameters` | `damping`、`max_iter`、`tol`、`stability_trials`、`seed_weighting`、`include_seed`、`restart_prob` |
| `graph_version` / `projection_version` | 可选；给了就必须与图文件一致，否则 `VERSION_MISMATCH` |

### 3.3 输出信封（关键字段）

`algorithm`、`algorithm_name`、`algorithm_tool`、`algorithm_source`、`algorithm_version`、
`model_version`、`result_version`、`parameters`、`graph_version`、`projection_version`、
`data_version`、`profile_version`、`T1`/`T2`、`train_only`、`code_version`、`created_at`、
`dev_fixture`、`graph_source`、`projection_spec`、`projection_stats`、`target`、`ranking`、
`score_semantics`、`metrics`、`resource_usage`、`limitations`

`ranking[i]` = `{rank, node_id, node_type, title, genres, score, evidence{is_seed,
adjacent_to_seed, seed_neighbors, relations[{relation, source, target, weight,
shared_users}], definition}}`

### 3.4 错误码（异常状态，一律不返回默认排名）

`INVALID_REQUEST`、`INVALID_PARAMETER`、`VERSION_MISMATCH`、`EMPTY_PROJECTION`、
`UNKNOWN_MOVIE`、`UNKNOWN_USER`、`INSUFFICIENT_HISTORY`、`NO_VALID_CONNECTION`、
`DATA_UNAVAILABLE`、`ALGORITHM_FAILED`、`INTERNAL_ERROR`

## 四、分数语义（答辩时必须照此解释）

> 分数 = 加权随机游走在全图上停留于该电影的概率质量（PageRank 静止分布）。
> 它反映该电影在“共同高分共现”网络中的**全局结构重要性**，
> 不代表电影质量、评分高低或任何用户的偏好。

RWR 版本：

> 分数 = 带重启的随机游走（每次以 `restart_prob` 概率跳回种子）在该电影上停留的概率质量，
> 反映它与种子的**网络邻近程度（关联强度）**，不代表电影质量、流行度或用户偏好。

这两段文字由工具生成、随结果返回，前端**逐字展示**，不允许前端改写或加“推荐度”之类措辞。

## 五、对 Agent 的接入改动（需成员B review 后合并）

为把 link_analysis 接进现有编排，改了以下文件（均在本仓库工作区，未提交远端）：

| 文件 | 改动 | 原因 |
| --- | --- | --- |
| `agent/config/analysis.json` | 新增 `algorithms.link_analysis`（pagerank/random_walk 的 module/entry/parameters/algorithm_source/selection_rule/timeout_s）、`allowed_parameters.pagerank/random_walk`、`artifacts.link_analysis_dir` | 注册表以该文件为唯一真源，不登记则 `ALGORITHM_NOT_READY` |
| `agent/src/analysis_runner.py` | `CATEGORY_ENV_KEYS['link_analysis']`；`tool_payload()` 改为按类别取键（不再无条件读 `plan['user_ids']`/`plan['profile_version']`）；新增 `PROFILE_CATEGORIES`、`FIT_STAGES`、`PUBLISH_CATEGORIES`；`run_task` 不再强制链接分析建画像；失败落账记录真实环节 | 原 `tool_payload` 对**所有**非链路类别都读 `plan['user_ids']`，链接分析与图挖掘的 plan 都没有这个键，会 `KeyError` → `INTERNAL_ERROR`（图挖掘任务 `task_20261201_0027` 实测复现） |
| `agent/src/router_v3.py` | `plan_link_analysis()`、`LINK_SEED_FIELDS`、`_int_field()`，并在 `route()` 中分派 | 原先 link_analysis 走 `plan_not_implemented`，且算法名归一化后 `'randomwalk'` 永远匹配不上登记名 |
| `agent/src/api.py` | 新增 `GET /api/graph/status`；`/health` 的 `available_algorithms` 纳入“只登记了迭代三算法的类别”；建任务时把 `graph_status` 摘要写进 plan 并回传 | 前端需要图谱状态；否则下拉框里出现没有算法的“推荐/图谱构建” |
| `agent/src/graph_state.py` | 双源读取：`graph.status_file`（约定文件）或 `data/graphs/<版本>/manifest.json`（成员A 工件）；状态接受 `SUCCESS`/`PUBLISHED`；`train_cutoff` 缺失时由 `T1_epoch` 换算；显式 `status_file` 配置只认该文件 | 成员A 只产 manifest（`status:'PUBLISHED'`），不写 `status.json`，三类任务原本全部 `GRAPH_NOT_READY` |
| `agent/tools/link_analysis/la_core.py` | `--kg-dir`/`graph_from_kg()` 从 `RATED` 边现算投影；投影工件缓存（`graph.projection.artifacts_dir`）；`--export-projection`；复用 `artifact_path` | 成员A 的 `nodes/edges.jsonl` 不入库、本机无清洗快照时也要能跑 |

**语义约定（请 B 确认）**：链接分析任务不建画像、不读 `hadoop/output/clean`，
只依赖图谱/投影工件；`profile_version` 仅作版本口径透传，不代表读了画像。

## 六、前端改动

| 文件 | 改动 |
| --- | --- |
| `frontend/public/js/api.js` | 新增 `graphStatus()` |
| `frontend/public/js/app.js` | 任务类型 `link_analysis`/`graph_mining`；目标三选一联动；`top_k`；`buildLinkPayload()`/`buildGraphMiningPayload()`；图谱状态加载与“未就绪禁用两类入口”；健康检查后刷新图谱状态 |
| `frontend/public/js/render.js` | `graphStatus()`；链接分析排名表/指标/分数语义/目标/图谱与投影来源/算法对照；图挖掘社区摘要表/代表电影/结构统计/算法对照；`analysisSample()`/`analysisReport()` 的两种任务分支 |
| `frontend/public/index.html` | 图谱状态卡、链接分析输入区、图挖掘输入区、任务类型选项 |
| `frontend/public/style.css` | 图谱状态卡、分数语义框、排名表、社区卡片样式 |

前端遵守的硬约束：
- 所有数值来自接口；未完成/失败任务不显示任何占位数值；
- 分数语义逐字来自接口，不二次措辞；
- 图谱未就绪时 `link_analysis` 与 `graph_mining` 选项禁用并说明原因；
- 算法对照区明确写“两算法使用同一图谱版本与同一投影版本”“不能跨算法比较大小”；
- 图挖掘的模块度 Q 明确解释上下界与不可跨图比较，单社区（占比≥90%）时给出“几乎没有社区结构信息”的警告；
- 开发用小图（`dev_fixture=true`）在页面上显著提示“不得用于最终展示、报告或答辩”；
- 页面不回显服务器绝对路径（只显示来源类型与文件名）。

## 七、测试

| 测试 | 数量 | 结果 | 命令 |
| --- | --- | ---: | --- |
| 算法与工具单测 `tests/agent/test_link_analysis.py` | 37 | 通过 | `cd tests/agent && python -m unittest test_link_analysis` |
| 接入测试 `tests/agent/test_link_analysis_integration.py` | 19 | 通过 | 同上（换模块名） |
| 图谱前置检查 `tests/agent/test_graph_state.py` | 19 | 通过 | 覆盖 status.json 与 manifest 双源、六项检查的每条失败路径 |
| API 端到端 `tests/agent/test_link_analysis_api.py` | 7 | 通过 | 起真实 `api.py` 子进程 → 建任务 → 轮询 → 校验信封/错误态 |
| 注册/路由回归 `tests/agent/test_registry_router.py` | 23 | 通过 | 含 `link_analysis_pagerank/random_walk` 在册断言 |
| 前端渲染（链接分析） `tests/frontend/test_link_render.mjs` | 13 | 通过 | `node tests/frontend/test_link_render.mjs` |
| 前端渲染（图挖掘） `tests/frontend/test_graph_mining_render.mjs` | 13 | 通过 | `node tests/frontend/test_graph_mining_render.mjs` |
| 前端渲染（推荐） `tests/frontend/test_recommendation_render.mjs` | 11 | 通过 | `node tests/frontend/test_recommendation_render.mjs` |
| 前端接线回归 `tests/frontend/test_app_wiring.mjs` | 5 | 通过 | `node tests/frontend/test_app_wiring.mjs` |
| 前端回归（既有） | 28 | 通过 | `node tests/frontend/test_render.mjs`、`test_render_contract.mjs` |

合计：**Python 109 用例（含 skipped=2）+ Node 70 用例，全部通过**（2026-12-02 本机）；全量 590 用例 0 失败。

`python tests/run_all.py --only frontend` → **70 用例 0 失败**。

关于 `--only agent` 的 100 项失败：全部出现在使用 `tempfile.mkdtemp()` 的既有用例上。
本机处于受限沙箱（低完整性令牌），`tempfile` 以 0700 建的目录连本进程都无法遍历，
`shutil.rmtree` 报 `PermissionError: [WinError 5]`。用同一份 `_repo_main.zip` 解出的
**未改动代码**跑 `test_api`：18 用例、6 失败、20 错误，与改动后完全一致，
说明是环境问题而非本次改动引入。**在无沙箱的普通 Windows 环境请重跑一次
`python tests/run_all.py` 复核**，这一步不能省略。

## 八、复现步骤

```bash
# 1) 开发用小图（52 部电影）端到端
python tests/fixtures/link_analysis_dev/make_dev_graph.py
python tests/fixtures/link_analysis_dev/make_dev_config.py

# 2) 起服务（指向开发配置）
ML_ANALYSIS_CONFIG=tests/fixtures/link_analysis_dev/analysis-dev.json \
ML_LLM_DISABLE=1 python agent/src/api.py --port 8095

# 3) 建链接分析任务
curl -s -X POST http://127.0.0.1:8095/api/analysis/link-analysis/tasks \
  -H 'Content-Type: application/json' \
  -d '{"target_movie_id":1,"top_k":10}'

# 4) 打开前端（serve.py 反代到 8095）
python frontend/src/serve.py --port 8096 --api http://127.0.0.1:8095
```

## 九、风险与待办

1. **算法依据用文献页码**：`algorithm_source` 已改为引用论文章节
   （Brin & Page 1998 §2.2/§4、Tong 等 2006 §2–§3、Haveliwala 2002 §3），
   `status` 为“已核对（文献）”；不再登记讲义页码，报告中也不再出现“页码待补”。
2. **真实图谱数值已就绪**：本机用成员A 的 `graph_build.py` 重建了 `20261201_001`
   （与 A 的 manifest 计数逐项一致），实验记录中的数值来自真实图谱，不是 dev 小图。
   若换机器，用 `data/graphs/` 下的同名版本即可复现；图谱文件本身不入库。
3. **推荐区未做**：等 A 的推荐接口返回真实推荐与证据（`.pt` 权重未入库、本机无 torch），
   届时在 `render.js` 的 `analysisEntry` 增加分支，不动既有结构。
   图挖掘区已完成并接入真实结果。
4. **内存指标口径**：`resource_usage.peak_memory_kb` 为**进程峰值常驻内存**
   （Windows `PeakWorkingSetSize`，含读图与解释器基线，真实图谱约 0.4 GB）；
   早期用 `tracemalloc` 统计，会把百万级边的迭代放慢 20 倍以上，已移除。
5. **对照语义**：两种算法的分数不可跨算法比较大小，前端已声明；
   报告中也只能用“差异/排序相关性”描述，不能写“A 比 B 高 0.05 所以更好”。
6. **图挖掘的投影口径**：Graph Mining 工具从清洗快照重建投影，链接分析从知识图谱
   的 `RATED` 边现算，两者边权口径（共同用户数）+ 阈值（≥3 / ≥10）一致时
   `projection_version` 才可比；页面对“版本不同”的情况已提示“不可直接比较”。
7. **合并冲突已处理**：`analysis.json`、`tests/agent/test_registry_router.py`
   与成员A 的提交合并时人工解决；`test_registry_router.py` 里“不存在
   `link_analysis_*` 工具”的占位断言已改为“必须存在 `link_analysis_pagerank`/
   `link_analysis_random_walk`”，并把守卫对象改为 `graph_build_`。
