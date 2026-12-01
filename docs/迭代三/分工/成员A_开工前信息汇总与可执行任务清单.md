# 成员A 开工前信息汇总与可执行任务清单

> **文档性质：** 成员A 在迭代三开工前的信息汇总与决策清单。只登记：已确认的事实、据此推出的任务拆解、当前可立即执行的部分、仍需本人决定的部分。
>
> **选型状态：** 已完成。推荐算法一 = **Wide & Deep Learning**，算法二 = **KGAT（Knowledge Graph Attention Network）**，依据为 `keJian/` 下两份课程课件（详见 §7）。
>
> 依据：迭代三七份正式文档、`hadoop/config/rules.json`、`agent/config/versions.json`、`agent/config/analysis.json`、`agent/artifacts/profiles/profile-v1.meta.json`、作业四/五/六/七、`keJian/` 下 13 份课程课件（全文已转文本至 `keJian/txt/`）。

---

## 一、结论先行

### 1.1 三句话结论

1. **知识图谱（成员A 主责）不依赖任何未决事项，可立即开工。** schema 已由团队正式文档锁定为 `User`/`Movie`/`Genre` + `RATED`/`HAS_GENRE`；输入数据、版本、时间边界全部已在仓库登记并实测可用。
2. **推荐算法选型已完成，阻塞解除。** 算法一 = **Wide & Deep**（`keJian/Wide  Deep Learning for Recommender Systems.pdf`），算法二 = **KGAT**（`keJian/KGAT Knowledge Graph Attention Network for recommendation.pdf`）。两份均为课程课件，符合"算法必须从课程 PPT 中选择"的要求（§7）。
3. **课件同时为成员B、C 提供了算法依据**：成员B 可用 `Community detection in graphs`（Fortunato, Physics Reports 486）与 `DeepWalk`；成员C 可用 `PAGERANK BEYOND THE WEB`（Gleich）。全组三条算法线均有据可依（§3.4）。

### 1.2 任务状态总览

| 成员A 的任务 | 状态 | 阻塞点 |
|---|---|---|
| I3-01 盘点迭代一/二输入产物及版本 | 🟢 立即可执行 | 无 |
| I3-02 设计图谱 schema 与来源字段 | 🟢 立即可执行（草案见 §6） | 无 |
| I3-03 实现图谱构建与校验 | 🟢 可执行（依赖 I3-02） | 无 |
| 提供 B/C 可用的训练期测试小图 | 🟢 可执行（依赖 I3-03） | 无 |
| I3-04 推荐算法一（Wide & Deep） | 🟢 **已解锁** | 无（选型已定） |
| I3-05 推荐算法二（KGAT）及对照报告 | 🟢 **已解锁** | 无（选型已定） |
| 推荐选型记录表（课件/章节/页码） | 🟢 **已完成**（§7.4） | 无 |

> ⚠️ **一个待补齐的工程前置项（非算法阻塞）：** `build_knowledge_graph` 请求体要求 `classifier_model` 与 `user_group` 两个版本字段，但 `agent/config/versions.json` 目前未登记其独立版本号，需先补齐（§5.1 第 5 条）。

---

## 二、从项目文档确认的事实（必须遵守的约束）

### 2.1 职责边界

依据 `迭代三项目分工文档.md §2`、`成员A_知识图谱与推荐任务书.md`、`迭代三需求追踪表.md`：

| 职责 | 具体内容 | 代码位置 |
|---|---|---|
| 知识图谱建设 | schema、实体/关系抽取、构建、校验、版本与来源追踪 | `agent/src/knowledge_graph/` |
| 图谱工具 | `build_knowledge_graph`、图谱状态查询、图查询 | `agent/tools/knowledge_graph/` |
| 推荐算法 | 两种推荐算法，各自封装为 Agent 可独立调用的工具 | `agent/tools/recommendation/` |
| 测试 | 图谱测试、推荐测试 | `tests/agent/knowledge_graph/`、`tests/agent/recommendation/` |
| 报告 | 图谱构建/校验报告、推荐实验报告 | `reports/iteration3/` |

**成员A 不负责：** 图投影定义与社区发现（B）、链接分析（C）、前端（C）、Agent 路由与工具注册（B）。

**成员A 必须向 B/C 提供：** ①图谱 schema 草案与字段字典；②可查询的图谱最小版本及校验报告；③带版本标识的训练期小型测试图；④图查询/图投影访问契约。

### 2.2 硬性前置条件（课程需求原文）

> 知识图谱构建和校验成功后，推荐、图挖掘、链接分析才允许执行。图谱未完成、版本不一致或输入数据缺失时，必须返回明确状态，不得以模拟数据替代。

对成员A 的意义：**图谱是全组咽喉路径**，B 与 C 的所有算法都要等图谱（或 A 授权的测试图）才能产出正式结果，A 的图谱进度直接决定全组关键路径。

### 2.3 时间边界与防泄漏（已从配置实测读取）

依据 `hadoop/config/rules.json` 的 `time` 段。该文件是项目唯一口径来源，`agent/tools/common/split.py` 也只从此处读取。

| 项目 | 登记值 |
|---|---|
| `T1`（训练期截止） | `2000-11-22`（`T1_epoch = 974862386`） |
| `T2`（验证期截止） | `2000-12-10`（`T2_epoch = 976422054`） |
| 切分规则 | 训练期 `ts <= T1`；验证期 `T1 < ts <= T2`；测试期 `ts > T2` |
| 清洗后期望划分 | 训练 700,148 / 验证 150,031 / 测试 145,934 |

**对图谱构建的硬约束：**

- `RATED` 关系**只取 `Timestamp <= 974862386`** 的记录，共 **700,148** 条。
- 验证期、测试期评分**不得**进入图谱输入关系。
- `HAS_GENRE` 来自 `movies.dat` 静态元数据，不受时间切分影响，但**必须与清洗快照同版本**。

### 2.4 清洗快照与迭代二产物（已实测）

