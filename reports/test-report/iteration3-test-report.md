# 迭代三测试报告（成员C：链接分析与前端）

> 记录时间：2026-12-01（历史记录）　｜　合并复核：2026-12-02（见第 8 节）　｜　仓库：`Leaf-21/movielens-data-agent`
> 本报告只记录**实际运行过**的测试；未运行的一律写"未运行"，不写"应通过"。

## 1. 测试范围与责任划分

| 范围 | 负责人 | 本报告是否覆盖 |
| --- | --- | --- |
| 链接分析工具（PageRank / RWR）单元测试 | 成员C | 覆盖 |
| 链接分析接入 Agent（注册/路由/执行器/接口） | 成员C | 覆盖 |
| 图谱前置检查（status.json / manifest 双源） | 成员C（改）、成员B（原实现） | 覆盖 |
| 前端渲染（链接分析、图挖掘、图谱状态） | 成员C | 覆盖 |
| 知识图谱构建与校验 | 成员A | 不覆盖（A 的 `tests/agent/test_knowledge_graph.py`，本机未跑，缺清洗快照） |
| 推荐工具 | 成员A | 不覆盖（本机无 torch，`.pt` 未入库） |
| 图挖掘工具 | 成员B | 前端侧用真实输出做夹具；工具单测见 B 的 `test_graph_mining.py` |
| 端到端（三人同版本） | 全员 | **部分覆盖**（见第 5 节） |

## 2. 测试环境

- Windows 11 + 受限沙箱（低完整性令牌），Python 3.13.7，Node v24.20.0
- 图谱：`data/graphs/20261201_001`（成员A 的 `graph_build.py` 在本机用
  `movielens-1m-v2-clean-v1` 重建，manifest 计数与 A 的提交逐项一致）
- 清洗快照：`lab3/_repo/data/movielens-1m-v2-clean-v1`（三个 .dat，SHA256 与 `data/DATASETS.md` 一致）
- LLM：测试时 `ML_LLM_DISABLE=1`（路由分类走 URL 回退，不依赖网络）

## 3. 结果总览

| 套件 | 用例数 | 结果 | 命令 |
| --- | ---: | --- | --- |
| `tests/agent/test_link_analysis.py` | 37 | 通过 | `cd tests/agent && python -m unittest test_link_analysis` |
| `tests/agent/test_link_analysis_integration.py` | 19 | 通过 | 同上（换模块名） |
| `tests/agent/test_link_analysis_api.py` | 7 | 通过 | 同上（起真实 `api.py` 子进程） |
| `tests/agent/test_graph_state.py` | 19 | 通过 | `python -m unittest test_graph_state` |
| `tests/frontend/test_render.mjs` | 14 | 通过 | `node tests/frontend/test_render.mjs` |
| `tests/frontend/test_render_contract.mjs` | 14 | 通过 | `node tests/frontend/test_render_contract.mjs` |
| `tests/frontend/test_link_render.mjs` | 13 | 通过 | `node tests/frontend/test_link_render.mjs` |
| `tests/frontend/test_graph_mining_render.mjs` | 13 | 通过 | `node tests/frontend/test_graph_mining_render.mjs` |

合计：**Python 82 用例 + Node 54 用例，全部通过**；`python tests/run_all.py --only frontend` → 54 用例 / 0 失败。

## 4. 覆盖的关键行为

### 4.1 算法层

- 无目标（全局 PageRank）与三类种子（目标电影 / 目标用户训练期高分片 / 类型主题）都能产出排序
- 分数语义字符串逐字包含"不代表电影质量"；`dev_fixture` 标记随图来源传递
- 收敛：L1 残差 < `tol`；迭代次数有上限；`converged=false` 时结果照常返回但标注
- 退化输入：空图 → `EMPTY_PROJECTION`；种子孤立 → `NO_VALID_CONNECTION`；
  未知电影 → `UNKNOWN_MOVIE`；用户无评分 → `UNKNOWN_USER`；有评分但无高分 → `INSUFFICIENT_HISTORY`
- 版本：请求版本与图不一致 → `VERSION_MISMATCH`；图谱未通过校验 → `GRAPH_NOT_READY`

