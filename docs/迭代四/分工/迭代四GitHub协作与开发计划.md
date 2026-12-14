# 迭代四 GitHub 协作与开发计划

## 一、目录安排

保持现有仓库顶层结构，不为本轮重建仓库。建议增量目录如下（若已有对应模块则直接复用）：

```text
movielens-data-agent/
├── docs/
│   ├── 第四次迭代实验.pdf
│   └── 迭代四相关规范与任务书.md
├── agent/
│   ├── src/
│   │   └── harness/                 # PTC 运行、工具适配、Token 统计（成员C）
│   ├── tools/
│   │   ├── dimensionality_reduction/ # PCA 单类型工具（成员A）
│   │   └── clustering/               # K-means 单类型工具（成员B）
│   └── config/
├── tests/
│   └── agent/
│       ├── dimensionality_reduction/
│       ├── clustering/
│       └── harness/
└── reports/
    ├── iter4/                       # 八组原始记录、汇总和图表
    └── test-report/
```

PDF 实验原件是否入库遵守团队已有大文件管理约定；不应提交超大模型、数据缓存或未经讨论的生成文件。

## 二、分支规则

- 主分支：`main`，保持可运行。
- 成员 A：`feature/iter4-pca-evaluation`
- 成员 B：`feature/iter4-kmeans-evaluation`
- 成员 C：`feature/iter4-harness-ptc`
- 公共接口变更：从对应功能分支提出 PR，必要时临时使用 `feature/iter4-contract`，合并后其他分支同步。

三人都可以提交 PR，但建议禁止直接 push 到 `main`。至少一名非作者成员 review；涉及公共接口、数据切分和 Token 口径的 PR 需 A/B/C 中至少两人确认。

## 三、开发顺序

### 阶段 0：规范冻结

- 全员确认选用降维和聚类，明确分类不在范围内。
- A 提交数据/画像/split schema；B 确认可复用；C 确认工具入参/返回和报告引用。
- 冻结两个单类型工具的名字、参数、状态和摘要字段。
- C 准备四份 Prompt 模板并冻结配对文本。

### 阶段 1：数据和单类型工具并行

- A 先生成画像、全局划分清单，再完成 PCA Action 专项工具；扩展到其他类型单独调用。
- B 使用同一画像/划分接口开发 K-means Action 专项工具；扩展到其他类型单独调用。
- C 可以用明确标注的 mock schema 测试 Harness 适配器，但不得把 mock 作为正式实验结果；等待 A/B 工具可用后开展真实联调。

### 阶段 2：PTC 与标准模式联调

- C 将 A/B 工具接入统一调用注册表，完成 TypeScript 执行器和 Token usage 统计。
- A/B 配合验证工具返回的完整报告、摘要、存储路径和异常状态。
- 先各跑一次 Action 专项测试，再分别验证十次批量调用。

### 阶段 3：八组实验

- 冻结数据快照、T1、画像版本、split_id、工具版本、模型与 Prompt。
- 按 E1-E8 逐组运行；每组生成独立 run_id。
- 对照实验建议成对连续执行，避免代码或数据版本在两次运行之间发生变化。
- 结果一致性核验通过后再分析 Token 差异。

### 阶段 4：报告和合并

- C 汇总图表、截图、Prompt、usage 记录和分析，生成署名 PDF。
- A/B 对各自数值和算法解释负责复核。
- 全员 review 最终报告、测试清单和运行说明。
- 将所有迭代四 PR 合并 main，打版本标签或记录最终 commit。

## 四、PR 模板必填内容

1. 对应任务编号和需求追踪编号。
2. 本次变更范围、负责人和协作者。
3. 是否修改公共接口/数据口径；若修改，链接对应规范 PR/Issue。
4. 数据版本、profile_version、split_id、T1（适用时）。
5. 算法参数、工具版本和运行命令。
6. 测试命令与真实测试结果。
7. 报告/模型/明细产物路径；大文件不直接混入源码 PR。
8. 已知问题、异常和回滚方式。

## 五、Git 提交约定

建议提交信息：

- `feat(iter4-pca): add single-genre PCA evaluation`
- `feat(iter4-cluster): add single-genre KMeans evaluation`
- `feat(iter4-harness): add PTC execution adapter`
- `test(iter4): verify genre batch call count`
- `docs(iter4): add experiment protocol`

## 六、协作边界

- A 不得改变全局 split 规则而不通知 B/C；任何变化必须使所有八组实验重新冻结。
- B 不得自行构造独立的用户划分；应引用 A 的 split_id。
- C 不得为 PTC 单独简化 PCA/K-means 逻辑；只负责调用组织和摘要筛选。
- 任何模式的工具调用次数异常、Token 记录缺失或结果不一致都应先建 Issue，不可用手工修改实验表的方式“修正”。
