# 成员B 迭代四交付说明：单类型 K-means 聚类工具与 3.1/3.2 结果

> 对应里程碑：M2（单类型工具）+ M3（真实通道接入支持）+ 本地 3.1/3.2 验证结果
> 分支：`feature/iter4-kmeans-evaluation`
> 冻结口径依据：`docs/迭代四/第四次迭代实验.pdf` 第 5 页、`docs/迭代四/分工/迭代四M0冻结清单.md`、`docs/迭代四/分工/迭代四实验配置.json`

---

## 一、新增文件清单（未改动迭代二/三既有工具）

| 模块/文件 | 用途 | 依赖 |
|---|---|---|
| `agent/tools/clustering/iter4_kmeans_tool.py` | 单类型 K-means 评估工具 `evaluate_kmeans_for_genre`（`tool_version = kmeans-iter4-v1`） | Python 标准库 + `numpy` + `scikit-learn` |
| `tests/agent/test_iter4_kmeans_tool.py` | K-means 核心算法、契约异常、Harness 自动发现、CLI 与标准/PTC 双模式等价性测试（14 项） | `unittest` + `numpy` + `scikit-learn` + Node（仅 PTC 联调用例） |
| `reports/iter4/memberb-iter4-v1-summary.md` / `.json` | 3.1 专项 + 3.2 十类型本地验证汇总表 | 无 |
| `reports/iter4/memberb-iter4-v1-special/**` | Action 专项 3.1 完整报告与明细 | 由工具生成 |
| `reports/iter4/memberb-iter4-v1-batch/**` | 十类型批量 3.2 完整报告与明细 | 由工具生成 |

## 二、给成员 C 的接入说明

### 1. 工具名与自动发现

- 统一工具名：`evaluate_kmeans_for_genre`
- 自动发现首选入口：`clustering.iter4_kmeans_tool:run_kmeans_genre_evaluation`
- 同时提供别名：`evaluate_kmeans_for_genre`、`run_for_genre`
- 运行 `python3 agent/src/harness/run_experiment.py check` 可见：

```json
"evaluate_kmeans_for_genre": {
  "available": true,
  "source": "clustering.iter4_kmeans_tool:run_kmeans_genre_evaluation"
}
```

### 2. 入参与返回

严格遵循冻结接口，一次只接受一种电影类型：

```json
{
  "genre": "Action",
  "data_version": "movielens-1m-v2-clean-v1",
  "profile_version": "profile-iter4-v1",
  "split_id": "split-iter4-v1",
  "t1": 974862386,
  "experiment_run_id": "由 Harness 适配器注入",
  "output_uri": "由 Harness 适配器注入"
}
```

- 拒绝 `genres: [...]` 多类型入参、未知字段、非法 `genre`、缺失字段、非整数 `t1`（返回 `INVALID_INPUT`）。
- 返回统一信封：`status, tool_name, genre, experiment_run_id, data_version, profile_version, split_id, tool_version, summary, report_uri, detail_uri, metrics, error, warnings`。
- 状态值：`SUCCESS`、`PARTIAL`、`INSUFFICIENT_DATA`、`DATA_UNAVAILABLE`、`INVALID_INPUT`、`FAILED`。
  - 正常完成返回 `SUCCESS`；
  - 测试集轮廓系数不可计算时保留结果并返回 `PARTIAL`，在 `error` / `warnings` 中说明，不补造指标；
  - 样本不足或所有候选 K 均无效时返回 `INSUFFICIENT_DATA` 并落盘原因。

`summary` 至少包含：

```text
fit_user_count, validation_user_count, test_user_count
candidate_k_results: [{k, valid, validation_silhouette, invalid_reason}, ...]
selected_k, validation_silhouette
test_silhouette, test_mean_squared_centroid_distance
clusters: [{cluster_id, test_user_count, test_user_ratio,
            top_types: [{genre, weight}, ...]}, ...]
needs_review_count, audit_user_count
worst_audit_user_id, worst_audit_user_silhouette
```

