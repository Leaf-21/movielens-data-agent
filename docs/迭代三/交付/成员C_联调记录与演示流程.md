# 成员C 联调记录与演示流程（迭代三）

- 撰写人：成员 C（链接分析与前端）
- 版本：2026-12-02
- 依据：`docs/迭代三/分工/迭代三项目分工文档.md` 第 6.4 节“联调记录和演示流程”、第 8 节阶段出口
- 状态：链接分析、图挖掘、图谱状态三条链路已在本机真实数据上联调通过；推荐区与“三类任务同版本对照”仍依赖成员 A 的模型产物

## 一、联调环境与前置

| 项 | 值 | 说明 |
|---|---|---|
| Python | 3.13.7 | 工具与 Agent 均为纯标准库（无 numpy / 无 torch） |
| Node.js | v24.20.0 | 仅用于前端渲染测试 |
| 清洗快照 | `C:\Users\HP\OneDrive\Desktop\DaShuJu\lab3\_repo\data\movielens-1m-v2-clean-v1` | ratings.dat / movies.dat / users.dat，SHA256 与 `data/DATASETS.md` 登记值一致 |
| 知识图谱 | `data/graphs/20261201_001/` | 由 `agent/tools/knowledge_graph/graph_build.py` 用上表快照重建；9,926 节点 / 704,447 边，7 项校验全过 |
| 链接分析投影工件 | `agent/artifacts/link_analysis/projection-kp-a5b00398c20e.json`（count@3，1,883,564 边）<br>`projection-kp-2026ba5b2fa2.json`（cosine@10，833,883 边） | 首次运行自动生成；命中后单算法约 5 s |
| 演示配置 | `agent/runtime/demo-config.json` | `analysis.json` 的副本，仅把 `input.clean_dir` 改为上面清洗快照的绝对路径 |

重建图谱（约 20 s，可跳过——仓库已有 manifest，但 jsonl 不入库时需要重跑）：

```powershell
python agent/tools/knowledge_graph/graph_build.py `
  --graph-version 20261201_001 `
  --data-dir C:\Users\HP\OneDrive\Desktop\DaShuJu\lab3\_repo\data\movielens-1m-v2-clean-v1 `
  --output agent/runtime/kg_build_out.json
```

## 二、启动步骤（本机演示）

```powershell
# 1) Agent（8090）
$env:ML_ANALYSIS_CONFIG='agent/runtime/demo-config.json'
$env:ML_LLM_DISABLE='1'
python agent/src/api.py --port 8090

# 2) 前端（8010，代理到 8090）
python frontend/src/serve.py --port 8010 --agent-url http://127.0.0.1:8090

