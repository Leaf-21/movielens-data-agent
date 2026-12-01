# 迭代三知识图谱构建与校验报告

- 图谱版本：`20261201_001`（来源 manifest；未在此脚本中重建图谱）
- 数据版本：`movielens-1m-v2-clean-v1`；规则版本：`rule-v2`
- 时间边界：T1=`2000-11-22` (974862386)，T2=`2000-12-10` (976422054)；图谱 `RATED` 仅使用训练期。
- 实体计数：`{"user": 6025, "movie": 3883, "genre": 18}`；关系计数：`{"rated": 698039, "has_genre": 6408}`；异常数：`2374`。
- 校验状态：**通过**；检查项：7。

## 校验明细

| 校验项 | 结果 | 摘要 |
|---|---|---|
| pk_uniqueness | 通过 | 节点 9926，边 704447；重复 node_id=0，重复业务主键=0，重复 edge_id=0 |
| rated_endpoints | 通过 | RATED 边 698039 条；悬挂 User 端=0，悬挂 Movie 端=0；入图训练期评分 698039 条（与边数应相等） |
| has_genre_endpoints | 通过 | HAS_GENRE 边 6408 条；悬挂 Movie 端=0，悬挂 Genre 端=0，越出词表类型=0 |
| field_domain | 通过 | 违例计数: 0（全部合法） |
| provenance | 通过 | 缺失或错配计数: 0（全部齐全且一致） |
| derived_provenance | 通过 | 图中无派生元素（迭代二结果按设计不入图，见 §6.5 选项 A），本条以"零派生元素"通过；manifest 另行登记迭代二各产物版本 |
| isolation_report | 通过 | 异常类别 6 项齐全=True；总异常条目 2374 |

异常隔离与数据覆盖详情以 `data/graphs/20261201_001/manifest.json` 为准。