| 产物 | 版本 | 实测行数/统计 | 校验值 |
|---|---|---|---|
| `hadoop/output/clean/ratings.dat` | `movielens-1m-v2-clean-v1` | 996,113 行 | sha256 `82be75a4…7bfa0fd` |
| `hadoop/output/clean/movies.dat` | 同上 | 3,883 行 | sha256 `7ffe7c6a…486d91daa` |
| `hadoop/output/clean/users.dat` | 同上 | 6,025 行 | sha256 `9497271c…c50c14b23` |
| 清洗规则版本 | `rule-v2` | 定义于 `hadoop/config/rules.json` | — |
| 画像 `profile-v1` | `profile-v1` | 27 维；OK 用户 4,783 | jsonl sha256 `b5665c17…a8b72b6d` |
| 聚类 `iter2-analysis-v1/clustering` | K-Means + DBSCAN | K-Means k=6；DBSCAN 1 簇 + 223 噪声 | 已在 `versions.json` 登记 |

画像用户状态分布（`profile-v1.meta.json`，是图谱 User 实体覆盖情况的直接依据）：

| 状态 | 数量 | 含义 |
|---|---|---|
| `n_users_total` | 6,025 | `users.dat` 用户总数 |
| `n_profile_ok` | 4,783 | 画像可用（训练期评分数 ≥ 10） |
| `n_insufficient_history` | 74 | 训练期评分数 < 10 |
| `n_no_train_history` | 1,168 | 无训练期评分 |
| `n_train_users_not_in_users_dat` | **13** | ⚠️ 训练期评分记录中出现、但 `users.dat` 中不存在的用户 |

孤儿 UserID 明细（`profile-v1.meta.json` 已登记）：`1259, 1434, 2106, 2853, 3355, 3905, 4454, 4538, 4913, 4973, 5100, 5510, 5904`。

> **这是 I3-02/I3-03 的必答题：** 这 13 人在训练期 ratings 中有评分记录，却没有对应的 User 实体。若直接抽取 `RATED` 边，会产生**悬挂边**（端点不存在）。处置必须显式声明并写入报告，见 §6.4。

### 2.5 接口与版本约定

依据 `迭代三接口规范.md`：

- 公共信封字段：`task_id` / `status` / `task_type` / `graph_version` / `projection_version` / `algorithm` / `algorithm_version` / `parameters` / `result` / `error`。
- 构建请求 `build_knowledge_graph` 必填：`dataset_version`、`iteration2_artifact_versions{classifier_model, user_profile, user_group, dimensionality_reduction}`、`train_cutoff`、`rule_version`。
- 构建响应必含：`graph_version`、`entity_counts{user, movie, genre}`、`relationship_counts{rated, has_genre}`、`coverage`、`anomaly_count`、`validation{passed, checks}`。
- 推荐接口 `POST /api/analysis/recommendations`，工具命名 `recommendation_algorithm_a` / `recommendation_algorithm_b`。
- 推荐响应每项必含：`rank`、`movie_id`、`score`、`evidence[]`（`evidence_type`/`source_node`/`relation`/`target_node`/`source_record`）。
- 成员A 相关错误码：`UPSTREAM_ARTIFACT_MISSING`、`VERSION_MISMATCH`、`TIME_BOUNDARY_INVALID`、`GRAPH_NOT_READY`、`UNKNOWN_USER`、`UNKNOWN_MOVIE`、`INSUFFICIENT_HISTORY`、`INSUFFICIENT_CANDIDATES`、`ALGORITHM_NOT_READY`、`ALGORITHM_FAILED`。
- 依据 `迭代三数据图谱与实验规范.md §4`，`graph_version` 需记录：输入数据集版本、清洗规则版本、迭代二各产物版本、训练截止时间、schema 版本、构建代码 Git commit、构建时间、实体数、关系数、异常与校验状态。

### 2.6 现有代码资产（可复用）

| 资产 | 路径 | 复用价值 |
|---|---|---|
| 时间切分与数据读取 | `agent/tools/common/split.py` | `split_of()`、`iter_ratings()`、`time_bounds()` 可直接用于按 `ts <= T1` 过滤，**避免另写一份口径不一致的读取逻辑** |
| 规则唯一来源 | `hadoop/config/rules.json` | T1/T2、`genres.valid`（18 类，含 `Children's` 撇号）、`users.valid_*`、`id_domains` 可直接引用 |
| 版本登记 | `agent/config/versions.json` | 新增 `graph-v1` 时按同一格式登记，并更新 `hadoop/config/rules.json` 指针（该文件 `_comment` 明确要求） |
| 算法注册表 | `agent/tools/registry.py` + `agent/config/analysis.json` | 迭代三需扩展 `CATEGORIES`，推荐工具沿用 `recommendation_<algorithm>` 命名 |
| 工具契约 | `registry.py` 模块 docstring | `run(payload, acfg=None, rcfg=None)` 统一信封 + `python3 -I <file> --request req.json --output out.json` CLI，两种推荐工具必须与之一致 |

> **注意：** `registry.py` 当前 `CATEGORIES = ('clustering', 'classification', 'dimensionality_reduction')`。迭代三需新增 `knowledge_graph` / `recommendation`（以及 B/C 的 `graph_mining` / `link_analysis`）。这是**接口变更**，按 `迭代三接口规范 §9` 须先提 Issue、更新文档、通知 B/C。

---

## 三、从四份课程作业得到的可用信息

四份作业与迭代三的关系不同，必须分开对待。

| 作业 | 算法主题 | 与迭代三的关系 | 对成员A 的价值 |
|---|---|---|---|
| **作业四** 分类算法调研 | 朴素贝叶斯 / 决策树 / 逻辑回归 | ❌ 属迭代二 | 仅可复用**工程纪律**（§3.1），算法本体用不上 |
| **作业五** 聚类算法调研 | K-Means / DBSCAN / Ward | → 迭代二实现 | 提供**画像定义与训练期边界**论证，是图谱 User/Movie 属性的口径来源 |
| **作业六** 降维调研 | PCA / 截断 SVD / DeepSeek MLA | ❌ 纯理论，迭代三无关 | 无 |
| **作业七** 链接分析设计 | **PageRank / 主题敏感 PageRank** | ✅ 直接支撑成员C 的整个任务 | **提供图谱 schema、版本机制、校验规则、错误码的完整参考实现** |

> **注：** 四份作业本身均不含推荐算法内容。推荐算法的依据来自 `keJian/` 目录下的课程课件，见 §3.4 与 §7。

