# 迭代四 E1–E8 实验汇总（2026-12-18）

生成时间：2026-12-18T13:35:50Z（UTC）；模型：`qwen3.8-flash`；Prompt：冻结 v1；数据/画像/划分：`movielens-1m-v2-clean-v1` / `profile-iter4-v1` / `split-iter4-v1`；T1=`974862386`。

## 八组主表

| 组 | 模式 | Prompt | run_id | 模型请求 | 工具调用 | input | output | total | cached | reasoning | 一致性 | 状态 |
|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|
| E1 | STANDARD | P-PCA-S | `iter4-20261218-E1` | 2 | 1 | 3533 | 1927 | 5460 | 1024 | 669 | 一致 | SUCCESS |
| E2 | PTC | P-PCA-S | `iter4-20261218-E2` | 2 | 1 | 3029 | 6605 | 9634 | 1024 | 6181 | 一致 | SUCCESS |
| E3 | STANDARD | P-PCA-B | `iter4-20261218-E3` | 11 | 10 | 82708 | 4745 | 87453 | 65536 | 2006 | 一致 | SUCCESS |
| E4 | PTC | P-PCA-B | `iter4-20261218-E4` | 2 | 10 | 12300 | 13634 | 25934 | 1024 | 12198 | 一致 | SUCCESS |
| E5 | STANDARD | P-KM-S | `iter4-20261218-E5` | 2 | 1 | 3460 | 1711 | 5171 | 1024 | 734 | 一致 | SUCCESS |
| E6 | PTC | P-KM-S | `iter4-20261218-E6` | 2 | 1 | 3794 | 6092 | 9886 | 1024 | 4672 | 一致 | SUCCESS |
| E7 | STANDARD | P-KM-B | `iter4-20261218-E7` | 11 | 10 | 79900 | 5312 | 85212 | 61696 | 2545 | 一致 | SUCCESS |
| E8 | PTC | P-KM-B | `iter4-20261218-E8` | 2 | 10 | 11127 | 14607 | 25734 | 2048 | 12968 | 一致 | SUCCESS |

> Token 口径：服务端 usage 的 `total_tokens`（等于 `prompt_tokens + completion_tokens`）；`cached` 是输入的缓存命中子集，`reasoning` 是输出的推理子集，均原样保留、不重复加减。`tool_call_count` 来自实际轨迹日志。

## 配对 Token 变化（PTC 相对标准）

| 对照对 | 标准 total | PTC total | Δtotal | Δinput | Δoutput | 标准请求→PTC请求 |
|---|---:|---:|---:|---:|---:|---|
| E1/E2 | 5,460 | 9,634 | +4174 (+76.4%) | -504 (-14.3%) | +4678 (+242.8%) | 2→2 |
| E3/E4 | 87,453 | 25,934 | -61519 (-70.3%) | -70408 (-85.1%) | +8889 (+187.3%) | 11→2 |
| E5/E6 | 5,171 | 9,886 | +4715 (+91.2%) | +334 (+9.7%) | +4381 (+256.0%) | 2→2 |
| E7/E8 | 85,212 | 25,734 | -59478 (-69.8%) | -68773 (-86.1%) | +9295 (+175.0%) | 11→2 |

## 结果一致性核验

核验规则：离散字段/字符串/状态/人数/版本精确相等；数值与浮点按 `|a-b| <= 1e-12 + 1e-12*max(|a|,|b|)` 比较；排除运行期路径/耗时字段 `experiment_run_id, report_uri, detail_uri, model_uri, model_spec_uri, generated_at, elapsed_ms, peak_alloc_bytes`。

| 对照对 | 比较文件数 | 控制变量 | 调用核验 | 最大浮点绝对差 | 非数值差异 | 结论 |
|---|---:|---|---|---:|---:|---|
| E1/E2 | 2 / 2 | 一致 | 通过 | 0.00e+00 | 0 | 一致 |
| E3/E4 | 20 / 20 | 一致 | 通过 | 0.00e+00 | 0 | 一致 |
| E5/E6 | 3 / 3 | 一致 | 通过 | 1.11e-16 | 0 | 一致 |
| E7/E8 | 30 / 30 | 一致 | 通过 | 1.11e-16 | 0 | 一致 |

总体结论：**四对结果一致**。

## 图表与报告文件

- `reports/iter4/figures/fig_token_comparison.png`：四对 Token 对比图
- `reports/iter4/figures/fig_requests_calls.png`：请求数与工具调用数图
- `reports/iter4/12_Hearthstone_第四次迭代实验报告.pdf`：署名 PDF 报告
