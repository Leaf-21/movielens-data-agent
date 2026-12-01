# 迭代三推荐模型实验报告

- 图谱：`20261201_001`；数据版本：`movielens-1m-v2-clean-v1`；规则版本：`rule-v2`。
- 时间边界：训练 `Timestamp <= 2000-11-22`（T1 epoch `974862386`）；验证 `974862386 < Timestamp <= 2000-12-10`（T2 epoch `976422054`）。测试期未用于训练、调参或报告。
- 相关项定义：验证期评分 `Rating >= 4`；候选集为图谱全量电影减去用户训练期已评分电影；仅统计训练期评分数不少于 10 的用户。
- 指标：用户宏平均 Recall@10、NDCG@10；额外报告类型目录覆盖、训练期热门度分位数及 Top-10 图谱证据覆盖率。
- 训练样本：评分 `>=4` 作为正反馈；Wide & Deep 使用未评分电影负采样与二元交叉熵，KGAT 使用 BPR 成对损失。随机种子固定为 42。

## 算法依据与实现

- **Wide & Deep**：课程课件 `Wide  Deep Learning for Recommender Systems` §3.1–§3.4（PDF p.2–p.4）。Wide 部分包含 user/movie/group 线性项及 group×genre、occupation×genre 交叉；Deep 部分对用户、电影、类型嵌入拼接后经 MLP 排序。
- **KGAT**：课程课件 `KGAT Knowledge Graph Attention Network for recommendation` §2–§3.4（PDF p.2–p.7）。关系注意力分别聚合`Movie-HAS_GENRE->Genre` 与用户训练历史 `User-RATED->Movie`，以 BPR 优化排序。
- 本实验按配置固定一组超参数，未用测试集选择；报告的 Recall/NDCG基于完整图谱电影候选池，服务侧只返回带真实图谱路径证据的候选。

## 实验结果

| 算法 | Recall@10 | NDCG@10 | 验证用户 | 相关项 | 类型覆盖 | 证据覆盖 | 热门度分位 | 运行秒 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| wide_deep | 0.048204 | 0.161082 | 441 | 16940 | 0.9444 | 0.9957 | 0.9873 | 17.531 |
| kgat | 0.010934 | 0.039095 | 441 | 16940 | 1.0000 | 0.9785 | 0.6979 | 74.375 |

- `wide_deep`: 参数 `{"embedding_dim": 16, "hidden_dims": [64, 32], "dropout": 0.1, "learning_rate": 0.005, "weight_decay": 0.0001, "batch_size": 1024, "epochs": 2, "seed": 42, "min_train_ratings": 10, "max_evidence": 3}`；训练损失 `[0.5150194902465028, 0.40100672477446264]`；模型文件 `agent/artifacts/recommendation/wide_deep.pt`。
- `kgat`: 参数 `{"embedding_dim": 32, "dropout": 0.1, "learning_rate": 0.001, "l2": 1e-05, "batch_size": 512, "epochs": 2, "history_size": 16, "seed": 42, "min_train_ratings": 10, "max_evidence": 3}`；训练损失 `[2.794446691477074, 1.962086325621455]`；模型文件 `agent/artifacts/recommendation/kgat.pt`。

## 局限与复现

- 类型覆盖和热门度分位仅为结果分布观察，不表示公平性或因果偏好。
- user_group 未独立登记，Wide & Deep 使用 `profile-v1` 对应的 K-Means指派；服务结果会显式标注该回退来源。
- 人口学字段未经独立核验，只作为模型特征。模型分数是排序分数，不等于用户真实意图或显式评分预测。
- 复现命令：`python agent/tools/recommendation/train_recommenders.py --graph-version 20261201_001`。