### 3.1 作业四的可复用纪律（非算法）

作业四虽属迭代二，但建立了三条工程纪律，迭代三应原样继承：

1. **时间切分而非随机切分**：随机切分会让"未来"样本进入训练，历史统计特征偷看未来，导致离线指标虚高。迭代三对应约束是"图谱输入关系只来自训练期"。
2. **未知 ID 安全回退**：作业四用 `handle_unknown="ignore"` 保证"任何事件都能返回结果"。迭代三对应做法是返回明确状态码（`UNKNOWN_USER`），**不崩溃、不编造**。
3. **统一接口约定**：两个算法工具返回完全一致的字段口径，使 Agent 可并行调用比对。迭代三沿用于 `recommendation_algorithm_a` / `_b`。

> ⚠️ 作业四引用的 MovieLens 统计（6,040 用户 / 3,706 电影 / 填充率 4.5%）是**官方口径**。本项目实际使用 `movielens-1m-v2-clean-v1`（6,025 用户 / 3,883 电影 / 996,113 评分），**图谱报告不得直接引用作业四的数字**，否则构成数据版本混用。

### 3.2 作业五的可复用结论（画像口径）

作业五 §4.4 与 §5.2 的边界纪律与迭代三完全一致，可直接引用：

- 训练期用于构建画像、拟合预处理器、训练模型并确定参数；
- 验证期只用于检查时间稳定性，**不参与拟合或参数选择**；
- 测试期只在方案冻结后用于最终评价；
- 预处理参数只在训练期拟合，冻结后不再重拟合。

作业五画像的五个特征组与仓库已实现的 `profile-v1`（27 维）对应关系：

| 作业五特征组 | `profile-v1` 对应字段 | 维数 |
|---|---|---|
| 电影类型偏好向量 | `genre_share_*`（18 类） | 18 |
| 评分水平与高分倾向 | `avg_rating`、`rating_bias`、`high_share` | 3 |
| 评分离散程度 | `std_rating` | 1 |
| 观影活跃度与时间跨度 | `n_ratings`、`active_span_days`、`avg_gap_days` | 3 |
| 所评分电影训练期热度 | `avg_movie_pop`、`share_top_pop` | 2 |

> **一个已知冗余：** 作业五 §4「K3」以公式证明，若把"平均评分"与"平均评分减去训练期全局均值"两列同时入模做逐列 z-score，变换后逐位相同。仓库 `profile-v1.meta.json` 实测印证：`avg_rating` 与 `rating_bias` 的 `std` 均为 `0.429352791830873…`（小数点后 14 位一致），`mean` 相差恰为全局均值 `3.60188131652165`。**成员A 若把画像作为图谱派生属性或在推荐中作相似度输入，需显式决定是否保留两列，不能默认两列都是独立信号。**

### 3.3 作业七的可用内容（成员A 的免费规范）

作业七名义上是链接分析作业，但其 §2.1 定义的图谱部分**与团队正式文档一致，可直接作为成员A 的实现参考**：

| 作业七内容 | 对应团队正式文档 | 一致性 |
|---|---|---|
| 实体 `User{userId}` / `Movie{movieId, title, genres}` / `Genre{规范化名称}` | `数据图谱与实验规范 §3` | ✅ 一致 |
| 关系 `User-[RATED]->Movie`（有向，含 rating/ts） | `数据图谱与实验规范 §3` | ✅ 一致 |
| 关系 `Movie-[BELONGS_TO]->Genre` | `数据图谱与实验规范 §3` 写作 `Movie-[HAS_GENRE]->Genre` | ⚠️ **名称不一致** |
| 版本命名 `YYYYMMDD_NNN` | 正式文档未规定具体格式 | ➕ 补充 |
| 发布流程 staging → 校验 → 生成版本 → 写目录 → 写记录 → 更新指针 + `_SUCCESS` | 正式文档仅要求"未通过校验不发布为可用版本" | ➕ 补充细化 |
| 校验五项及其阻断语义 | `成员A任务书 §3.4` 列了 7 项校验 | ➕ 可合并 |
| 错误码 `UNKNOWN_ENTITY`/`EMPTY_SEED`/`NO_VALID_EDGES`/`NOT_CONVERGED`/`RESULT_NOT_READY` | `接口规范 §8` 错误码表 | ⚠️ 作业七更细，需与团队表归并 |
| 衔接链"清洗 → 图谱 → 图投影 → 算法结果"，节点分数**不回灌**为输入边 | `数据图谱与实验规范 §7` | ✅ 一致 |

> **结论：`HAS_GENRE` 是团队正式文档的唯一合法关系名，`BELONGS_TO` 是作业七的旧称/别名。成员A 实现时必须使用 `HAS_GENRE`，并在 schema 中注明该别名，避免成员C 按作业七实现时对不上。**

### 3.4 课程课件清单与归属（`keJian/`，共 13 份）

> 全文已用 PyMuPDF 转换至 `keJian/txt/*.txt`，下文页码均为 **PDF 物理页码**。

| # | 课件文件 | 页数 | 主题 | 归属 | 本次用途 |
|---|---|---|---|---|---|
| 1 | `Wide  Deep Learning for Recommender Systems.pdf` | 4 | 推荐（Google Play, DLRS'16） | **A** | **推荐算法一**（§7.2） |
| 2 | `KGAT Knowledge Graph Attention Network for recommendation.pdf` | 9 | 推荐 + 图谱（KDD'19） | **A** | **推荐算法二**（§7.3） |
| 3 | `Fairness and Diversity in Recommender Systems： A Survey.pdf` | 28 | 推荐评价综述（TIST'25） | **A** | 评价维度与局限讨论（§7.5） |
| 4 | `PAGERANK BEYOND THE WEB.pdf` | 37 | PageRank（Gleich） | C | 链接分析依据 |
| 5 | `Community detection in graphs.pdf` | 100 | 社区发现（Fortunato） | B | 图挖掘依据 |
| 6 | `DeepWalk Online Learning of Social Representations.pdf` | 10 | 图嵌入（KDD'14） | B | 图挖掘备选路线 |
| 7 | `Randomized Algorithms for Matrices and Data.pdf` | 31 | 矩阵随机近似 | B | 可扩展性备选 |
| 8 | `ATutorial on Principal Component Analysis.pdf` | 12 | PCA（Shlens） | — | 迭代二降维 |
| 9 | `18012024_Kingma-and-Welling-2022 Auto-Encoding Variational Bayes.pdf` | 14 | VAE | — | 降维备选 |
| 10 | `Clustering by fast search and find of density peaks via heat diffusion.pdf` | 8 | CFSFDP | — | 聚类备选 |
| 11 | `A density-based algorithm for discovering clusters in large spatial databases with noise.pdf` | 6 | DBSCAN 原始论文（KDD'96） | — | 迭代二聚类 |
| 12 | `26Fall-007-大数据存储及处理1010 (1).pdf` | 61 | Hadoop / HDFS / HBase / Hive | A | 图谱存储与版本机制参考（§3.4.2） |
| 13 | `26Fall-008-分类1010+1014 (2).pdf` | 62 | 分类（朴素贝叶斯、决策树） | — | 迭代二旧课件 |

