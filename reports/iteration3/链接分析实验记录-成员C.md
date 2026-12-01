# 链接分析实验记录（成员C）

- 日期：2026-12-01
- 实验对象：`link_analysis` 类别的两种算法（PageRank / Random Walk with Restart）
- 对应交付：`docs/迭代三/交付/成员C_链接分析与前端交付说明.md`
- **本文件第 5、6 节的数值来自真实知识图谱 `la-local-001`，不是开发小图。**

## 1. 实验目的

1. 验证两种链接分析工具在同一张图、同一投影版本下都能给出可复现的排序、分数、收敛与开销；
2. 验证两者的分数差异确实来自“全局 vs 个性化”的算法语义，而不是实现差异；
3. 测定稳定性（边权扰动下的排序稳定性）、投影口径敏感性（边权定义）与错误状态行为，
   为前端与测试提供真实响应样例。

## 2. 环境与数据

### 2.1 运行环境

| 项 | 值 |
| --- | --- |
| 运行环境 | Windows，Python 3.13.7，纯标准库（无第三方依赖） |
| 代码版本 | 本仓库工作区（`code_version` 由工具自动写入，见每份信封） |
| 图谱版本 | `la-local-001`（由 `graph_build.py` 本地重建，与成员A 的 `20261201_001` 内容等价） |
| 清洗快照 | `movielens-1m-v2-clean-v1`（ratings 996,113 / movies 3,883 / users 6,025） |
| 时间窗口 | `timestamp <= T1 = 2000-11-22`（T1_epoch 974862386） |
| 评分阈值 | `min_rating = 4`；投影阈值与边权见 2.2 |
| 边语义 | 两部电影被同一用户在训练期各给过 ≥4 分 → 一条无向边 |

### 2.2 投影口径（由 `agent/tools/link_analysis/la_core.py::graph_from_kg` 现算）

直接从知识图谱的 `RATED` 边计算电影-电影协评投影，**不经过成员B 的投影构建器**，
以保证 `graph_version` 与推荐、图挖掘同源：

| 口径 | 取值 | 说明 |
| --- | --- | --- |
| 数据源 | `data/graphs/la-local-001/edges.jsonl` | 只读 `RATED`，`attributes.rating/timestamp` |
| 评分过滤 | `rating >= 4` | 保留 406,730 条高分评分 |
| 时间过滤 | `timestamp <= 974862386` | 训练期，验证/测试期不入图 |
| 建边 | 同一用户的高分电影两两相连 | 权重 = 满足条件的共同用户数 |
| 剪枝 | `min_shared_users` | 共同用户数低于阈值不建边 |
| 边权 | `count` / `cosine` | count = 共同用户数；cosine = count/√(n_a·n_b) |
| 投影版本 | `kp-<sha256(口径+graph_version)[:12]>` | `kp` = knowledge-graph projection，与 B 的 `mp-` 区分 |

两种口径各跑一组（其余参数相同），用于说明**边权定义对结论的影响**：

| 组 | `min_shared_users` | 边权 | 节点 | 边 | 密度 | 孤立节点 | 投影版本 |
| --- | ---: | --- | ---: | ---: | ---: | ---: | --- |
| A（默认口径） | 3 | count | 3,883 | 1,883,564 | 0.249912 | 760 | `kp-10b34dea85ba` |
| B（稀疏+余弦） | 10 | cosine | 3,883 | 833,883 | 0.110640 | 1,437 | `kp-…`（见信封） |

### 2.3 图谱可用性核对（为什么敢用这份图）

清洗快照的三个文件与 `data/DATASETS.md` 登记值逐一比对通过：

| 文件 | 行数 | SHA256 |
| --- | ---: | --- |
| `ratings.dat` | 996,113 | `82be75a4cf84…` |
| `movies.dat` | 3,883 | `7ffe7c6a5934…` |
| `users.dat` | 6,025 | `9497271cb958…` |

本地重建图谱与成员A 的 `20261201_001/manifest.json` 计数完全一致：
user 6,025 / movie 3,883 / genre 18；RATED 698,039 / HAS_GENRE 6,408；
异常 2,374；7 项校验全过；覆盖率 0.997517 / 0.935102 / 0.03190777。
因此 `la-local-001` 与成员A 的图谱**内容等价**，仅版本号不同。

## 3. 参数

