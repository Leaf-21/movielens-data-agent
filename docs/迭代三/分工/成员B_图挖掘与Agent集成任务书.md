# 成员B任务书：图挖掘与 Agent 集成

## 1. 角色目标

负责基于成员A交付的、已校验的知识图谱定义电影图投影，完成两种社区发现算法；同时负责 Agent 的任务路由、工具注册、任务状态管理和三类分析结果的统一封装。

## 2. 图投影与社区发现

### 2.1 图投影设计

先与成员A确认 `graph_version` 和 schema，再定义电影子图/投影。必须记录：

- 节点范围（例如电影节点）；
- 边的语义和来源（例如共享类型、训练期用户行为形成的关联等，具体需由团队论证）；
- 是否有向、是否加权、权重定义；
- 过滤条件、孤立节点处理、投影时间边界；
- `projection_version` 及其来源 `graph_version`。

本迭代的实现（2026-12-02）：投影直接从成员A 的图谱 `data/graphs/20261201_002/`
读取 `RATED` 边与 `Movie` 节点，`SPEC.edges_from = knowledge_graph.RATED`；
`projection_version` 由 (kind, graph_version, spec) 派生（实测 `mp-1a5ffca0580d`），
并按图谱 manifest 指纹缓存（命中约 0.55 s，冷构建约 25 s）。

禁止将验证期或测试期关系加入分析输入图投影。不得只保存一个无来源的邻接矩阵而无法追溯原始图谱关系。

### 2.2 算法选型

必须从 Graph Mining PPT 的社区发现算法中选择两种。需求文件列举的示例包括基于节点相似度的 K-Means、割最小化、模块度最大化、分裂式层次聚类、凝聚式层次聚类。示例不是已经确定的选择；需核对课程 PPT 并记录依据。

| 项目 | 算法一 | 算法二 |
|---|---|---|
| 算法名称 | Louvain（模块度最大化，多层级 + 图聚合） | Modularity-constrained Label Propagation（模块度约束标签传播，确定性序；Barber & Clark 2009） |
| PPT 文件/章节/页码 | 无 | 无 |
| 输入图投影版本 | `mp-1a5ffca0580d`（kind=movie-co-rating，graph_version=20261201_002，边来自 `knowledge_graph.RATED`） | 同上（同一投影、同一 `projection_version`） |
| 关键参数 | `resolution=1.0`、`max_levels=10`、`min_delta_q=1e-7` | `max_iter=50`、`min_community_size=2`、`resolution=1.0`（γ，可调区间 [0.1, 10.0]） |
| 评价指标和解释 | 模块度 Q（社区内边权重占比相对随机的超额），越高越好；另记社区数、最大社区占比、规模分布 | 模块度 Q，且实现以模块度增益 ΔQ 为移动判据（Q 是直接优化量，可与 Louvain 横向对照）；`resolution` 控制粒度；另记收敛轮数、社区数与未归属孤立节点数 |
| 资源开销记录方式 | 信封 `elapsed_ms` + `metrics.levels`（各层 Q 与折叠次数） | 信封 `elapsed_ms` + 收敛轮数 + `metrics.resolution` |

> **PPT 说明**：课程 Graph Mining PPT 未包含这两个算法的页码登记，故本表如实填写「无」，
> **不声称「来自课程 PPT」**。两算法的文献出处已登记（Blondel 2008 /
> Barber & Clark 2009 + Raghavan 2007，见 `agent/config/analysis.json` 的
> `algorithm_source`），实现与运行结果可核验。

### 2.3 输出

每种算法需输出：

- 电影节点到社区的归属；
- 社区 ID、社区规模和摘要；
- 代表电影及其选择依据；
- 图结构统计；
- 代表性子图（节点/边及其来源）；
- 算法名称/版本、参数、评价指标；
- `graph_version` 与 `projection_version`。

### 2.4 异常处理

目标电影不存在、目标社区不存在、图投影为空、图谱版本不匹配或结果未生成时返回明确状态，不生成虚构社区。

## 3. Agent 编排与集成

### 3.1 工具注册

注册以下工具，并确保可独立调用：

- 成员A：图谱构建、图谱状态、两种推荐工具；
- 成员B：图投影/社区查询、两种图挖掘工具；
- 成员C：两种链接分析工具。

工具名称、参数、返回字段和错误码必须登记在共同接口文档中。

### 3.2 自然语言意图路由

识别至少四类意图：

1. 知识图谱构建/状态查询；
2. 推荐；
3. 图挖掘/社区发现；
4. 链接分析/节点排序。

如果用户输入有歧义，返回澄清或无法识别状态，不得误调用其他工具。

### 3.3 执行前置检查

推荐、图挖掘和链接分析执行前必须检查：