#### 3.4.1 对成员A 的三点直接结论

1. **推荐算法已可依据课件落地**：算法一取 Wide & Deep（课件 #1），算法二取 KGAT（课件 #2），不再存在"无 PPT 依据"的问题。
2. **KGAT 反过来验证了本文件 §6 的 schema 设计**：KGAT 的"协同知识图谱（CKG）"就是"用户-物品图 + 物品属性知识图谱"的混合结构，与本项目 `RATED`（用户-物品）+ `HAS_GENRE`（物品-属性）完全同构，见 §7.3.2。
3. **`Genre` 必须是独立节点，不能只做 Movie 属性**：KGAT 的核心是"高阶连通性"，路径形如 `User -RATED-> Movie -HAS_GENRE-> Genre <-HAS_GENRE- Movie`。若把 genres 仅存为 Movie 的属性列，这条路径不存在，算法二的图谱证据将无法生成。这为 §6.1 "属性 + 独立实体双保存"提供了明确理由。

#### 3.4.2 课件 #12 对图谱存储与版本机制的参考价值

`26Fall-007` 的 HBase 部分（PDF 第 47–55 页）可作为 §6.6 版本发布与存储实现的工程参考：

| 课件 #12 内容 | 页码 | 对应本文件的设计 |
|---|---|---|
| `RowKey`：主键，记录按 RowKey 排序 | p.53 | 图谱节点主键采用规范化的 `user_id` / `movie_id` / `genre_name`（§6.1） |
| `Timestamp`：每次操作的时间戳，可看作数据的 version number | p.53 | 每条 `RATED` 边携带 `timestamp` 与 `train_cutoff`（§6.2、§6.3） |
| `.META.` → `-ROOT-` → `Zookeeper` 三级寻址 | p.55 | `graph_version` 的多级登记与指针（§6.6） |
| 面向列的稀疏存储 | p.48 | 图谱边表天然稀疏（训练期填充率约 700k / (6025×3883) ≈ 3%） |
| `importtsv` / bulkload 批量导入流程 | p.56 | 大规模边写入的批量落盘参考 |

> 这些仅影响**存储实现方式**，不改变 schema 语义，因此 §6 的草案无需因此调整。

---

## 四、成员A 完整任务拆解

### 4.1 任务清单（按依赖顺序）

| 编号 | 任务 | 依赖 | 状态 | 主要产出 |
|---|---|---|---|---|
| I3-01 | 盘点迭代一/二输入产物及版本 | 无 | 🟢 可执行 | 输入清单 + 版本校验结果 |
| I3-02 | 设计图谱 schema 与来源字段 | I3-01 | 🟢 可执行 | schema 文档 + 字段字典 |
| I3-02b | 向 B/C 发出 schema 评审通知 | I3-02 | 🟡 需评审 | Issue + 评审记录 |
| I3-03 | 实体/关系抽取、去重、ID 映射、构图写入 | I3-02 | 🟢 可执行 | `agent/src/knowledge_graph/` |
| I3-03b | 图谱校验（含 §6.4 的 7 类异常） | I3-03 | 🟢 可执行 | 校验模块 + 校验报告 |
| I3-03c | 版本发布机制（`_SUCCESS` + 版本目录 + 版本登记） | I3-03 | 🟢 可执行 | `versions.json` 条目 |
| I3-03d | 训练期小型测试图供 B/C 并行开发 | I3-03 | 🟢 可执行 | `graph-*-mini` |
| I3-04 | 推荐算法一（Wide & Deep）实现与封装 | §7 选型 | 🟢 可执行 | 推荐工具一 |
| I3-05 | 推荐算法二（KGAT）+ 对照报告 | I3-04 | 🟢 可执行 | 推荐工具二 + 报告 |
| — | 推荐选型记录表（课件/章节/页码/理由/参数/指标） | 课件 | 🟢 **已完成** | §7.4 |

### 4.2 关键路径分析

```text
I3-01 ─► I3-02 ─► I3-03 ─► I3-03b ─► I3-03c ─► [B/C 正式结果解锁]
                     └────► I3-03d ─► [B/C 并行开发解锁]

[选型已完成 §7] ─► I3-04 (W&D) ─► I3-05 (KGAT) ─► 推荐对照报告
                          ↑
              依赖图谱图查询接口与证据结构
```

**选型阻塞已解除。** 推荐路径当前只受一个技术依赖约束：**两种算法都需要从图谱取证据**，因此 I3-03 的图查询接口应先于 I3-04 的最终联调完成。但两者的**模型实现**可以并行开发（KGAT 需 `Genre` 独立节点，见 §7.3.2）。

### 4.3 时间敏感度

- B 的 I3-06（图投影定义）依赖 I3-02；B 的 I3-07/08（社区发现）依赖 I3-03d。**I3-02 每推迟一天，B 就多停一天。**
- C 的 I3-11/12（链接分析）依赖 I3-06/测试图；C 的 I3-13（前端）依赖接口基线。
- **结论：I3-02（schema）是全组最紧急的单项交付**，本文件 §6 已给出草案，可直接用于评审。

---

## 五、当前可以立刻实现的部分

以下内容**不依赖任何未决事项**，可立即执行。

### 5.1 I3-01 输入盘点（立即可做）

盘点并校验：