### 3. 产物布局

按冻结合同，`output_uri = reports/iter4/<experiment_run_id>/evaluate_kmeans_for_genre/<genre>`：

- `report.json`：溯源信息、口径定义、候选 K 结果、选定 K、测试指标、簇统计与偏好、核查统计、完整 `summary`，并登记 `model_uri`、`model_spec_uri`、`environment`（实际 Python / numpy / scikit-learn / joblib 版本）与 `code_commit`。
- `detail.json`：三组用户 ID 清单与人数、拟合簇大小与全部簇心、**全部测试用户**的簇归属/簇心距离/个人轮廓系数、抽查用户明细、核查统计，并登记模型与环境信息。
- `model.joblib`：选定 K 的拟合 sklearn KMeans 模型（仅用拟合集训练），可用 `joblib.load` 加载复现预测。
- `model.json`：可读模型规格，含 `selected_k`、KMeans 参数、18 维特征顺序、簇心、`n_features`、训练范围、数据/画像/划分版本、代码 commit 与运行环境。
- 不提供一次处理十类的批量业务工具；3.2 的批量循环由标准模式模型或 PTC 程序调用该单类型工具 10 次完成。

### 4. 调用示例

```bash
# 单次调用（专项 3.1）
python3 agent/tools/clustering/iter4_kmeans_tool.py \
  --genre Action --experiment-run-id memberb-iter4-v1-special

# CLI stdin 协议（外部命令通道可用）
python3 agent/tools/clustering/iter4_kmeans_tool.py --stdin < payload.json

# 十类型顺序调用（批量 3.2 的调用方逻辑）
for g in Action Adventure Animation Comedy Crime Drama Horror Romance Sci-Fi Thriller; do
  python3 agent/tools/clustering/iter4_kmeans_tool.py \
    --genre "$g" --experiment-run-id memberb-iter4-v1-batch
done
```

## 三、算法与口径（与 PDF 第 5 页 / 冻结规范一致）

- 复用成员 A 的 `agent/tools/data_common/iter4_profile.py`：
  - `load_iter4_profile_and_split(...)` 加载并校验 `profile-iter4-v1` / `split-iter4-v1`；
  - `select_genre_splits(...)` 在每个全局集合内筛选当前类型高分次数 `>= 5` 的用户；
  - 不重新划分、不做 PCA、不做逐维标准化。
- `KMeans` 参数固定：`init="k-means++"`、`random_state=42`、`n_init=20`、`max_iter=300`、`tol=1e-4`、`algorithm="lloyd"`。
- 仅拟合集参与拟合；用户按 UserID 升序输入；候选 `K = 2,3,4,5,6`。
- 验证用户按最近拟合簇心分配；对**全部验证用户**计算平均轮廓系数；有效候选中取最高分，与最高分相差 `<= 1e-12` 时取较小 K；无效 K 记录原因、不参与比较。
- 测试指标：全测试集平均轮廓系数（`sklearn.metrics.silhouette_score`）、平均平方簇心距离、各簇测试人数与占比。
- 簇偏好：拟合簇心权重最高的前三类型及实际权重；权重并列按类型英文名升序。
- 边界核查：测试用户按 UserID 升序，等距抽查最多 32 人；个人轮廓系数用 `silhouette_samples` 在**全部测试用户**范围内计算；负值标“需核查”；最低分者为最差抽查用户，并列取 UserID 较小者。
- 指标定义口径：
  - `needs_review_count` = 全部测试用户中个人轮廓系数 `< 0` 的人数（另在 `metrics.audit_needs_review_count` 记录抽查用户中负值人数）；
  - `worst_audit_user_*` 仅在等距抽查用户中按 `(个人轮廓系数, UserID)` 取最小值；
  - 负值只提示边界风险，不判定分群错误。

## 四、真实数据本地验证结果

