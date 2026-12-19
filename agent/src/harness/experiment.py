#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
迭代四冻结实验配置加载与运行入口（成员C，M3 前准备）

职责：
  · 读取已冻结的 docs/迭代四/分工/迭代四实验配置.json（含 data/profile/split/
    prompt/tool/mode/expected_tool_calls）；
  · 把 E1-E8 任一实验与 freeze 元数据合并成 standard/ptc runner 所需 config；
  · 校验冻结 Prompt 的 SHA-256，以及配对实验（E1↔E2 等）控制变量一致；
  · 按 mode 分派到 run_standard_experiment / run_ptc_experiment，不重算业务逻辑。
"""

import hashlib
import json
import os

from .ptc import run_ptc_experiment
from .registry import ALLOWED_GENRES, TOOL_NAMES
from .standard import run_standard_experiment


class ExperimentConfigError(ValueError):
    pass


def repo_root():
    env = os.environ.get('ML_ITER4_REPO_ROOT')
    if env:
        return os.path.abspath(env)
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.dirname(os.path.dirname(os.path.dirname(here)))


def default_frozen_config_path(root=None):
    root = root or repo_root()
    return os.path.join(root, 'docs', '迭代四', '分工', '迭代四实验配置.json')


def load_frozen_config(path=None, root=None):
    root = root or repo_root()
    path = path or default_frozen_config_path(root)
    if not os.path.isfile(path):
        raise ExperimentConfigError('冻结实验配置不存在: %s' % path)
    with open(path, 'r', encoding='utf-8') as f:
        frozen = json.load(f)
    if not isinstance(frozen, dict) or 'freeze' not in frozen \
            or 'experiments' not in frozen:
        raise ExperimentConfigError('冻结实验配置缺少 freeze / experiments 段')
    return frozen


def _find_experiment(frozen, experiment_id):
    for exp in frozen.get('experiments') or []:
        if exp.get('experiment_id') == experiment_id:
            return exp
    raise ExperimentConfigError('未知实验编号: %r' % (experiment_id,))


def verify_frozen_prompt_hashes(frozen, root=None):
    """逐一校验冻结 Prompt 模板实际 SHA-256 与配置登记值；返回校验结果列表。"""
    root = root or repo_root()
    results = []
    prompt_meta = (frozen.get('freeze') or {}).get('prompts') or {}
    for prompt_id, meta in sorted(prompt_meta.items()):
        rel = (meta or {}).get('file')
        expected = (meta or {}).get('sha256')
        path = os.path.join(root, rel) if rel else None
        actual = None
        exists = bool(path and os.path.isfile(path))
        if exists:
            with open(path, 'rb') as f:
                actual = hashlib.sha256(f.read()).hexdigest()
        results.append({
            'prompt_id': prompt_id,
            'file': rel,
            'exists': exists,
            'expected_sha256': expected,
            'actual_sha256': actual,
            'matches': bool(actual and expected and actual == expected),
        })
    return results


def build_experiment_config(frozen, experiment_id, run_id=None,
                            model_id=None, model_parameters=None,
                            max_rounds=20, ptc_timeout_s=300.0):
    """合并冻结元数据与实验条目，返回 runner 可消费的 config dict。"""
    exp = _find_experiment(frozen, experiment_id)
    freeze = frozen.get('freeze') or {}
    data = freeze.get('data') or {}
    profile = freeze.get('profile') or {}
    split = freeze.get('split') or {}
    tool_name = exp.get('tool_name')
    genres = list(exp.get('genres') or [])
    expected = exp.get('expected_tool_calls')
    if tool_name not in TOOL_NAMES:
        raise ExperimentConfigError(
            '实验 %s 的 tool_name 非法: %r' % (experiment_id, tool_name))
    if not genres or any(g not in ALLOWED_GENRES for g in genres):
        raise ExperimentConfigError(
            '实验 %s 的 genres 含未支持类型: %r' % (experiment_id, genres))
    if expected is None:
        expected = len(genres)
    if int(expected) != len(genres):
        raise ExperimentConfigError(
            '实验 %s expected_tool_calls=%s 与 genres 数 %d 不一致'
            % (experiment_id, expected, len(genres)))
    for key in ('data_version', 't1'):
        if key not in data:
            raise ExperimentConfigError('freeze.data 缺少 %s' % key)
    pv = profile.get('profile_version')
    sid = split.get('split_id')
    if not pv or not sid:
        raise ExperimentConfigError('freeze.profile/split 缺少版本标识')

    prompt_values = {
        'data_version': data['data_version'],
        'profile_version': pv,
        'split_id': sid,
        't1': data['t1'],
    }
    config = {
        'experiment_id': experiment_id,
        'mode': exp.get('mode'),
        'task': exp.get('task'),
        'direction': exp.get('direction'),
        'task_scope': exp.get('task_scope'),
        'tool_name': tool_name,
        'genres': genres,
        'expected_tool_calls': int(expected),
        'prompt_id': exp.get('prompt_id'),
        'prompt_values': prompt_values,
        'data_version': data['data_version'],
        'profile_version': pv,
        'split_id': sid,
        't1': data['t1'],
        'model_id': model_id,
        'model_parameters': dict(model_parameters or {}),
        'max_rounds': max_rounds,
        'ptc_timeout_s': float(ptc_timeout_s),
    }
    if run_id is not None:
        if not isinstance(run_id, str) or not run_id.strip():
            raise ExperimentConfigError('run_id 必须为非空字符串')
        config['run_id'] = run_id.strip()
    return config


def pair_experiments(frozen):
    """按冻结元数据自动归并 E1-E8 为四对标准/PTC 对照实验。"""
    groups = {}
    for exp in frozen.get('experiments') or []:
        key = (exp.get('direction'), exp.get('task_scope'),
               exp.get('tool_name'), exp.get('prompt_id'),
               tuple(exp.get('genres') or ()))
        groups.setdefault(key, []).append(exp)
    pairs = []
    for exps in groups.values():
        if len(exps) != 2:
            raise ExperimentConfigError(
                '配对分组不是 2 组: %s' % [e.get('experiment_id') for e in exps])
        modes = sorted(str(e.get('mode') or '').upper() for e in exps)
        if modes != ['PTC', 'STANDARD']:
            raise ExperimentConfigError(
                '配对实验模式必须为 STANDARD + PTC: %s' % modes)
        exps = sorted(exps, key=lambda e: (
            str(e.get('mode')).upper() != 'STANDARD', e.get('experiment_id')))
        pairs.append(tuple(e.get('experiment_id') for e in exps))
    pairs.sort()
    return pairs


def validate_pair_configs(cfg_a, cfg_b):
    """校验一对标准/PTC 实验的控制变量完全一致（仅模式/运行标识可不同）。"""
    if str(cfg_a.get('mode')).upper() == str(cfg_b.get('mode')).upper():
        differences = [{'field': 'mode', 'left': cfg_a.get('mode'),
                        'right': cfg_b.get('mode')}]
    else:
        differences = []
    fields = (
        'prompt_id', 'prompt_values', 'data_version', 'profile_version',
        'split_id', 't1', 'tool_name', 'genres', 'expected_tool_calls',
        'model_id', 'model_parameters', 'task', 'direction', 'task_scope',
        'max_rounds', 'ptc_timeout_s',
    )
    for field in fields:
        if cfg_a.get(field) != cfg_b.get(field):
            differences.append({
                'field': field, 'left': cfg_a.get(field),
                'right': cfg_b.get(field),
            })
    return {
        'consistent': not differences,
        'differences': differences,
        'compared_fields': list(fields),
    }


def run_experiment(frozen, experiment_id, run_id, registry, model_call,
                   artifact_dir=None, model_id=None, model_parameters=None,
                   max_rounds=20, ptc_timeout_s=300.0, root=None):
    """按冻结配置运行一组实验（标准或 PTC）并落盘；不修改任何算法数值。"""
    root = root or repo_root()
    cfg = build_experiment_config(
        frozen, experiment_id, run_id=run_id, model_id=model_id,
        model_parameters=model_parameters, max_rounds=max_rounds,
        ptc_timeout_s=ptc_timeout_s)
    mode = str(cfg.get('mode') or '').upper()
    if artifact_dir is None:
        artifact_dir = os.path.join(
            root, 'reports', 'iter4', cfg['run_id'], 'artifacts', experiment_id)
    if mode == 'STANDARD':
        return run_standard_experiment(cfg, registry, model_call, artifact_dir)
    if mode == 'PTC':
        return run_ptc_experiment(cfg, registry, model_call, artifact_dir)
    raise ExperimentConfigError('未知模式: %r' % cfg.get('mode'))


__all__ = [
    'ExperimentConfigError', 'default_frozen_config_path',
    'load_frozen_config', 'verify_frozen_prompt_hashes',
    'build_experiment_config', 'pair_experiments',
    'validate_pair_configs', 'run_experiment',
]