### 4.2 接入层

- `registry` 能解析 `link_analysis_pagerank` / `link_analysis_random_walk` 并定位到文件
- 路由算法名归一化（`random-walk`、`randomwalk` 都能落到 `random_walk`）
- 双算法对照、单算法、缺种子、双种子、`top_k` 越界、topic 非字符串均给出 4xx/明确错误
- `analysis_runner.tool_payload()` 对 link_analysis / graph_mining / recommendation 都不再
  依赖 `plan['user_ids']`（回归用例 2 条）

### 4.3 前端

- 链接分析：排名表、证据列（种子/相邻/共同用户数）、指标、分数语义、图谱与投影来源、算法对照、Top-5 交集
- 图挖掘：社区摘要表、代表电影、代表性子图（SVG）、单社区退化警告、算法对照"不可跨图比较"
- 图谱状态：SUCCESS / NOT_READY / 网络错误三态；未就绪时禁用链接分析与图挖掘入口
- 所有电影标题、社区摘要都经 HTML 转义（XSS 用例通过）
- 页面不回显服务器绝对路径（断言 `C:\Users` 不出现）

## 5. 未完成 / 未覆盖（如实记录）

1. **推荐区前端未做**：本机无 torch、`wide_deep.pt`/`kgat.pt` 未入库，A 的推荐工具无法运行，
   页面上没有真实推荐数据可展示。该项不写"通过"。
2. **三人同版本端到端未做**：已完成"链接分析 / 图挖掘两类任务在同一图谱 `20261201_001` 下跑通"，
   推荐任务未跑，因此"三类任务同版本"这条验收**未闭环**。
3. **图谱未就绪的页面级验证**：接口层与渲染层都测了 NOT_READY，但未在浏览器里手工走一遍
   （开发配置 + 故意缺 status.json）。演示前需补。
4. **`python tests/run_all.py` 全量（agent 部分）未能在本机跑通**：沙箱下 `tempfile.mkdtemp()`
   建的 0700 目录本进程无法遍历，`shutil.rmtree` 报 `PermissionError: [WinError 5]`。
   用同一份 `_repo_main.zip` 解出的**未改动代码**跑 `test_api`，失败数与改动后一致，
   证明是环境问题。**需在普通 Windows 环境重跑一次全量并附结果**。
5. 知识图谱与推荐工具的单测（A 的 `test_knowledge_graph.py`、`test_recommendation_tools.py`）
   未在本机运行。

## 6. 结论

- 成员C 负责的**链接分析工具、接入链路、图谱状态、链接分析与图挖掘两个结果区**：
  测试证据完备，82 + 54 用例通过。
- **不能宣布"迭代三整体测试通过"**：推荐区与三类任务同版本端到端仍空；
  全量 agent 套件受沙箱限制未能复核。

## 7. 复现命令

```bash
# Python（成员C 范围）
cd tests/agent
python -m unittest test_link_analysis test_link_analysis_integration test_graph_state
python -m unittest test_link_analysis_api        # 起真实 api.py 子进程，约 30 s

# Node（前端）
node tests/frontend/test_render.mjs
node tests/frontend/test_render_contract.mjs
node tests/frontend/test_link_render.mjs
node tests/frontend/test_graph_mining_render.mjs

# 全量（普通 Windows 环境下执行）
python tests/run_all.py --report reports/test-report/test-report.md
```

## 8. 合并后复核（2026-12-02，WSL Ubuntu-22.04）

本节记录 `origin/main c373890` 并入本地工作树后的实际复核。与第 5 节的历史环境限制冲突时，以本节为准；第 1—7 节保留为原始测试记录。

### 8.1 环境与版本

- 环境：Ubuntu-22.04 / Python 3.10.12 / Node v22.23.2；WSL `/usr/bin/python3` 提供 torch 2.14.1+cpu、numpy 2.2.6。
- 图谱版本：`20261201_002`。`analysis.json.graph.graph_version`、`versions.json.graph_versions._latest` 与两模型登记的 `graph_version` 一致。
- 推荐模型已在 002 上重训并核验 SHA256：wide_deep `88ee2c9b5c2854f0c026a7793c7dd012573bacc4f7293e8f8ae9d029e6a56c77`、kgat `68def3d38596b3dde6096426dfecc215109774a087e07fe8c754405633bdd750`。

