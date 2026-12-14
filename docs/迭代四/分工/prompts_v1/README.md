# 迭代四 Prompt v1（2026-12-14 已确认冻结）

本目录是 4 份任务 Prompt 模板的 v1 冻结件，对应《需求追踪与实验记录表》中的 P-PCA-S / P-PCA-B / P-KM-S / P-KM-B。

## 文件

| Prompt ID | 文件 | 对应任务 |
|---|---|---|
| P-PCA-S | `P-PCA-S.txt` | 任务 2.1 PCA 专项（Action） |
| P-PCA-B | `P-PCA-B.txt` | 任务 2.2 PCA 十类型批量 |
| P-KM-S | `P-KM-S.txt` | 任务 3.1 K-means 专项（Action） |
| P-KM-B | `P-KM-B.txt` | 任务 3.2 K-means 十类型批量 |

## 设计约定（已确认）

1. **配对逐字一致**：每个任务只有一份任务 Prompt，标准模式与 PTC 模式使用完全相同的文本（按相同实验固定参数渲染后字节一致）；两模式的差异只体现在 Harness 暴露的工具调用方式（标准：直接函数调用 / PTC：生成程序调用受控工具适配器），不在任务 Prompt 中写入模式名、"节省 Token"等提示。
2. **占位符**：`{{DATA_VERSION}}`、`{{PROFILE_VERSION}}`、`{{SPLIT_ID}}`、`{{T1}}` 由 Harness 在两种模式下用同一组实验元数据渲染，且这些值在全部八组实验间相同。冻结时同时保存模板原文、渲染后全文与 SHA-256。
3. **运行期参数不写入 Prompt**：`experiment_run_id` 与 `output_uri` 因每组实验运行时标识不同，不进入 Prompt 文本；由 Harness 适配器在工具调用时自动注入（`output_uri = reports/iter4/<experiment_run_id>/<tool_name>/<genre>`）。这样 E1↔E2、E3↔E4、E5↔E6、E7↔E8 的 Prompt 渲染结果可保持逐字一致，同时八组仍各有独立 `run_id`。
4. **不改数**：明确要求所有数值原样来自工具返回，异常状态保留原因；批量不能跳过类型。
5. **无偏向**：不要求模型输出过程推理，也不限制标准模式接收完整报告；最终回答字段为作业要求的最小汇总集合。
