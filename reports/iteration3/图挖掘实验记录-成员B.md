# 迭代三图挖掘实验记录（成员B）

> 代码基线：迭代三开发分支本地工作副本（2026-12-02）
> 口径：`graph_version = 20261201_002`，`projection_version = mp-1a5ffca0580d`
> 投影来源：成员A 已校验知识图谱 `data/graphs/20261201_002/`（manifest status=PUBLISHED）
> 数据：图谱 `RATED` 边，**仅训练期（timestamp <= T1 = 2000-11-22）**
> 所有数字均为本机真实运行产物（WSL2 / Python 3.10.12 / 纯标准库），非示例。

## 0. 结论摘要

| 项目 | 结果 |
|---|---|
| 投影 | 3,443 个电影节点、1,883,564 条无向加权边，密度 0.31788，`mp-1a5ffca0580d` |
| 投影来源可追溯 | `spec.edges_from = knowledge_graph.RATED`；manifest sha256、T1、扫描/保留计数全部写入信封 |
| 算法一 Louvain | 324 个社区，Q = **0.0816602892**，4 个层级，3.59 s |
| 算法二 模块度约束 LPA | 3 个社区（1354 / 909 / 860），Q = **0.0909169704**，21 轮收敛，10.51 s |
| 正确性交叉验证 | networkx 3.4.2 复算两种分区 Q，误差 < 1e-10；与成员C 的 KG 投影边集**逐边相等** |
| 投影耗时 | 冷构建 24.89 s；缓存命中 0.55 s（缓存 73.4 MiB，已 gitignore） |

## 1. 图投影定义

| 项 | 取值 |
|---|---|
| 投影种类 | `movie-co-rating`（电影共现图） |
| 节点 | Movie，来自 `knowledge_graph.Movie`；仅含训练期有 `Rating >= 4` 记录的电影 |
| 边 | 无向；两电影被同一用户在训练期都评 `>= 4` 分 |
| 边来源 | `knowledge_graph.RATED`（不读清洗快照重建） |
| 权重 | 共现用户数（整数） |
| 方向 | 无向（`u < v` 只存一次，无自环） |
| 过滤 | 权重 `>= min_shared_users`（默认 3） |
| 孤立节点 | 保留在节点表，**不参与**社区发现，如实统计 |
| 时间范围 | `timestamp <= T1`；构建前断言 `rated_edges_after_t1 == 0` |
| `projection_version` | 由 (kind, graph_version, spec) 的 sha256 前 12 位派生 |

`SPEC` 新增 `edges_from` / `node_attrs_from` / `time_window` 三项，直接写进信封，
因此“这条边从图谱哪类关系来”可随结果回查，而不是只留一个邻接矩阵。

**为什么用「共同高分」而非「共同评分」**：`Rating >= 4` 表示偏好成立；
若把 1–3 分也算进来，会把“都不喜欢”的用户连在一起，这种边在图挖掘里没有语义价值。

### 1.1 缓存与失效

投影冷构建约 25 s，因此加了本地 pickle 缓存（`agent/artifacts/graph_mining/projections/`，
已写入 `.gitignore`）。缓存键 = `projection_version` + 知识图谱 manifest 指纹
（graph_version / T1 / 输入文件行数与 sha256 派生）；图谱重发布、参数变化或 `SPEC` 变化
都会使缓存失效。命中时 `source_stats.cache = 'hit'`，冷构建写 `'miss'`，不会把缓存
命中伪装成重新计算。

## 2. 投影实测

| 指标 | 值 |
|---|---|
| 图谱 `RATED` 边总数 | 698,039 |
| `rated_edges_after_t1`（必须为 0） | 0 |
| 低分边（`Rating < 4`） | 291,309 |
| 高分边（`Rating >= 4`） | 406,730 |
| 训练期评分行数 | 698,039 |
| 有高分记录的电影 | 3,443 |
| 候选边对（共现过） | 3,312,437 |
| 保留边（权重 >= 3） | 1,883,564 |
| 节点数 | 3,443 |
| 边数 | 1,883,564 |
| 密度 | **0.31787948** |
| 平均度 / 最大度 | 1,094.14 / 2,901 |
| 孤立节点 | 320 |
| 总权重（共现用户数之和） | 35,507,445 |
| 投影耗时 | 冷 24.89 s；缓存命中 0.55 s |
| `projection_version` | `mp-1a5ffca0580d` |

