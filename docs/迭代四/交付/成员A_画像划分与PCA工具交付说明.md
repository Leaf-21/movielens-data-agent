# 成员A 迭代四交付说明：18维画像、全局划分与单类型 PCA 工具

> 对应里程碑：M1（数据就绪）+ M2（PCA 单类型工具）
> 分支：`feature/iter4-pca-evaluation`
> 冻结口径依据：`docs/迭代四/第四次迭代实验.pdf` 第 4 页、`docs/迭代四/分工/迭代四M0冻结清单.md`、`docs/迭代四/分工/迭代四实验配置.json`

---

## 一、新增文件清单（未改动迭代二/三既有工具）

| 模块/文件 | 用途 | 依赖 |
|---|---|---|
| `agent/tools/data_common/iter4_profile.py` | 18 维高分占比画像构建、全局划分持久化与统一加载接口（A/B 共用） | 仅 Python 标准库 |
| `agent/tools/dimensionality_reduction/iter4_pca_tool.py` | 单类型 PCA 评估工具 `evaluate_pca_for_genre`（`tool_version = pca-iter4-v1`） | Python 标准库 + `numpy` |
| `tests/agent/test_iter4_profile_split.py` | 画像与全局划分边界单测（5 项） | `unittest` |
| `tests/agent/test_iter4_pca_tool.py` | PCA 核心算法、契约异常、Harness 自动发现及标准/PTC 双模式等价性测试（11 项） | `unittest` + `numpy` + Node |

---

## 二、给成员 B（K-means）的复用接口

成员 B 无需另行解析清洗数据或重新洗牌，直接复用 `data_common.iter4_profile`：

```python
from data_common import iter4_profile as P

# 1. 加载已持久化的 18 维画像与全局划分（自动校验版本号、T1、18 维顺序与 standardization=none）
bundle = P.load_iter4_profile_and_split(
    profile_version='profile-iter4-v1',
    split_id='split-iter4-v1',
    data_version='movielens-1m-v2-clean-v1',
    t1=974862386,
)

# 2. 按当前类型高分次数 >= 5 筛选三集合（不重新划分，各集合内部已按 UserID 升序排列）
splits = P.select_genre_splits(bundle, genre='Action', min_high_ratings=5)
# splits['fit'] / splits['validation'] / splits['test'] 每项结构：
# {'user_id': int, 'vector': [18 floats], 'genre_high_count': int, ...}
```

- 默认产物目录：`agent/artifacts/iter4/`（可通过环境变量 `ML_ITER4_ARTIFACT_DIR` 覆盖）：
  - `profile-iter4-v1.jsonl`：每行一位合格用户，含 `user_id`、`total_ratings_t1`、`high_rating_count_t1`、`genre_high_counts`、`vector`（18 维原始高分占比，方案 A，不做逐维标准化）、`vector_sum`
  - `profile-iter4-v1.meta.json`：特征字典、数据快照 SHA-256、`T1`、孤儿评分/重复对数据质量统计、筛选前后人数、各类型 ≥5 人数、生成时间与代码 commit
  - `split-iter4-v1.json`：全局 `fit / validation / test` UserID 清单（`UserID 升序 -> random.Random(42).shuffle -> floor(0.64N), floor(0.80N)`）

---

## 三、给成员 C（Harness / PTC）的接入说明

- **自动发现已生效**：`agent/src/harness/real_tools.py` 会直接自动发现首选入口：
  `dimensionality_reduction.iter4_pca_tool:run_pca_genre_evaluation`
- 运行 `python agent/src/harness/run_experiment.py check` 可见：
  - `real_tools.evaluate_pca_for_genre.available = true`
  - `real_tools.evaluate_pca_for_genre.source = "dimensionality_reduction.iter4_pca_tool:run_pca_genre_evaluation"`
