#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
统一测试入口（成员C 主导整体测试）

一次运行三块测试并汇总，生成 Markdown 测试报告：
  1. hadoop   —— 成员A：清洗与五维评分（tests/hadoop，若存在 unittest 用例）
  2. agent    —— 成员B：Agent 接口与调度（tests/agent）
  3. frontend —— 成员C：前端渲染（Node）+ 三层一致性（Python）
  4. consistency —— 成员C：Hadoop→Agent→前端 端到端一致性

用法：
  python tests/run_all.py                # 跑全部
  python tests/run_all.py --only frontend
  python tests/run_all.py --report ../reports/test-report/test-report.md

零依赖：仅标准库 + 可选调用本机 node。
"""

import argparse
import datetime
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))

# 统一测试入口一律不访问真实大模型：追问已改为大模型主路径，
# 不关闭会让测试真的发网络请求（慢且不确定）。
os.environ.setdefault('ML_LLM_DISABLE', '1')
REPO = os.path.dirname(HERE)


def _run_subprocess(cmd, cwd, env=None):
    """跑一条命令，返回 (returncode, 合并输出)。"""
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                           encoding='utf-8', errors='replace', env=env,
                           shell=False)
        return p.returncode, (p.stdout or '') + (p.stderr or '')
    except FileNotFoundError as e:
        return 127, '命令不可用: %s' % e


def run_python_unittest(start_dir):
    """逐测试模块使用独立子进程，隔离项目中的同名 common 模块。

    子进程方式的原因：各块测试用 `import _paths` 依赖"当前目录即测试目录"
    的约定（成员B设定）；成员A/B 的工具目录都含名为 common 的模块，
    因此还需隔离同一测试块内的模块缓存。

    返回 (总数, 失败数, 输出)。
    """
    if not os.path.isdir(start_dir):
        return 0, 0, '（目录不存在：%s）' % start_dir
    modules = sorted(os.path.splitext(f)[0] for f in os.listdir(start_dir)
                     if f.startswith('test_') and f.endswith('.py'))
    if not modules:
        return 0, 0, '（无 test_*.py 用例）'
    env = dict(os.environ)
    env['PYTHONIOENCODING'] = 'utf-8'
    total = bad = 0
    outputs = []
    for module in modules:
        code, out = _run_subprocess(
            [sys.executable, '-m', 'unittest', '-v', module],
            cwd=start_dir, env=env)
        outputs.append('--- %s ---\n%s' % (module, out))
        module_total = 0
        module_bad = 0
        for line in out.splitlines():
            s = line.strip()
            if s.startswith('Ran ') and ' test' in s:
                try:
                    module_total += int(s.split()[1])
                except (ValueError, IndexError):
                    pass
            if line.startswith('FAIL:') or line.startswith('ERROR:'):
                module_bad += 1
        if code != 0 and module_bad == 0:
            module_bad = 1
        total += module_total
        bad += module_bad
    return total, bad, '\n'.join(outputs)


def _parse_node_counts(out):
    """从 Node 测试输出的 "结果：X 通过, Y 失败" 行取 (通过, 失败)。"""
    import re
    for line in out.splitlines():
        if line.startswith('结果：'):
            nums = [int(x) for x in re.findall(r'\d+', line)]
            if len(nums) >= 2:
                return nums[0], nums[1]
    return None


def run_node_frontend():
    """运行前端全部 Node 用例。

    包括：
      · test_render.mjs          —— 构造数据驱动的渲染逻辑单测
      · test_render_contract.mjs —— 真实任务字段驱动的契约测试
        （防止"字段错配但单测仍全绿"再次发生，见 前端问题修复清单）
      · test_link_render.mjs     —— 迭代三链接分析：真实 API 结果驱动的
        排名/指标/算法对照/图谱状态渲染测试（成员C）
      · test_graph_mining_render.mjs —— 迭代三图挖掘：真实任务结果驱动的
        社区表/代表电影/模块度语义/单社区退化/算法对照渲染测试（成员C）
      · test_recommendation_render.mjs —— 迭代三推荐：真实任务结果驱动的
        推荐表/证据/分数语义/算法对照渲染测试（成员C）
    """
    scripts = ['test_render.mjs', 'test_render_contract.mjs',
               'test_link_render.mjs', 'test_app_wiring.mjs',
               'test_graph_mining_render.mjs', 'test_recommendation_render.mjs']
    total = failed = 0
    outputs = []
    found = False
    for name in scripts:
        script = os.path.join(HERE, 'frontend', name)
        if not os.path.exists(script):
            continue
        found = True
        code, out = _run_subprocess(['node', script], cwd=REPO)
        outputs.append('--- %s ---\n%s' % (name, out))
        counts = _parse_node_counts(out)
        if counts is None:
            total += 1
            failed += 1  # 非零退出/无汇总行，保守记 1 失败
        else:
            total += counts[0] + counts[1]
            failed += counts[1]
            if code != 0 and counts[1] == 0:
                failed += 1
    if not found:
        return 0, 0, '（无前端 Node 用例）'
    return total, failed, '\n'.join(outputs)


def main():
    ap = argparse.ArgumentParser(description='统一测试入口（成员C）')
    ap.add_argument('--only', choices=['hadoop', 'agent', 'frontend',
                                       'consistency', 'all'], default='all')
    ap.add_argument('--report', default=None,
                    help='测试报告输出路径（Markdown）')
    args = ap.parse_args()

    targets = [] if args.only == 'all' else [args.only]
    blocks = []  # (名称, 总数, 失败, 输出)

    def want(name):
        return args.only == 'all' or name in targets

    print('=' * 64)
    print(' MovieLens 数据治理系统 · 统一测试（成员C 主导）')
    print(' 时间：%s' % datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
    print('=' * 64)

    if want('hadoop'):
        d = os.path.join(HERE, 'hadoop')
        t, b, o = run_python_unittest(d)
        blocks.append(('Hadoop 清洗与评分（成员A）', t, b, o))
        print('\n[Hadoop] %d 用例, %d 失败' % (t, b))

    if want('agent'):
        d = os.path.join(HERE, 'agent')
        t, b, o = run_python_unittest(d)
        blocks.append(('Agent 接口与调度（成员B）', t, b, o))
        print('\n[Agent] %d 用例, %d 失败' % (t, b))

    if want('frontend'):
        t, b, o = run_node_frontend()
        blocks.append(('前端渲染逻辑（成员C · Node）', t, b, o))
        print('\n[Frontend/渲染] %d 用例, %d 失败' % (t, b))

    if want('consistency'):
        d = os.path.join(HERE, 'frontend')
        t, b, o = run_python_unittest(d)
        blocks.append(('三层结果一致性（成员C · Python）', t, b, o))
        print('\n[Consistency] %d 用例, %d 失败' % (t, b))

    # ---- 汇总 ----
    total = sum(b[1] for b in blocks)
    failed = sum(b[2] for b in blocks)

    print('\n' + '=' * 64)
    print(' 汇总：共 %d 用例，失败 %d' % (total, failed))
    for name, t, b, _ in blocks:
        print('   %-40s %3d 用例 / %d 失败' % (name, t, b))
    print('=' * 64)

    if args.report:
        write_report(args.report, blocks)

    return 1 if failed else 0


def write_report(path, blocks):
    total = sum(b[1] for b in blocks)
    failed = sum(b[2] for b in blocks)
    lines = []
    lines.append('# 系统测试报告（成员C）\n')
    lines.append('- 生成时间：%s' % datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
    lines.append('- 运行环境：Python %s · Node %s'
                 % (sys.version.split()[0], _node_version()))
    lines.append('- 用例总数：**%d**，失败：**%d**，结论：**%s**\n'
                 % (total, failed, '通过' if failed == 0 else '存在失败'))

    lines.append('## 一、测试范围与结果\n')
    lines.append('| 测试块 | 负责人 | 用例数 | 失败数 | 结果 |')
    lines.append('| --- | --- | ---: | ---: | :--: |')
    owner = {
        'Hadoop 清洗与评分（成员A）': '成员A',
        'Agent 接口与调度（成员B）': '成员B',
        '前端渲染逻辑（成员C · Node）': '成员C',
        '三层结果一致性（成员C · Python）': '成员C',
    }
    for name, t, b, _ in blocks:
        lines.append('| %s | %s | %d | %d | %s |'
                     % (name, owner.get(name, '—'), t, b,
                        'PASS' if b == 0 else 'FAIL'))

    lines.append('\n## 二、测试类别说明\n')
    lines.append('''\
本测试覆盖分工文档"第六.5 系统测试"要求的三个类别：

### 1. 功能测试
- 能否提交任务（POST /api/tasks 正常返回 task_id）；
- Agent 能否正常调用 Hadoop（起测试夹具模拟成员A服务）；
- Hadoop 是否成功返回结果；
- 前端是否正确显示结果（渲染逻辑单测 + 端到端代理采样）。
- 迭代二 PCA/t-SNE 数学性质、参数边界、可复现性与 CLI 子进程协议；
- 迭代二分类、聚类、降维结果字段及降维坐标图例/指标的前端渲染。

### 2. 异常测试
- Hadoop 执行失败（在 clean / before / after 各环节注入失败）；
- 数据文件不存在 / Hadoop 服务不可用；
- 请求参数非法（缺 prompt、非法 data_version / rule_version / score_config）；
- Agent 调用失败时前端反代返回可解析错误、不崩溃；
- 任务超时（前端轮询上限）。
- 分析工具信封按任务类别校验；不把聚类专属字段强加给分类或降维工具；
- 快照缺失、未知用户和模型不可用时返回明确失败，不生成虚构分析结果。

### 3. 结果一致性测试（成员C 重点）
验证三层数据一致：
```
Hadoop 实际结果  →  Agent 返回结果  →  前端展示结果
```
- 前端代理出口结果与 Agent 直连接口结果**逐字节一致**；
- Agent 结果的五维分值、统计量、变化值与 Hadoop 层输出**逐字段一致**；
- 任务未完成时**不返回任何数值**（接口规范第 2.2 节）。

## 三、复现方式

```bash
# 全部测试
python tests/run_all.py --report reports/test-report/test-report.md

# 仅前端渲染（Node）
node tests/frontend/test_render.mjs

# 仅三层一致性（Python）
python tests/frontend/test_e2e_consistency.py
```
''')

    lines.append('\n## 四、各测试块原始输出\n')
    for name, t, b, o in blocks:
        lines.append('### %s（%d 用例 / %d 失败）\n' % (name, t, b))
        lines.append('```')
        lines.append((o or '').strip())
        lines.append('```\n')

    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))
    print('\n测试报告已写入: %s' % path)


def _node_version():
    try:
        p = subprocess.run(['node', '--version'], capture_output=True,
                           text=True, encoding='utf-8')
        return (p.stdout or '').strip() or '—'
    except Exception:
        return '—'


if __name__ == '__main__':
    sys.exit(main())