数据：`movielens-1m-v2-clean-v1`、`profile-iter4-v1`、`split-iter4-v1`、`T1=974862386`、`tool_version=kmeans-iter4-v1`。3.1 专项与 3.2 十类型批量共 11 次独立调用，全部返回 `SUCCESS`。

- 专项运行 ID：`memberb-iter4-v1-special`（报告：`reports/iter4/memberb-iter4-v1-special/...`）
- 批量运行 ID：`memberb-iter4-v1-batch`（报告：`reports/iter4/memberb-iter4-v1-batch/...`）
- 汇总表：`reports/iter4/memberb-iter4-v1-summary.md`、`reports/iter4/memberb-iter4-v1-summary.json`
- 每类产物包含 `report.json`、`detail.json`、`model.joblib`、`model.json`；本次 11 次结果的 `code_commit` 均为 `5fd10de`（工具代码提交），`environment` 记录实际运行依赖版本。

### 3.1 Action 专项

| 类型 | 状态 | 拟合 | 验证 | 测试 | 选定 K | 验证轮廓 | 测试轮廓 | 平均平方簇心距离 | 需核查 | 抽查 | 最差抽查 UserID | 最差轮廓 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Action | SUCCESS | 2268 | 563 | 682 | 2 | 0.281385 | 0.298049 | 0.142391 | 29 | 32 | 2224 | -0.024455 |

Action 选定 K=2：测试集簇 0 有 485 人（71.1%），前三偏好为 Drama / Comedy / Action；簇 1 有 197 人（28.9%），前三偏好为 Action / Sci-Fi / Thriller。该描述只来自拟合簇心权重，不将簇标签解释为好/坏用户。

### 3.2 十类型批量

| 类型 | 状态 | 拟合 | 验证 | 测试 | 选定 K | 验证轮廓 | 测试轮廓 | 平均平方簇心距离 | 需核查 | 抽查 | 最差抽查 UserID | 最差轮廓 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Action | SUCCESS | 2268 | 563 | 682 | 2 | 0.281385 | 0.298049 | 0.142391 | 29 | 32 | 2224 | -0.024455 |
| Adventure | SUCCESS | 1713 | 410 | 525 | 2 | 0.310504 | 0.318490 | 0.124348 | 21 | 32 | 4250 | -0.042742 |
| Animation | SUCCESS | 764 | 183 | 246 | 3 | 0.220855 | 0.255204 | 0.078763 | 28 | 32 | 4556 | -0.202264 |
| Comedy | SUCCESS | 2590 | 657 | 828 | 2 | 0.249849 | 0.255731 | 0.145339 | 29 | 32 | 2144 | 0.007250 |
| Crime | SUCCESS | 1444 | 360 | 479 | 2 | 0.276262 | 0.305597 | 0.109449 | 5 | 32 | 4904 | 0.053176 |
| Drama | SUCCESS | 2769 | 695 | 865 | 2 | 0.259378 | 0.268223 | 0.151068 | 19 | 32 | 3934 | 0.038649 |
| Horror | SUCCESS | 915 | 219 | 281 | 3 | 0.331063 | 0.325198 | 0.086635 | 7 | 32 | 3990 | -0.052286 |
| Romance | SUCCESS | 1890 | 457 | 585 | 2 | 0.250368 | 0.253169 | 0.118727 | 10 | 32 | 5157 | -0.005896 |
| Sci-Fi | SUCCESS | 1781 | 445 | 560 | 2 | 0.305782 | 0.312443 | 0.131777 | 27 | 32 | 3819 | -0.064738 |
| Thriller | SUCCESS | 2201 | 551 | 696 | 2 | 0.288022 | 0.295761 | 0.140208 | 19 | 32 | 3726 | -0.016826 |

## 五、测试记录

执行命令（在 WSL / 有数据环境中）：