1. 三个清洗文件存在性 + 行数（实测 996,113 / 3,883 / 6,025，与 `versions.json` 登记一致）；
2. 三文件 sha256 与 `profile-v1.meta.json` 的 `input_sha256` 逐项比对；
3. `T1/T2` 从 `hadoop/config/rules.json` 读取并记录（不得写死）；
4. `profile-v1`、`iter2-analysis-v1/clustering` 版本可读；
5. **逐项标注缺失项**：`build_knowledge_graph` 请求体要求 `classifier_model`、`user_group` 两项版本，但 `versions.json` 中**目前未登记其独立版本号**，需在盘点报告中如实标注为"待补"，**不得以画像版本顶替**。必须先补齐这两个字段才能构建图谱。

### 5.2 I3-02 图谱 schema（立即可做，草案见第六节）

### 5.3 I3-03 图谱构建与校验（I3-02 通过后立即可做）

### 5.4 I3-03d 测试小图（给 B/C 解锁并行）

建议：从训练期 700,148 条评分中取一个确定性、带版本号的子集（如固定种子的用户分层抽样），构建 `graph-mini-<版本>`，公开统计与校验结果，并在 manifest 中明确标注"仅用于并行开发与接口联调，不得用于最终报告与前端展示"。依据 `迭代三项目分工文档 §7` 注：Mock/样例数据只用于开发测试，不能用于最终展示或报告。

### 5.5 推荐部分：已可定稿

选型已完成（§7），以下内容均可直接落实现：

- 推荐工具的输入/输出契约（严格按 `接口规范 §4`）；
- 证据结构（`evidence_type`/`source_node`/`relation`/`target_node`/`source_record`）的实现；
- 异常状态处理（`UNKNOWN_USER` / `INSUFFICIENT_HISTORY` / `INSUFFICIENT_CANDIDATES`）；
- 评价指标：Recall@K、NDCG@K（口径见 §7.5）；
- 时间边界与候选集过滤逻辑。

> **仍须遵守：** 算法名必须与 §7.4 选型表、课件出处一一对应；`analysis.json` 中登记的 `algorithm_version` 需与代码实现版本同步递增。若后续调整算法或参数，须同步更新 §7.4 与 `analysis.json`，不得只改代码。

---


## 六、图谱 schema 草案与待确认项


以下是 I3-02 需要明确的所有决策点。**"建议"一栏是基于现有文档的推导提案，其中 §6.1 的 `Genre` 独立节点已由 §7.3.2 的 KGAT 结构要求确认，其余仍待最终拍板。**

### 6.1 实体

| 实体 | 主键 | 属性 | 建议 | 依据 |
|---|---|---|---|---|
| `User` | `user_id`（int，域 1–6040） | `gender`、`age`、`occupation`、`zipcode` | **属性而非独立实体** | `数据图谱与实验规范 §3`、`成员A任务书 §3.1` 均允许二者之一；属性方式边数更少、查询更简单 |
| `Movie` | `movie_id`（int，域 1–3952） | `title`、`genres`（多值，规范化拆分） | **属性 + 独立 Genre 实体双保存** | genres 既要作为 Movie 属性返回展示，也要建 `HAS_GENRE` 边满足课程要求 |
| `Genre` | `genre_name`（string，18 类枚举） | 无 | **规范化类型名作主键** | `rules.json genres.valid` 已是固定 18 类词表；用名称比另造 `genre_id` 更可解释、更易与 C 的种子定义对齐 |

**Genre 词表必须严格取自 `hadoop/config/rules.json` 的 `genres.valid`（18 类，注意 `Children's` 带撇号），不得自行生成或拼接。**

### 6.2 关系

| 关系 | 方向 | 属性 | 建议 |
|---|---|---|---|
| `RATED` | `User → Movie` | `rating`（1–5）、`timestamp`、`source_record_id` | 每条训练期评分一条边；`source_record_id` 可定位到原始行 |
| `HAS_GENRE` | `Movie → Genre` | 无（或 `weight=1.0`） | 多类型电影产生多条边 |

> ⚠️ **关系名统一为 `HAS_GENRE`**，不使用作业七的 `BELONGS_TO`（见 §3.3）。

### 6.3 来源与版本字段（每条实体/关系必填）

严格按 `成员A任务书 §3.2`：

| 字段 | 取值 |
|---|---|
| `source_dataset_version` | `movielens-1m-v2-clean-v1` |
| `source_rule_version` | `rule-v2` |
| `source_record_id` | 原始文件行号或可定位键（如 `ratings.dat:12345`） |
| `train_cutoff` | `974862386` |
| `created_by` | `source_data`（建议 A 方案下全部为原始事实） |
| `artifact_version` | `graph_version` |

### 6.4 ⚠️ 必须在 schema 中显式声明的 7 类异常处理

这是 I3-03b 校验的必答题，每类都必须有明确处置并写入报告，**不得静默丢弃**：

| # | 异常 | 实测情况 | 建议处置 | 影响 |
|---|---|---|---|---|
| 1 | **孤儿用户（悬挂边）** | 13 个 UserID 在训练期 ratings 中存在但 `users.dat` 中不存在 | **不创建 User 实体，相应 `RATED` 边不写入**，隔离并计数上报 | 训练期边数将从 700,148 减少，减少量必须精确统计 |
| 2 | 孤立电影节点 | 训练期内无任何评分的电影 | 保留 Movie 实体、边数为 0，单独统计并列出 | 影响 B/C 的图投影与孤立节点处理 |
| 3 | 无类型的电影 | `movies.dat` 中 Genres 为空 | 保留 Movie，不建 `HAS_GENRE` 边，记录覆盖缺口 | 影响基于内容的推荐与类型主题种子 |
| 4 | 未在 `movies.dat` 中出现的 MovieID | 清洗阶段若存在 | `RATED` 边悬挂，隔离并计数 | 同 #1 |
| 5 | 重复边 | `(UserID, MovieID)` 在清洗快照中应唯一 | 校验并断言为 0；不为 0 则阻断构图 | 重复边会扭曲后续图投影的边权 |
| 6 | 时间越界 | 应已由清洗剔除 | 断言所有入图 `RATED` 的 `ts <= T1` | 防泄漏红线 |
| 7 | 用户属性缺失/非法 | 清洗后应在合法域内 | 保留用户，属性按 schema 处理并记录填充率 | 用户属性未经核验，须标注限制 |

