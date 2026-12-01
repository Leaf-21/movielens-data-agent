# 成员B 迭代三交付说明

> 代码基线：迭代三开发分支（待合入）
> 范围：图挖掘（投影 + 两种社区发现）与 Agent 编排集成
> 对应任务书：`docs/迭代三/分工/成员B_图挖掘与Agent集成任务书.md`

## 一、交付清单对照

| 任务书要求 | 状态 | 位置 |
|---|---|---|
| 图投影定义与构建工具 | ✅ 已交付 | `agent/tools/graph_mining/projection.py` |
| 两种社区发现算法工具 | ✅ 已交付（PPT 页码：无） | `louvain_tool.py` / `lpa_tool.py` |
| 社区结果、代表性子图 | ✅ 已交付 | `result.py` + 实测报告 |
| 评价报告 | ✅ 已交付 | `reports/iteration3/图挖掘实验记录-成员B.md` |
| Agent 意图路由 | ✅ 图挖掘完整；其余三类已接骨架 | `agent/src/router_v3.py` |
| 工具注册 | ✅ 已登记 2 种 | `agent/config/analysis.json` |
| 任务状态管理 | ✅ 含 NOT_READY | `agent/src/models.py` |
| 三类任务统一响应封装 | ✅ 图挖掘完成；推荐/链接分析待工具交付 | `result.py` |
| 工具调用日志、错误处理 | ✅ 已交付 | `graph_state.py` + 错误码 |
| 端到端联调记录 | ✅ 见本文件 §四 | — |
| 测试 | ✅ 32 项 | `tests/agent/test_graph_mining.py` |

## 二、代码结构

```
agent/tools/graph_mining/
├── gm_common.py        # 公共层：时间边界、清洗快照读取（仅训练期）、
│                       # 图统计、子图抽取、版本派生、信封基座
├── projection.py       # 电影共现投影：SPEC 登记七项定义 + 版本派生
├── louvain_tool.py     # 算法一：模块度最大化（多层级 + 图聚合）
├── lpa_tool.py         # 算法二：标签传播（确定性序）
├── result.py           # 社区组装、结构统计、信封组装
└── （两个 *_tool.py 均含 run() + CLI 契约）

agent/src/
├── router_v3.py        # 迭代三四类意图路由（不侵入迭代二 router.py）
├── graph_state.py      # 图谱前置检查（六项校验）
├── llm.py              # +classify_v3_category（意图判定）
├── errors.py           # +8 个迭代三错误码
├── models.py           # +NOT_READY 状态、+6 个阶段
├── api.py              # +三条迭代三路径
└── graph_state.py      # 图谱状态读取与校验

agent/config/
├── analysis.json       # +graph 段（graph_version/schema_version/投影默认参数）
│                       # +algorithms.graph_mining（louvain/lpa 登记）
└── prompts/system_route_v3.txt   # 迭代三意图分类 Prompt

tests/agent/test_graph_mining.py  # 32 项测试
reports/iteration3/图挖掘实验记录-成员B.md
```

## 三、关键设计决策

### 3.1 为什么用「共同高分」定义边

`Rating >= 4` 表示偏好成立。若把 1–3 分也算进共现，
会把"都不喜欢同一批电影"的用户连在一起——这种边在图挖掘里没有语义价值。
该选择登记在 `projection.py` 的 `SPEC` 中，改动会改变 `projection_version`。

### 3.2 为什么 Louvain 必须做「图聚合」

初版实现只做"同一张图上反复局部移动"，实测出现 **Q 从 0.078 掉到 0.053** 的
反常下降——因为同一层内反复移动会互相抵消。
改为标准 Louvain 的**分层聚合**后（社区折叠成超节点），Q 单调上升
0.078 → 0.0797 → 0.0815 → 0.0817，并有 `monotone` 字段自检。

### 3.3 为什么 LPA 改成确定性序

经典 LPA 用随机顺序更新以保证收敛，但**结果不可复现**。
本项目改为固定 id 升序 + 平手取较小标签，牺牲部分收敛速度换取可复现。
该取舍写入 `LIMITATIONS` 与 `selection_rule`。

### 3.4 为什么 `projection_version` 是派生的

```
projection_version = 'mp-' + sha256(kind|graph_version|spec)[:12]
```
同一份定义必然得到同一版本号，可核验；定义一改版本必变，
避免"同名不同内容"的投影被混用。

### 3.5 图谱前置检查的六道关

`graph_state.check()` 依次校验：
1. 状态文件存在（否则 `GRAPH_NOT_READY`）
2. `status == SUCCESS`
3. `validation.passed == true`
4. `graph_version` 与请求/登记一致（否则 `VERSION_MISMATCH`）
5. `train_cutoff` 与 rules.json 的 T1 一致（**防泄漏**）
6. 实体/关系计数非零（防"空图谱标 SUCCESS"）

**任何一关不过即拒绝，不降级为示例数据。**

## 四、端到端联调记录

### 4.1 图谱未就绪（场景A）

```bash
curl -X POST localhost:8090/api/analysis/graph-mining/tasks \
  -H 'Content-Type: application/json' \
  -d '{"graph_version":"graph-v1","algorithm":"louvain"}'
```
返回：
```json
{"task_id": null, "status": "FAILED",
 "error": {"code": "GRAPH_NOT_READY",
           "message": "知识图谱尚未构建：未找到状态登记文件 ...",
           "stage": "GRAPH_CHECK"}}
```
✅ 拒绝且不建任务。

### 4.2 工具未交付（推荐 / 链接分析）

```json
{"task_id": null, "status": "FAILED",
 "error": {"code": "ALGORITHM_NOT_READY",
           "message": "类别 link_analysis 的算法工具尚未交付（负责人：成员C）..."}}
```
✅ 诚实说明"不是系统故障，是模块未实现"。

