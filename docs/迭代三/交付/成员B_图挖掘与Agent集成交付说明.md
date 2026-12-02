# 成员B 迭代三交付说明

> 代码基线：迭代三开发分支（待合入）
> 范围：图挖掘（投影 + 两种社区发现）与 Agent 编排集成
> 对应任务书：`docs/迭代三/分工/成员B_图挖掘与Agent集成任务书.md`

## 一、交付清单对照

| 任务书要求 | 状态 | 位置 |
|---|---|---|
| 图投影定义与构建工具 | ✅ 已交付 | `agent/tools/graph_mining/projection.py` |
| 两种社区发现算法工具 | ✅ 已交付（PPT 页码：无）：Louvain + 模块度约束 LPA | `louvain_tool.py` / `lpa_tool.py` |
| 社区结果、代表性子图 | ✅ 已交付 | `result.py` + 实测报告 |
| 评价报告 | ✅ 已交付 | `reports/iteration3/图挖掘实验记录-成员B.md` |
| Agent 意图路由 | ✅ 四类意图均已接入（图谱状态 / 推荐 / 图挖掘 / 链接分析） | `agent/src/router_v3.py` |
| 工具注册 | ✅ 图挖掘 2 种（全库 12 种，迭代三 6 种） | `agent/config/analysis.json` |
| 任务状态管理 | ✅ 含 NOT_READY | `agent/src/models.py` |
| 三类任务统一响应封装 | ✅ 三类任务共用同一信封（推荐、链接分析工具已交付） | `result.py` |
| 工具调用日志、错误处理 | ✅ 已交付 | `graph_state.py` + 错误码 |
| 端到端联调记录 | ✅ 见本文件 §四 | — |
| 测试 | ✅ 37 项 | `tests/agent/test_graph_mining.py` |

## 二、代码结构

```
agent/tools/graph_mining/
├── gm_common.py        # 公共层：时间边界、图统计、子图抽取、版本派生、信封基座
├── projection.py       # 电影共现投影：从图谱 RATED 边构建，SPEC 登记来源/定义 + 指纹缓存
├── louvain_tool.py     # 算法一：模块度最大化（多层级 + 图聚合）
├── lpa_tool.py         # 算法二：模块度约束标签传播（确定性序，resolution 可调）
├── result.py           # 社区组装、结构统计、信封组装
└── （两个 *_tool.py 均含 run() + CLI 契约）

agent/src/
├── router_v3.py        # 迭代三四类意图路由（不侵入迭代二 router.py）
├── graph_state.py      # 图谱状态读取、前置检查（六项校验）
├── llm.py              # +classify_v3_category（意图判定）
├── errors.py           # +8 个迭代三错误码
├── models.py           # +NOT_READY 状态、+6 个阶段
└── api.py              # +三条迭代三路径

agent/config/
├── analysis.json       # +graph 段（graph_version/schema_version/投影默认参数）
│                       # +algorithms.graph_mining（louvain/lpa 登记）
└── prompts/system_route_v3.txt   # 迭代三意图分类 Prompt

tests/agent/test_graph_mining.py  # 37 项测试
reports/iteration3/图挖掘实验记录-成员B.md
```

## 三、关键设计决策

### 3.1 为什么用「共同高分」定义边

`Rating >= 4` 表示偏好成立。若把 1–3 分也算进共现，
会把"都不喜欢同一批电影"的用户连在一起——这种边在图挖掘里没有语义价值。
该选择登记在 `projection.py` 的 `SPEC` 中，改动会改变 `projection_version`。

投影的数据来源同样登记在 `SPEC`：`edges_from = knowledge_graph.RATED`、
`node_attrs_from = knowledge_graph.Movie`、`time_window = timestamp <= T1`。
构建前先过 `graph_state.check()`，扫描时断言 `rated_edges_after_t1 == 0`；
实测 3,443 个电影节点、1,883,564 条边，`projection_version = mp-1a5ffca0580d`
（graph_version = 20261201_002）。早期从清洗快照重建的版本（3,444 部 / 1,891,537 条）
已废弃；差异来自 13 个孤立用户不在图谱中（约 0.3% 的评分）。

### 3.2 为什么 Louvain 必须做「图聚合」

初版实现只做"同一张图上反复局部移动"，实测出现 **Q 从 0.078 掉到 0.053** 的
反常下降——因为同一层内反复移动会互相抵消。
改为标准 Louvain 的**分层聚合**后（社区折叠成超节点），Q 单调上升
0.0781 → 0.0794 → 0.0817（第 4 层无节点移动，收敛），并有 `monotone` 字段自检。

### 3.3 为什么 LPA 不是教科书版本

经典 LPA 用随机顺序更新以保证收敛，但**结果不可复现**；本项目初版改为固定 id 升序后，
又暴露出更严重的问题：在旧清洗快照投影上第 2 轮即吞成单一社区（3,124 个有边节点、Q=0），
社区发现失去区分度。合成图测试证明实现正确，这是 LPA 在高密度图上的典型失效模式；
经典 LPA 既无目标函数、也无分辨率参数，无法在不改边定义的前提下修复。

