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

### 2.4 算法依据（引用论文页码，不引用讲义页码）

两种算法都在 `agent/config/analysis.json` 的 `algorithm_source` 里登记了出处，
报告与答辩一律引用论文的章节号：

| 算法 | 出处 | 用到的部分 |
| --- | --- | --- |
| PageRank | Brin & Page (1998), *The Anatomy of a Large-Scale Hypertextual Web Search Engine*, Computer Networks 30(1-7) | §2.2 随机游走与阻尼定义；§4 迭代求解与收敛 |
| Random Walk with Restart | Tong, Faloutsos & Pan (2006), *Fast Random Walk with Restart and Its Applications*, ICDM | §2–§3 重启项与幂迭代解法 |
| 主题种子（Topic-Sensitive） | Haveliwala (2002), *Topic-Sensitive PageRank*, WWW | §3 把种子分布换成主题分布 |

课程讲义目录里没有链接分析专章，因此不登记讲义页码；`algorithm_source` 的 `status` 为
“已核对（文献）”，前端“证据与版本”区会原样展示这段出处。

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

### 5.4 三种种子入口（cosine@10，top_k=10，stability_trials=5）

RWR 的种子有三种来源：目标电影、目标用户的训练期高分电影、类型/标题主题。

| 种子 | 种子数 | 迭代 | L1 残差 | coverage | top_k_mass | 稳定性 mean | top-1（ID / 标题 / 分数） | 耗时 | `result_version` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: | --- |
| `target_movie_id=1196` | 1 | 16 | 9.671e-09 | 0.629925 | 0.013969 | 1.000 | 1196 / Star Wars V / 0.001542 | 1,968 ms | `lares-3d9b3be8a446` |
| `target_user_id=1208` | 36 | 17 | 4.490e-09 | 0.629925 | 0.017262 | 0.964 | 608 / Fargo / 0.002963 | 2,604 ms | `lares-cfcb89aa8c25` |
| `topic=Comedy` | 793 | 17 | 3.414e-09 | 0.629925 | 0.017750 | 1.000 | 1196 / Star Wars V / 0.002091 | 6,565 ms | `lares-b8a4be95dae6` |
| `topic=Film-Noir` | 34 | 18 | 5.492e-09 | 0.629925 | 0.019732 | 1.000 | 858 / Godfather / 0.005114 | 2,295 ms | `lares-1d93eef706df` |
| `topic=Horror` | 199 | 17 | 8.295e-09 | 0.629925 | 0.017439 | 0.891 | 1196 / Star Wars V / 0.001999 | 10,329 ms | `lares-f7140e464671` |

用户 1208 在训练期有 40 部 ≥4 分电影，其中 4 部不在投影里（被 `min_shared_users=10` 剪掉或成为孤立节点），
剩余 36 部构成种子；`target.description` 里如实写了“36 部，另有 4 部不在投影中”。

三条观察：

1. **默认不展示种子**（`include_seed=false`）：种子本身拿到的质量远高于榜单上的电影
   （例如 34 个种子时 restart_prob=0.5，每个种子至少 0.0147），但它们被排除在排名外，
   所以榜单回答的是“与种子最相邻的电影”，而不是“种子自己”。想看种子只需 `include_seed=true`。
2. **三种种子的 top-10 全部与种子直接相邻（10/10）**，且每条都带
   `evidence.relations`（共同高分用户数）——个性化确实生效，但“生效”体现在
   *邻近关系* 上，不体现在 *类型一致* 上（见下一条）。
3. **类型纯度很低，这是投影口径决定的**：Film-Noir 的 34 个种子跑出来，top-10 里 0 部 Film-Noir，
   第 1 名是《教父》。因为边语义是“被同一批用户共同打高分”，noir 观众同样看 crime/drama，
   所以《教父》才是与 noir 种子共评最强的邻居。**演示时必须主动说明这一点**，
   否则容易被误读成“算法把 noir 找错了”。

`restart_prob` 敏感性（Film-Noir，34 个种子）：

| `restart_prob` | 迭代 | top-1 分数 | top_k_mass | 取回 top-10 与种子的相邻率 |
| ---: | ---: | ---: | ---: | ---: |
| 0.15 | 18 | 0.005114 | 0.019732 | 10/10 |
| 0.30 | 15 | 0.007357 | 0.022366 | 10/10 |
| 0.50 | 12 | 0.008241 | 0.021936 | 10/10 |
| 0.70 | 9 | 0.006732 | 0.016775 | 10/10 |

重启概率越大，质量越集中在种子（种子被排除后，榜单上的 `top_k_mass` 反而在 0.7 时降到 0.0168），
但头部排序不变——在这个稠密投影上，“个性化强度”主要改变质量分布，而不是改变谁是第一名。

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
2. **种子规模会改变结论**：种子越多越接近全局（Comedy 的 793 个种子几乎退化成 PageRank），
   种子少才明显局部化（Film-Noir 的 34 个）。本报告只抽样了 3 个主题和 1 个用户，
   没有做“种子规模 → 排序偏移”的系统扫描，所以不能外推到任意主题。
3. **稳定性只做了 5 次扰动**：Jaccard 的方差没有估计；`stability_trials` 越大越稳，但耗时线性增长。
4. **内存口径不完整**：见 6.6，投影构建的内存没有计入 `resource_usage`。
5. **投影仍需现算**：cosine@10 的投影已导出为工件（`agent/artifacts/link_analysis/projection-kp-2026ba5b2fa2.json`），
   通过 `--projection` 复用时端到端约 2 秒；但工件本身不随图谱变更自动失效，换图后必须重新导出。
6. **只在单机单次运行上观测**：没有并发或多任务同时跑的资源数据；`elapsed_ms` 是单次测量的结果。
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

1. **投影缓存常态化**：cosine@10 已有工件（`projection-kp-2026ba5b2fa2.json`，21 MB），
   演示时用 `--projection` 直接读，端到端约 2 秒；换图后需重新导出并更新 `.meta.json`。
2. **种子规模扫描**：把 `topic` 的种子数从 10 扫到 800，画出“种子规模 → top-10 偏移/`top_k_mass`”曲线，
   回答“多少种子之后个性化就退化成全局”这个问题。
3. **推荐区与图挖掘区联动**：推荐区需要 `torch` + `.pt`（成员A），图挖掘区已可用；
   三块结果共用同一 `graph_version` 的展示口径已在页面上写明。
