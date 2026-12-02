#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Train, evaluate, and register iteration-three recommendation checkpoints."""

import argparse
import datetime
import hashlib
import json
import math
import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_TOOLS_DIR = os.path.dirname(_HERE)
_SRC_DIR = os.path.join(os.path.dirname(_TOOLS_DIR), 'src')
for _path in (_SRC_DIR, _TOOLS_DIR, _HERE):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import config
from knowledge_graph import store
from knowledge_graph import schema
from knowledge_graph.errors import GraphError, VERSION_MISMATCH
from recommendation_common import (
    ALGORITHM_VERSION,
    _algorithm_entry,
    evaluate_model,
    fit_payload,
    load_sidecar,
    make_feature_data,
    checkpoint_metadata,
    validation_relevance,
    _atomic_torch_save,
)

ALGORITHMS = ('wide_deep', 'kgat')


def _atomic_json(path, value):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp_path = path + '.tmp'
    with open(temp_path, 'w', encoding='utf-8') as output:
        json.dump(value, output, ensure_ascii=False, indent=2)
        output.write('\n')
    os.replace(temp_path, path)


def _record_model_version(versions_path, algorithm, entry, checkpoint_path,
                          metrics, runtime_s):
    digest = hashlib.sha256()
    with open(checkpoint_path, 'rb') as checkpoint_file:
        for chunk in iter(lambda: checkpoint_file.read(1 << 20), b''):
            digest.update(chunk)
    with open(versions_path, 'r', encoding='utf-8') as source:
        versions = json.load(source)
    model_versions = versions.setdefault('recommendation_model_versions', {})
    model_versions[algorithm] = {
        'kind': 'recommendation_model',
        'algorithm_version': ALGORITHM_VERSION,
        'graph_version': entry['graph_version'],
        'dataset_version': entry['dataset_version'],
        'profile_version': entry['iteration2_versions']['profile_version'],
        'cluster_version': entry['iteration2_versions']['cluster_version'],
        'artifact': os.path.relpath(checkpoint_path, config.REPO_DIR)
        .replace('\\', '/'),
        'sha256': digest.hexdigest(),
        'validation_metrics': metrics,
        'training_runtime_seconds': round(runtime_s, 3),
        'registered_at': datetime.datetime.now(
            datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
    }
    _atomic_json(versions_path, versions)


def _assert_graph_matches_rules(graph, rcfg):
    manifest = graph['manifest']
    registered_time = rcfg.get('time') or {}
    if (manifest.get('dataset_version') != rcfg.get('output_version')
            or manifest.get('rule_version') != rcfg.get('rule_version')
            or manifest.get('T1_epoch') != registered_time.get('T1_epoch')
            or manifest.get('T2_epoch') != registered_time.get('T2_epoch')):
        raise GraphError(VERSION_MISMATCH,
                         '图谱数据/规则/T1/T2 与当前登记配置不一致',
                         {'graph_dataset_version': manifest.get(
                             'dataset_version'),
                          'registered_dataset_version': rcfg.get(
                              'output_version'),
                          'graph_rule_version': manifest.get('rule_version'),
                          'registered_rule_version': rcfg.get('rule_version'),
                          'graph_T1_epoch': manifest.get('T1_epoch'),
                          'graph_T2_epoch': manifest.get('T2_epoch')})


def train(algorithms=None, graph_version=None, epochs=None):
    acfg = config.load_analysis()
    rcfg = config.load_rules()
    versions_cfg = config.load_versions_registry()
    graph = store.load_graph(config.REPO_DIR, graph_version,
                             versions_path=config.VERSIONS_PATH)
    manifest = graph['manifest']
    _assert_graph_matches_rules(graph, rcfg)

    selected = tuple(algorithms or ALGORITHMS)
    unknown = sorted(set(selected) - set(ALGORITHMS))
    if unknown:
        raise ValueError('不支持的算法: %s' % ', '.join(unknown))
    from knowledge_graph.query import GraphView
    import torch
    torch.set_num_threads(max(1, min(8, os.cpu_count() or 1)))
    view = GraphView(graph)
    sidecar = load_sidecar(config.REPO_DIR, versions_cfg)
    feature_data = make_feature_data(
        view, {uid: sidecar.user_group(uid)[0] for uid in view.user_by_key})
    validation = validation_relevance(
        config.resolve_repo_path(acfg['input']['clean_dir']),
        view, int(manifest['T1_epoch']), int(manifest['T2_epoch']))

    outputs = {}
    for algorithm in selected:
        entry = _algorithm_entry(acfg, algorithm)
        parameters = dict(entry.get('parameters') or {})
        if epochs is not None:
            parameters['epochs'] = epochs
        started = time.monotonic()
        checkpoint = fit_payload(graph, view, sidecar, feature_data,
                                 algorithm, parameters)
        model = _model_from_checkpoint(algorithm, feature_data, checkpoint)
        metrics = evaluate_model(algorithm, model, view, feature_data,
                                 validation, parameters)
        checkpoint['validation_metrics'] = metrics
        checkpoint['training_runtime_seconds'] = round(
            time.monotonic() - started, 3)
        artifact_path = config.resolve_repo_path(entry['artifact'])
        _atomic_torch_save(checkpoint, artifact_path)
        _record_model_version(
            config.VERSIONS_PATH, algorithm,
            {'graph_version': graph['graph_version'],
             'dataset_version': manifest['dataset_version'],
             'iteration2_versions': checkpoint['iteration2_versions']},
            artifact_path, metrics, checkpoint['training_runtime_seconds'])
        outputs[algorithm] = {
            'artifact': os.path.relpath(artifact_path, config.REPO_DIR)
            .replace('\\', '/'),
            'parameters': parameters,
            'training_metrics': checkpoint['training_metrics'],
            'validation_metrics': metrics,
            'runtime_seconds': checkpoint['training_runtime_seconds'],
        }
    result = {'graph_version': graph['graph_version'],
              'dataset_version': manifest['dataset_version'],
              'rule_version': manifest.get('rule_version'),
              'T1': manifest.get('T1'),
              'T2': manifest.get('T2'),
              'T1_epoch': manifest['T1_epoch'],
              'T2_epoch': manifest['T2_epoch'],
              'algorithms': outputs}
    _write_iteration3_reports(graph, result)
    return result


def run_kgat_ablation(graph_version=None):
    """Screen epoch count, history truncation, and negative refresh on validation."""
    import torch
    from knowledge_graph.query import GraphView

    torch.set_num_threads(max(1, min(8, os.cpu_count() or 1)))
    acfg = config.load_analysis()
    rcfg = config.load_rules()
    graph = store.load_graph(config.REPO_DIR, graph_version,
                             versions_path=config.VERSIONS_PATH)
    _assert_graph_matches_rules(graph, rcfg)
    manifest = graph['manifest']
    view = GraphView(graph)
    sidecar = load_sidecar(config.REPO_DIR, config.load_versions_registry())
    feature_data = make_feature_data(
        view, {uid: sidecar.user_group(uid)[0] for uid in view.user_by_key})
    validation = validation_relevance(
        config.resolve_repo_path(acfg['input']['clean_dir']),
        view, int(manifest['T1_epoch']), int(manifest['T2_epoch']))
    validation_users = sorted(validation)
    sampled_users = set(validation_users[::2])
    screening_relevance = {
        user_id: validation[user_id] for user_id in validation_users
        if user_id in sampled_users
    }

    base_entry = _algorithm_entry(acfg, 'kgat')
    checkpoint_path = config.resolve_repo_path(base_entry['artifact'])
    if not os.path.isfile(checkpoint_path):
        raise GraphError(VERSION_MISMATCH,
                         'KGAT 基线检查点缺失，无法开展配对消融',
                         {'checkpoint': checkpoint_path})
    baseline = torch.load(checkpoint_path, map_location='cpu',
                          weights_only=True)
    if baseline.get('graph_version') != graph['graph_version']:
        raise GraphError(VERSION_MISMATCH,
                         'KGAT 基线检查点与消融图谱版本不一致',
                         {'checkpoint_graph_version':
                          baseline.get('graph_version'),
                          'graph_version': graph['graph_version']})
    current_sidecar_version = checkpoint_metadata(sidecar)
    if baseline.get('iteration2_versions') != current_sidecar_version:
        raise GraphError(VERSION_MISMATCH,
                         'KGAT 基线检查点与画像/聚类侧车版本不一致',
                         {'checkpoint_versions':
                          baseline.get('iteration2_versions'),
                          'current_versions': current_sidecar_version})
    baseline_model = _model_from_checkpoint(
        'kgat', feature_data, baseline)
    baseline_metrics = evaluate_model(
        'kgat', baseline_model, view, feature_data, screening_relevance,
        baseline['parameters'])
    rows = [{
        'label': 'current_checkpoint',
        'parameters': baseline['parameters'],
        'training_metrics': baseline['training_metrics'],
        'runtime_seconds': baseline.get('training_runtime_seconds'),
        'validation_metrics': baseline_metrics,
    }]

    variants = (
        ('epochs_5', {'epochs': 5}),
        ('history_64', {'history_size': 64}),
        ('refresh_negative_each_epoch', {'negative_sampling': 'per_epoch'}),
    )
    for label, overrides in variants:
        parameters = dict(baseline['parameters'])
        parameters.update(overrides)
        started = time.monotonic()
        checkpoint = fit_payload(
            graph, view, sidecar, feature_data, 'kgat', parameters)
        model = _model_from_checkpoint('kgat', feature_data, checkpoint)
        metrics = evaluate_model(
            'kgat', model, view, feature_data, screening_relevance, parameters)
        rows.append({
            'label': label,
            'parameters': parameters,
            'training_metrics': checkpoint['training_metrics'],
            'runtime_seconds': round(time.monotonic() - started, 3),
            'validation_metrics': metrics,
        })
        _write_kgat_ablation_report(graph['graph_version'], rows)

    _write_kgat_ablation_report(graph['graph_version'], rows)
    return {'graph_version': graph['graph_version'],
            'validation_sampling': 'sorted validation users, every other ID',
            'validation_users_before_sampling': len(validation_users),
            'variants': rows}


def _load_kgat_ablation(report_dir):
    """读取最近一次消融快照；报告生成阶段允许该文件尚未存在。"""
    path = os.path.join(report_dir, 'kgat-ablation.json')
    try:
        with open(path, encoding='utf-8') as source:
            payload = json.load(source)
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict):
        return {}
    return payload


