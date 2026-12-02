# 迭代三推荐模型实验报告

- 图谱：`20261201_002`；数据版本：`movielens-1m-v2-clean-v1`；规则版本：`rule-v2`。
- 时间边界：训练 `Timestamp <= 2000-11-22`（T1 epoch `974862386`）；验证 `974862386 < Timestamp <= 2000-12-10`（T2 epoch `976422054`）。测试期未用于训练、调参或报告。
- 相关项定义：验证期评分 `Rating >= 4`；候选集为图谱全量电影减去用户训练期已评分电影；仅统计训练期评分数不少于 10 的用户。
- 指标分两种候选口径：全目录 Recall@10/NDCG@10，以及服务实际可返回的“与用户高分训练电影共享 Genre”候选池 Recall@10/NDCG@10（仅在成功返回至少 10 项的用户上计算）。另报告服务成功率、候选证据覆盖、相关项证据覆盖、类型覆盖和热门度分位数。
- 训练样本：评分 `>=4` 作为正反馈；Wide & Deep 使用未评分电影负采样与二元交叉熵，KGAT 使用 BPR 成对损失，当前每个正例配 1 个固定随机未评分电影负例。KGAT 验证期单因素消融与正式指标使用同一图谱 `20261201_002`。`current_checkpoint` 已是 `5` epoch，`epochs_5` 与其参数相同，仅作固定种子重复性检查（服务池 Recall@10 +0.000000、NDCG@10 +0.000000）。`history_64` 呈混合变化，服务池 Recall@10 -0.001166、NDCG@10 +0.003317。`refresh_negative_each_epoch` 同时提高两项服务指标，服务池 Recall@10 +0.008444、NDCG@10 +0.009238。上述差异只代表该固定种子验证子集上的观测，不等同于统计显著或普遍因果结论。
- 版本口径：本表正式指标均基于最终图谱 `20261201_002`；`kgat-ablation.md` / `kgat-ablation.json` 记录同一图谱 `20261201_002` 的固定种子验证期筛查，与正式全量验证使用同一版本，但筛查结果不能替代全量评价。

## 算法依据与实现

- **Wide & Deep**：课程课件 `Wide  Deep Learning for Recommender Systems` §3.1–§3.4（PDF p.2–p.4）。Wide 部分包含 user/movie/group 线性项及 group×genre、occupation×genre 交叉；Deep 部分对用户、电影、类型嵌入拼接后经 MLP 排序。
- **KGAT**：课程课件 `KGAT Knowledge Graph Attention Network for recommendation` §2–§3.4（PDF p.2–p.7）。关系注意力分别聚合`Movie-HAS_GENRE->Genre` 与用户训练历史 `User-RATED->Movie`，以 BPR 优化排序。
- 本实验未使用测试集。训练超参数固定；KGAT 的 epoch/history/负样本消融筛查见 `kgat-ablation.md`（图谱 `20261201_002`）。

## 实验结果

| 算法 | Recall@10 全目录 | NDCG@10 全目录 | Recall@10 服务池（成功用户） | NDCG@10 服务池（成功用户） | 服务成功率 | 候选证据覆盖 | 相关项证据覆盖 | 平均候选 logit 标准差 | sigmoid 饱和率 | 用户 | 相关项 | 运行秒 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| wide_deep | 0.044273 | 0.161988 | 0.044379 | 0.162582 | 1.0000 | 0.9555 | 0.9826 | 2.0360 | 0.0000 | 441 | 16940 | 8.950 |
| kgat | 0.023202 | 0.086231 | 0.023229 | 0.086419 | 1.0000 | 0.9555 | 0.9826 | 6.4175 | 0.1899 | 441 | 16940 | 96.104 |

- `wide_deep`: 参数 `{"embedding_dim": 16, "hidden_dims": [64, 32], "dropout": 0.1, "learning_rate": 0.005, "weight_decay": 0.0001, "batch_size": 1024, "epochs": 2, "seed": 42, "min_train_ratings": 10, "max_evidence": 3}`；训练损失 `[0.5160544418192631, 0.4014707208055093]`；模型文件 `agent/artifacts/recommendation/wide_deep.pt`。
- `kgat`: 参数 `{"embedding_dim": 32, "dropout": 0.1, "learning_rate": 0.001, "l2": 1e-05, "batch_size": 512, "epochs": 5, "history_size": 16, "negative_sampling": "fixed", "negative_ratio": 1, "seed": 42, "min_train_ratings": 10, "max_evidence": 3}`；训练损失 `[2.7898301383109776, 1.963482156658653, 1.453580540283501, 1.130404551773888, 0.9184922557183417]`；模型文件 `agent/artifacts/recommendation/kgat.pt`。

