#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
迭代四 Prompt 渲染与 SHA-256 登记（成员C）

- 四个模板已由 M0 冻结于 docs/迭代四/分工/prompts_v1/；
- 模板仅含 {{DATA_VERSION}} / {{PROFILE_VERSION}} / {{SPLIT_ID}} / {{T1}} 占位符，
  不含 experiment_run_id / output_uri（由 Harness 适配器注入以保证配对 Prompt 逐字一致）；
- 渲染后保存全文与 SHA-256，供 E1-E8 对照实验登记和核验。
"""

import hashlib
import json
import os
import re

PROMPT_SPECS = {
    'P-PCA-S': {
        'task': 'PCA 专项 Action',
        'file': 'docs/迭代四/分工/prompts_v1/P-PCA-S.txt',
        'template_sha256': '31f8ec58835e95b27c30b82d888066fd55327d89ecb8f7146dbd005299285c4b',
    },
    'P-PCA-B': {
        'task': 'PCA 十类型批量',
        'file': 'docs/迭代四/分工/prompts_v1/P-PCA-B.txt',
        'template_sha256': '1a7f02936e1545f1161441edf88d6775db9598b806f9737056005da7b305393d',
    },
    'P-KM-S': {
        'task': 'K-means 专项 Action',
        'file': 'docs/迭代四/分工/prompts_v1/P-KM-S.txt',
        'template_sha256': '2d507dc09e428f117487efd6c1a9f1ed950b757c8dd508de15fbbfb07bee8640',
    },
    'P-KM-B': {
        'task': 'K-means 十类型批量',
        'file': 'docs/迭代四/分工/prompts_v1/P-KM-B.txt',
        'template_sha256': 'e3e828011cf53264c3f0703d170beb09e6c6c63946fed94659befd1698d4a5dc',
    },
}

PLACEHOLDERS = (
    'DATA_VERSION', 'PROFILE_VERSION', 'SPLIT_ID', 'T1',
)
_PLACEHOLDER_RE = re.compile(r'\{\{([A-Z0-9_]+)\}\}')


class PromptIntegrityError(ValueError):
    pass


def repo_root():
    env = os.environ.get('ML_ITER4_REPO_ROOT')
    if env:
        return os.path.abspath(env)
    here = os.path.dirname(os.path.abspath(__file__))
    # agent/src/harness/prompts.py -> 仓库根
    return os.path.dirname(os.path.dirname(os.path.dirname(here)))


def sha256_text(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def load_prompt_template(prompt_id, root=None, verify=True):
    if prompt_id not in PROMPT_SPECS:
        raise KeyError('未知 Prompt ID: %r' % (prompt_id,))
    spec = PROMPT_SPECS[prompt_id]
    path = os.path.join(root or repo_root(), spec['file'])
    with open(path, 'rb') as f:
        raw = f.read()
    digest = hashlib.sha256(raw).hexdigest()
    if verify and digest != spec['template_sha256']:
        raise PromptIntegrityError(
            'Prompt 模板哈希与 M0 冻结值不一致: %s 期望 %s 实际 %s'
            % (prompt_id, spec['template_sha256'], digest))
    return raw.decode('utf-8'), digest, path


def render_prompt_template(template_text, data_version, profile_version,
                           split_id, t1):
    values = {
        'DATA_VERSION': str(data_version),
        'PROFILE_VERSION': str(profile_version),
        'SPLIT_ID': str(split_id),
        'T1': str(t1),
    }
    rendered = template_text
    for key in PLACEHOLDERS:
        rendered = rendered.replace('{{%s}}' % key, values[key])
    left = _PLACEHOLDER_RE.findall(rendered)
    if left:
        raise PromptIntegrityError(
            '渲染后仍有未替换占位符: %s' % sorted(set(left)))
    return rendered


def render_prompt(prompt_id, data_version, profile_version, split_id, t1,
                  root=None, verify=True):
    template_text, template_sha, path = load_prompt_template(
        prompt_id, root=root, verify=verify)
    rendered = render_prompt_template(
        template_text, data_version, profile_version, split_id, t1)
    return {
        'prompt_id': prompt_id,
        'task': PROMPT_SPECS[prompt_id]['task'],
        'template_path': path,
        'template_sha256': template_sha,
        'rendered_sha256': sha256_text(rendered),
        'rendered_text': rendered,
        'values': {
            'data_version': str(data_version),
            'profile_version': str(profile_version),
            'split_id': str(split_id),
            't1': str(t1),
        },
    }


def resolve_prompt_text(config, root=None):
    """从实验配置得到任务 Prompt 全文与元数据。

    支持 config['prompt_text'] 直接给出，或 config['prompt_id'] + prompt_values/meta 渲染。
    """
    if isinstance(config.get('prompt_text'), str) and config['prompt_text']:
        text = config['prompt_text']
        return {
            'prompt_id': config.get('prompt_id'),
            'task': config.get('task'),
            'rendered_text': text,
            'rendered_sha256': sha256_text(text),
            'template_sha256': None,
            'template_path': None,
            'values': None,
        }
    prompt_id = config.get('prompt_id')
    if not prompt_id:
        raise PromptIntegrityError('实验配置缺少 prompt_text 或 prompt_id')
    values = config.get('prompt_values') or {}
    data_version = values.get('data_version', config.get('data_version'))
    profile_version = values.get('profile_version',
                                 config.get('profile_version'))
    split_id = values.get('split_id', config.get('split_id'))
    t1 = values.get('t1', config.get('t1'))
    return render_prompt(prompt_id, data_version, profile_version,
                         split_id, t1, root=root, verify=True)


def save_prompt(artifact_dir, prompt_info):
    os.makedirs(artifact_dir, exist_ok=True)
    text_path = os.path.join(artifact_dir, 'prompt.txt')
    with open(text_path, 'w', encoding='utf-8', newline='') as f:
        f.write(prompt_info['rendered_text'])
    meta = {k: v for k, v in prompt_info.items() if k != 'rendered_text'}
    meta['prompt_text_path'] = text_path
    meta_path = os.path.join(artifact_dir, 'prompt_meta.json')
    with open(meta_path, 'w', encoding='utf-8') as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
        f.write('\n')
    return text_path, meta_path, meta