| 参数 | PageRank | RWR | 说明 |
| --- | --- | --- | --- |
| `damping`（PageRank 的 d） | 0.85 | — | 与 RWR 的 `1-restart_prob` 对齐 |
| `restart_prob`（RWR 的 α） | — | 0.15 | 与 PageRank 的 `1-d` 对齐，便于对照 |
| `max_iter` | 100 | 100 | 上限，实际用 18 / 16 次 |
| `tol` | 1e-8 | 1e-8 | L1 残差阈值 |
| `top_k` | 10 | 10 | 返回条数 |
| `stability_trials` | 5 | 5 | 边权 ±5% 均匀扰动次数 |
| `seed_weighting` | — | `uniform` | 用户种子模式下可用 `rating` 按评分加权 |
| RWR 种子 | — | `target_movie_id = 1196`（Star Wars: Episode V，1979） | 说明“从一个具体电影出发”的个性化场景 |

实现口径：`x ← walk_prob · Pᵀx + (1-walk_prob) · restart`，`walk_prob = 1 - restart_prob`；
悬挂节点（度为 0）的质量按均匀分布再分配；PageRank 的 restart 为均匀分布，
RWR 的 restart 为种子上的归一化分布。两者共用同一 `power_iteration()` 内核，
只是 restart 向量不同——这是“同一张图、同一套数值口径”的实现保证。

## 4. 指标定义

| 指标 | 定义 |
| --- | --- |
| `iterations` / `converged` / `l1_residual` | 幂迭代次数、是否在 `max_iter` 内达到 `tol`、最后一次迭代的 L1 变化量 |
| `coverage` | 分数 > 0 的节点占比。PageRank 下悬挂/孤立节点会保留 `(1-d)/n` 的跳转质量，故可为 1.0；RWR 下只在种子可达的连通分量内非零 |
| `top_k_mass` | 前 k 名分数之和 / 全图分数之和，衡量分数集中度（**只能在同算法内比较，不能跨算法比较大小**） |
| `score_entropy_normalized` | 分数分布的归一化熵（除以 `log n_nonzero`），越小越集中 |
| `spearman_vs_weighted_degree` | 分数向量与加权度向量的 Spearman 秩相关（只在非零节点上计算），衡量“是否只是度排序” |
| `stability.mean_jaccard` | 边权 ±5% 扰动 `stability_trials` 次后，top-N 集合与基线的 Jaccard 均值 |
| `resource_usage.elapsed_ms` | 工具端到端墙钟时间（含读图 / 现算投影 / 迭代 / 指标 / 稳定性试验） |
| `resource_usage.peak_memory_kb` | 进程峰值常驻内存（Windows `PeakWorkingSetSize`；含读图与解释器基线）。**早期版本用 `tracemalloc`，会把百万级边的迭代放慢 20 倍以上，已移除**，故旧表里的 KB 级数字不可与本节比较 |

## 5. 结果（真实图谱 la-local-001）

### 5.1 汇总表（top_k=10，stability_trials=5，cosine@10）

| 指标 | PageRank | RWR（target_movie_id=1196） |
| --- | ---: | ---: |
| 迭代次数 | 18 | 16（在 tol=1e-8 边界，偶发 17） |
| 收敛 | 是 | 是 |
| L1 残差 | 3.445e-09 | 9.671e-09 |
| 非零分数节点 | 3,883 / 3,883 | 2,446 / 3,883 |
| coverage | 1.000000 | 0.629925 |
| top_k_mass | 0.017714 | 0.013969 |
| 归一化熵 | 0.935158 | 0.808194 |
| 与加权度 Spearman | 0.999923 | 0.999660 |
| 稳定性（5 次扰动）mean Jaccard | 1.000000 | 1.000000 |
| 耗时（迭代阶段） | 2,376 ms | 1,968 ms |
| 进程峰值内存 | 405.5 MB | 408.5 MB |
| `result_version` | `lares-d668f5681434` | `lares-3d9b3be8a446` |

注：以 `target_movie_id=1`（Toy Story）为种子时，RWR 的稳定性为 mean 0.927（min 0.818 / max 1.0）——
种子落在稠密片区，扰动更容易挤动 top-10 的第 9、10 名。

对照：count@3 口径下（1,883,564 条边）PageRank 迭代 13 次、残差 2.358e-09、
`spearman` 0.999848、`top_k_mass` 0.026865；RWR 迭代 13 次、coverage 0.804275、
`top_k_mass` 0.027074；单算法端到端约 5 s（读图约 2 s + 迭代约 3 s）。

### 5.2 Top-10 对照（cosine@10，同一图谱版本、同一投影版本）