### 8.2 实际运行结果

| 复核范围 | 用例数 | 结果 | 命令 |
| --- | ---: | --- | --- |
| 推荐 + 链接分析 Python 聚焦套件 | 72 | 通过 | `cd tests/agent && ML_LLM_DISABLE=1 /usr/bin/python3 -m unittest test_recommendation_tools test_link_analysis test_link_analysis_integration test_link_analysis_api` |
| 链接分析前端 | 13 | 通过 | `node tests/frontend/test_link_render.mjs` |
| 图挖掘前端 | 13 | 通过 | `node tests/frontend/test_graph_mining_render.mjs` |
| 全量统一测试 | 561 / 565 | 两次均通过 / 0 失败 | `ML_LLM_DISABLE=1 /usr/bin/python3 tests/run_all.py`（第二次加 `--report`） |

全量分布：首次 Hadoop 7 / Agent 492 / 前端 Node 54 / 三层一致性 8（合计 561）；报告写入那次 Hadoop 7 / Agent 496 / 前端 Node 54 / 三层一致性 8（合计 565）。两次均 0 失败；Agent 用例数差异来自两次运行的测试发现差异，不作为失败项。

### 8.3 对第 5 节限制的更新

1. 第 5.1 条“推荐工具因本机无 torch 未跑”：已在 WSL 用 torch 2.14.1+cpu 实际运行；推荐工具聚焦用例通过，并在 002 上完成重训与哈希核验。该项不再是阻塞。
2. 第 5.2 条“三人同版本端到端未闭环”：推荐任务执行链已在 `16c4d1a` 接通，路由/工具/调度均被当前全量测试覆盖；但三类任务的**手工端到端演示**仍未单独走一遍，不写“演示通过”。
3. 第 5.4 条“全量 agent 套件受沙箱限制未能复核”：已在 WSL 重跑 `tests/run_all.py`，561/0。
4. 第 5.5 条“A 的知识图谱与推荐工具单测未运行”：推荐工具单测已纳入上述 72 例并全部通过；知识图谱构建/校验证据见 `reports/iteration3/graph-validation.md` 与 `data/graphs/20261201_002/manifest.json`。

### 8.4 合并后结论

- 成员C 负责的链接分析工具、接入链路、图谱状态与两个前端结果区，在当前合并工作树上仍有 82 + 54 用例证据，且新增复核再次通过。
- 当前合并工作树两次全量分别为 561/0 与 565/0；尚未关闭的是浏览器手工 NOT_READY 演练与三类任务同版本的手工端到端演示，这两项属于演示级验证，不计入上述自动化测试结论。

### 8.5 成员C 追加：推荐区前端与真实 fixture（2026-12-02 13:40）

- 本机装好 PyTorch 2.14.1+cpu（关闭 Smart App Control 后未签名 DLL 才能加载）并训练出
  `wide_deep.pt`（944 KB）/`kgat.pt`（3.06 MB），训练脚本同时写入 `versions.json` 的
  `recommendation_model_versions`。
- `POST /api/analysis/recommendation/tasks` 实测任务 `task_20261202_0017`：两个算法均 SUCCESS，
  真实响应保存为 `tests/frontend/fixtures/recommendation_task_real.json`（未改字段与数值）。
- 新增 `tests/frontend/test_recommendation_render.mjs`（11 例）：推荐表、两种证据、分数语义、
  算法对照、样例与报告追溯、空列表、XSS 与阶段条，全部通过。
- 前端合计由 58 增至 **70 用例 0 失败**（`python tests/run_all.py --only frontend`）；
  成员C 的 Python 侧仍为 109 用例（含 skipped=2）；全量 `python tests/run_all.py` 为 **590 用例 0 失败**
  （Hadoop 7 / Agent 505 / 前端 70 / 一致性 8，WSL 本机）。
- 推荐区的“算法对照”只比较 Top-10 名单与证据，不比较分数大小（两个模型的 logit 尺度不同）。