**与旧口径的差异（不是 bug）**：上一版投影从清洗快照 `ratings.dat` 重建，得到
3,444 部电影 / 1,891,537 条边；改为从知识图谱取 `RATED` 边后为 3,443 部 / 1,883,564 条。
差异来自 13 个孤立用户在知识图谱中不存 User 节点（其 2,109 条评分未进入 `RATED`，约占 0.3%）。
本迭代以**图谱为唯一事实源**，成员C 的链接分析投影同样来自图谱，两个任务因此天然同源。

**与成员C 的投影交叉核对**（同一 `graph_version`，同 `min_rating=4`、`min_shared_users=3`）：
- 边集**逐条相等**：1,883,564 条边及权重完全一致；
- 节点数不同（B 3,443 / C 3,883）：B 只保留有高分记录的电影，C 保留全部 Movie 节点（含 760 部孤立电影）。
  两边在 `projection_version` 与页面提示中已声明“节点口径不同，社区规模不可直接比较”。

**密度 0.318 说明什么**：这是高密度图——平均每部电影与约 1/3 的其它电影有共现边，
热门电影（如 Star Wars）几乎与所有电影被同一批用户评过。社区边界因此模糊，
两种算法的 Q 都不高，这是数据本身的性质，不是实现缺陷。

## 3. 算法选型

| 项 | 算法一 | 算法二 |
|---|---|---|
| 名称 | Louvain（模块度最大化，多层级 + 图聚合） | Modularity-constrained Label Propagation（模块度约束标签传播，确定性序） |
| 类别 | 凝聚式 / 模块度优化 | 邻域标签共识 + 模块度增益判据 |
| 文献出处 | Blondel et al., J. Stat. Mech. 2008 | Barber & Clark, Phys. Rev. E 80, 026130 (2009)；原始 LPA：Raghavan et al., Phys. Rev. E 76 (2007) |
| PPT 页码 | 无（课程 Graph Mining PPT 未登记这两个算法） | 无（同上） |
| 关键参数 | `resolution=1.0`、`max_levels=10`、`min_delta_q=1e-7` | `max_iter=50`、`min_community_size=2`、`resolution=1.0` |
| 实现 | 纯标准库，无 networkx 依赖 | 纯标准库 |
| 优化目标 | 模块度 Q | 模块度增益 ΔQ（每轮取 ΔQ 最大的标签） |

**为什么算法二不是教科书 LPA**：上一版实现的是经典 LPA（邻域多数投票）。在真实共现图上
它第 2 轮就吞成单一社区（旧清洗快照投影的 3,124 个有边节点、Q=0），社区发现失去区分度；合成图测试证明实现本身正确，
这是 LPA 在高密度图上的典型失效模式。经典 LPA 没有目标函数、也没有可调分辨率，
无法在不改边定义的前提下修复。

因此本迭代把算法二升级为 **Barber & Clark (2009) 的模块度约束 LPA**：
节点只在“换标签能提高模块度”时才移动，判据为

```
ΔQ = (k_u,c - k_c,u)/m - γ·[((tot_c + k_u)² - tot_c²) + ((tot_c,u - k_u)² - tot_c,u²)] / (4m²)
```

其中 `γ = resolution`（默认 1.0）。这样既保留标签传播的局部、近线性特点，又让 Q 成为
算法**直接优化**的量，同时获得可调分辨率；标签更新仍按电影 ID 升序、候选标签排序后逐个比较，
结果确定可复现。算法名、`variant`、`objective`、`resolution` 均已写入信封与
`analysis.json` 的 `algorithm_source / selection_rule`，不冒充成原始 LPA。

**关于 PPT 页码**：已确认课程 Graph Mining PPT 未登记这两个算法的页码，故一律填「无」，
**不声称“来自课程 PPT”**。选型依据以文献出处与实测结果为准。

## 4. 实测结果

### 4.1 同一投影上的两算法对照

