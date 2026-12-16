# 成员C 迭代四 M3 前交付说明（2026-12-16）

> 范围：按《迭代四时间计划与任务分解》D1–D2 及《成员C任务书》完成的 M3 前
> Harness / PTC / usage / 真实执行通道 / 冻结配置准备工作。M3 真实联调
> （E1/E2、E5/E6）需等待成员 A/B 单类型工具交付后执行。

## 一、已完成事项

| 文档任务 | 交付物 | 状态 |
|---|---|---|
| 白名单注册表与 `invokeTool` 适配器 | `agent/src/harness/registry.py`、`adapter.py` | 已完成（白名单/schema 校验/注入 run_id+output_uri/去重/轨迹/统计） |
| TS PTC 执行器与受控工具访问 | `ptc.py`、`ptc_wrapper.mjs` | 已完成（Node 类型擦除、静态危险语法拒绝、`--permission`、白名单桥接、超时杀进程组、源码/日志/轨迹/摘要落盘） |
| 标准模式执行循环 | `standard.py` | 已完成（直接 tool_calls、结果回传、最多 20 轮、逐请求 usage/轨迹落盘） |
| 逐请求与组级 Token 统计 | `usage.py` | 已完成（服务端 usage 映射、原始子字段保留、缺失标「不可获取」不填 0、PTC 程序 Token 不重复加计） |
| 真实工具执行通道 | `real_tools.py` | 已实现：`module:function` / `file.py:function` / 可调用对象 / 外部命令 stdin JSON→stdout JSON；统一信封契约校验；异常与违约转 FAILED，不伪造 SUCCESS |
| 标准/PTC 模型调用配置 | `model_client.py` | 已实现：复用 `agent/src/llm.py` provider 配置（OpenAI 兼容/Anthropic），返回 Harness 所需 OpenAI 兼容响应，保留 response.id/model/usage，支持 temperature/max_tokens 覆盖 |
| 4 份 Prompt v1 与 SHA-256 | `docs/迭代四/分工/prompts_v1/`、`prompts.py` | 已完成冻结与哈希校验；`run_experiment.py check` 校验 4/4 通过 |
| 冻结实验配置与配对校验 | `experiment.py`、`docs/迭代四/分工/迭代四实验配置.json` | 已实现 E1–E8 配置合并、冻结 Prompt 哈希校验、四对控制变量一致性校验与 runner 分派 |
| mock 端到端 1 次/10 次调用核验 | `tests/agent/test_iter4_harness.py` | 已完成（标准/PTC 专项 1 次、批量 10 次、顺序、摘要回传、失败行保留、超时与白名单） |
| 真实工具/模型调用通道测试 | `tests/agent/test_iter4_pre_m3.py` | 已覆盖模块函数/关键字签名/外部命令/契约违约/未接入工具/模型调用转换/配置配对/调用核验 |

## 二、真实工具接入方式（A/B 交付后）

无需修改 Harness 代码，按以下任一方式登记 A/B 单类型工具：

1. 自动发现候选：
   - PCA：`dimensionality_reduction.iter4_pca_tool:run_pca_genre_evaluation`
     等候选（含名称带 `iter4`/`genre` 的新工具文件扫描）；
   - K-means：`clustering.iter4_kmeans_tool:run_kmeans_genre_evaluation` 等候选。
2. 环境变量：
   - `ML_ITER4_PCA_TOOL=module:function` 或 `file.py:function`
   - `ML_ITER4_KMEANS_TOOL=module:function`
   - `ML_ITER4_TOOL_SPECS='{"evaluate_pca_for_genre": "...", ...}'`（或 JSON 文件路径）
3. 外部命令协议（可选）：spec 传 `{"command": [...], "timeout_s": ...}`，
   命令从 stdin 读取 payload JSON，stdout 输出统一信封 JSON。

工具函数既支持 `run(payload_dict)`，也兼容任务书示例的分字段关键字签名
（`genre, data_version, profile_version, split_id, t1, output_dir`）。

## 三、检查与运行命令

```bash
# M3 前准备自检：Prompt 哈希、四对配对配置、模型身份、真实工具接入状态
python3 agent/src/harness/run_experiment.py check

# A/B 工具交付后运行单组实验（真实模型 + 真实单类型工具）
python3 agent/src/harness/run_experiment.py run --experiment E1 --run-id <run_id>
```

注意：
- `run` 在真实工具未接入或大模型未配置时明确报 `TOOL_NOT_AVAILABLE` /
  `LLM_UNAVAILABLE`，不会用 mock 结果冒充正式实验；mock 验证只在单测中执行；
- 产物路径按冻结合同：工具报告/明细在 `reports/iter4/<run_id>/<tool>/<genre>/`，
  Harness 运行记录在 `reports/iter4/<run_id>/artifacts/<experiment_id>/`；
- 正式实验前需按 D4 要求完成版本冻结（数据/画像/split_id/工具版本/commit/Prompt）。

## 四、待后续阶段完成（非 M3 前）

- 接入 A/B 真实单类型工具并执行 E1/E2、E5/E6 技术联调与 E3/E4、E7/E8 批量联调（M3）；
- 正式八组实验与四对一致性核验（M4）；
- 汇总图表与署名 PDF 报告（M5）。