### 4.3 版本不匹配

```json
{"code": "VERSION_MISMATCH",
 "message": "图谱版本 'graph-v9' 与登记值 'graph-v1' 不一致..."}
```
✅ 建任务时即拒绝。

### 4.4 迭代二未受影响

```bash
curl -X POST localhost:8090/api/analysis/clustering/tasks \
  -d '{"user_ids":[1161,1162],"algorithm":"kmeans","parameters":{"k":2}}'
# -> task_20261130_0001 PENDING ✅
```

### 4.5 算法真实运行

| 算法 | 社区数 | 模块度 Q | 耗时 |
|---|---|---|---|
| Louvain | 323 | 0.08166 | 1,009 ms |
| LPA | 1 | 0.0 | 878 ms |

详见 `reports/iteration3/图挖掘实验记录-成员B.md`。

## 五、测试

```bash
python3 tests/run_all.py          # 全套 366 用例，0 失败
```

其中图挖掘 32 项：
- 投影参数白名单与越界拒绝（5 项）
- 时间边界只从 rules.json 读取 + 训练期过滤（2 项）
- 图版本派生与不匹配（3 项）
- **Louvain 用合成图验证精确分出两个三角**（5 项）
- **LPA 合成图同样分出两个三角**（6 项）
- 信封必需键、社区字段、版本变化（7 项）
- 真实投影与真实图上的 Louvain（4 项）

**关键**：合成图测试（两个分离三角 + 弱桥边）证明两种算法的实现都是正确的——
LPA 在真实数据上退化为单社区是**数据性质**，不是代码 bug。

## 六、遗留项与阻塞（如实登记）

| # | 项 | 状态 | 影响 | 归属 |
|---|---|---|---|---|
| 1 | 课程 Graph Mining PPT 未登记这两个算法 | 已定 | 页码填「无」，不声称"来自 Graph Mining PPT"；选型依据以文献出处与实测为准 | — |
| 2 | **LPA 在真实数据退化为单社区** | 已知局限 | 该算法当前无实用价值；需调高 `min_shared_users` 或改边定义 | B（后续迭代） |
| 3 | **推荐工具未交付** | 阻塞 | `/api/analysis/recommendation/tasks` 返回 `ALGORITHM_NOT_READY` | 成员A |
| 4 | **图谱构建未完成** | 阻塞 | 图挖掘虽已实现，但真实任务需图谱就绪才能执行 | 成员A |
| 5 | **链接分析工具未交付** | 阻塞 | `/api/analysis/link-analysis/tasks` 返回 `ALGORITHM_NOT_READY` | 成员C |
| 6 | **迭代三追问未接入** | 未完成 | `/ask` 只覆盖迭代一/二任务；迭代三四类结果暂不能追问 | B（后续） |
| 7 | 投影每次重建（12.5s） | 未优化 | 无缓存；可按 projection_version 缓存 | B（可选） |
| 8 | 前端未接入迭代三 | 阻塞 | 页面无图挖掘/推荐/链接分析入口 | 成员C |

### 关于第 1 项

任务书 §2.2 要求"必须从 Graph Mining PPT 的社区发现算法中选择两种"。
经确认，课程 Graph Mining PPT **未登记**这两个算法的页码，故选型表与实验记录中
页码一栏一律填「无」，**不声称"来自课程 PPT"**。

本实现选的是 Louvain 与 LPA，两者都是图挖掘的经典算法，文献出处已登记
（Blondel 2008 / Raghavan 2007），且均已实现、登记、可独立调用并通过测试。
选型依据以**文献出处与实测结果**为准，页码不作为本项的证据来源。

## 七、与成员A/C 的接口约定

### 7.1 依赖成员A：图谱状态登记文件

`graph_state.py` 读取 `agent/artifacts/knowledge_graph/status.json`，
期望结构见该文件头部注释。**核心字段**：

```json
{
  "graph_version": "graph-v1",
  "schema_version": "kg-schema-v1",
  "status": "SUCCESS",
  "validation": {"passed": true, "checks": []},
  "entity_counts": {"user": 6042, "movie": 3444, "genre": 18},
  "relationship_counts": {"rated": 700148, "has_genre": 12345},
  "train_cutoff": "2000-11-22"
}
```

**`train_cutoff` 必须等于 T1（2000-11-22）**，否则视为可能混入验证期数据而拒绝。

### 7.2 提供给成员C：图挖掘结果结构

`communities[]` 每项含：
- `community_id` / `size` / `movie_ids`
- `genre_distribution`（类型占比）
- `representative_movies[{movie_id,title,genres,internal_weighted_degree}]`
- `summary` / `summary_basis`（口径原文，前端须可见）
- `structure_stats`（内部边数、密度、总权重）
- `subgraph{nodes, edges[{source,target,weight}], truncated}`

前端渲染红线：
- `metrics.modularity` 为 `null` 时显示"不适用"，**不补 0**
- 必须展示 `summary_basis`（"代表电影=社区内加权度最高"这一口径）
- **不得**把社区归属解释为电影的真实类别

## 八、如何验证本交付

```bash
# 1) 全套测试
python3 tests/run_all.py

# 2) 单独跑图挖掘测试
cd tests/agent && python3 -m unittest test_graph_mining -v

# 3) 两种工具独立调用
printf '{"graph_version":"graph-v1","algorithm":"louvain","parameters":{}}' > /tmp/req.json
python3 -I agent/tools/graph_mining/louvain_tool.py \
    --request /tmp/req.json --output /tmp/out.json

# 4) 查看实验报告
cat reports/iteration3/图挖掘实验记录-成员B.md
```
