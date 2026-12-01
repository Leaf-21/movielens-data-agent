#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Random Walk with Restart 链接分析工具（成员C，迭代三）

工具名：link_analysis_random_walk
算法：带重启的随机游走 x = (1-alpha)·Pᵀx + alpha·r
  · 种子（三选一）：target_movie_id / target_user_id / topic
      - target_user_id：该用户在训练期给出 >=4 分的电影（按评分加权可选）
      - topic：命中类型的电影集合；此时 r 即"主题偏好向量"，
        等价于 Topic-Sensitive PageRank 的一般形式
  · alpha = restart_prob（默认 0.15），越大越聚焦种子邻域
输出：ranking / metrics / resource_usage / score_semantics / 版本信封

分数含义：从种子出发、每步以 alpha 概率回到种子的随机游走，
长期停留在该电影的概率质量——反映与种子的网络邻近程度，
不代表电影质量、流行度或用户偏好。

CLI（调度器约定）：
    python3 -I random_walk_tool.py --request req.json --output out.json
"""

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import la_core as C                                          # noqa: E402

ALGORITHM = 'random_walk'


def run(payload, acfg=None, rcfg=None):
    """统一工具入口：返回结果信封；失败抛 AnalysisError。"""
    return C.execute(ALGORITHM, payload or {}, acfg=acfg, rcfg=rcfg)


if __name__ == '__main__':
    sys.exit(C.main(ALGORITHM))