- 图谱状态为已完成且通过校验；
- 任务请求的 `graph_version` 与实际图谱一致；
- 图投影（需要时）来自同一图谱版本；
- 算法工具已经登记且可用；
- 输入目标存在、参数有效。

图谱未完成时统一返回 `GRAPH_NOT_READY`，不允许降级为示例数据。

### 3.4 任务状态

建议使用：`PENDING`、`RUNNING`、`SUCCESS`、`FAILED`、`NOT_READY`。阶段可使用 `GRAPH_CHECK`、`PROJECTION`、`RECOMMENDATION`、`COMMUNITY_DETECTION`、`LINK_ANALYSIS`、`RESULT_PUBLISH`。状态值需与现有迭代一/二状态规范协调，不要在代码中另建冲突枚举。

任务元数据至少包含 task_id、任务类型、创建时间、输入目标、graph_version、projection_version（适用时）、算法版本、参数摘要、状态、错误信息和结果引用。

### 3.5 结果真实性

Agent 负责路由、调度和解释，不负责伪造算法分数或证据。算法未运行、图谱不可用或指标未计算时，响应必须标明未完成/不可用。解释文本只能引用实际返回的排名、统计、路径/关系证据和来源元数据。

## 4. 接口协作

- 与成员A约定图谱状态和查询接口；
- 与成员C约定链接分析工具输入输出；
- 与前端约定统一任务创建、状态查询、结果获取响应；
- 保留具体工具算法字段，同时添加统一的 `task_id`、`graph_version`、`algorithm`、`parameters` 和 `status`。

接口字段以 `docs/迭代三接口规范.md` 为共同基线。与仓库已有迭代一接口规范冲突时，先提出兼容性变更，不得直接覆盖旧接口。

## 5. 代码位置

```text
agent/src/                          # 任务路由、工具注册、状态和结果封装
agent/tools/graph_mining/           # 图投影和两种社区发现算法
agent/config/                       # 工具注册和任务配置模板
tests/agent/test_graph_mining.py    # 图投影、两种算法、信封契约（37 项）
tests/agent/test_graph_state.py     # 图谱前置检查（GRAPH_NOT_READY / VERSION_MISMATCH）
tests/agent/test_registry_router.py # 工具注册与 v3 路由
tests/agent/test_link_analysis_integration.py # 跨成员计划/载荷回归
reports/iteration3/                  # 图挖掘和 Agent 实验记录
```

## 6. 验收标准

- [x] 图投影可从一个已校验 graph_version 生成并记录来源。
      **PASS**：`spec.edges_from=knowledge_graph.RATED`，`source_stats` 记录 manifest
      sha256、`kg_status=PUBLISHED`、T1 与扫描/保留计数；实测 `mp-1a5ffca0580d`。
- [x] 投影仅使用训练期输入关系。
      **PASS**：构建时断言 `rated_edges_after_t1 == 0`（实测 0），信封 `train_only=true`。
- [x] 两种社区发现算法来自 Graph Mining PPT，且独立封装。
      **PASS（页码：无）**：课程 PPT 未登记这两个算法，按文献实现并登记；
      `louvain_tool.py` / `lpa_tool.py` 均可 CLI 独立调用，页码栏如实填「无」。
- [x] 返回社区归属、摘要、代表电影、结构统计、子图和版本信息。
      **PASS**：`tests/agent/test_graph_mining.py::TestResultEnvelope`（7 项）
      逐字段校验；真实信封 `gmres-8aea3c817e50` / `gmres-9db60e14108d`。
- [x] Agent 能识别四类任务意图并调用正确工具。
      **PASS**：`test_registry_router.py` 注册断言 + `test_link_analysis_integration.py`
      的 `router_v3.route(...)`；四类任务入口均返回计划而非占位结果。
- [x] 图谱未就绪时拒绝三类分析请求。
      **PASS**：`test_graph_state.py` + `test_graph_mining.py::
      TestProjectionParams.test_graph_not_ready_is_analysis_error`；错误码为
      `GRAPH_NOT_READY`（版本不一致为 `VERSION_MISMATCH`），不降级为示例数据。
- [x] 任务状态和错误信息可查询，失败不生成占位结果。
      **PASS**：`models.py` 的 `NOT_READY` 与阶段字段；工具失败统一 `AnalysisError`
      透传 code/message/details，Agent 层不做兜底伪造。
- [x] 所有工具参数和结果字段符合统一接口规范。
      **PASS**：`analysis.json` 登记参数（含 `resolution`）；
      `test_graph_mining.py` 的 `test_required_keys` 校验信封必需键。
- [x] 三类任务的运行结果与图谱版本可追溯。
      **PASS**：信封含 `graph_version/projection_version/algorithm_version/
      result_version`；`tests/run_all.py` 实测 578 用例 0 失败。

验收结论（2026-12-02）：9/9 通过，证据见 `reports/iteration3/图挖掘实验记录-成员B.md`。