| 排名 | PageRank（ID / 标题 / 分数） | RWR（ID / 标题 / 分数） |
| ---: | --- | --- |
| 1 | 2858 / American Beauty (1999) / 0.002071 | 260 / Star Wars: Episode IV (1977) / 0.001542 |
| 2 | 608 / Fargo (1996) / 0.002033 | 1198 / Raiders of the Lost Ark (1981) / 0.001494 |
| 3 | 1196 / Star Wars: Episode V (1980) / 0.001911 | 1240 / Terminator, The (1984) / 0.001421 |
| 4 | 593 / Silence of the Lambs (1991) / 0.001815 | 593 / Silence of the Lambs (1991) / 0.001372 |
| 5 | 260 / Star Wars: Episode IV (1977) / 0.001752 | 2571 / Matrix, The (1999) / 0.001369 |
| 6 | 2762 / Sixth Sense, The (1999) / 0.001640 | 1206 / Back to the Future (1985) / 0.001367 |
| 7 | 2571 / Matrix, The (1999) / 0.001639 | 608 / Fargo (1996) / 0.001365 |
| 8 | 110 / Léon (1994) / 0.001638 | 105 / E.T. (1982) / 0.001350 |
| 9 | 1198 / Raiders of the Lost Ark (1981) / 0.001610 | 1237 / Alien (1979) / 0.001348 |
| 10 | 587 / L.A. Confidential (1997) / 0.001603 | 110 / Léon (1994) / 0.001341 |

两者 top-10 交集 6 部。PageRank 面上是“普遍高分、跨类型的大众片”
（American Beauty / Fargo / Sixth Sense / L.A. Confidential），
RWR 面明显向种子 1196 的 Action·Adventure·Sci-Fi 邻域收拢
（Star Wars IV / Raiders / Terminator / Matrix / Back to the Future / Alien）。

### 5.3 开发小图上的冒烟结果（不作为结论）

52 节点 / 132 边的 `dev-graph-v0.json`（`projection_version=mp-aeec468d9ce0`、`dev_fixture=true`）：
PageRank 69 次迭代、`spearman` 0.894627、耗时 19 ms；RWR 83 次迭代、coverage 0.923077、
`spearman` 0.285537、耗时 17 ms。仅用于验证实现与契约，**不得写入报告结论或答辩材料**。

## 6. 结果分析

1. **在稠密协评图上，PageRank 退化为“流行度排行”**：count@3 口径下密度高达 0.25
   （每部电影平均近千个邻居），PageRank 与加权度 Spearman = 0.99985；
   换成 cosine@10（密度 0.11）仍是 0.99992。这不是实现错误，而是**投影口径决定的**：
   当边权主要由“有多少人共同喜欢”驱动时，隐式图本身就编码了流行度，
   全局随机游走只是把流行度再算一遍。报告必须如实写这一点，不能宣称“PageRank 发现了好电影”。
2. **RWR 的个性化在真实图上是可见的**：种子 1196 的 top-10 中 8 部是
   Action/Adventure/Sci-Fi 或与种子直接相连的高分片；与 PageRank 的 top-10 只有 6 部重合。
   每条结果都带 `evidence.relations`（与种子或与邻居的共同高分用户数），
   可以人工核验“它为什么排在这里”——这是把结构分数翻译成可解释证据的关键。
3. **coverage 差异来自算法语义，不是覆盖率缺陷**：PageRank 因跳转质量让全图非零（1.0）；
   RWR 的 0.6299 表示“种子可达且能分到质量的节点占比”，1437 部孤立电影永远拿不到质量。
   前端指标区已注明该定义，避免被误读为“PageRank 更全面”。
4. **稳定性第一次给出非平凡结果**：PageRank 的 top-10 在 ±5% 边权扰动下完全不变（Jaccard 1.0），
   而 RWR 的均值为 0.927（最低 0.818）——个性化排序对边权更敏感。
   这一差异本身可以作为“两种算法语义不同”的证据，也提醒演示时不要只展示单次运行。
5. **收敛很快、端到端可接受**：16–18 次迭代、残差 ~1e-9；单算法端到端约 5 秒
   （读投影约 2 秒 + 幂迭代约 3 秒）。早期版本用 `tracemalloc` 统计内存，会把同样的
   迭代拖到 74 秒（实测 3.0 s → 74.3 s），已弃用——这是“跑一次要几分钟”的真正原因。
6. **内存口径**：`peak_memory_kb` 现在是进程峰值常驻内存（约 405–409 MB，含读图与
   解释器基线），页面按此说明展示；它不是“算法本身的内存”，报告里不要那样写。

## 7. 错误状态实测