- **严格单类型契约**：
  - `run_pca_genre_evaluation(payload)` 单参数签名，直接接收 Harness 注入 `experiment_run_id` 和 `output_uri` 后的 7 字段 payload；
  - 拒绝 `genres` 多类型入参与未知字段（返回 `INVALID_INPUT`）；
  - 缺失画像/划分返回 `DATA_UNAVAILABLE`；样本不足（`n_fit < 10` 或验证/测试为空或零方差）返回 `INSUFFICIENT_DATA` 并记录原因，不补造指标；
  - 同时支持外部命令 `--stdin` 协议（stdin JSON payload → stdout 统一信封 JSON）。
- **算法实现与口径说明（写入 `report.json` 的 `definitions` 字段）**：
  - PCA 拟合：仅拟合集协方差矩阵 + `np.linalg.eigh` + 确定性符号规范化（每主成分最大绝对值载荷取正号）；
  - 重构 RMSE：元素级 RMSE $\sqrt{\text{mean}((X - \hat{X})^2)}$；候选维数 `2/4/6/8/10/12` 在验证集计算，最终选定维数在全测试集计算；
  - Top-10 近邻检索：拟合检索库内精确欧氏距离，距离并列严格按 `UserID` 升序；
  - 选维与回退：累计解释方差比 ≥ 0.80 且验证保留率 ≥ 0.80 的最小有效维数；无候选达标回退 18 维（`compression_ratio = 0.0`）；
  - 测试验收与抽查：全测试集保留率 ≥ 0.80 标 `PASS` 否则 `REVIEW`；按 `UserID` 升序等距抽查最多 32 人，保留数 < 8 标「回退候选」，最差用户按保留数最少、并列取 `UserID` 最小；全测试集指标与抽查统计分开报告。
- **落盘文件**（位于 `output_uri` 对应目录）：
  - `report.json`：完整报告（含溯源信息、口径定义、全测试集指标、抽查统计、完整特征谱与 `summary`）
  - `detail.json`：PCA 变换器参数（均值 + 选定主成分载荷矩阵）、全部抽查用户的 `original_top10` / `reduced_top10` 名单与保留数、回退候选明细

---

## 四、在有清洗数据机器上的复现步骤

仓库不包含 gitignored 的 `.dat` 清洗快照文件。在拥有 `hadoop/output/clean/*.dat`（或 `data/movielens-1m-v2-clean-v1/*.dat`）的环境（如 WSL）中按顺序执行：

```bash
# 1. 生成冻结版 18 维画像与全局划分（核对输出：eligible_users=4727, split=3025/756/946, orphan=2109）
python3 agent/tools/data_common/iter4_profile.py

# 2. 检查 Harness 真实工具自动发现与冻结 Prompt 哈希
python3 agent/src/harness/run_experiment.py check

# 3. 独立自检任务 2.1：Action 专项 PCA
python3 agent/tools/dimensionality_reduction/iter4_pca_tool.py \
  --genre Action --experiment-run-id local-verify-21

# 4. 独立自检任务 2.2：按固定顺序逐类调用 10 次单类型工具
for g in Action Adventure Animation Comedy Crime Drama Horror Romance Sci-Fi Thriller; do
  python3 agent/tools/dimensionality_reduction/iter4_pca_tool.py \
    --genre "$g" --experiment-run-id local-verify-22
done

# 5. 运行成员 A 单测与 Harness 联调测试
cd tests/agent
python3 -m unittest -v test_iter4_profile_split test_iter4_pca_tool test_iter4_pre_m3 test_iter4_harness
```

---

## 五、本机验证记录

- `test_iter4_profile_split` + `test_iter4_pca_tool`：**16/16 通过**（包含真实 `evaluate_pca_for_genre` 经 Harness 跑通 E1↔E2 与 E3↔E4 标准/PTC 双模式逐字段一致性验证）
- `test_iter4_pre_m3` + `test_iter4_harness`：**30/30 通过**
- `run_experiment.py check`：`evaluate_pca_for_genre` 自动发现状态为 `available: true`
- 全仓回归（`tests/run_all.py`）：Hadoop 7/7、Frontend 74/74、Consistency 8/8 全部通过；Agent 588/590（2 项失败为旧迭代二 `test_dimensionality_reduction.py` 在 Windows GBK 环境下的 `python -I` 编码问题，与本次迭代四新增文件无关）
