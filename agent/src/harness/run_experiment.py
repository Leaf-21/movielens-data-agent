#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
迭代四实验运行/联调检查 CLI（成员C，M3 前准备）

用法（在仓库根执行）：
  python3 agent/src/harness/run_experiment.py check
  python3 agent/src/harness/run_experiment.py run --experiment E1 --run-id <run_id>

说明：
  · check 只读取冻结配置/真实工具接入状态/模型身份，不调用算法与模型；
  · run 会调用真实模型与 A/B 单类型工具；工具未交付时明确失败，不生成 mock 结果；
  · mock 全链路验证在 tests/agent/test_iter4_harness.py 中，不写入 reports/iter4。
"""

import argparse
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_SRC = os.path.dirname(_HERE)
_REPO = os.path.dirname(os.path.dirname(_SRC))
for _p in (_SRC,
           os.path.join(_REPO, 'agent', 'tools'),
           os.path.join(_REPO, 'agent', 'tools', 'clustering')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from harness.experiment import (  # noqa: E402
    build_experiment_config, load_frozen_config, pair_experiments,
    run_experiment, validate_pair_configs, verify_frozen_prompt_hashes,
)
from harness.model_client import (  # noqa: E402
    default_model_id, make_model_call, model_identity,
)
from harness.real_tools import (  # noqa: E402
    build_real_registry, describe_real_tool_status,
)


def _print(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def cmd_check(args):
    frozen = load_frozen_config(args.config, root=_REPO)
    prompt_checks = verify_frozen_prompt_hashes(frozen, root=_REPO)
    pairs = pair_experiments(frozen)
    pair_results = {}
    for e1, e2 in pairs:
        c1 = build_experiment_config(frozen, e1)
        c2 = build_experiment_config(frozen, e2)
        pair_results['%s/%s' % (e1, e2)] = validate_pair_configs(c1, c2)
    tools = describe_real_tool_status(
        specs=args.tool_specs, repo_root_path=_REPO)
    out = {
        'frozen_config': args.config or 'docs/迭代四/分工/迭代四实验配置.json',
        'prompt_hashes': prompt_checks,
        'prompt_hashes_ok': all(x['matches'] for x in prompt_checks),
        'pairs': pairs,
        'pair_controls': pair_results,
        'pair_controls_ok': all(x['consistent']
                                for x in pair_results.values()),
        'model': model_identity(),
        'default_model_id': default_model_id(),
        'real_tools': tools,
    }
    _print(out)
    return 0


def cmd_run(args):
    frozen = load_frozen_config(args.config, root=_REPO)
    cfg = build_experiment_config(
        frozen, args.experiment, run_id=args.run_id,
        model_id=args.model_id or default_model_id(),
        model_parameters={
            'temperature': args.temperature,
            'max_tokens': args.max_tokens,
        })
    tool_name = cfg['tool_name']
    status = describe_real_tool_status(
        specs=args.tool_specs, repo_root_path=_REPO)
    if not status.get(tool_name, {}).get('available'):
        _print({
            'status': 'FAILED',
            'error': {
                'code': 'TOOL_NOT_AVAILABLE',
                'message': '真实单类型工具 %s 尚未接入；请等成员 A/B 交付后'
                           '通过 ML_ITER4_TOOL_SPECS/环境变量或自动发现接入'
                           % tool_name,
                'details': status,
            },
        })
        return 2
    if not model_identity().get('enabled'):
        _print({'status': 'FAILED',
                'error': {'code': 'LLM_UNAVAILABLE',
                          'message': '大模型未接入，无法运行正式实验'}})
        return 2
    model_config = {
        'model_id': cfg.get('model_id'),
        'model_parameters': {
            k: v for k, v in cfg.get('model_parameters', {}).items()
            if v is not None
        },
    }
    registry = build_real_registry(specs=args.tool_specs,
                                   repo_root_path=_REPO)
    model_call = make_model_call(model_config)
    result = run_experiment(
        frozen, args.experiment, args.run_id, registry, model_call,
        artifact_dir=args.artifact_dir, model_id=cfg.get('model_id'),
        model_parameters=model_config['model_parameters'],
        ptc_timeout_s=args.ptc_timeout, root=_REPO)
    summary = {
        'status': result.get('status'),
        'experiment_id': result.get('experiment_id'),
        'mode': result.get('mode'),
        'experiment_run_id': result.get('experiment_run_id'),
        'verification': result.get('verification'),
        'usage_summary': result.get('usage_summary'),
        'files': result.get('files'),
        'error': result.get('error'),
        'warnings': result.get('warnings'),
    }
    _print(summary)
    return 0 if result.get('status') == 'SUCCESS' else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description='迭代四 Harness 实验运行/检查')
    parser.add_argument('--config', default=None, help='冻结实验配置路径')
    parser.add_argument('--tool-specs', default=None,
                        help='真实工具规格 JSON 或 JSON 文件路径')
    sub = parser.add_subparsers(dest='command')
    p_check = sub.add_parser('check', help='检查 M3 前准备状态')
    p_check.set_defaults(func=cmd_check)
    p_run = sub.add_parser('run', help='运行一组冻结实验')
    p_run.add_argument('--experiment', required=True, help='E1..E8')
    p_run.add_argument('--run-id', required=True, help='独立实验 run_id')
    p_run.add_argument('--artifact-dir', default=None)
    p_run.add_argument('--model-id', default=None)
    p_run.add_argument('--temperature', type=float, default=None)
    p_run.add_argument('--max-tokens', type=int, default=None)
    p_run.add_argument('--ptc-timeout', type=float, default=300.0,
                       help='PTC TypeScript 程序执行超时秒数（默认 300）')
    p_run.set_defaults(func=cmd_run)
    args = parser.parse_args(argv)
    if not getattr(args, 'func', None):
        parser.print_help()
        return 2
    return args.func(args)


if __name__ == '__main__':
    sys.exit(main())