| 场景 | 返回 |
| --- | --- |
| `target_movie_id` 不存在 | `UNKNOWN_MOVIE`，HTTP 200 + `status=FAILED`，不产出任何排名 |
| 既不给目标也不给主题 | `INVALID_REQUEST`，建任务阶段即拒绝，`task_id=null` |
| 同时给电影和用户 | `INVALID_REQUEST` |
| `topic` 不在图覆盖的类型里 | `INVALID_PARAMETER`，消息里列出可用类型 |
| 请求的 `graph_version` 与图不一致 | `VERSION_MISMATCH` |
| 用户存在但训练期无 ≥4 分记录 | `INSUFFICIENT_HISTORY` |
| 空的投影/图 | `EMPTY_PROJECTION` |
| 图谱 `manifest.validation.passed != true` | `GRAPH_NOT_READY`（工具层直接拒绝，不返回空排名） |
| 图谱 `status` 不是 PUBLISHED/SUCCESS | `GRAPH_NOT_READY` |
| 图谱目录/文件缺失 | `DATA_UNAVAILABLE` |

以上均有自动化用例覆盖（`tests/agent/test_link_analysis.py` 的 `TestGraphFromKG` / `TestErrorStates`、
`test_link_analysis_integration.py`、`test_link_analysis_api.py`）。

## 8. 局限

1. **边权定义会改变结论**：count 口径下两种算法都接近流行度排行；cosine 口径下 RWR 才明显局部化。
   本报告的结论只在“cosine@10”口径下成立，换口径必须重跑，不能外推。
2. **只有一个种子**：RWR 只测了 `target_movie_id=1196`，用户种子与主题种子尚未在真实图上跑；
   演示前应至少补 1 个用户种子用例。
3. **稳定性只做了 5 次扰动**：Jaccard 的方差没有估计；`stability_trials` 越大越稳，但耗时线性增长。
4. **内存口径不完整**：见 6.6，投影构建的内存没有计入 `resource_usage`。
5. **投影不可缓存**：每次调用都从 edges.jsonl 现算（10 秒级）；若后续要频繁换参数，
   应把投影落成工件（`projection.artifact_path`）复用。
6. **算法来源页码待补**：`analysis.json` 的 `ppt_page` 仍为 `null`、`status` 为“待核对”；
   成员A 的 `keJian/PAGERANK BEYOND THE WEB.pdf`（Gleich，37 页）是本项目的课程依据，
   拿到后回填。
7. **无向加权图**：PageRank 的“权威性”语义在有向图（用户→电影）上更强；
   本实验结论仅限电影-电影无向共现投影。

## 9. 复现命令

```bash
# 0) 前置：清洗快照（三个文件的 SHA256 见 2.3）与本地图谱目录
#    CLEAN=<...>/movielens-1m-v2-clean-v1
#    python agent/tools/knowledge_graph/graph_build.py \
#        --graph-version la-local-001 --data-dir "$CLEAN"

# 1) 真实图上的两种算法（cosine@10，含 5 次稳定性扰动）
python agent/tools/link_analysis/pagerank_tool.py \
  --kg-dir data/graphs/la-local-001 --top-k 10 \
  --projection-parameters '{"min_shared_users":10,"weighting":"cosine"}' \
  --parameters '{"stability_trials":5}' --output agent/runtime/final-pr.json

python agent/tools/link_analysis/random_walk_tool.py \
  --kg-dir data/graphs/la-local-001 --target-movie 1196 --top-k 10 \
  --projection-parameters '{"min_shared_users":10,"weighting":"cosine"}' \
  --parameters '{"stability_trials":5}' --output agent/runtime/final-rwr.json

# 2) 错误状态（期望退出码 2 + UNKNOWN_MOVIE）
python agent/tools/link_analysis/random_walk_tool.py \
  --kg-dir data/graphs/la-local-001 --target-movie 99999 ; echo $?

# 3) 自动化
cd tests/agent && python -m unittest \
  test_link_analysis test_link_analysis_integration test_link_analysis_api
```

## 10. 下一步

1. **补种子维度**：`target_user_id`（真实用户）与 `topic`（如 `Action`）各跑一次，
   补进 5.2 的对照表——三种种子入口是本工具相对“只做 PageRank”的核心增量。
2. **投影缓存**：把 cosine@10 的投影落成 `agent/artifacts/link_analysis/` 工件并登记
   `projection.artifact_path`，把端到端从 11 秒降到 1 秒级，避免演示时等待。
3. **与 B 的前置检查对齐**：`graph_state` 目前只认 `agent/artifacts/knowledge_graph/status.json`，
   不认 `data/graphs/<v>/manifest.json`；在它修好前，Agent 端到端仍会被 `GRAPH_NOT_READY` 拦住，
   本报告的第 5 节数值只能由工具直接调用复现（命令见第 9 节）。
4. **页码回填**：拿到 `PAGERANK BEYOND THE WEB.pdf` 后更新 `algorithm_source`。