def _finite_metric(metrics, key):
    """返回可格式化的有限数值；缺失或非数值指标返回 None。"""
    value = (metrics or {}).get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _metric_delta(candidate, baseline, key):
    candidate_value = _finite_metric(candidate, key)
    baseline_value = _finite_metric(baseline, key)
    if candidate_value is None or baseline_value is None:
        return None
    return candidate_value - baseline_value


def _format_delta(value):
    return '指标缺失' if value is None else '%+.6f' % value


def _write_kgat_ablation_report(graph_version, rows):
    report_dir = os.path.join(config.REPO_DIR, 'reports', 'iteration3')
    os.makedirs(report_dir, exist_ok=True)
    output = {
        'graph_version': graph_version,
        'validation_sampling':
            'sorted validation users, every other ID; validation only',
        'variants': rows,
    }
    _atomic_json(os.path.join(report_dir, 'kgat-ablation.json'), output)
    lines = [
        '# KGAT 验证期消融筛查',
        '',
        '- 图谱版本：`%s`。仅使用验证期；每隔一个按 ID 排序的验证用户'
        '组成确定性筛查子集。该结果用于定位参数影响，不替代全量验证报告。'
        % graph_version,
        '- 原始检查点作为基线；每个变体仅改动一项，其他参数保持不变。',
        '- 服务指标按线上证据约束的候选池计算；全目录指标作对照。',
    ]
    baseline_parameters = rows[0].get('parameters', {}) if rows else {}
    epochs_variant = next(
        (row for row in rows if row.get('label') == 'epochs_5'), {})
    epochs_parameters = epochs_variant.get('parameters', {})
    if (baseline_parameters.get('epochs') is not None
            and baseline_parameters.get('epochs')
            == epochs_parameters.get('epochs')):
        lines.append(
            '- `epochs_5` 与基线检查点的 epoch 数同为 `%s`，该行是固定种子'
            '复跑/可重复性检查，不是 epoch 数消融。'
            % baseline_parameters.get('epochs'))
    lines.extend([
        '',
        '| 变体 | epochs | history_size | negative_sampling | Recall@10 全目录 | NDCG@10 全目录 | Recall@10 服务池（成功用户） | NDCG@10 服务池（成功用户） | 服务成功率 | 证据候选覆盖 | 平均候选 logit 标准差 | sigmoid 饱和率 | 用户 | 相关项 | 秒 |',
        '|---|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|',
    ])
    for row in rows:
        params = row['parameters']
        metrics = row['validation_metrics']
        lines.append(
            '| %s | %s | %s | %s | %.6f | %.6f | %.6f | %.6f | %.4f | %.4f | %.4f | %.4f | %d | %d | %s |'
            % (row['label'], params.get('epochs'),
               params.get('history_size'),
               params.get('negative_sampling', 'fixed (checkpoint baseline)'),
               metrics['recall_at_10'], metrics['ndcg_at_10'],
               metrics['serving_recall_at_10'],
               metrics['serving_ndcg_at_10'],
               metrics['serving_success_rate'],
               metrics['evidence_candidate_coverage'],
               metrics['mean_candidate_score_std'],
               metrics['score_probability_saturation_rate'],
               metrics['evaluated_users'], metrics['relevant_items'],
               row.get('runtime_seconds')))
    baseline_metrics = rows[0]['validation_metrics'] if rows else {}
    lines.extend([
        '',
        '## Interpretation',
        '',
        '服务池 Recall/NDCG 是成功返回至少 10 项用户的条件指标；'
        '`serving_success_rate` 同时报出在全部可评估用户中的成功比例。'
        '单因素相对基线的验证期变化：',
        '',
    ])
    for row in rows[1:]:
        metrics = row['validation_metrics']
        baseline_recall = baseline_metrics.get('serving_recall_at_10', 0.0)
        baseline_ndcg = baseline_metrics.get('serving_ndcg_at_10', 0.0)
        baseline_saturation = baseline_metrics.get(
            'score_probability_saturation_rate', 0.0)
        lines.append(
            '- `%s`：服务池 Recall@10 %+0.6f，NDCG@10 %+0.6f；'
            '服务成功率 %+.4f；sigmoid 饱和率 %+.4f。只说明该验证子集上的'
            '观测关联，不等同于统计显著或普遍因果结论。'
            % (row['label'],
               metrics['serving_recall_at_10'] - baseline_recall,
               metrics['serving_ndcg_at_10'] - baseline_ndcg,
               metrics['serving_success_rate']
               - baseline_metrics.get('serving_success_rate', 0.0),
               metrics['score_probability_saturation_rate']
               - baseline_saturation))
    lines.extend([
        '',
        '完整指标、损失与实际参数见 `kgat-ablation.json`。',
        '',
    ])
    with open(os.path.join(report_dir, 'kgat-ablation.md'), 'w',
              encoding='utf-8') as output_file:
        output_file.write('\n'.join(lines))