### 6.5 迭代二结果是否入图（待确认）

`成员A任务书 §3.1` 允许"迭代二结果可保存为实体属性或带版本的派生关系"。三个选项：

| 选项 | 做法 | 优点 | 缺点 | 建议 |
|---|---|---|---|---|
| A | 不入图，仅在图谱元数据登记迭代二版本号 | 图谱纯净，`created_by` 全为 `source_data`，追溯最简单 | 推荐需画像时另行读取 `profile-v1` | ✅ **建议采用** |
| B | 画像入图作为 User 属性 | 查询一体 | 每属性需标 `created_by=algorithm` + 版本 + 参数；27 维会让 User 属性膨胀 | 可留作二期 |
| C | 聚类/降维结果作为派生关系写入 | 满足"派生关系"要求 | 派生关系必须严格标来源且不得与原始事实混淆（`数据图谱与实验规范 §7`） | 不必要 |

> 建议 A 的理由：`接口规范 §7` 要求派生结果不得覆盖原始事实、重跑应生成新版本。聚类/降维在迭代三仍可能重跑，写入图谱会引出"图谱版本随算法版本变化"的连锁问题。**推荐直接读取已登记的 `profile-v1` 即可满足证据回查。**

> **与 §7.2 的衔接：** Wide & Deep 会用到 `user_group` 作为稀疏特征，该字段从 `profile-v1` 侧车读取即可，**无需入图**。这也是选项 A 可行的直接证据。

### 6.6 版本与发布机制（建议）

合并作业七的成熟做法与 `数据图谱与实验规范 §4`：

```text
staging 目录（data/graphs/staging/）
  -> 校验通过
  -> 生成 graph_version = YYYYMMDD_NNN
  -> 写入 data/graphs/<graph_version>/
  -> 写 manifest：schema_version、dataset_version、rule_version、
                 iteration2 产物版本、train_cutoff、git commit、
                 build_time、entity_counts、relationship_counts、
                 anomaly_count、validation
  -> 写 _SUCCESS 标记
  -> 更新 agent/config/versions.json 的 graph_versions 指针
```

**未通过校验的图谱不写 `_SUCCESS`，不得作为可查询版本。**

---

## 七、推荐算法选型（已完成）

### 7.1 选型依据与合规性

`迭代三需求追踪表` 注要求：

> 算法必须从相应课程 PPT 中选择。若未取得/未核对 PPT，不得把候选算法示例写成最终选型。

本节的两种算法**均出自 `keJian/` 目录下的课程课件**，满足该要求：

- 算法一 **Wide & Deep** —— 来源 `keJian/Wide  Deep Learning for Recommender Systems.pdf`（Cheng et al., Google, DLRS'16）
- 算法二 **KGAT** —— 来源 `keJian/KGAT Knowledge Graph Attention Network for recommendation.pdf`（Wang et al., KDD'19）

### 7.2 算法一：Wide & Deep Learning

#### 7.2.1 出处

- **课件文件：** `keJian/Wide  Deep Learning for Recommender Systems.pdf`（共 4 页）
- **对应章节与页码：**

| 内容 | 页码 | 说明 |
|---|---|---|
| 论文摘要与核心思想（memorization + generalization） | p.1 | 联合训练 wide 线性模型与 deep 神经网络 |
| 推荐系统总体流程（Retrieval → Ranking） | p.2（Fig.2） | 本工具定位为 Ranking 阶段 |
| Wide 组件：`y = wᵀx + b`，交叉特征变换 `φ_k(x) = ∏ x_i^{c_ki}` | p.2–p.3（§3.1, 式(1)） | 对应本项目的交叉特征构造 |
| Deep 组件：embedding + 隐层 | p.3（§3.2） | 稠密表示用于泛化 |
| 联合训练与输出 `P(Y=1|x)`，联合损失 | p.3–p.4（§3.3–§3.4） | 训练目标 |
| 系统实现与 Google Play 在线实验 | p.4（§4–§5） | 参数与规模参考 |

#### 7.2.2 与本项目图谱的对应

| Wide & Deep 概念 | 本项目实现 |
|---|---|
| 稀疏特征（用户侧） | `user_id`、`user_group`（来自迭代二 `user_group`）、`gender`/`age`/`occupation` 离散化 |
| 稀疏特征（物品侧） | `movie_id`、`genres`（`HAS_GENRE` 边的目标节点名称） |
| 交叉特征 `φ_k(x)` | `AND(user_group, genre)`、`AND(occupation, genre)` 等显式交叉 |
| Deep 侧 embedding | `user_id` / `movie_id` / `genre` 的低维稠密向量 |
| 输出 `score` | `P(Y=1|x)`，使用 sigmoid 后的概率作为排序分数 |

> **注意：** Wide & Deep 的交叉特征由**显式构造**产生，其"证据"只能落到特征层面（如"用户属 X 组且喜欢 Y 类型"），不天然对应单条 `RATED` 边。因此本算法输出的 `evidence[]` 需按 `genres` 反查该用户确实评过高分的同类型电影，构造 `User -RATED-> Movie -HAS_GENRE-> Genre` 形式的证据链（见 §7.6）。

#### 7.2.3 关键参数与候选值

| 参数 | 候选值 | 说明 |
|---|---|---|
| Wide 学习率 | 0.01 / 0.05 / 0.1 | 仅作用于 wide 部分 |
| Deep 学习率 | 0.001 / 0.005 / 0.01 | 仅作用于 deep 部分 |
| embedding 维度 | 8 / 16 / 32 | 需小于稀疏特征基数 |
| 隐层结构 | [64,32] / [128,64] / [256,128,64] | ReLU |
| batch size | 256 / 512 / 1024 | — |
| 正则 / dropout | L2=0 / 1e-5 / 1e-4；dropout 0 / 0.2 | 防过拟合 |
| 负样本比例 | 1:1 / 1:2 / 1:4 | 训练期已评分记为正例 |

> 参数搜索只在**验证期**上进行，测试期仅在方案冻结后使用（§7.5）。

### 7.3 算法二：KGAT（Knowledge Graph Attention Network）