| 指标 | Louvain | 模块度约束 LPA |
|---|---|---|
| 社区数 | 324（4 个主社区 + 320 个单节点社区） | 3 |
| 模块度 Q | 0.0816602892 | **0.0909169704** |
| 最大社区 | 919 部（26.69%） | 1,354 部（43.36%） |
| 已归属电影 | 3,443 | 3,123（另 320 部孤立电影未归属，信封 `metrics.isolated_count` 明示） |
| 中位社区规模 | 1 | 909 |
| 收敛 | 4 层，Q 单调不降 | 21 轮，`converged=true` |
| 纯算法耗时 | 3.59 s | 10.51 s |
| 代表电影（最大社区） | Star Wars V、Matrix、Raiders | Star Wars V、Star Wars IV、Raiders |

**Q 怎么读**：两种算法给出的是**不同粒度**的划分。Q 在高密度图上偏向粗划分，
所以 LPA 的 3 个巨型社区 Q 更高（0.0909），但区分度弱；Louvain 的 4 个主社区
（Action/Thriller、Drama/Comedy、Drama/Romance、Comedy/Children's）更细，更利于展示
“社区摘要 + 代表电影”。**不能因为 0.0909 > 0.0817 就说 LPA 更好**，两者社区数相差两个数量级。

### 4.2 Louvain 各层

| 层 | 移动节点数 | 社区数 | Q |
|---|---|---|---|
| 1 | 3,123 | 389 | 0.0781121772 |
| 2 | 69 | 328 | 0.0793964956 |
| 3 | 5 | 324 | 0.0816602892 |
| 4 | 0 | 324 | 0.0816602892（收敛） |

4 个主社区摘要（真实信封原文）：

| 社区 | 规模 | 主要类型 Top3 | 代表电影 |
|---|---|---|---|
| 0 | 919 | Action 41.9%、Thriller 25.9%、Comedy 24.9% | Star Wars V、Matrix、Raiders |
| 1 | 826 | Drama 56.5%、Comedy 33.2%、Romance 13.1% | American Beauty、Fargo、Silence of the Lambs |
| 2 | 811 | Drama 52.2%、Comedy 25.5%、Romance 14.5% | Star Wars IV、Godfather、Casablanca |
| 3 | 567 | Comedy 51.7%、Drama 37.9%、Children's 28.6% | Toy Story、Forrest Gump、Big |

社区 1 与社区 2 都以 Drama 为主，说明**类型不是划分依据**，划分来自共现行为；
页面与报告都不得把社区归属解释成电影的真实类别。

### 4.3 LPA 三个社区

| 社区 | 规模 | 主要类型 Top3 | 代表电影 |
|---|---|---|---|
| 0 | 1,354 | Comedy 38.6%、Action 28.0%、Drama 19.9% | Star Wars V、Star Wars IV、Raiders |
| 1 | 909 | Drama 45.3%、Comedy 23.1%、Thriller 12.0% | Godfather、Casablanca、Wizard of Oz |
| 2 | 860 | Drama 63.6%、Comedy 31.5%、Romance 18.5% | American Beauty、Fargo、Silence of the Lambs |

## 5. 参数敏感性：LPA 的 resolution

固定其它参数，只改 `resolution`（γ），同一投影上的实测：

| γ | 社区数 | Q（标准模块度） | 收敛轮数 | 最大社区 | 纯算法耗时 |
|---|---|---|---|---|---|
| 1.0 | 3 | 0.0909169704 | 21 | 1,354 | 10.51 s |
| 1.2 | 18 | 0.0728269176 | 15 | 743 | 8.21 s |
| 1.5 | 73 | 0.0416403008 | 13 | 454 | 8.96 s |
| 2.0 | 190 | 0.0190124249 | 10 | 282 | 11.14 s |
| 3.0 | 342 | 0.0052009991 | 9 | 148 | 13.02 s |

γ 越大，合并惩罚越重，社区越细；表中 Q 是**标准 Q**（γ=1 公式）对非 1 划分的评价值，
所以随 γ 上升而下降，这是预期行为，不是“质量变差”。默认 `resolution=1.0` 与 Louvain
的默认分辨率对齐，便于横向对照；`allowed_parameters.lpa.resolution` 的合法区间为
`[0.1, 10.0]`，越界或非数值返回 `INVALID_PARAMETER`。

## 6. 正确性验证