因此算法二升级为 **Barber & Clark (2009) 的模块度约束 LPA**：节点只在
“换标签能提高模块度”时移动，判据为 ΔQ（见实验记录 §3），`resolution`（γ）默认 1.0、
可调区间 [0.1, 10.0]；标签顺序仍固定为 id 升序、候选标签排序后比较，结果可复现。
信封用 `variant` / `objective` / `resolution` 明示变体，**不冒充原始 LPA**；
`analysis.json` 的 `algorithm_source` 与 `selection_rule` 同步登记。

### 3.4 为什么 `projection_version` 是派生的

```
projection_version = 'mp-' + sha256(kind|graph_version|spec)[:12]
```
同一份定义必然得到同一版本号，可核验；定义一改版本必变，
避免"同名不同内容"的投影被混用。

### 3.5 图谱前置检查的六道关

`graph_state.check()` 依次校验：
1. 状态登记存在（状态文件或图谱 manifest；否则 `GRAPH_NOT_READY`）
2. `status == SUCCESS`（图谱 manifest 为 `PUBLISHED`）
3. `validation.passed == true`
4. `graph_version` 与请求/登记一致（否则 `VERSION_MISMATCH`）
5. `train_cutoff` 与 rules.json 的 T1 一致（**防泄漏**）
6. 实体/关系计数非零（防"空图谱标 SUCCESS"）

**任何一关不过即拒绝，不降级为示例数据。**

### 3.6 投影缓存

冷构建约 25 s，因此按 `projection_version` + 图谱 manifest 指纹做 pickle 缓存
（默认 `agent/artifacts/graph_mining/projections/`，已 gitignore）。
命中约 0.55 s，`source_stats.cache` 如实记 `hit`/`miss`；图谱重发布、参数变化或
`SPEC` 变化都会使缓存失效，不会出现“同名不同内容”。

## 四、端到端联调记录

### 4.1 图谱未就绪（场景A）

```bash
curl -X POST localhost:8090/api/analysis/graph-mining/tasks \
  -H 'Content-Type: application/json' \
  -d '{"graph_version":"20261201_002","algorithm":"louvain"}'
```
返回：
```json
{"task_id": null, "status": "FAILED",
 "error": {"code": "GRAPH_NOT_READY",
           "message": "知识图谱尚未构建：未找到状态登记文件 ...",
           "stage": "GRAPH_CHECK"}}
```
✅ 拒绝且不建任务。（真实图谱已就绪；以上是临时移走状态文件时的实测返回，用于验证场景A。）

### 4.2 未登记算法（错误路径保留）

```json
{"task_id": null, "status": "FAILED",
 "error": {"code": "ALGORITHM_NOT_READY",
           "message": "算法 'spectral' 未在 analysis.json 登记..."}}
```
✅ 迭代三六种算法工具均已交付后，这条路径仍保留为防误调用的守卫。

### 4.3 版本不匹配

```json
{"code": "VERSION_MISMATCH",
 "message": "图谱版本 '20261201_999' 与登记值 '20261201_002' 不一致..."}
```
✅ 建任务时即拒绝。

### 4.4 迭代二未受影响

```bash
curl -X POST localhost:8090/api/analysis/clustering/tasks \
  -d '{"user_ids":[1161,1162],"algorithm":"kmeans","parameters":{"k":2}}'
# -> task_20261130_0001 PENDING ✅
```

### 4.5 算法真实运行

| 算法 | 社区数 | 模块度 Q | 已归属电影 | CLI 信封耗时 |
|---|---|---|---|---|
| Louvain | 324（4 个主社区 + 320 个单节点社区） | 0.0816602892 | 3,443 | 3,820 ms |
| 模块度约束 LPA | 3（1354 / 909 / 860） | 0.0909169704 | 3,123（另 320 部孤立，`isolated_count=320`） | 10,021 ms |

投影冷构建 24.89 s、缓存命中 0.55 s；信封耗时含算法与结果组装，纯算法单次测量
（3.59 s / 10.51 s）见实验记录 §4.1；与成员C 的 KG 投影**边集逐条相等**，
networkx 复算两种分区 Q 的误差 < 1e-10。详见 `reports/iteration3/图挖掘实验记录-成员B.md`。

## 五、测试

```bash
python3 tests/run_all.py          # 全套 574 用例，0 失败
```

其中图挖掘 37 项：
- 投影参数白名单、越界拒绝、图谱未就绪映射（6 项）
- 时间边界只从 rules.json 读取 + 训练期过滤（2 项）
- 图版本派生与不匹配（3 项）
- **Louvain 用合成图验证精确分出两个三角**（5 项）
- **模块度约束 LPA 合成图、确定性、resolution 校验与粒度**（8 项）
- 信封必需键、社区字段、版本变化（7 项）
- 真实投影、KG 来源字段、真实图上的两种算法（6 项）

**关键**：合成图测试（两个分离三角 + 弱桥边）证明两种算法实现正确；
真实图上两种算法均产出非退化结果（LPA 3 社区 / Q=0.0909），不再出现单社区。

## 六、遗留项与阻塞（如实登记）

