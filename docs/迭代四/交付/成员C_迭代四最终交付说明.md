# 成员C 迭代四最终交付说明（M3 真实联调 / M4 八组实验 / M5 报告）

> 日期：2026-12-18（2026-12-19 更新：前端任务页也已重新执行 E1–E8 并生成 10 页新版报告）
> 范围：在成员 A（画像/划分/PCA 工具）与成员 B（K-means 工具）交付并合入 main（`4d9aa0e`）后，完成 Harness/PTC 真实联调、E1–E8 正式实验、四对一致性核验、Token 汇总图表与署名 PDF 报告。
> 2026-12-19 更新：标准/PTC 模式已扩展到全部迭代任务；新增前端任务页的 Harness 结果/Token 展示与通用模式执行器；E1–E8 重新在新版前端任务页执行并生成新版 10 页报告（含对比图与结果页截图，数据/截图/汇总见 `reports/iter4/frontend-20261219/`，报告生成器 `agent/src/harness/iter4_report_frontend.py`）。
> 前置交付：`docs/迭代四/交付/成员C_M3前交付说明.md`（M3 前 Harness/PTC/usage/真实通道/冻结配置）。

## 一、本轮完成事项

| 任务 | 交付物 | 状态与证据 |
|---|---|---|
| M3 真实工具接入与联调 | `agent/src/harness/real_tools.py` 自动发现 A/B 单类型工具；真实模型调用通道 `model_client.py`；`run_experiment.py check/run` | 已完成。`run_experiment.py check` 显示真实工具 `evaluate_pca_for_genre`、`evaluate_kmeans_for_genre` 均 `available=true`，Prompt 哈希 4/4、四对配对控制变量一致；E1–E8 均使用真实工具与真实模型运行 |
| PTC 运行稳定性修复 | `agent/src/harness/ptc.py`、`experiment.py`、`run_experiment.py` | 已完成。精简 PTC 接口说明、支持未闭合代码围栏提取；增加 `ptc_timeout_s`（默认 300s）；正式八组全部成功 |
| M4 E1–E8 正式实验 | `reports/iter4/iter4-20261218-E1` … `E8` | 已完成。每组独立 `run_id`、完整 artifacts（Prompt、transcript、trajectory、model_responses、usage_requests、usage_summary、PTC program.ts/执行日志/摘要）与工具报告/明细/模型文件 |
| 四对结果一致性核验 | `agent/src/harness/iter4_report.py`；`reports/iter4/iter4-consistency.json/md` | 已完成。E1/E2、E3/E4、E5/E6、E7/E8 四对全部一致；离散字段精确相等，浮点按声明容差 `1e-12` 比较，实测最大浮点差 `1.11e-16`（K-means 舍入级，不影响选 K/簇统计/核查） |
| Token 汇总与对比 | `reports/iter4/iter4-summary.json/md` | 已完成。逐请求 usage 与组级汇总包含模型请求数、实际工具调用数、input/output/total tokens 及 cached/reasoning 原始子字段 |
| 汇总图表 | `reports/iter4/figures/fig_token_comparison.png`、`fig_requests_calls.png` | 已完成。四对 input/output/total Token 对比图、模型请求数与工具调用数图，均已嵌入 PDF |
| M5 署名 PDF 报告 | `reports/iter4/12_Hearthstone_第四次迭代实验报告.pdf`（2026-12-19 新版：10 页 = 封面 + 9 页正文） | 已完成。按实际课程组号/组名命名（封面显示 `Hearthstone（12组）`）；按 PDF Skill 的 ReportLab 生产管线制作；新报告包含四对 Token 对比图、八组结果页截图、四份 Prompt 全文、PTC 分析和 Harness 作用，数据与截图在 `reports/iter4/frontend-20261219/` |
| 需求追踪表更新 | `docs/迭代四/分工/迭代四需求追踪与实验记录表.md` | 已更新 R2–R11、八组主表、核验表、问题追踪与材料清单；R12 可选 DeepSeek Harness 轨迹未开展并已注明 |
| 单测补充 | `tests/agent/test_iter4_report.py` | 覆盖一致性比较的浮点容差、离散/结构差异、运行期字段排除与 artifacts 目录跳过 |

## 二、E1–E8 最终实测结果

统一配置：模型 `qwen3.8-flash`，`max_tokens=8192`，temperature 未显式覆盖（服务默认）；数据 `movielens-1m-v2-clean-v1`，画像 `profile-iter4-v1`，划分 `split-iter4-v1`，T1=`974862386`；PCA 工具 `evaluate_pca_for_genre`（`pca-iter4-v1`），K-means 工具 `evaluate_kmeans_for_genre`（`kmeans-iter4-v1`），工具代码提交 `4d9aa0e`。

