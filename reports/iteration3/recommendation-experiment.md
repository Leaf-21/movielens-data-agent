# 迭代三推荐模型实验报告

- 图谱：`20261201_002`；数据版本：`movielens-1m-v2-clean-v1`；规则版本：`rule-v2`。
- 时间边界：训练 `Timestamp <= 2000-11-22`（T1 epoch `974862386`）；验证 `974862386 < Timestamp <= 2000-12-10`（T2 epoch `976422054`）。测试期未用于训练、调参或报告。
- 相关项定义：验证期评分 `Rating >= 4`；候选集为图谱全量电影减去用户训练期已评分电影；仅统计训练期评分数不少于 10 的用户。
- 指标分两种候选口径：全目录 Recall@10/NDCG@10，以及服务实际可返回的“与用户高分训练电影共享 Genre”候选池 Recall@10/NDCG@10。另报告服务成功率、候选证据覆盖、相关项证据覆盖、类型覆盖和热门度分位数。
- 训练样本：评分 `>=4` 作为正反馈；Wide & Deep 使用未评分电影负采样与二元交叉熵，KGAT 使用 BPR 成对损失。随机种子固定为 42。

## 算法依据与实现

- **Wide & Deep**：课程课件 `Wide  Deep Learning for Recommender Systems` §3.1–§3.4（PDF p.2–p.4）。Wide 部分包含 user/movie/group 线性项及 group×genre、occupation×genre 交叉；Deep 部分对用户、电影、类型嵌入拼接后经 MLP 排序。
- **KGAT**：课程课件 `KGAT Knowledge Graph Attention Network for recommendation` §2–§3.4（PDF p.2–p.7）。关系注意力分别聚合`Movie-HAS_GENRE->Genre` 与用户训练历史 `User-RATED->Movie`，以 BPR 优化排序。
- 本实验未使用测试集。训练超参数固定；KGAT 的 epoch/history/负样本消融筛查见 `kgat-ablation.md`。

## 实验结果

| 算法 | Recall@10 全目录 | NDCG@10 全目录 | Recall@10 服务池 | NDCG@10 服务池 | 服务成功率 | 候选证据覆盖 | 相关项证据覆盖 | 平均候选 logit 标准差 | sigmoid 饱和率 | 用户 | 相关项 | 运行秒 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| wide_deep | 0.044273 | 0.161988 | 0.044379 | 0.162582 | 1.0000 | 0.9555 | 0.9826 | 2.0360 | 0.0000 | 441 | 16940 | 12.326 |
| kgat | 0.011485 | 0.039703 | 0.011489 | 0.039576 | 1.0000 | 0.9555 | 0.9826 | 6.3273 | 0.1287 | 441 | 16940 | 48.253 |

- `wide_deep`: 参数 `{"embedding_dim": 16, "hidden_dims": [64, 32], "dropout": 0.1, "learning_rate": 0.005, "weight_decay": 0.0001, "batch_size": 1024, "epochs": 2, "seed": 42, "min_train_ratings": 10, "max_evidence": 3}`；训练损失 `[0.5160544418192631, 0.4014707208055093]`；模型文件 `agent/artifacts/recommendation/wide_deep.pt`。
- `kgat`: 参数 `{"embedding_dim": 32, "dropout": 0.1, "learning_rate": 0.001, "l2": 1e-05, "batch_size": 512, "epochs": 2, "history_size": 16, "seed": 42, "min_train_ratings": 10, "max_evidence": 3}`；训练损失 `[2.7898301383109776, 1.963482156658653]`；模型文件 `agent/artifacts/recommendation/kgat.pt`。

## 局限与复现

- 类型覆盖和热门度分位仅为结果分布观察，不表示公平性或因果偏好。
- user_group 未独立登记，Wide & Deep 使用 `profile-v1` 对应的 K-Means指派；服务结果会显式标注该回退来源。
- 人口学字段未经独立核验，只作为模型特征。输出 `score` 为 raw logit，`score_probability` 为未校准 sigmoid 变换；模型分数是排序分数，不等于用户真实意图或显式评分预测。
- `score_probability_saturation_rate` 统计完整候选池中 sigmoid 分数达到 0.99999 的比例；排序和离线评估均直接使用 raw logit，因此概率饱和不会打乱排名。
- 复现命令：`python agent/tools/recommendation/train_recommenders.py --graph-version 20261201_002`。