| 验证 | 方法 | 结果 |
|---|---|---|
| Louvain 分区 Q | networkx 3.4.2 `community.modularity` 对同一分区复算 | 0.081660289166 vs 0.0816602892，误差 3.4e-11 |
| LPA 分区 Q | 同上（320 个孤立节点作为单例补全） | 0.090916970362 vs 0.0909169704，误差 3.8e-11 |
| 算法正确性 | 合成双三角图：两算法都应分出 {1,2,3} / {4,5,6} | 均正确；LPA 在 γ=10 时保持 6 个单例，证明 ΔQ 判据生效 |
| 边集一致性 | 与成员C `la_core.graph_from_kg` 的 1,883,564 条边逐条比较 | 完全相等（权重一致） |
| 确定性 | 同输入重复运行，比较 `community` 与 Q | 完全一致（两算法均有测试） |
| 训练期约束 | 构建时断言 `rated_edges_after_t1 == 0`；测试断言 Q 只来自训练期边 | 通过 |

## 7. 资源开销

| 环节 | 耗时 / 占用 |
|---|---|
| 投影冷构建（含扫描 698,039 条图谱 RATED 边） | 24.89 s |
| 投影缓存命中 | 0.55 s |
| 缓存文件 | `projection-mp-1a5ffca0580d.pkl`，76,956,824 字节（73.4 MiB） |
| Louvain（CLI 信封，含结果组装） | 3,820 ms（纯算法单次 3.59 s） |
| LPA（γ=1.0，CLI 信封） | 10,021 ms（纯算法单次 10.51 s） |
| γ 扫描 5 个取值 | 8.2 – 13.0 s / 次 |

环境：WSL2 Ubuntu 22.04，Python 3.10.12，纯标准库实现（无 numpy / networkx 运行时依赖；
networkx 仅用于离线交叉验证）。

## 8. 复现

```bash
# 两种算法独立调用（CLI 子进程协议）
printf '{"graph_version":"20261201_002","algorithm":"louvain","parameters":{}}' > req-louvain.json
printf '{"graph_version":"20261201_002","algorithm":"lpa","parameters":{"resolution":1.0}}' > req-lpa.json
python3 -I agent/tools/graph_mining/louvain_tool.py --request req-louvain.json --output out-louvain.json
python3 -I agent/tools/graph_mining/lpa_tool.py     --request req-lpa.json     --output out-lpa.json

# 删掉缓存可复现冷构建
rm -f agent/artifacts/graph_mining/projections/projection-mp-1a5ffca0580d.pkl
```

全套测试：`python3 tests/run_all.py`（574 用例，含 37 项图挖掘测试）。

## 9. 已知局限（如实登记）

| # | 局限 | 影响 / 处理 |
|---|---|---|
| 1 | 课程 Graph Mining PPT 未登记这两个算法 | 页码填「无」，不声称“来自课程 PPT”；以文献出处与实测为准 |
| 2 | 经典 LPA 在真实数据上退化为单社区 | 已升级为模块度约束 LPA；信封 `variant / objective` 明示变体，不冒充原始 LPA |
| 3 | 投影密度 0.318 过高 | 社区边界模糊，Q 偏低；报告中按结构质量解释，不夸大 |
| 4 | Louvain 实现为每层一次局部移动 | Q 低于穷尽式 Louvain（离线探测多轮移动可得 Q≈0.0840），按“不改算法实现”决定保留，如实记录 |
| 5 | 320 部电影孤立 / 未归属 | Louvain 记为单节点社区，LPA 明确 `isolated_count=320`；两者都不删节点 |
| 6 | 投影冷构建 24.9 s、缓存 73.4 MiB | 已实现指纹缓存并 gitignore；换机器首次运行需重建 |
| 7 | 仅用训练期 | 验证/测试期关系未进入（符合规范，但可用边数受限） |
| 8 | 代表电影按内部加权度选 | 属结构性选择依据，不代表“最受欢迎”或“质量最高” |
| 9 | 与成员C 的节点口径不同 | B 只含有高分记录的电影，C 含全部 Movie；边集一致、节点数不同，已声明不可直接比较社区规模 |

## 10. 产物位置

| 内容 | 位置 |
|---|---|
| 投影与两算法实现 | `agent/tools/graph_mining/` |
| 算法登记 | `agent/config/analysis.json` 的 `algorithms.graph_mining` |
| 测试 | `tests/agent/test_graph_mining.py`（37 项） |
| 本报告 | `reports/iteration3/图挖掘实验记录-成员B.md` |