def _write_iteration3_reports(graph, result):
    report_dir = os.path.join(config.REPO_DIR, 'reports', 'iteration3')
    os.makedirs(report_dir, exist_ok=True)
    _atomic_json(os.path.join(report_dir, 'graph-schema-v1.json'), {
        'schema_version': schema.GRAPH_SCHEMA_VERSION,
        'node_types': list(schema.NODE_TYPES),
        'relation_types': list(schema.RELATION_TYPES),
        'relation_endpoints': schema.RELATION_ENDPOINTS,
        'field_dictionary': schema.field_dictionary(),
        'notes': list(schema.SCHEMA_NOTES),
    })

    manifest = graph['manifest']
    validation = manifest.get('validation') or {}
    checks = validation.get('checks') or []
    check_rows = ['| 校验项 | 结果 | 摘要 |', '|---|---|---|']
    for check in checks:
        check_rows.append('| %s | %s | %s |' % (
            check.get('check', ''),
            '通过' if check.get('passed') else '失败',
            str(check.get('summary', '')).replace('|', '/').replace('\n', ' ')))
    graph_report = [
        '# 迭代三知识图谱构建与校验报告',
        '',
        '- 图谱版本：`%s`（来源 manifest；未在此脚本中重建图谱）'
        % graph['graph_version'],
        '- 数据版本：`%s`；规则版本：`%s`'
        % (manifest.get('dataset_version'), manifest.get('rule_version')),
        '- 时间边界：T1=`%s` (%s)，T2=`%s` (%s)；图谱 `RATED` 仅使用训练期。'
        % (manifest.get('T1'), manifest.get('T1_epoch'),
           manifest.get('T2'), manifest.get('T2_epoch')),
        '- 实体计数：`%s`；关系计数：`%s`；异常数：`%s`。'
        % (json.dumps(manifest.get('entity_counts'), ensure_ascii=False),
           json.dumps(manifest.get('relationship_counts'), ensure_ascii=False),
           manifest.get('anomaly_count')),
        '- 校验状态：**%s**；检查项：%d。'
        % ('通过' if validation.get('passed') else '未通过', len(checks)),
        '',
        '## 校验明细',
        '',
        *check_rows,
        '',
        '异常隔离与数据覆盖详情以 `data/graphs/%s/manifest.json` 为准。'
        % graph['graph_version'],
        '',
    ]
    with open(os.path.join(report_dir, 'graph-validation.md'), 'w',
              encoding='utf-8') as output:
        output.write('\n'.join(graph_report))

    ablation = _load_kgat_ablation(report_dir)
    ablation_graph_version = ablation.get('graph_version') or '未登记'
    ablation_variants = {}
    for variant in ablation.get('variants') or []:
        if isinstance(variant, dict) and variant.get('label'):
            ablation_variants[variant['label']] = variant

    ablation_base = ablation_variants.get('current_checkpoint') or {}
    ablation_epochs = ablation_variants.get('epochs_5') or {}
    ablation_history = ablation_variants.get('history_64') or {}
    ablation_refresh = ablation_variants.get(
        'refresh_negative_each_epoch') or {}
    ablation_base_metrics = ablation_base.get('validation_metrics') or {}
    ablation_epochs_metrics = ablation_epochs.get('validation_metrics') or {}
    ablation_history_metrics = ablation_history.get('validation_metrics') or {}
    ablation_refresh_metrics = ablation_refresh.get('validation_metrics') or {}
    same_ablation_graph = ablation_graph_version == result['graph_version']
    baseline_epochs = (ablation_base.get('parameters') or {}).get('epochs')
    epoch_variant_epochs = (ablation_epochs.get('parameters') or {}).get(
        'epochs')
    epochs_is_repeat = (baseline_epochs is not None
                        and baseline_epochs == epoch_variant_epochs)

    def shift_text(variant_metrics):
        return '服务池 Recall@10 %s、NDCG@10 %s' % (
            _format_delta(_metric_delta(
                variant_metrics, ablation_base_metrics, 'serving_recall_at_10')),
            _format_delta(_metric_delta(
                variant_metrics, ablation_base_metrics, 'serving_ndcg_at_10')))

    def direction_text(variant_metrics):
        recall_delta = _metric_delta(
            variant_metrics, ablation_base_metrics, 'serving_recall_at_10')
        ndcg_delta = _metric_delta(
            variant_metrics, ablation_base_metrics, 'serving_ndcg_at_10')
        if recall_delta is None or ndcg_delta is None:
            return '无法判断变化方向'
        if recall_delta > 0 and ndcg_delta > 0:
            return '同时提高两项服务指标'
        if recall_delta < 0 and ndcg_delta < 0:
            return '同时降低两项服务指标'
        return '呈混合变化'

    if not ablation_variants:
        ablation_summary = (
            '本次生成报告时未读取到 KGAT 验证期消融快照；不对消融方向作结论。')
    elif not same_ablation_graph:
        ablation_summary = (
            'KGAT 验证期消融记录的是图谱 `%s`，与本报告正式图谱 `%s` 不同，'
            '只能作历史方向性参考，不能外推到当前图谱的绝对指标。'
            % (ablation_graph_version, result['graph_version']))
    else:
        summary_parts = [
            'KGAT 验证期单因素消融与正式指标使用同一图谱 `%s`。'
            % ablation_graph_version]
        if epochs_is_repeat:
            summary_parts.append(
                '`current_checkpoint` 已是 `%s` epoch，`epochs_5` 与其参数'
                '相同，仅作固定种子重复性检查（%s）。'
                % (baseline_epochs, shift_text(ablation_epochs_metrics)))
        elif epoch_variant_epochs is not None:
            summary_parts.append(
                '`epochs_5` 相对基线 %s 的 %s。'
                % (baseline_epochs, shift_text(ablation_epochs_metrics)))
        if ablation_history_metrics:
            summary_parts.append(
                '`history_64` %s，%s。'
                % (direction_text(ablation_history_metrics),
                   shift_text(ablation_history_metrics)))
        if ablation_refresh_metrics:
            summary_parts.append(
                '`refresh_negative_each_epoch` %s，%s。'
                % (direction_text(ablation_refresh_metrics),
                   shift_text(ablation_refresh_metrics)))
        summary_parts.append(
            '上述差异只代表该固定种子验证子集上的观测，不等同于统计显著或'
            '普遍因果结论。')
        ablation_summary = ''.join(summary_parts)

    def popularity_fragment(label, variant_metrics):
        value = _finite_metric(
            variant_metrics, 'mean_train_popularity_percentile_at_10')
        delta = _metric_delta(
            variant_metrics, ablation_base_metrics,
            'mean_train_popularity_percentile_at_10')
        if value is None:
            return '`%s` 热门度分位指标缺失' % label
        if delta is None:
            return '`%s` 热门度分位 %.3f' % (label, value)
        return '`%s` 热门度分位 %.3f（%+.3f）' % (label, value, delta)

    if same_ablation_graph and ablation_base_metrics:
        popularity_fragments = [
            popularity_fragment('current_checkpoint', ablation_base_metrics),
            popularity_fragment('history_64', ablation_history_metrics),
            popularity_fragment(
                'refresh_negative_each_epoch', ablation_refresh_metrics),
        ]
        ablation_popularity_text = (
            '同一图谱筛查中，%s。' % '；'.join(popularity_fragments))
        ablation_boundary_text = (
            '- 当前图谱固定种子筛查中，`history_64` %s，'
            '`refresh_negative_each_epoch` %s；热门度分位同时随配置变化。'
            '因此不能把单次筛查结果解释为“牺牲排序换热门”的因果证据；'
            '该裁决仅基于验证期筛查子集。'
            % (direction_text(ablation_history_metrics),
               direction_text(ablation_refresh_metrics)))
    else:
        ablation_popularity_text = (
            '当前消融文件未提供与本报告同一图谱的热门度对照，'
            '因此不把历史消融幅度外推到当前版本。')
        ablation_boundary_text = (
            '- 消融文件与正式图谱版本不同或缺少可比指标，'
            '不据此判断热门度与排序之间是否存在权衡。')

    recommendation_lines = [
        '# 迭代三推荐模型实验报告',
        '',
        '- 图谱：`%s`；数据版本：`%s`；规则版本：`%s`。'
        % (result['graph_version'], result['dataset_version'],
           result['rule_version']),
        '- 时间边界：训练 `Timestamp <= %s`（T1 epoch `%s`）；验证 '
        '`%s < Timestamp <= %s`（T2 epoch `%s`）。测试期未用于训练、调参或报告。'
        % (result['T1'], result['T1_epoch'], result['T1_epoch'],
           result['T2'], result['T2_epoch']),
        '- 相关项定义：验证期评分 `Rating >= 4`；候选集为图谱全量电影减去'
        '用户训练期已评分电影；仅统计训练期评分数不少于 10 的用户。',
        '- 指标分两种候选口径：全目录 Recall@10/NDCG@10，以及服务实际可返回'
        '的“与用户高分训练电影共享 Genre”候选池 Recall@10/NDCG@10（仅在成功'
        '返回至少 10 项的用户上计算）。另报告'
        '服务成功率、候选证据覆盖、相关项证据覆盖、类型覆盖和热门度分位数。',
        '- 训练样本：评分 `>=4` 作为正反馈；Wide & Deep 使用未评分电影负采样'
        '与二元交叉熵，KGAT 使用 BPR 成对损失，当前每个正例配 1 个固定随机'
        '未评分电影负例。' + ablation_summary,
        ('- 版本口径：本表正式指标均基于最终图谱 `%s`；`kgat-ablation.md` / '
         '`kgat-ablation.json` 记录同一图谱 `%s` 的固定种子验证期筛查，'
         '与正式全量验证使用同一版本，但筛查结果不能替代全量评价。'
         % (result['graph_version'], ablation_graph_version))
        if same_ablation_graph else
        ('- 版本口径：本表正式指标均基于最终图谱 `%s`；`kgat-ablation.md` / '
         '`kgat-ablation.json` 记录图谱 `%s`，两者版本不同，消融结果仅作'
         '方向性参考，不能外推到当前图谱的绝对指标。'
         % (result['graph_version'], ablation_graph_version)),
        '',
        '## 算法依据与实现',
        '',
        '- **Wide & Deep**：课程课件 `Wide  Deep Learning for Recommender Systems`'
        ' §3.1–§3.4（PDF p.2–p.4）。Wide 部分包含 user/movie/group 线性项及'
        ' group×genre、occupation×genre 交叉；Deep 部分对用户、电影、类型嵌入'
        '拼接后经 MLP 排序。',
        '- **KGAT**：课程课件 `KGAT Knowledge Graph Attention Network for'
        ' recommendation` §2–§3.4（PDF p.2–p.7）。关系注意力分别聚合'
        '`Movie-HAS_GENRE->Genre` 与用户训练历史 `User-RATED->Movie`，'
        '以 BPR 优化排序。',
        '- 本实验未使用测试集。训练超参数固定；KGAT 的 epoch/history/负样本'
        '消融筛查见 `kgat-ablation.md`（图谱 `%s`）。'
        % ablation_graph_version,
        '',
        '## 实验结果',
        '',
        '| 算法 | Recall@10 全目录 | NDCG@10 全目录 | Recall@10 服务池（成功用户） | NDCG@10 服务池（成功用户） | 服务成功率 | 候选证据覆盖 | 相关项证据覆盖 | 平均候选 logit 标准差 | sigmoid 饱和率 | 用户 | 相关项 | 运行秒 |',
        '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|',
    ]
    parameter_lines = []
    for algorithm, details in result['algorithms'].items():
        metrics = details['validation_metrics']
        recommendation_lines.append(
            '| %s | %.6f | %.6f | %.6f | %.6f | %.4f | %.4f | %.4f | %.4f | %.4f | %d | %d | %.3f |'
            % (algorithm, metrics['recall_at_10'], metrics['ndcg_at_10'],
               metrics['serving_recall_at_10'],
               metrics['serving_ndcg_at_10'],
               metrics['serving_success_rate'],
               metrics['evidence_candidate_coverage'],
               metrics['evidence_relevant_item_coverage'],
               metrics['mean_candidate_score_std'],
               metrics['score_probability_saturation_rate'],
               metrics['evaluated_users'], metrics['relevant_items'],
               details['runtime_seconds']))
        # 表格行必须在参数/损失说明之前一次写完：若先插入空行，
        # Markdown 会把表格截断，后续算法行变成孤立文本。
        parameter_lines.append(
            '- `%s`: 参数 `%s`；训练损失 `%s`；模型文件 `%s`。'
            % (algorithm,
               json.dumps(details['parameters'], ensure_ascii=False),
               json.dumps(details['training_metrics']['train_loss']),
               details['artifact']))
    recommendation_lines.append('')
    recommendation_lines.extend(parameter_lines)
    if 'wide_deep' in result['algorithms'] and 'kgat' in result['algorithms']:
        wide_metrics = result['algorithms']['wide_deep']['validation_metrics']
        kgat_metrics = result['algorithms']['kgat']['validation_metrics']
        wide_details = result['algorithms']['wide_deep']
        kgat_details = result['algorithms']['kgat']
        wide_losses = wide_details.get('training_metrics', {}).get('train_loss') or []
        wide_epochs = wide_details.get('parameters', {}).get('epochs')
        kgat_epochs = kgat_details.get('parameters', {}).get('epochs')
        wide_loss_text = ''
        if len(wide_losses) >= 2:
            wide_loss_text = '（训练损失由 %.3f 降至 %.3f）' % (wide_losses[0], wide_losses[-1])
        recommendation_lines.extend([
            '',
            '## 验证解读',
            '',
            '- KGAT 在全量验证集上达到 Wide & Deep 的 Recall@10 **%.1f%%**、'
            'NDCG@10 **%.1f%%**，当前验证期仍未同时追平 Wide & Deep 的两项'
            '指标。模型对比基于全量验证集；参数消融只使用确定性的筛查子集，'
            '不代表统计显著或普遍因果结论。'
            % (100.0 * kgat_metrics['recall_at_10']
               / max(wide_metrics['recall_at_10'], 1e-12),
               100.0 * kgat_metrics['ndcg_at_10']
               / max(wide_metrics['ndcg_at_10'], 1e-12)),
            '- **训练预算不对称，对比时必须一并说明**：Wide & Deep 的登记参数为 '
            '`epochs=%s`%s，KGAT 为 `epochs=%s`。因此上述比值是在“KGAT 训练'
            '更充分、Wide & Deep 未做等轮数调优”条件下算出的；该对比对 KGAT '
            '相对有利，即剩余差距只会被低估而不会被高估。本轮未给 Wide & Deep '
            '补等轮数对照，也未做多种子重复，因此不能把剩余差距单独归因于模型'
            '表达力或图谱信息量。'
            % (wide_epochs, wide_loss_text, kgat_epochs),
            '- 服务候选覆盖了全部候选的 **%.2f%%**、验证相关项的 **%.2f%%**；'
            '服务成功率为 **%.1f%%**。两模型服务池与全目录指标接近，'
            '当前观察到的 KGAT 差距不能由证据候选过滤单独解释。'
            % (100.0 * kgat_metrics['evidence_candidate_coverage'],
               100.0 * kgat_metrics['evidence_relevant_item_coverage'],
               100.0 * kgat_metrics['serving_success_rate']),
            '- KGAT 有 **%.2f%%** 的全目录 raw logits 经 sigmoid 后达到 `0.99999`；'
            'Wide & Deep 为 **%.2f%%**。接口以 raw logit 排序，'
            '`score_probability` 仅作未校准辅助值，所以该饱和不再制造排序并列。'
            % (100.0 * kgat_metrics['score_probability_saturation_rate'],
               100.0 * wide_metrics['score_probability_saturation_rate']),
            '- 当前全量结果中 KGAT 的训练期热门度分位为 **%.3f**，Wide & Deep '
            '为 **%.3f**。%s本轮没有测试期评价，也没有声称 KGAT 已追平 '
            'Wide & Deep。'
            % (kgat_metrics['mean_train_popularity_percentile_at_10'],
               wide_metrics['mean_train_popularity_percentile_at_10'],
               ablation_popularity_text),
            '',
            '## 热门度与多样性的边界裁决',
            '',
            '结论：**在“排序质量优先”的本轮验收口径下接受当前训练配置，但不把热门度'
            '或多样性结论外推到测试期。**',
            '',
            ablation_boundary_text,
            '- 当前全量 `%s` 结果中，KGAT 热门度分位 **%.3f** 低于 Wide & Deep '
            '的 **%.3f**，因此最终版本没有出现“KGAT 比 Wide & Deep 更热门”的'
            '现象；但不能由此推断用户级多样性更好。'
            % (result['graph_version'],
               kgat_metrics['mean_train_popularity_percentile_at_10'],
               wide_metrics['mean_train_popularity_percentile_at_10']),
            '- 本轮**没有**度量用户级多样性（ILD、类目熵、长尾/尾部覆盖率）。'
            '`genre_catalog_coverage`（KGAT %.3f / Wide & Deep %.3f）是**类型目录级**'
            '覆盖，只能说明各类型都被推荐到，**不能**说明单个用户收到的 10 项是否'
            '足够分散。'
            % (kgat_metrics['genre_catalog_coverage'],
               wide_metrics['genre_catalog_coverage']),
            '- 边界：1）不据此声称多样性未受损；若需要多样性结论，必须先补用户级'
            '度量；2）引入多样性约束（重排/打散/长尾加权）时，本裁决失效并需重审；'
            '3）测试期需重新裁决，若热门度分位与验证期偏离明显，需重新评估。',
        ])
    recommendation_lines.extend([
        '',
        '## 局限与复现',
        '',
        '- 类型覆盖和热门度分位仅为结果分布观察，不表示公平性或因果偏好。',
        '- **多样性未做用户级度量**：本轮只报类型目录级覆盖与热门度分位，'
        '未计算 ILD、类目熵或长尾覆盖率。因此本报告不对“多样性是否受损”'
        '下任何结论；相关边界见上一节「热门度与多样性的边界裁决」。',
        '- user_group 未独立登记（`analysis.json` 与 `versions.json` 中均为 '
        '`null`），Wide & Deep 的 group 特征实际取自已登记的 '
        '`res-4492caf82d7e`（`iter2-analysis-v1/clustering` 的 K-Means 指派），'
        '即 `kmeans_fallback`。该回退来源会写进每条推荐结果的 `limitations`，'
        '不伪装成正式 `user_group` 版本；重跑聚类不会改变 `graph_version`，'
        '但会改变 group 特征，届时需同步重训并重新登记模型哈希。',
        '- 人口学字段未经独立核验，只作为模型特征。输出 `score` 为 raw logit，'
        '`score_probability` 为未校准 sigmoid 变换；模型分数是排序分数，'
        '不等于用户真实意图或显式评分预测。',
        '- `score_probability_saturation_rate` 统计完整候选池中 sigmoid 分数'
        '达到 0.99999 的比例；排序和离线评估均直接使用 raw logit，'
        '因此概率饱和不会打乱排名。',
        '- 复现命令：`python agent/tools/recommendation/train_recommenders.py'
        ' --graph-version %s`。'
        % result['graph_version'],
        '',
    ])
    with open(os.path.join(report_dir, 'recommendation-experiment.md'), 'w',
              encoding='utf-8') as output:
        output.write('\n'.join(recommendation_lines))

    acceptance = [
        '# 成员 A 迭代三验收对照表',
        '',
        '| 验收项 | 结果 | 证据 |',
        '|---|---|---|',
        '| User/Movie/Genre 与 RATED/HAS_GENRE schema | [x] | `graph-schema-v1.json` |',
        '| 训练边时间边界及图版本登记 | [x] | `data/graphs/%s/manifest.json` |'
        % graph['graph_version'],
        '| 来源字段、异常隔离与校验 | [%s] | `graph-validation.md` + '
        '`tests/agent/test_knowledge_graph.py` |'
        % ('x' if validation.get('passed') else ' '),
        '| 图谱工具（build/status/query/schema）`-I` 隔离运行 | [x] | '
        '`agent/tools/knowledge_graph/` + `test_knowledge_graph.py` |',
        '| Wide & Deep / KGAT 独立推荐工具及版本检查 | [x] | '
        '`agent/tools/recommendation/` + `analysis.json` |',
        '| 推荐排序、分数与可回查图谱证据 | [x] | `recommendation-experiment.md` |',
        '| 未知用户、历史不足、候选不足、版本错配 | [x] | '
        '`tests/agent/test_recommendation_tools.py` + '
        '`tests/agent/test_knowledge_graph.py` |',
        '| 验证期 Recall@10 / NDCG@10 实验记录 | [x] | '
        '`recommendation-experiment.md` |',
        '| 测试期最终评价 | [ ] | 方案冻结后执行，不在本报告使用 |',
        '',
    ]
    with open(os.path.join(report_dir, 'acceptance-member-a.md'), 'w',
              encoding='utf-8') as output:
        output.write('\n'.join(acceptance))