| 组 | 模式 | Prompt | 模型请求 | 工具调用 | input | output | total | 工具执行耗时(ms) | 状态 |
|---|---|---|---:|---:|---:|---:|---:|---:|---|
| E1 | STANDARD | P-PCA-S | 2 | 1 | 3,533 | 1,927 | 5,460 | 1,422 | SUCCESS |
| E2 | PTC | P-PCA-S | 2 | 1 | 3,029 | 6,605 | 9,634 | 1,512 | SUCCESS |
| E3 | STANDARD | P-PCA-B | 11 | 10 | 82,708 | 4,745 | 87,453 | 9,441 | SUCCESS |
| E4 | PTC | P-PCA-B | 2 | 10 | 12,300 | 13,634 | 25,934 | 9,772 | SUCCESS |
| E5 | STANDARD | P-KM-S | 2 | 1 | 3,460 | 1,711 | 5,171 | 4,391 | SUCCESS |
| E6 | PTC | P-KM-S | 2 | 1 | 3,794 | 6,092 | 9,886 | 4,391 | SUCCESS |
| E7 | STANDARD | P-KM-B | 11 | 10 | 79,900 | 5,312 | 85,212 | 20,120 | SUCCESS |
| E8 | PTC | P-KM-B | 2 | 10 | 11,127 | 14,607 | 25,734 | 33,721 | SUCCESS |

关键结论：

- 四对全部 `all_checks_passed=true`、`usage_complete=true`、Prompt 渲染哈希配对一致；
- 批量任务 PTC 显著节省总 Token：E3→E4 下降 70.3%（输入 -85.1%），E7→E8 下降 69.8%（输入 -86.1%）；标准批量需 11 次模型请求，PTC 批量仅 2 次；
- 专项任务 PTC 总 Token 反而上升：E1→E2 +76.4%，E5→E6 +91.2%，主要来自生成 TypeScript 程序的输出/推理 Token（`reasoning_tokens` 分别为 6,181 / 4,672，批量 E4/E8 为 12,198 / 12,968）；
- 不预设 PTC 一定节省：报告第 5 节如实分析“多次重复调用 + 大结果集 + 程序内筛选汇总”才使 PTC 受益。

## 三、复现命令

```bash
# 在仓库根目录、WSL/Ubuntu 环境（真实工具与模型可用）
python3 agent/src/harness/run_experiment.py check
python3 agent/src/harness/run_experiment.py run --experiment E1 --run-id iter4-20261218-E1 --max-tokens 8192
# 其余 E2..E8 同理；每组必须使用独立 run_id，失败重跑时更换新 run_id

# 按 PDF Skill 生成最终精简报告 PDF（封面 + 仅报告要求内容，Hearthstone（12组））
python3 agent/src/harness/iter4_report_final.py --run-prefix iter4-20261218-

# 全量测试
python3 tests/run_all.py
```

## 四、已知限制与未测量项

1. 仅测试 `qwen3.8-flash` 单一模型且每组运行一次，未估计多次运行方差；temperature 未显式覆盖（使用服务默认采样）。
2. Token 使用服务端 usage；缓存计费折扣、推理 Token 单独计费规则未测量；不把工具耗时或字节数换算为 Token。原始 `cached_tokens`/`reasoning_tokens` 子字段已保留。
3. 早期调试曾因默认 `max_tokens=2048` 导致 PTC 程序截断，以及 E8 旧超时 30s 导致失败；已修复并删除早期调试目录，仅保留最终 `E1–E8` 正式产物，过程记录在需求追踪表问题追踪与报告限制中。
4. 附加探索（DeepSeek Harness 执行轨迹截图）未开展，报告已如实注明，不伪造截图。
5. PDF 已按实际课程组号/组名 `12_Hearthstone` 命名并生成（`reports/iter4/12_Hearthstone_第四次迭代实验报告.pdf`，6 页 = 封面 + 5 页正文），采用 PDF Skill 的 ReportLab 管线，正文仅包含报告要求声明的三项内容（结果图/Token 表/Prompt、PTC 分析、Harness 作用）；`pdf_qa.py --skip-cover` 12 项检查全部通过（表格居中、字体嵌入、无溢出、留白比例、封面满版、标点行首规则等）。
6. 工具代码提交为 `4d9aa0e`；本轮 `ptc.py`/`experiment.py`/`run_experiment.py` 的时序/围栏增强、`iter4_report.py`、`iter4_report_skill.py`、`iter4_report_final.py` 已落在工作区，按团队 PR 流程提交合并；正式实验产物目录 `reports/iter4/iter4-20261218-E1..E8`、汇总/核验/图表/PDF 已生成（是否入库按团队大文件约定决定，至少保留在工作区交付）。