| # | 项 | 状态 | 影响 | 归属 |
|---|---|---|---|---|
| 1 | 课程 Graph Mining PPT 未登记这两个算法 | 已定 | 页码填「无」，不声称"来自 Graph Mining PPT"；选型依据以文献出处与实测为准 | — |
| 2 | LPA 真实数据退化 | 已解决 | 已升级为模块度约束 LPA：3 社区 / Q=0.090917；`isolated_count` 明示未归属 | B（本轮） |
| 3 | 推荐工具未交付 | 已解决 | 成员A 已交付两种推荐工具，复用同一信封 | 成员A |
| 4 | 图谱构建未完成 | 已解决 | `20261201_002` 已 PUBLISHED 并通过校验，图挖掘真实运行 | 成员A |
| 5 | 链接分析工具未交付 | 已解决 | 成员C 已交付 pagerank / random_walk | 成员C |
| 6 | 迭代三追问未接入 | 已解决 | `explainer` 已支持三类分析结果与 `/ask` | B（本轮） |
| 7 | 投影每次重建（12.5s） | 已解决 | 指纹缓存：冷 24.89 s / 命中 0.55 s | B（本轮） |
| 8 | 前端未接入迭代三 | 已解决 | 成员C 已接入图挖掘/链接分析区（推荐区待权重） | 成员C |
| 9 | Louvain 每层一次局部移动，Q 低于穷尽式实现（约 0.0840） | 已知局限 | 保留现实现，报告如实记录，不与 LPA 简单比大小 | B |
| 10 | 与成员C 节点口径不同（B 3,443 / C 3,883） | 已声明 | 边集完全一致，社区规模不可直接比较 | B/C |

### 关于第 1 项

任务书 §2.2 要求"必须从 Graph Mining PPT 的社区发现算法中选择两种"。
经确认，课程 Graph Mining PPT **未登记**这两个算法的页码，故选型表与实验记录中
页码一栏一律填「无」，**不声称"来自课程 PPT"**。

本实现选的是 Louvain 与**模块度约束 LPA**，两者都是图挖掘的经典算法，文献出处已登记
（Blondel 2008 / Barber & Clark 2009 + Raghavan 2007），且均已实现、登记、可独立调用并通过测试。
选型依据以**文献出处与实测结果**为准，页码不作为本项的证据来源。

## 七、与成员A/C 的接口约定

### 7.1 依赖成员A：图谱状态登记文件

`graph_state.py` 按顺序读取两种登记来源：① `agent/artifacts/knowledge_graph/status.json`
（兼容旧约定）；② `data/graphs/<graph_version>/manifest.json`（成员A 的实际产物，
status 取 PUBLISHED / BUILDING / FAILED）。当前生效版本 `20261201_002` 走第 ② 种。
核心字段（manifest 归一化后）：

```json
{
  "graph_version": "20261201_002",
  "schema_version": "graph-schema-v1",
  "status": "PUBLISHED",
  "validation": {"passed": true},
  "entity_counts": {"user": 6025, "movie": 3883, "genre": 18},
  "relationship_counts": {"rated": 698039, "has_genre": 6408},
  "train_cutoff": "2000-11-22"
}
```

**`train_cutoff` 必须等于 T1（2000-11-22）**，否则视为可能混入验证期数据而拒绝；
状态文件缺失或 status 非 SUCCESS/PUBLISHED → `GRAPH_NOT_READY`。

### 7.2 提供给成员C：图挖掘结果结构

`communities[]` 每项含：
- `community_id` / `size` / `movie_ids`
- `genre_distribution`（类型占比）
- `representative_movies[{movie_id,title,genres,internal_weighted_degree}]`
- `summary` / `summary_basis`（口径原文，前端须可见）
- `structure_stats`（内部边数、密度、总权重）
- `subgraph{nodes, edges[{source,target,weight}], truncated}`
- 指标层：`metrics.modularity` / `n_communities` / `n_assigned_movies` /
  `largest_community_share`；LPA 另有 `variant` / `resolution` / `isolated_count`

前端渲染红线：
- `metrics.modularity` 为 `null` 时显示"不适用"，**不补 0**
- 单社区退化警告保留为防御性 UI；当前真实 LPA 结果为 3 社区，不再触发该警告
- 必须展示 `summary_basis`（"代表电影=社区内加权度最高"这一口径）
- **不得**把社区归属解释为电影的真实类别

## 八、如何验证本交付

```bash
# 1) 全套测试
python3 tests/run_all.py

# 2) 单独跑图挖掘测试
cd tests/agent && python3 -m unittest test_graph_mining -v

# 3) 两种工具独立调用
printf '{"graph_version":"20261201_002","algorithm":"louvain","parameters":{}}' > /tmp/req.json
python3 -I agent/tools/graph_mining/louvain_tool.py \
    --request /tmp/req.json --output /tmp/out.json

# 4) 查看实验报告
cat reports/iteration3/图挖掘实验记录-成员B.md

# 5) 冷/热投影耗时（缓存位于 agent/artifacts/graph_mining/projections/，已 gitignore）
#    删除缓存后首次运行约 25 s，之后约 0.55 s
```
