# -*- coding: utf-8 -*-
"""生成链接分析的开发用配置（仅本机联调/前端契约测试用，不进最终报告）。

它和 agent/config/analysis.json 同构，只把图谱来源换成开发小图：
  · graph.graph_version      -> dev-fixture-v0
  · graph.projection.artifact_path -> 开发小图 JSON
  · graph.status_file        -> 开发状态文件（六项校验同样要过）
另起一份而不是改真配置，是为了保证"生产配置永远指向成员A 的真图谱"。
"""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, '..', '..', '..'))
SRC = os.path.join(REPO, 'agent', 'config', 'analysis.json')
OUT = os.path.join(HERE, 'analysis-dev.json')

with open(SRC, 'r', encoding='utf-8') as f:
    cfg = json.load(f)

graph = cfg.setdefault('graph', {})
graph['graph_version'] = 'dev-fixture-v0'
graph['status_file'] = 'tests/fixtures/link_analysis_dev/status.json'
proj = graph.setdefault('projection', {})
proj['artifact_path'] = 'tests/fixtures/link_analysis_dev/dev-graph-v0.json'

# 开发图里没有人口学/派生画像，但链接分析只用图结构与标题/类型，
# profile_version 仍登记，便于结果信封标明"画像版本"。
with open(OUT, 'w', encoding='utf-8', newline='\n') as f:
    json.dump(cfg, f, ensure_ascii=False, indent=2)
    f.write('\n')
print('wrote', OUT)