```bash
cd tests/agent
ML_NODE=/path/to/node python3 -m unittest -v test_iter4_kmeans_tool
# 本机 WSL 的 PATH 中没有 node（Node 在 vscode-server 自带二进制中）；
# 若不设 ML_NODE，本模块 PTC 等价性用例会自动 skip，成员 A 的 PCA PTC 用例则会直接失败。
# 验收复跑请确保 node 在 PATH 或设置 ML_NODE。
```

结果（设置 `ML_NODE` 后）：

- `test_iter4_kmeans_tool`：**21/21 通过**（含真实工具经 Harness 自动发现的 1 次 Action 与 10 类型批量调用；含标准模式与 PTC 模式调用同一 K-means 工具的 E5↔E6、E7↔E8 结果逐字段一致性验证）。
- 迭代四已有测试加本模块回归：`test_iter4_profile_split test_iter4_pca_tool test_iter4_pre_m3 test_iter4_harness test_iter4_kmeans_tool` 合计 **67 项，62 通过、5 项跳过**。跳过的 5 项为既有 C 侧 `test_iter4_harness` 的 PTC 用例，原因是当前 WSL 的 `PATH` 中没有 `node`（其跳过条件未识别 `ML_NODE`）；不是失败，也不影响 B 工具逻辑。
- `python3 agent/src/harness/run_experiment.py check`：`evaluate_kmeans_for_genre.available = true`，来源为 `clustering.iter4_kmeans_tool:run_kmeans_genre_evaluation`。

本模块测试覆盖：

- 固定 KMeans 参数与候选 K 范围；
- 验证集全量轮廓系数选 K、`1e-12` 并列取小 K；
- 簇心前三类型权重并列按英文名排序；
- 等距抽查 `m=1`、`n<32`、`n>=32` 边界；
- 负轮廓标“需核查”、最差抽查用户并列取小 UserID；
- 无效 K（K 超过拟合人数、验证集仅分配到 1 簇、拟合阶段形成少于 K 个非空簇等）记录原因且不补造选择结果；
- 数据隔离：spy 断言 KMeans.fit 只接收拟合集、silhouette_score 只接收验证集、silhouette_samples 只接收测试集；改动测试集不改变拟合中心和选 K；
- 用户输入乱序后结果一致；
- 负轮廓标“需核查”、最差抽查用户并列取小 UserID；测试集人数超过 32 时，抽查范围外的负轮廓仍计入 `needs_review_count`；
- 选 K 并列时 `summary.validation_silhouette` 取选中 K 的分数，而不是最高分本身；
- 拒绝多类型入参、非法 genre、缺失/未知字段、非法 t1；
- 画像/划分缺失返回 `DATA_UNAVAILABLE`，样本不足返回 `INSUFFICIENT_DATA`；测试轮廓不可计算时返回 `PARTIAL` 并保留原因；拟合空簇退化分支；
- 成功结果的 `report.json` / `detail.json` / `model.joblib` / `model.json` 落盘、模型可加载、环境版本与摘要字段完整、重复运行确定性；
- CLI `--stdin` 外部命令协议；
- Harness 自动发现与专项 1 次 / 批量 10 次固定顺序调用；
- 标准模式与 PTC 模式真实工具结果一致性。

## 六、复现步骤

在拥有 `hadoop/output/clean/*.dat` 或 `data/movielens-1m-v2-clean-v1/*.dat` 的环境中：

```bash
# 0. 画像与全局划分（如尚未生成；成员 A 已有产物时可跳过）
python3 agent/tools/data_common/iter4_profile.py

# 1. 检查 Harness 自动发现
python3 agent/src/harness/run_experiment.py check

# 2. 3.1 Action 专项
python3 agent/tools/clustering/iter4_kmeans_tool.py \
  --genre Action --experiment-run-id memberb-iter4-v1-special

# 3. 3.2 十类型批量（固定顺序，逐类独立调用；不得用一次调用替代）
for g in Action Adventure Animation Comedy Crime Drama Horror Romance Sci-Fi Thriller; do
  python3 agent/tools/clustering/iter4_kmeans_tool.py \
    --genre "$g" --experiment-run-id memberb-iter4-v1-batch
done

# 4. 测试
cd tests/agent
python3 -m unittest -v test_iter4_kmeans_tool
```