#### 7.3.1 出处

- **课件文件：** `keJian/KGAT Knowledge Graph Attention Network for recommendation.pdf`（共 9 页）
- **对应章节与页码：**

| 内容 | 页码 | 说明 |
|---|---|---|
| 摘要与动机：CF 无法建模 side information，SL 方法忽略高阶关系 | p.1 | 引入知识图谱的必要性 |
| Fig.1 协同知识图谱示例与高阶连通性 | p.2（Fig.1） | `u1 —r1→ i1 —r2→ e1 —r2→ i2 —r1→ {u2,u3}` |
| 问题形式化：CKG、高阶关系 | p.2–p.3（§1–§2） | 三元组与用户-物品图的混合 |
| 嵌入传播（Embedding Propagation）与注意力权重 | p.4–p.5（§3.2–§3.3） | 邻居信息递归聚合 |
| 注意力机制与关系权重 | p.5–p.6（§3.3） | 区分邻居重要性 → **证据来源** |
| 预测层与 BPR 损失 | p.6–p.7（§3.4） | pairwise 训练目标 |
| 实验与可解释性分析 | p.7–p.8（§4–§5） | 注意力可视化支撑可解释推荐 |

#### 7.3.2 KGAT 与本项目图谱的结构同构性（重要）

KGAT 的核心是"协同知识图谱（CKG）= 用户-物品图 + 物品属性知识图谱"，与 §6 的 schema **完全同构**：

| KGAT 论文概念 | 本项目对应 | 本文件对应章节 |
|---|---|---|
| 用户-物品图（user-item bipartite） | `User -[RATED]-> Movie` | §6.2 |
| 物品属性知识图谱（item-attribute KG） | `Movie -[HAS_GENRE]-> Genre` | §6.2 |
| CKG 三元组 `(u, r, i)`、`(i, r, e)` | `(User, RATED, Movie)`、`(Movie, HAS_GENRE, Genre)` | §6.2 |
| 高阶连通性 `u1 —r1→ i1 —r2→ e1 —r2→ i2` | `User → Movie → Genre ← Movie` | 见下 |
| 注意力权重 `π(u, r, i)` | `evidence[]` 的权重来源 | §7.6 |

本项目图中的一条典型高阶路径：

```text
User(u) -RATED(r_rated)-> Movie(i) -HAS_GENRE(r_genre)-> Genre(g) <-HAS_GENRE- Movie(j) <-RATED- User(u)
```

> **由此得到一条硬性 schema 约束：`Genre` 必须是独立节点，不能仅作为 Movie 的属性字段。** 若 `genres` 只存为 Movie 的属性列，上述路径不存在，KGAT 的高阶嵌入传播无法进行，算法二的图谱证据也就无法生成。这确认了 §6.1 中"Movie 属性与 Genre 实体双保存"的选择是必需的，而非可选优化。

#### 7.3.3 关键参数与候选值

| 参数 | 候选值 | 说明 |
|---|---|---|
| embedding 维度 `d` | 64 / 128 / 256 | 论文基准常用 d=64 |
| 传播层数 `L` | 1 / 2 / 3 | 层数↑ → 高阶路径↑，但过平滑风险 |
| 注意力维度 | 同 `d` 或 `d/2` | 用于计算邻居权重 |
| 关系注意力维度 | 同 `d` | 区分 `RATED` / `HAS_GENRE` |
| 学习率 | 1e-3 / 5e-4 / 1e-4 | Adam |
| 批大小 | 1024 / 2048 / 4096 | BPR 需成对采样 |
| 消息 dropout / 节点 dropout | 0.1 / 0.2 | 防过拟合 |
| L2 正则 | 1e-5 / 1e-4 | — |
| 负采样数量 | 每正例 1 / 2 / 4 个 | 与 BPR loss 配套 |

> **负采样必须排除用户已评分电影**，与 `接口规范 §4` 的 `exclude_movie_ids` 保持一致，否则会引入标签泄漏。

### 7.4 选型记录表（正式版）

| 项目 | 算法一 | 算法二 |
|---|---|---|
| **算法名称** | Wide & Deep Learning | KGAT（Knowledge Graph Attention Network） |
| **课件文件** | `keJian/Wide  Deep Learning for Recommender Systems.pdf` | `keJian/KGAT Knowledge Graph Attention Network for recommendation.pdf` |
| **章节 / 页码** | §3.1 Wide 组件（p.2–p.3，式(1)）；§3.2 Deep 组件（p.3）；§3.3 联合训练（p.3–p.4）；§4 系统实现（p.4） | §2 问题形式化与 CKG（p.2–p.3，Fig.1）；§3.2 嵌入传播（p.4–p.5）；§3.3 注意力（p.5–p.6）；§3.4 BPR 损失（p.6–p.7） |
| **选择理由** | ①课件原文即面向推荐排序；②线性宽部件提供可解释的交叉特征记忆，深度部件提供泛化；③结构简单，纯向量/MLP 运算，便于在项目内复现与调参 | ①与项目"知识图谱 + 推荐"的课题定位最贴合；②直接消费 `RATED` 与 `HAS_GENRE` 两类关系，**与 §6 schema 同构**（§7.3.2）；③注意力权重天然充当 `evidence[]` 的权重来源，满足 `接口规范 §4` 的可核验证据要求 |
| **主要输入关系 / 特征** | 稀疏特征：`user_id`、`user_group`、`gender`/`age`/`occupation`、`movie_id`、`genres`；交叉特征 `AND(user_group, genre)` 等 | 图结构：`User -RATED-> Movie`、`Movie -HAS_GENRE-> Genre`，以三元组形式输入嵌入传播 |
| **关键参数** | 学习率 0.01–0.1（wide）/ 0.001–0.01（deep）；embedding 8–32；隐层 [64,32]–[256,128,64]；batch 256–1024 | `d`=64–256；传播层数 `L`=1–3；学习率 1e-4–1e-3（Adam）；batch 1024–4096；负采样 1:1–1:4 |
| **评价指标及口径** | Recall@10、NDCG@10（验证期选参，测试期报告） | 同左，**口径完全一致以便对照** |
| **资源开销口径** | 单机 CPU 可训练；参数量 ≈ 特征维度 × 隐层；训练时长以 epoch 计时 | 需 GPU（推荐）；Param ≈ (|U|+|M|+|G|)·d；每层需邻居采样，内存随 `L` 增长 |
| **局限** | 交叉特征需人工构造，覆盖不到未出现过的特征组合；证据链需按 `genres` 反查构造，不如 KGAT 直接 | 实现复杂度高；层数过深易过平滑；依赖图谱质量（若 `HAS_GENRE` 覆盖不全则高阶路径缺失） |
| **实现依赖** | numpy / PyTorch（均可） | PyTorch + 图采样（如 torch_geometric，或自行实现邻居采样） |

