# 迭代四 E1–E8 四对一致性核验

总体结论：**一致**

核验口径：离散字段、字符串、版本、状态、人数、选维/选 K 精确比较；业务数值/浮点字段按 |a-b| <= 1e-12 + 1e-12*max(|a|,|b|) 比较，未对全部字段统一四舍五入。

排除字段：`artifact_dir, detail_uri, duration_ms, elapsed_ms, experiment_run_id, files, finished_at, generated_at, model_spec_uri, model_uri, peak_alloc_bytes, report_uri, started_at`

| 对照对 | 比较文件数 | 最大浮点绝对差 | 非数值差异 | 结论 |
|---|---:|---:|---:|---|
| E1/E2 | 2 | 0.00e+00 | 0 | 一致 |
| E3/E4 | 20 | 0.00e+00 | 0 | 一致 |
| E5/E6 | 3 | 1.11e-16 | 0 | 一致 |
| E7/E8 | 30 | 1.11e-16 | 0 | 一致 |

详细逐文件比较结果见 `reports/iter4/iter4-consistency.json`。