依赖：WSL 中 `scikit-learn`、`numpy` 可用；K-means 不使用 LLM，也不读取 `.env`。PTC 联调用例额外需要 Node。

## 七、给 C 的联调注意点

1. **不要另写批量 K-means 工具**；用同一 `evaluate_kmeans_for_genre` 在标准模式下逐类调用 10 次，或在 PTC 里循环 10 次。
2. **适配器注入**：模型/程序只传前 5 个业务字段；`experiment_run_id`、`output_uri` 由适配器注入。工具会校验二者必填。
3. **报告引用**：每类产物独立落盘，PTC 只把每类 `summary` 返回模型即可；完整 `report.json` / `detail.json` 与 `model.joblib` / `model.json` 已保存，报告内可用 `model_uri` / `model_spec_uri` 定位。
4. **结果一致性核验字段**：三组人数、候选 K 有效性与验证轮廓、选定 K、测试轮廓、平均平方簇心距离、簇人数/占比、前三偏好、需核查/抽查人数、最差抽查用户；离散字段严格一致，浮点可按预先声明容差比较（同数据同实现下当前候选验证轮廓与测试指标可复现一致）。
5. **PTC 环境**：本机若 `PATH` 中没有 `node`，PTC 执行会报 `NODE_UNAVAILABLE`/`NODE_START_FAILED`；需像成员 C 的现有方案一样提供可用 Node（本项目部分用例支持 `ML_NODE`）。
6. **E5–E8 正式实验尚未执行**：本交付包含 3.1/3.2 的本地真实数据验证结果；八组实验的模型调用、Token 统计、四对一致性表与 PDF 仍由成员 C 组织，B 负责结果核对。

## 八、已知限制与未决问题

- 本次运行环境：Python 3.12.3、numpy 2.5.4、scikit-learn 1.9.1、joblib 1.6.0（D0 预研记录为 scikit-learn 1.7.2 / numpy 2.2.6）；每份报告已把这些实际版本写入 `environment`。`model.joblib` 由当前 scikit-learn 版本生成，跨版本加载需以 `environment` 核对。
- 若某类型测试集轮廓系数不可计算（例如测试用户只落到 1 个簇），工具会返回 `PARTIAL` 并把该字段记为 `null`、附原因，不填造数值；本次 11 次真实数据调用未出现该情况。
- 若某候选 K 因样本量/簇数条件无效，会在 `candidate_k_results[].invalid_reason` 写明原因并排除比较；本次 11 次真实数据调用 5 个候选 K 均有效。
- `needs_review_count` 当前口径为全部测试用户中个人轮廓系数 `< 0` 的人数，抽查中的负值人数另记在 `metrics.audit_needs_review_count`；建议与成员 C 及验收方再确认一次对 PDF 措辞的读法。
- 正式实验环境需统一数据快照、画像/划分版本、工具 commit 与模型配置；本说明中的 run_id 仅为 B 本地验证，不要与 E5–E8 的正式 run_id 混用。
- 本交付的 3.1/3.2 本地结果是在工具代码提交 `5fd10de` 后重新生成并另做一次结果提交；复现时请检出报告中 `code_commit` 对应的提交。

## 九、交付检查

- [x] Action 专项 K-means 完整报告、模型、归属与核查明细
- [x] 十类型单类型聚类工具
- [x] 十类独立模型、归属、摘要和完整报告
- [x] 十类型统一汇总表
- [x] 固定参数和选 K 过程记录
- [x] 边界用户核查明细及异常说明
- [x] 单元/集成测试与复现说明
- [x] 对 C 的稳定工具名、schema、返回字段和调用示例