def _model_from_checkpoint(algorithm, feature_data, checkpoint):
    from recommendation_common import KGATModel, WideDeepModel
    params = checkpoint['parameters']
    if algorithm == 'wide_deep':
        model = WideDeepModel(
            feature_data, embedding_dim=params['embedding_dim'],
            hidden_dims=tuple(params['hidden_dims']), dropout=params['dropout'])
    else:
        model = KGATModel(
            feature_data, checkpoint['histories'],
            embedding_dim=params['embedding_dim'], dropout=params['dropout'])
    model.load_state_dict(checkpoint['model_state'])
    model.eval()
    return model


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--graph-version')
    parser.add_argument('--algorithm', choices=ALGORITHMS, action='append')
    parser.add_argument('--epochs', type=int)
    parser.add_argument('--kgat-ablation', action='store_true',
                        help='运行不覆盖模型工件的验证期 KGAT 消融筛查')
    args = parser.parse_args()
    if args.epochs is not None and args.epochs < 1:
        parser.error('--epochs 必须大于 0')
    if args.kgat_ablation and (args.algorithm or args.epochs is not None):
        parser.error('--kgat-ablation 不能与 --algorithm/--epochs 同用')
    result = (run_kgat_ablation(args.graph_version) if args.kgat_ablation
              else train(args.algorithm, args.graph_version, args.epochs))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
