# 成员 A 迭代三验收对照表

| 验收项 | 结果 | 证据 |
|---|---|---|
| User/Movie/Genre 与 RATED/HAS_GENRE schema | [x] | `graph-schema-v1.json` |
| 训练边时间边界及图版本登记 | [x] | `data/graphs/20261201_001/manifest.json` |
| 来源字段、异常隔离与校验 | [x] | `graph-validation.md` + `tests/agent/test_knowledge_graph.py` |
| 图谱工具（build/status/query/schema）`-I` 隔离运行 | [x] | `agent/tools/knowledge_graph/` + `test_knowledge_graph.py` |
| Wide & Deep / KGAT 独立推荐工具及版本检查 | [x] | `agent/tools/recommendation/` + `analysis.json` |
| 推荐排序、分数与可回查图谱证据 | [x] | `recommendation-experiment.md` |
| 未知用户、历史不足、候选不足、版本错配 | [x] | `tests/agent/test_recommendation_tools.py` + `tests/agent/test_knowledge_graph.py` |
| 验证期 Recall@10 / NDCG@10 实验记录 | [x] | `recommendation-experiment.md` |
| 测试期最终评价 | [ ] | 方案冻结后执行，不在本报告使用 |
