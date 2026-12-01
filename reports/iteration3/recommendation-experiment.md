# 迭代三推荐模型实验报告

- 图谱：`20261201_001`；数据版本：`movielens-1m-v2-clean-v1`；规则版本：`rule-v2`。
- 时间边界：训练 `Timestamp <= 2000-11-22`（T1 epoch `974862386`）；验证 `974862386 < Timestamp <= 2000-12-10`（T2 epoch `976422054`）。测试期未用于训练、调参或报告。
- 相关项定义：验证期评分 `Rating >= 4`；候选集为图谱全量电影减去用户训练期已评分电影；仅统计训练期评分数不少于 10 的用户。
- 指标分两种候选口径：全目录 Recall@10/NDCG@10，以及服务实际可返回的“与用户高分训练电影共享 Genre”候选池 Recall@10/NDCG@10（仅在成功返回至少 10 项的用户上计算）。另报告服务成功率、候选证据覆盖、相关项证据覆盖、类型覆盖和热门度分位数。
- 训练样本：评分 `>=4` 作为正反馈；Wide & Deep 使用未评分电影负采样与二元交叉熵，KGAT 使用 BPR 成对损失，当前每个正例配 1 个固定随机未评分电影负例。验证期单因素消融显示，5 epoch 有收益；逐 epoch 重采负例在该筛查子集上未改善指标。

## 算法依据与实现

- **Wide & Deep**：课程课件 `Wide  Deep Learning for Recommender Systems` §3.1–§3.4（PDF p.2–p.4）。Wide 部分包含 user/movie/group 线性项及 group×genre、occupation×genre 交叉；Deep 部分对用户、电影、类型嵌入拼接后经 MLP 排序。
- **KGAT**：课程课件 `KGAT Knowledge Graph Attention Network for recommendation` §2–§3.4（PDF p.2–p.7）。关系注意力分别聚合`Movie-HAS_GENRE->Genre` 与用户训练历史 `User-RATED->Movie`，以 BPR 优化排序。
- 本实验未使用测试集。训练超参数固定；KGAT 的 epoch/history/负样本消融筛查见 `kgat-ablation.md`。

## 实验结果

| 算法 | Recall@10 全目录 | NDCG@10 全目录 | Recall@10 服务池（成功用户） | NDCG@10 服务池（成功用户） | 服务成功率 | 候选证据覆盖 | 相关项证据覆盖 | 平均候选 logit 标准差 | sigmoid 饱和率 | 用户 | 相关项 | 运行秒 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| wide_deep | 0.048204 | 0.161082 | 0.048165 | 0.161367 | 1.0000 | 0.9555 | 0.9826 | 2.1152 | 0.0000 | 441 | 16940 | 41.016 |
| kgat | 0.023105 | 0.084282 | 0.023128 | 0.084671 | 1.0000 | 0.9555 | 0.9826 | 6.3987 | 0.1833 | 441 | 16940 | 352.844 |

- `wide_deep`: 参数 `{"embedding_dim": 16, "hidden_dims": [64, 32], "dropout": 0.1, "learning_rate": 0.005, "weight_decay": 0.0001, "batch_size": 1024, "epochs": 2, "seed": 42, "min_train_ratings": 10, "max_evidence": 3}`；训练损失 `[0.5150194902465028, 0.40100672477446264]`；模型文件 `agent/artifacts/recommendation/wide_deep.pt`。
- `kgat`: 参数 `{"embedding_dim": 32, "dropout": 0.1, "learning_rate": 0.001, "l2": 1e-05, "batch_size": 512, "epochs": 5, "history_size": 16, "negative_sampling": "fixed", "negative_ratio": 1, "seed": 42, "min_train_ratings": 10, "max_evidence": 3}`；训练损失 `[2.794446691477074, 1.962086325621455, 1.4531873849203, 1.1284922102712236, 0.9184812775198019]`；模型文件 `agent/artifacts/recommendation/kgat.pt`。

## 验证解读

- KGAT 在全量验证集上达到 Wide & Deep 的 Recall@10 **47.9%**、NDCG@10 **52.3%**；5 epoch 相比原 2 epoch 筛查基线有明显改善，但仍未追平 Wide & Deep。逐 epoch 重采负例没有实质提升。因此，现有证据支持“训练轮数不足是部分原因”，不支持把差距归因于候选池过滤或认为单靠更换负采样方式即可解决；消融是固定随机种子的验证期筛查，不代表统计显著或普遍因果结论。
- **训练预算不对称，对比时必须一并说明**：Wide & Deep 的登记参数为 `epochs=2`（训练损失由 0.515 降至 0.401，已处该配置的收敛点），KGAT 为 `epochs=5`。因此上述 47.9% / 52.3% 是“KGAT 训练更充分、Wide & Deep 未做等轮数调优”条件下算出的比值——该对比对 KGAT 相对有利，即差距只会被低估而不会被高估。但本轮未给 Wide & Deep 补等轮数对照，也未做多种子重复，因此不能把剩余差距单独归因于模型表达力或图谱信息量。
- 服务候选覆盖全部候选的 **95.55%**、验证相关项的 **98.26%**；服务成功率 **100%**。两模型服务池与全目录指标接近，当前观察到的 KGAT 差距不能由证据候选过滤单独解释。
- KGAT 有 **18.33%** 的全目录 raw logits 经 sigmoid 后达到 `0.99999`，Wide & Deep 为 **0%**。接口以 raw logit 排序，`score_probability` 仅作未校准辅助值，因此该饱和不再制造排序并列。
- 训练轮数增加也提高了推荐结果的训练期热门度分位（筛查子集由 0.744 升至 0.917；全量 5-epoch 结果为 0.914）。这是效果提升的取舍，需结合多样性/热门度目标评审；本轮没有测试期评价，也没有声称 KGAT 已达到 Wide & Deep 水平。

## 局限与复现

- 类型覆盖和热门度分位仅为结果分布观察，不表示公平性或因果偏好。
- user_group 未独立登记（`analysis.json` 与 `versions.json` 中均为 `null`），Wide & Deep 的 group 特征实际取自已登记的 `res-4492caf82d7e`（`iter2-analysis-v1/clustering` 的 K-Means 指派），即 `kmeans_fallback`。该回退来源会写进每条推荐结果的 `limitations`，不伪装成正式 `user_group` 版本；重跑聚类不会改变 `graph_version`，但会改变 group 特征，届时需同步重训并重新登记模型哈希。
- 人口学字段未经独立核验，只作为模型特征。输出 `score` 为 raw logit，`score_probability` 为未校准 sigmoid 变换；模型分数是排序分数，不等于用户真实意图或显式评分预测。
- `score_probability_saturation_rate` 统计完整候选池中 sigmoid 分数达到 0.99999 的比例；排序和离线评估均直接使用 raw logit，因此概率饱和不会打乱排名。
- 复现命令：`python agent/tools/recommendation/train_recommenders.py --graph-version 20261201_001`。
