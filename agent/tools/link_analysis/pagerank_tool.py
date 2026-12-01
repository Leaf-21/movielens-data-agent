#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PageRank 链接分析工具（成员C，迭代三）

工具名：link_analysis_pagerank
算法：加权 PageRank（阻尼系数 d，默认 0.85；悬挂节点质量均匀再分配）
输入：图投影（成员B 的 movie-co-rating 投影，或 JSON 投影工件）+ 参数
输出：ranking / metrics / resource_usage / score_semantics / 版本信封

分数含义：加权随机游走在全图上停留于该电影的概率质量（静止分布），
只反映全局结构重要性，不代表电影质量、评分高低或用户偏好。

CLI（调度器约定）：
    python3 -I pagerank_tool.py --request req.json --output out.json
"""

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import la_core as C                                          # noqa: E402

ALGORITHM = 'pagerank'


def run(payload, acfg=None, rcfg=None):
    """统一工具入口：返回结果信封；失败抛 AnalysisError。"""
    return C.execute(ALGORITHM, payload or {}, acfg=acfg, rcfg=rcfg)


if __name__ == '__main__':
    sys.exit(C.main(ALGORITHM))