## 验证解读

- KGAT 在全量验证集上达到 Wide & Deep 的 Recall@10 **52.4%**、NDCG@10 **53.2%**，当前验证期仍未同时追平 Wide & Deep 的两项指标。模型对比基于全量验证集；参数消融只使用确定性的筛查子集，不代表统计显著或普遍因果结论。
- **训练预算不对称，对比时必须一并说明**：Wide & Deep 的登记参数为 `epochs=2`（训练损失由 0.516 降至 0.401），KGAT 为 `epochs=5`。因此上述比值是在“KGAT 训练更充分、Wide & Deep 未做等轮数调优”条件下算出的；该对比对 KGAT 相对有利，即剩余差距只会被低估而不会被高估。本轮未给 Wide & Deep 补等轮数对照，也未做多种子重复，因此不能把剩余差距单独归因于模型表达力或图谱信息量。
- 服务候选覆盖了全部候选的 **95.55%**、验证相关项的 **98.26%**；服务成功率为 **100.0%**。两模型服务池与全目录指标接近，当前观察到的 KGAT 差距不能由证据候选过滤单独解释。
- KGAT 有 **18.99%** 的全目录 raw logits 经 sigmoid 后达到 `0.99999`；Wide & Deep 为 **0.00%**。接口以 raw logit 排序，`score_probability` 仅作未校准辅助值，所以该饱和不再制造排序并列。
- 当前全量结果中 KGAT 的训练期热门度分位为 **0.914**，Wide & Deep 为 **0.987**。同一图谱筛查中，`current_checkpoint` 热门度分位 0.919（+0.000）；`history_64` 热门度分位 0.925（+0.006）；`refresh_negative_each_epoch` 热门度分位 0.933（+0.014）。本轮没有测试期评价，也没有声称 KGAT 已追平 Wide & Deep。

## 热门度与多样性的边界裁决

结论：**在“排序质量优先”的本轮验收口径下接受当前训练配置，但不把热门度或多样性结论外推到测试期。**

- 当前图谱固定种子筛查中，`history_64` 呈混合变化，`refresh_negative_each_epoch` 同时提高两项服务指标；热门度分位同时随配置变化。因此不能把单次筛查结果解释为“牺牲排序换热门”的因果证据；该裁决仅基于验证期筛查子集。
- 当前全量 `20261201_002` 结果中，KGAT 热门度分位 **0.914** 低于 Wide & Deep 的 **0.987**，因此最终版本没有出现“KGAT 比 Wide & Deep 更热门”的现象；但不能由此推断用户级多样性更好。
- 本轮**没有**度量用户级多样性（ILD、类目熵、长尾/尾部覆盖率）。`genre_catalog_coverage`（KGAT 1.000 / Wide & Deep 0.944）是**类型目录级**覆盖，只能说明各类型都被推荐到，**不能**说明单个用户收到的 10 项是否足够分散。
- 边界：1）不据此声称多样性未受损；若需要多样性结论，必须先补用户级度量；2）引入多样性约束（重排/打散/长尾加权）时，本裁决失效并需重审；3）测试期需重新裁决，若热门度分位与验证期偏离明显，需重新评估。

## 局限与复现

- 类型覆盖和热门度分位仅为结果分布观察，不表示公平性或因果偏好。
- **多样性未做用户级度量**：本轮只报类型目录级覆盖与热门度分位，未计算 ILD、类目熵或长尾覆盖率。因此本报告不对“多样性是否受损”下任何结论；相关边界见上一节「热门度与多样性的边界裁决」。
- user_group 未独立登记（`analysis.json` 与 `versions.json` 中均为 `null`），Wide & Deep 的 group 特征实际取自已登记的 `res-4492caf82d7e`（`iter2-analysis-v1/clustering` 的 K-Means 指派），即 `kmeans_fallback`。该回退来源会写进每条推荐结果的 `limitations`，不伪装成正式 `user_group` 版本；重跑聚类不会改变 `graph_version`，但会改变 group 特征，届时需同步重训并重新登记模型哈希。
- 人口学字段未经独立核验，只作为模型特征。输出 `score` 为 raw logit，`score_probability` 为未校准 sigmoid 变换；模型分数是排序分数，不等于用户真实意图或显式评分预测。
- `score_probability_saturation_rate` 统计完整候选池中 sigmoid 分数达到 0.99999 的比例；排序和离线评估均直接使用 raw logit，因此概率饱和不会打乱排名。
- 复现命令：`python agent/tools/recommendation/train_recommenders.py --graph-version 20261201_002`。
