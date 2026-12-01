#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Wide & Deep recommendation tool (course material §3.1–§3.4)."""

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_TOOLS_DIR = os.path.dirname(_HERE)
_KG_TOOLS = os.path.join(_TOOLS_DIR, 'knowledge_graph')
for _path in (_HERE, _KG_TOOLS):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import kg_common
from recommendation_common import recommend

TASK_TYPE = 'recommendation'


def run(payload, acfg=None, rcfg=None):
    return recommend(payload, 'wide_deep', acfg=acfg, rcfg=rcfg)


def main(args, request):
    return run(request)


if __name__ == '__main__':
    sys.exit(kg_common.run_tool(
        main, TASK_TYPE, argv=sys.argv[1:],
        description='Wide & Deep 电影推荐'))