### 7.5 评价指标口径（两算法共用）

- **数据集边界：** 训练期 `ts <= 974862386` 用于拟合；验证期 `974862386 < ts <= 976422054` 用于选参与指标选择；测试期 `ts > 976422054` 仅在方案冻结后报告。
- **主指标：** Recall@10、NDCG@10。
- **候选集：** 全量电影池减去该用户在对应时期已评分的电影（`exclude_movie_ids`）。
- **用户过滤：** 训练期评分数 < 10 的用户返回 `INSUFFICIENT_HISTORY`，不参与指标统计（阈值沿用 `profile-v1` 的 `min_train_ratings=10`）。
- **对照公平性：** 两种算法使用**完全相同**的候选集、评测用户集合与指标实现，仅算法与超参不同。

> 依据 `keJian/Fairness and Diversity in Recommender Systems： A Survey.pdf`（p.1 摘要；p.2 §1 关于 Filter Bubble、Matthew Effect 的讨论），**纯效用指标（Recall/NDCG）可能掩盖流行度偏置与多样性退化**。本报告在 `reports/iteration3/` 中除主指标外，需补充一条定性说明：两算法推荐结果的类型覆盖度与热门度分布差异，作为"超出效用"的观察项。该课件仅用于评价视角，不参与算法选型。

### 7.6 证据结构映射（两算法统一）

`接口规范 §4` 要求每项推荐包含 `evidence[]`，字段为 `evidence_type`/`source_node`/`relation`/`target_node`/`source_record`。

| 算法 | 证据构造方式 | 示例 |
|---|---|---|
| **Wide & Deep** | 从推荐影片的 `HAS_GENRE` 反查该用户训练期高评分影片中同 `Genre` 的记录 | `evidence_type=genre_match`；`source_node=User:4169`；`relation=RATED`；`target_node=Movie:1196`；`source_record=ratings.dat:20451` |
| **KGAT** | 直接取注意力权重最高的邻居路径 | `evidence_type=kg_attention_path`；`source_node=User:4169`；`relation=RATED`；`target_node=Movie:1196`；`source_record=ratings.dat:20451`，并附 `attention_weight` |

> 两算法的 `source_record` 必须可回溯到 `movielens-1m-v2-clean-v1` 的具体行，这是"可核验"的底线。

### 7.7 实现框架

推荐实现允许使用第三方框架（已确认）：

- **Wide & Deep：** PyTorch 或纯 numpy 均可（结构简单，numpy 手写亦可）。
- **KGAT：** 建议 PyTorch + `torch_geometric`（或自实现邻居采样）。
- **约束：** 框架依赖须登记到项目依赖清单；工具封装仍须遵守 `registry.py` 的 `run(payload, acfg, rcfg)` 契约与 `python3 -I <file> --request req.json --output out.json` CLI 形式，**框架不得破坏接口信封格式**。
- **可复现性：** 固定随机种子；`analysis.json` 中登记 `algorithm_version`、框架版本与关键超参。

---

## 八、附：事实快速核对表

| # | 事实 | 来源 |
|---|---|---|
| 1 | T1 = `974862386`（2000-11-22）、T2 = `976422054`（2000-12-10） | `hadoop/config/rules.json` |
| 2 | 训练期评分 700,148 条，是 `RATED` 边数上限 | 同上 `expected_split` |
| 3 | 清洗快照 996,113 / 3,883 / 6,025 | 实测 `hadoop/output/clean/` + `versions.json` |
| 4 | 13 个孤儿用户需在 schema 中显式处置 | `profile-v1.meta.json` |
| 5 | `classifier_model`、`user_group` 版本号未在 `versions.json` 登记 | `agent/config/versions.json`（缺项） |
| 6 | 正式关系名为 `HAS_GENRE`，非 `BELONGS_TO` | `数据图谱与实验规范 §3` |
| 7 | Genre 固定 18 类，含 `Children's` | `hadoop/config/rules.json genres.valid` |
| 8 | 四份作业本身均无推荐内容，推荐依据来自 `keJian/` 课件 | 作业四/五/六/七 + §3.4 |
| 9 | 推荐算法一 = Wide & Deep，算法二 = KGAT | `keJian/` 两份课件，见 §7.4 |
| 10 | KGAT 要求 `Genre` 为独立节点（高阶路径前提） | `keJian/KGAT...pdf` p.2 Fig.1；§7.3.2 |
| 11 | 作业七可直接支撑成员C 的链接分析 | 作业七 §2 |
| 12 | `registry.CATEGORIES` 需扩展 4 个类别 | `agent/tools/registry.py` |

---

## 九、下一步可立即启动

| 顺序 | 动作 | 是否需决策 |
|---|---|---|
| 1 | 产出 I3-01 输入盘点报告（含 `classifier_model`/`user_group` 待补标注） | 否 |
| 2 | 依 §6 出具 I3-02 schema 文档与字段字典（注意 §7.3.2 的 `Genre` 独立节点约束） | 否 |
| 3 | 向 B/C 发 schema 评审 Issue | 否 |
| 4 | 实现 I3-03 构图 + I3-03b 校验 + I3-03c 版本 | 否 |
| 5 | 产出 I3-03d 训练期测试小图 | 否 |
| 6 | 实现 I3-04 Wide & Deep 推荐工具（§7.2） | 否 |
| 7 | 实现 I3-05 KGAT 推荐工具（§7.3） | 否 |
| 8 | 产出推荐对照报告（§7.5 指标口径） | 否 |

> **全项已无算法级阻塞。** 唯一待补的工程前置项是 §5.1 第 5 条（`classifier_model` / `user_group` 版本号登记）。