# 3) 浏览器打开
start http://127.0.0.1:8010
```

注意：先确认左侧底部“Agent 在线”，再刷新一次页面让“知识图谱状态”卡片取到接口数据；卡片显示“已就绪”后才可提交链接分析 / 图挖掘任务。

## 三、演示脚本

### A. 图谱状态（约 10 s）

1. 页面顶部出现“知识图谱状态”卡片；
2. 讲解四行：图谱版本 `20261201_001`、训练截止 `2000-11-22`、实体 3,883 电影 / 6,025 用户 / 18 类型、关系 698,039 评分 + 6,408 类型归属；
3. 展开“校验项”，指出 7 项校验全部通过、校验状态 PASSED；
4. 强调口径：图谱来自**训练期**评分（`timestamp <= T1`），测试期数据不进入图谱。

接口对照：`GET /api/graph/status` → `status=SUCCESS`、`source=manifest`。

### B. 链接分析（约 10–15 s）

输入（三选一，演示建议全演一遍）：

| 目标 | 输入 | 预期（真实结果） |
|---|---|---|
| 目标电影 | 目标类型“目标电影”，电影 ID `1` | PageRank top3：2858《American Beauty》0.002071 / 608《Fargo》0.002033 / 1196《Star Wars V》0.001911；RWR top3：260《Star Wars IV》0.001542 / 1198《Raiders》0.001494 / 1240《Terminator》0.001421 |
| 目标用户 | 目标类型“目标用户”，用户 ID `1208` | 训练期 40 部高分电影中 36 部在投影内 → 种子 36 个；top1《Fargo》0.002963；稳定性 0.964 |
| 主题 | 目标类型“主题”，输入 `Film-Noir` | 种子 34 部；top1《The Godfather》0.005114；稳定性 1.0 |

讲解顺序：

1. “解析需求”说明 Agent 按登记顺序执行两个算法做对照；
2. 结果区自上而下：分析目标 → 排名表（排名 / 电影 ID / 标题 / 类型 / 分数 / 结构证据）→ 指标 → 分数含义 → 图谱与投影来源；
3. 指排名表的“结构证据”列：与种子是否相邻、共同高分用户数；
4. 读“分数含义”框原文：分数是随机游走停留在该电影的概率质量，**不代表电影质量、评分高低或用户偏好**；
5. 算法对照表：同一图谱 / 同一投影、Top-5 交集、两种算法的参数（`damping=0.85` vs `restart_prob=0.15`）；
6. 主动说明局限：PageRank 与度中心性的秩相关 0.9999，在稠密协评图上接近“流行度榜”，这是算法性质而不是 bug。

### C. 图挖掘（约 20 s）

输入：任务类型“图挖掘（图谱）”，算法“对照：全部登记算法”，其余留空。

预期：Louvain 324 个社区（4 个主社区 + 320 个单节点社区）、模块度 Q=0.0816602892、最大社区 919 部（26.69%）、代表电影《Star Wars: Episode V》；模块度约束 LPA 3 个社区（1354 / 909 / 860）、Q=0.0909169704、另 320 部孤立电影未归属（`isolated_count=320`）→ 对照表**不再**提示“退化为单社区”，改为提示两者粒度不同、Q 不可简单比大小。

讲解：社区划分反映“共同高分共现”的聚类，不是电影分类；Louvain 给出细粒度（主社区约 567–919 部），模块度约束 LPA 给出 3 个粗粒度社区（Q 更高但区分度弱），说明算法选择要基于粒度需求与实测，而不是只看 Q。

### D. 失败与边界（每个约 5 s）

| 场景 | 操作 | 预期 |
|---|---|---|
| 图谱未就绪 | 用 `agent/runtime/notready-config.json` 启动 API（`ML_ANALYSIS_CONFIG` 指向它），刷新页面 | 状态卡红色“未就绪”，下拉里“链接分析（图谱）/图挖掘（图谱）”置灰为“（图谱未就绪）”，提交被拒绝并提示 `GRAPH_NOT_READY`；页面不出现任何替代数据 |
| 未知电影 | 目标电影 `999999` | 任务 FAILED，`error.code=UNKNOWN_MOVIE`，不显示排名 |
| 版本不符 | 图谱版本填 `20261201_999` | 创建阶段即失败，`VERSION_MISMATCH`，不生成 task_id |
| 推荐未接入 | 调“推荐”类（curl 演示） | `ALGORITHM_NOT_READY`，`task_id=null`，不落僵尸任务 |

## 四、联调记录

| 日期 | 链路 | 操作 | 结果 | 证据 |
|---|---|---|---|---|
| 2026-12-01 | Agent→前端 | `/health`、`/api/graph/status` 经 8010 代理 | 200；图谱 SUCCESS / 20261201_001 | 页面状态卡 |
| 2026-12-01 | 链接分析 | 目标电影 1，双算法 | `task_20261201_0049` SUCCESS，约 12 s | `task_id` + 排名表 |
| 2026-12-01 | 图挖掘 | 双算法对照 | `task_20261201_0051` SUCCESS，约 32 s；323 社区 / 1 社区 | 对照表 |
| 2026-12-01 | 性能 | 单算法 19–113 s → 5 s | 移除 `tracemalloc`，改进程峰值 RSS | 实验记录 §5.1 |
| 2026-12-02 | 三种种子 | 电影 / 用户 1208 / 主题 Film-Noir | 36 个种子、稳定性 0.96；主题 top1《教父》 | 实验记录 §5.4 |
| 2026-12-02 | 未就绪 | `notready-config.json` | 页面禁用入口 + `GRAPH_NOT_READY` | 截图（本机留存） |
| 2026-12-02 | 回归 | 109 个 Python 用例 + 54 个前端用例 | 全部通过 | 测试报告 |

## 五、已知缺口（演示时必须说明）

1. **推荐区未接入**：缺 `torch` 与 `agent/artifacts/recommendation/*.pt`，前端也没有推荐渲染分支；调用会返回 `ALGORITHM_NOT_READY`。
2. **三类任务同版本对照未做**：需要推荐链路可用后，再用同一图谱版本连续跑推荐 / 图挖掘 / 链接分析并列表对照。
3. **全量 agent 测试需在无沙箱环境重跑**：沙箱下 `tempfile.mkdtemp()` 建的 0700 目录不可遍历，约 100 个既有用例报 `PermissionError`，与本轮改动无关（可用仓库原始 zip 复现）。
4. 图谱 `nodes.jsonl/edges.jsonl` 不入库，换机器演示前需按第一节重建。

## 六、演示注意事项

- 先刷新状态卡再提交，否则下拉可能仍是“图谱未就绪”的禁用态；
- 链接分析单算法约 5 s、双算法约 11 s；图挖掘约 30–45 s，期间阶段条会走过“图谱检查 → 链接分析/社区发现 → 发布结果”；
- 不要用 dev 小图（`dev-fixture-v0`）的结果做结论，该结果会带“【开发用小图】”限制；
- 讲分数时只讲结构含义，不讲“这部电影更好”；
- 三个任务的图谱版本必须一致（页面“证据与版本”区会显示），不一致时不要横向比较。
