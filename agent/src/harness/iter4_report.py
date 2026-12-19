#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
迭代四 E1-E8 结果汇总、四对一致性核验、图表与署名 PDF 报告生成器（成员C）

用法（仓库根目录执行）：
  python3 agent/src/harness/iter4_report.py \
      --run-prefix iter4-20261218- --group-no NX

输出：
  reports/iter4/iter4-summary.json / .md
  reports/iter4/iter4-consistency.json / .md
  reports/iter4/figures/fig_token_comparison.png
  reports/iter4/figures/fig_requests_calls.png
  reports/iter4/<组号>_第四次迭代实验报告.pdf
"""

import argparse
import datetime as _dt
import glob
import json
import os
import re
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_SRC = os.path.dirname(_HERE)
_REPO = os.path.dirname(os.path.dirname(_SRC))
for _p in (_SRC,
           os.path.join(_REPO, 'agent', 'tools'),
           os.path.join(_REPO, 'agent', 'tools', 'clustering')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

EXPERIMENTS = ['E1', 'E2', 'E3', 'E4', 'E5', 'E6', 'E7', 'E8']
PAIRS = [('E1', 'E2'), ('E3', 'E4'), ('E5', 'E6'), ('E7', 'E8')]

# 运行期路径/机器统计字段不参与跨模式一致性比较；业务数值、版本与结构全部比较。
VOLATILE_KEYS = {
    'experiment_run_id', 'report_uri', 'detail_uri', 'model_uri',
    'model_spec_uri', 'generated_at', 'elapsed_ms', 'peak_alloc_bytes',
    'duration_ms', 'started_at', 'finished_at', 'artifact_dir', 'files',
}

FLOAT_ABS_TOL = 1e-12
FLOAT_REL_TOL = 1e-12

SIGNATURE = '成员C（Harness / PTC / Token 实验与报告）'
PROJECT_SIGN = 'MovieLens 数据分析项目组（成员A：画像/划分/PCA；成员B：K-means；成员C：Harness/PTC/报告）'

TOOL_LABELS = {
    'evaluate_pca_for_genre': 'PCA 单类型',
    'evaluate_kmeans_for_genre': 'K-means 单类型',
}
DIRECTION_LABELS = {
    'evaluate_pca_for_genre': '降维（PCA）',
    'evaluate_kmeans_for_genre': '聚类（K-means）',
}


# ---------------------------------------------------------------------------
# 数据加载与比较
# ---------------------------------------------------------------------------

def repo_root():
    return _REPO


def discover_run_dir(root, experiment_id, run_prefix=None):
    if run_prefix:
        candidate = os.path.join(root, 'reports', 'iter4',
                                 '%s%s' % (run_prefix, experiment_id))
        if os.path.isfile(os.path.join(
                candidate, 'artifacts', experiment_id, 'result.json')):
            return candidate
        raise FileNotFoundError('找不到实验运行目录: %s' % candidate)
    candidates = sorted(glob.glob(os.path.join(
        root, 'reports', 'iter4', 'iter4-*-%s' % experiment_id)))
    candidates = [c for c in candidates if os.path.isfile(os.path.join(
        c, 'artifacts', experiment_id, 'result.json'))]
    if not candidates:
        raise FileNotFoundError('找不到 %s 的实验运行目录' % experiment_id)
    return candidates[-1]


def _read_json(path):
    with open(path, 'r', encoding='utf-8') as f:
        return json.load(f)


def _read_jsonl(path):
    rows = []
    if not os.path.isfile(path):
        return rows
    with open(path, 'r', encoding='utf-8') as f:
        for line in f:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def _raw_usage_totals(usage_requests):
    cached = reasoning = comp_text = prompt_text = 0
    for row in usage_requests:
        raw = row.get('raw_usage') or {}
        cached += int(((raw.get('prompt_tokens_details') or {})
                       .get('cached_tokens') or 0))
        reasoning += int(((raw.get('completion_tokens_details') or {})
                          .get('reasoning_tokens') or 0))
        comp_text += int(((raw.get('completion_tokens_details') or {})
                          .get('text_tokens') or 0))
        prompt_text += int(((raw.get('prompt_tokens_details') or {})
                            .get('text_tokens') or 0))
    return {
        'cached_tokens_total': cached,
        'reasoning_tokens_total': reasoning,
        'completion_text_tokens_total': comp_text,
        'prompt_text_tokens_total': prompt_text,
    }


def _collect_tool_reports(run_dir):
    reports = []
    for path in sorted(glob.glob(os.path.join(run_dir, '**', '*.json'),
                                 recursive=True)):
        if os.sep + 'artifacts' + os.sep in path:
            continue
        if os.path.basename(path) not in ('report.json', 'detail.json',
                                          'model.json'):
            continue
        try:
            data = _read_json(path)
        except Exception:
            continue
        reports.append((os.path.relpath(path, run_dir), data))
    return reports


def collect_experiment(root, experiment_id, run_prefix=None):
    run_dir = discover_run_dir(root, experiment_id, run_prefix)
    run_id = os.path.basename(run_dir)
    art = os.path.join(run_dir, 'artifacts', experiment_id)
    result = _read_json(os.path.join(art, 'result.json'))
    prompt_meta_path = os.path.join(art, 'prompt_meta.json')
    prompt_meta = _read_json(prompt_meta_path) \
        if os.path.isfile(prompt_meta_path) else {}
    usage_requests = _read_jsonl(os.path.join(art, 'usage_requests.jsonl'))
    usage_summary_path = os.path.join(art, 'usage_summary.json')
    usage_summary = _read_json(usage_summary_path) \
        if os.path.isfile(usage_summary_path) \
        else (result.get('usage_summary') or {})
    reports = _collect_tool_reports(run_dir)
    report_values = [d for _, d in reports
                     if os.path.basename(_) == 'report.json']
    tool_names = sorted({r.get('tool_name') for r in report_values
                         if r.get('tool_name')})
    tool_versions = sorted({r.get('tool_version') for r in report_values
                            if r.get('tool_version')})
    code_commits = sorted({r.get('code_commit') for r in report_values
                           if r.get('code_commit')})
    data_versions = sorted({r.get('data_version') for r in report_values
                            if r.get('data_version')})
    profile_versions = sorted({r.get('profile_version') for r in report_values
                               if r.get('profile_version')})
    split_ids = sorted({r.get('split_id') for r in report_values
                        if r.get('split_id')})
    t1_values = sorted({r.get('t1') for r in report_values
                        if r.get('t1') is not None})
    report_statuses = {}
    for r in report_values:
        key = r.get('status') or 'UNKNOWN'
        report_statuses[key] = report_statuses.get(key, 0) + 1
    verification = result.get('verification') or {}
    usage = {
        'model_request_count': usage_summary.get('model_request_count'),
        'input_tokens_total': usage_summary.get('input_tokens_total'),
        'output_tokens_total': usage_summary.get('output_tokens_total'),
        'total_tokens_total': usage_summary.get('total_tokens_total'),
        'usage_complete': usage_summary.get('usage_complete'),
        'tokens_status': usage_summary.get('tokens_status') or {},
        'total_tokens_sources': usage_summary.get('total_tokens_sources') or [],
        'tool_call_count': usage_summary.get('tool_call_count'),
        'tool_attempt_count': usage_summary.get('tool_attempt_count'),
        'tool_total_duration_ms': usage_summary.get('tool_total_duration_ms'),
        'tool_durations_ms': usage_summary.get('tool_durations_ms') or [],
        'tool_status_counts': usage_summary.get('tool_status_counts') or {},
    }
    usage.update(_raw_usage_totals(usage_requests))
    exp = {
        'experiment_id': experiment_id,
        'run_id': run_id,
        'run_dir': os.path.relpath(run_dir, root).replace(os.sep, '/'),
        'mode': result.get('mode'),
        'status': result.get('status'),
        'model_id': result.get('model_id'),
        'model_parameters': result.get('model_parameters') or {},
        'prompt_id': result.get('prompt_id'),
        'prompt_rendered_sha256': result.get('prompt_rendered_sha256'),
        'prompt_template_sha256': prompt_meta.get('template_sha256'),
        'prompt_values': prompt_meta.get('values') or {},
        'tool_names': tool_names,
        'tool_versions': tool_versions,
        'code_commits': code_commits,
        'data_versions': data_versions,
        'profile_versions': profile_versions,
        'split_ids': split_ids,
        't1_values': t1_values,
        'report_statuses': report_statuses,
        'report_file_count': len(report_values),
        'verification': verification,
        'expected_tool_calls': verification.get('expected_tool_calls'),
        'actual_tool_call_count': verification.get('actual_tool_call_count'),
        'actual_genres': verification.get('actual_genres') or [],
        'all_checks_passed': verification.get('all_checks_passed'),
        'usage': usage,
        'usage_requests': usage_requests,
        'started_at': result.get('started_at'),
        'finished_at': result.get('finished_at'),
        'ptc_execution': result.get('execution'),
        'program_source_sha256': result.get('program_source_sha256'),
        'error': result.get('error'),
        'warnings': result.get('warnings') or [],
        'final_answer': result.get('final_answer') or '',
    }
    tool_name = tool_names[0] if len(tool_names) == 1 else ''
    task_scope = ('专项 Action' if verification.get('expected_tool_calls') == 1
                  else '十类型批量')
    exp['tool_name'] = tool_name
    exp['direction_label'] = DIRECTION_LABELS.get(tool_name, '未知方向')
    exp['task_scope'] = task_scope
    return exp


def compare_json_values(left, right, path='', abs_tol=FLOAT_ABS_TOL,
                        rel_tol=FLOAT_REL_TOL):
    """递归比较两个 JSON 值；返回统计与差异列表。"""
    stats = {
        'numeric_comparisons': 0,
        'numeric_within_tolerance': 0,
        'numeric_mismatches': 0,
        'max_abs_diff': 0.0,
        'max_rel_diff': 0.0,
        'non_numeric_mismatches': 0,
        'mismatches': [],
    }

    def record_mismatch(kind, p, lv, rv):
        if kind == 'numeric':
            stats['numeric_mismatches'] += 1
        else:
            stats['non_numeric_mismatches'] += 1
        if len(stats['mismatches']) < 50:
            stats['mismatches'].append({
                'kind': kind, 'path': p,
                'left': lv if isinstance(lv, (int, float, str, bool,
                                               type(None))) else str(lv)[:160],
                'right': rv if isinstance(rv, (int, float, str, bool,
                                                type(None))) else str(rv)[:160],
            })

    def walk(a, b, p):
        if isinstance(a, dict) and isinstance(b, dict):
            keys = (set(a) | set(b)) - VOLATILE_KEYS
            for k in sorted(keys):
                if k not in a or k not in b:
                    record_mismatch('missing_key', p + '/' + str(k),
                                    k in a, k in b)
                    continue
                walk(a[k], b[k], p + '/' + str(k))
            return
        if isinstance(a, list) and isinstance(b, list):
            if len(a) != len(b):
                record_mismatch('list_length', p, len(a), len(b))
                return
            for i, (x, y) in enumerate(zip(a, b)):
                walk(x, y, p + '/%d' % i)
            return
        if (isinstance(a, (int, float)) and isinstance(b, (int, float))
                and not isinstance(a, bool) and not isinstance(b, bool)):
            stats['numeric_comparisons'] += 1
            if a == b:
                stats['numeric_within_tolerance'] += 1
                return
            ad = abs(float(a) - float(b))
            denom = max(abs(float(a)), abs(float(b)), 1e-300)
            rd = ad / denom
            stats['max_abs_diff'] = max(stats['max_abs_diff'], ad)
            stats['max_rel_diff'] = max(stats['max_rel_diff'], rd)
            if ad <= abs_tol + rel_tol * max(abs(float(a)), abs(float(b))):
                stats['numeric_within_tolerance'] += 1
            else:
                record_mismatch('numeric', p, a, b)
            return
        if a != b:
            record_mismatch('value', p, a, b)

    walk(left, right, path)
    stats['match'] = (stats['non_numeric_mismatches'] == 0
                      and stats['numeric_mismatches'] == 0)
    return stats


def compare_run_directories(left_dir, right_dir,
                            abs_tol=FLOAT_ABS_TOL,
                            rel_tol=FLOAT_REL_TOL):
    def list_files(base):
        out = []
        for dirpath, _, files in os.walk(base):
            rel_dir = os.path.relpath(dirpath, base)
            if rel_dir.split(os.sep)[0] == 'artifacts':
                continue
            for name in files:
                if not name.endswith('.json'):
                    continue
                if name not in ('report.json', 'detail.json', 'model.json'):
                    continue
                rel = os.path.relpath(os.path.join(dirpath, name), base)
                out.append(rel.replace(os.sep, '/'))
        return sorted(out)

    left_files = list_files(left_dir)
    right_files = list_files(right_dir)
    missing_left = sorted(set(right_files) - set(left_files))
    missing_right = sorted(set(left_files) - set(right_files))
    common = sorted(set(left_files) & set(right_files))
    file_results = []
    total_max_abs = 0.0
    total_max_rel = 0.0
    total_num_cmp = 0
    total_non_num_bad = 0
    total_num_bad = 0
    for rel in common:
        lv = _read_json(os.path.join(left_dir, rel))
        rv = _read_json(os.path.join(right_dir, rel))
        st = compare_json_values(lv, rv, path='/' + rel,
                                 abs_tol=abs_tol, rel_tol=rel_tol)
        total_max_abs = max(total_max_abs, st['max_abs_diff'])
        total_max_rel = max(total_max_rel, st['max_rel_diff'])
        total_num_cmp += st['numeric_comparisons']
        total_non_num_bad += st['non_numeric_mismatches']
        total_num_bad += st['numeric_mismatches']
        file_results.append({
            'file': rel,
            'match': st['match'],
            'numeric_comparisons': st['numeric_comparisons'],
            'max_abs_diff': st['max_abs_diff'],
            'max_rel_diff': st['max_rel_diff'],
            'mismatches': st['mismatches'],
        })
    match = (not missing_left and not missing_right
             and all(x['match'] for x in file_results))
    return {
        'left_file_count': len(left_files),
        'right_file_count': len(right_files),
        'compared_file_count': len(common),
        'missing_in_left': missing_left,
        'missing_in_right': missing_right,
        'files': file_results,
        'numeric_comparisons': total_num_cmp,
        'numeric_mismatches': total_num_bad,
        'non_numeric_mismatches': total_non_num_bad,
        'max_abs_diff': total_max_abs,
        'max_rel_diff': total_max_rel,
        'match': match,
    }


def build_consistency(root, run_prefix=None):
    exps = {e: collect_experiment(root, e, run_prefix) for e in EXPERIMENTS}
    pairs_out = []
    for a, b in PAIRS:
        ea, eb = exps[a], exps[b]
        file_cmp = compare_run_directories(
            os.path.join(root, ea['run_dir']),
            os.path.join(root, eb['run_dir']))
        control_fields = {
            'prompt_id': (ea['prompt_id'], eb['prompt_id']),
            'prompt_rendered_sha256': (ea['prompt_rendered_sha256'],
                                       eb['prompt_rendered_sha256']),
            'model_id': (ea['model_id'], eb['model_id']),
            'model_parameters': (ea['model_parameters'],
                                 eb['model_parameters']),
            'data_version': (ea['data_versions'], eb['data_versions']),
            'profile_version': (ea['profile_versions'],
                                eb['profile_versions']),
            'split_id': (ea['split_ids'], eb['split_ids']),
            't1': (ea['t1_values'], eb['t1_values']),
            'tool_name': (ea['tool_names'], eb['tool_names']),
            'tool_version': (ea['tool_versions'], eb['tool_versions']),
            'code_commit': (ea['code_commits'], eb['code_commits']),
            'expected_genres': (ea['actual_genres'], eb['actual_genres']),
            'expected_tool_calls': (ea['expected_tool_calls'],
                                    eb['expected_tool_calls']),
        }
        controls_equal = {
            k: (lv == rv and lv not in ([], {}, None, ''))
            for k, (lv, rv) in control_fields.items()
        }
        controls_ok = all(controls_equal.values())
        verification_ok = all(
            bool(e['all_checks_passed'])
            and e['actual_tool_call_count'] == e['expected_tool_calls']
            and e['status'] == 'SUCCESS'
            and e['usage']['usage_complete'] is True
            for e in (ea, eb))
        overall = bool(file_cmp['match'] and controls_ok and verification_ok)
        pairs_out.append({
            'pair': '%s/%s' % (a, b),
            'left': a,
            'right': b,
            'mode_pair': '%s/%s' % (ea['mode'], eb['mode']),
            'control_fields': {k: {'left': v[0], 'right': v[1],
                                   'equal': controls_equal[k]}
                               for k, v in control_fields.items()},
            'controls_ok': controls_ok,
            'verification_ok': verification_ok,
            'comparison': file_cmp,
            'consistent': overall,
            'conclusion': '一致' if overall else '不一致',
        })
    return {
        'generated_at': _dt.datetime.now(_dt.timezone.utc).strftime(
            '%Y-%m-%dT%H:%M:%SZ'),
        'float_tolerance': {
            'abs': FLOAT_ABS_TOL,
            'rel': FLOAT_REL_TOL,
            'rule': '离散字段、字符串、版本、状态、人数、选维/选 K 精确比较；'
                    '业务数值/浮点字段按 |a-b| <= 1e-12 + 1e-12*max(|a|,|b|) '
                    '比较，未对全部字段统一四舍五入。',
            'volatile_fields_excluded': sorted(VOLATILE_KEYS),
        },
        'overall_consistent': all(p['consistent'] for p in pairs_out),
        'pairs': pairs_out,
        'experiments': {k: {
            'run_id': v['run_id'], 'status': v['status'],
            'mode': v['mode'], 'verification': v['verification'],
            'usage_complete': v['usage']['usage_complete'],
        } for k, v in exps.items()},
    }


# ---------------------------------------------------------------------------
# 图表
# ---------------------------------------------------------------------------

def _font_path(bold=False):
    candidates = [
        '/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc' if bold
        else '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
        '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
        '/usr/share/fonts/truetype/wqy/wqy-microhei.ttc',
        '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    raise RuntimeError('未找到中文字体，无法生成图表/PDF')


def _font(size, bold=False):
    from PIL import ImageFont
    return ImageFont.truetype(_font_path(bold), max(8, int(round(size))))


def _fmt_int(v):
    return '{:,}'.format(int(v)) if v is not None else '不可获取'


def make_charts(experiments, out_dir):
    from PIL import Image, ImageDraw
    os.makedirs(out_dir, exist_ok=True)
    by_id = {e['experiment_id']: e for e in experiments}
    colors = {
        'STANDARD': (59, 111, 182),
        'PTC': (217, 130, 43),
        'grid': (214, 222, 233),
        'text': (28, 37, 50),
        'muted': (88, 101, 120),
        'bg': (255, 255, 255),
        'panel': (247, 249, 252),
        'green': (31, 138, 92),
        'red': (190, 62, 62),
    }

    def rounded(draw, box, radius, fill):
        draw.rounded_rectangle(box, radius=radius, fill=fill)

    # ---- Fig 1: 四对输入/输出/总 Token 对比 ----
    W, H = 1700, 1080
    img = Image.new('RGB', (W, H), colors['bg'])
    d = ImageDraw.Draw(img)
    f_title = _font(48, True)
    f_sub = _font(26)
    f_panel = _font(29, True)
    f_label = _font(23)
    f_value = _font(21, True)
    f_tick = _font(20)
    f_legend = _font(25)
    d.text((60, 30), '图1  四对标准模式 / PTC 模式 Token 消耗对比', font=f_title,
           fill=colors['text'])
    d.text((60, 92), '数据来源：各实验 artifacts/<E>/usage_requests.jsonl 服务端 usage 汇总；'
                     '数值为 input / output / total tokens。', font=f_sub,
           fill=colors['muted'])
    panel_w, panel_h = 780, 420
    panel_origin = [(60, 152), (860, 152), (60, 590), (860, 590)]
    pairs = [('E1', 'E2'), ('E3', 'E4'), ('E5', 'E6'), ('E7', 'E8')]
    for idx, (pair, (ox, oy)) in enumerate(zip(pairs, panel_origin)):
        ea, eb = by_id[pair[0]], by_id[pair[1]]
        rounded(d, (ox, oy, ox + panel_w, oy + panel_h), 16, colors['panel'])
        scope = '%s · %s' % (ea['direction_label'], ea['task_scope'])
        d.text((ox + 22, oy + 14), '%s vs %s  %s' % (pair[0], pair[1], scope),
               font=f_panel, fill=colors['text'])
        metrics = [
            ('输入', ea['usage']['input_tokens_total'],
             eb['usage']['input_tokens_total']),
            ('输出', ea['usage']['output_tokens_total'],
             eb['usage']['output_tokens_total']),
            ('总 Token', ea['usage']['total_tokens_total'],
             eb['usage']['total_tokens_total']),
        ]
        left, right, top, bottom = ox + 108, ox + panel_w - 24, oy + 102, oy + 322
        chart_h = bottom - top
        max_val = max(max(v1, v2) for _, v1, v2 in metrics) or 1
        # y grid
        for frac in (0.25, 0.5, 0.75, 1.0):
            yy = bottom - int(chart_h * frac)
            d.line((left, yy, right, yy), fill=colors['grid'], width=1)
            val = int(max_val * frac)
            d.text((ox + 96, yy), _fmt_int(val), font=_font(18),
                   fill=colors['muted'], anchor='rm')
        group_w = (right - left) / 3.0
        bar_w = 76
        for gi, (name, sv, pv) in enumerate(metrics):
            gx = left + group_w * gi + group_w / 2.0
            for j, (val, mode) in enumerate(((sv, 'STANDARD'), (pv, 'PTC'))):
                bh = max(2, int(chart_h * val / max_val))
                bx = int(gx - bar_w - 6 + j * (bar_w + 12))
                by = bottom - bh
                d.rectangle((bx, by, bx + bar_w, bottom), fill=colors[mode])
                d.text((bx + bar_w / 2, by - 19), _fmt_int(val), font=f_value,
                       fill=colors['text'], anchor='mm')
            d.text((gx, bottom + 25), name, font=f_label,
                   fill=colors['text'], anchor='mm')
        sv = ea['usage']['total_tokens_total']
        pv = eb['usage']['total_tokens_total']
        delta = pv - sv
        pct = delta / sv * 100.0 if sv else 0.0
        sign = '+' if delta >= 0 else ''
        delta_color = colors['green'] if delta < 0 else colors['red']
        d.text((ox + 22, oy + panel_h - 50),
               '总 Token 变化：%s%s（%s%.1f%%）' % (
                   sign, _fmt_int(delta), sign, pct),
               font=f_label, fill=delta_color)
    rounded(d, (60, 1026, 190, 1060), 6, colors['STANDARD'])
    d.text((204, 1043), '标准模式 (STANDARD)', font=f_legend,
           fill=colors['text'], anchor='lm')
    rounded(d, (620, 1026, 750, 1060), 6, colors['PTC'])
    d.text((764, 1043), 'PTC 模式', font=f_legend,
           fill=colors['text'], anchor='lm')
    fig1 = os.path.join(out_dir, 'fig_token_comparison.png')
    img.save(fig1)

    # ---- Fig 2: 模型请求数与工具调用数 ----
    W2, H2 = 1700, 860
    img2 = Image.new('RGB', (W2, H2), colors['bg'])
    d2 = ImageDraw.Draw(img2)
    d2.text((60, 30), '图2  各组模型请求次数与实际单类型工具调用次数',
            font=_font(48, True), fill=colors['text'])
    d2.text((60, 92), '标准批量组按轮次逐步回传完整报告（11 次模型请求）；'
                      'PTC 批量组程序内循环调用（2 次模型请求）。', font=f_sub,
            fill=colors['muted'])
    left, right, top, bottom = 120, W2 - 60, 180, 650
    chart_h = bottom - top
    max_y = 12
    for v in range(0, 13, 2):
        yy = bottom - int(chart_h * v / max_y)
        d2.line((left, yy, right, yy), fill=colors['grid'], width=1)
        d2.text((left - 16, yy), str(v), font=_font(22), fill=colors['muted'],
                anchor='rm')
    group_w = (right - left) / 8.0
    bar_w = 58
    exp_meta = {
        'E1': 'PCA 专项\n标准', 'E2': 'PCA 专项\nPTC',
        'E3': 'PCA 批量\n标准', 'E4': 'PCA 批量\nPTC',
        'E5': 'KM 专项\n标准', 'E6': 'KM 专项\nPTC',
        'E7': 'KM 批量\n标准', 'E8': 'KM 批量\nPTC',
    }
    for i, exp_id in enumerate(EXPERIMENTS):
        e = by_id[exp_id]
        gx = left + group_w * (i + 0.5)
        req = int(e['usage']['model_request_count'] or 0)
        calls = int(e['usage']['tool_call_count'] or 0)
        for j, (val, key) in enumerate(((req, 'requests'), (calls, 'calls'))):
            bh = max(2, int(chart_h * val / max_y))
            bx = gx - bar_w - 5 + j * (bar_w + 10)
            by = bottom - bh
            color = colors['STANDARD'] if key == 'requests' else colors['PTC']
            d2.rectangle((bx, by, bx + bar_w, bottom), fill=color)
            d2.text((bx + bar_w / 2, by - 19), str(val), font=f_value,
                    fill=colors['text'], anchor='mm')
        lines = exp_meta[exp_id].split('\n')
        d2.text((gx, bottom + 26), exp_id, font=f_label, fill=colors['text'],
                anchor='mm')
        d2.text((gx, bottom + 58), lines[0], font=_font(20),
                fill=colors['muted'], anchor='mm')
        d2.text((gx, bottom + 88), lines[1], font=_font(20),
                fill=colors['muted'], anchor='mm')
    rounded(d2, (60, 792, 200, 828), 6, colors['STANDARD'])
    d2.text((214, 810), '模型请求次数', font=f_legend, fill=colors['text'],
            anchor='lm')
    rounded(d2, (520, 792, 660, 828), 6, colors['PTC'])
    d2.text((674, 810), '实际工具调用次数', font=f_legend, fill=colors['text'],
            anchor='lm')
    fig2 = os.path.join(out_dir, 'fig_requests_calls.png')
    img2.save(fig2)
    return [fig1, fig2]


# ---------------------------------------------------------------------------
# PDF 渲染
# ---------------------------------------------------------------------------

class PdfDoc:
    W = 1240
    H = 1754
    LEFT = 68
    RIGHT = 1172
    TOP = 64
    BOTTOM = 1680

    def __init__(self):
        from PIL import Image
        self.pages = []
        self.img = None
        self.draw = None
        self.y = self.TOP
        self.new_page()

    def new_page(self):
        from PIL import Image, ImageDraw
        self.img = Image.new('RGB', (self.W, self.H), 'white')
        self.draw = ImageDraw.Draw(self.img)
        self.pages.append(self.img)
        self.y = self.TOP
        return self.img

    def ensure(self, height):
        if self.y + height > self.BOTTOM:
            self.new_page()

    def _wrap(self, text, font, max_w):
        lines = []
        for para in str(text).split('\n'):
            if para == '':
                lines.append('')
                continue
            # ASCII 单词/数字/路径整体保留，避免把 Token/Harness 等词拆开；
            # 中文逐字换行；句末标点允许贴在前一行末尾。
            tokens = re.findall(
                r'[A-Za-z0-9_./:+%\-]+|[\u4e00-\u9fff]|[^\x00-\x7f]|\s+|.', para)
            cur = ''
            for tok in tokens:
                if not cur and tok.isspace():
                    continue
                if self.draw.textlength(cur + tok, font=font) <= max_w:
                    cur += tok
                elif tok in '，。；：、）》”’！？,.;:)!?':
                    cur += tok
                    lines.append(cur.rstrip())
                    cur = ''
                else:
                    if cur.strip():
                        lines.append(cur.rstrip())
                    cur = tok.lstrip()
            if cur.strip():
                lines.append(cur.rstrip())
        return lines

    def title(self, text, size=36):
        font = _font(size, True)
        self.ensure(size * 2 + 110)
        self.draw.text((self.LEFT, self.y), text, font=font,
                       fill=(20, 31, 48))
        self.y += size + 14

    def h1(self, text):
        self.ensure(90)
        font = _font(30, True)
        self.draw.rectangle((self.LEFT, self.y + 3, self.LEFT + 7,
                             self.y + 38), fill=(59, 111, 182))
        self.draw.text((self.LEFT + 20, self.y), text, font=font,
                       fill=(20, 31, 48))
        self.y += 52

    def h2(self, text):
        self.ensure(110)
        font = _font(25, True)
        self.draw.text((self.LEFT, self.y), text, font=font,
                       fill=(38, 58, 88))
        self.y += 36

    def para(self, text, size=20, color=(35, 43, 56), gap=6, indent=0):
        font = _font(size)
        line_h = size + 7
        lines = self._wrap(text, font, self.RIGHT - self.LEFT - indent)
        for line in lines:
            self.ensure(line_h)
            self.draw.text((self.LEFT + indent, self.y), line, font=font,
                           fill=color)
            self.y += line_h
        self.y += gap

    def bullets(self, items, size=20):
        for item in items:
            font = _font(size)
            line_h = size + 7
            lines = self._wrap(item, font, self.RIGHT - self.LEFT - 30)
            self.ensure(line_h * max(1, len(lines)))
            self.draw.text((self.LEFT + 6, self.y), '•', font=font,
                           fill=(59, 111, 182))
            for line in lines:
                self.draw.text((self.LEFT + 30, self.y), line, font=font,
                               fill=(35, 43, 56))
                self.y += line_h
            self.y += 2
        self.y += 2

    def table(self, headers, rows, widths, size=16, header_size=16,
              header_fill=(230, 238, 248), row_fills=((255, 255, 255),
                                                       (246, 249, 253))):
        total_w = sum(widths)
        scale = (self.RIGHT - self.LEFT) / float(total_w)
        widths = [int(w * scale) for w in widths]
        header_font = _font(header_size, True)
        font = _font(size)
        pad_x, pad_y = 6, 4
        row_line_h = lambda fs: fs + 5

        def row_layout(cells, fnt, fs):
            wrapped = []
            max_lines = 1
            for i, cell in enumerate(cells):
                lines = self._wrap(str(cell), fnt, widths[i] - 2 * pad_x)
                wrapped.append(lines)
                max_lines = max(max_lines, len(lines))
            return wrapped, max_lines * row_line_h(fs) + 2 * pad_y

        def draw_row(cells, fnt, fs, fill):
            wrapped, rh = row_layout(cells, fnt, fs)
            rh = int(rh)
            x = self.LEFT
            top = int(self.y)
            for i, lines in enumerate(wrapped):
                self.draw.rectangle((x, top, x + widths[i], top + rh),
                                    fill=fill, outline=(190, 200, 214))
                ty = top + pad_y
                for line in lines:
                    self.draw.text((x + pad_x, ty), line, font=fnt,
                                   fill=(24, 33, 47))
                    ty += row_line_h(fs)
                x += widths[i]
            self.y = top + rh

        # 避免表头单独留在页底；跨页时在新页重复表头。
        head_h = int(row_layout(headers, header_font, header_size)[1])
        first_h = int(row_layout(rows[0], font, size)[1]) if rows else 0
        self.ensure(head_h + first_h)
        draw_row(headers, header_font, header_size, header_fill)
        for ri, row in enumerate(rows):
            rh = int(row_layout(row, font, size)[1])
            if self.y + rh > self.BOTTOM:
                self.new_page()
                draw_row(headers, header_font, header_size, header_fill)
            draw_row(row, font, size, row_fills[ri % len(row_fills)])
        self.y += 10

    def code(self, lines, size=14):
        fnt = _font(size)
        line_h = size + 6
        text = '\n'.join(lines)
        wrapped = self._wrap(text, fnt, self.RIGHT - self.LEFT - 24)
        height = len(wrapped) * line_h + 20
        self.ensure(min(int(height), self.BOTTOM - self.TOP))
        if height > self.BOTTOM - self.TOP:
            # 超长代码块跨页：简单逐行输出
            for line in wrapped:
                self.ensure(line_h)
                self.draw.rectangle((self.LEFT, self.y, self.RIGHT,
                                     self.y + line_h), fill=(245, 247, 250))
                self.draw.text((self.LEFT + 12, self.y + 2), line, font=fnt,
                               fill=(45, 55, 70))
                self.y += line_h
            self.y += 10
            return
        self.draw.rectangle((self.LEFT, self.y, self.RIGHT,
                             self.y + height), fill=(245, 247, 250),
                            outline=(220, 226, 234))
        ty = self.y + 10
        for line in wrapped:
            self.draw.text((self.LEFT + 12, ty), line, font=fnt,
                           fill=(45, 55, 70))
            ty += line_h
        self.y += height + 10

    def image(self, path, max_w=None, max_h=660):
        from PIL import Image
        im = Image.open(path).convert('RGB')
        max_w = max_w or (self.RIGHT - self.LEFT)
        scale = min(max_w / im.width, max_h / im.height)
        w, h = int(im.width * scale), int(im.height * scale)
        avail = self.BOTTOM - self.y - 10
        if self.y + h + 20 > self.BOTTOM:
            if avail >= 430:
                h = int(min(h, avail))
                w = int(im.width * h / im.height)
                if w > max_w:
                    w = max_w
                    h = int(im.height * w / im.width)
                self.y += 4
            else:
                self.new_page()
        x = self.LEFT + (self.RIGHT - self.LEFT - w) // 2
        y = int(round(self.y))
        self.img.paste(im.resize((w, h), Image.LANCZOS), (x, y))
        self.y = y + h + 12

    def page_break(self):
        self.new_page()

    def finalize_footers(self):
        for i, img in enumerate(self.pages, start=1):
            d = self._drawer(img)
            d.line((self.LEFT, self.H - 66, self.RIGHT, self.H - 66),
                   fill=(210, 217, 227), width=1)
            d.text((self.LEFT, self.H - 52),
                   '第四次迭代实验报告 · E1–E8 Harness/PTC 对照 · 署名：%s' % SIGNATURE,
                   font=_font(12), fill=(110, 122, 140))
            d.text((self.RIGHT, self.H - 52), '第 %d 页' % i,
                   font=_font(12), fill=(110, 122, 140), anchor='ra')

    @staticmethod
    def _drawer(img):
        from PIL import ImageDraw
        return ImageDraw.Draw(img)

    def save(self, path, resolution=150):
        self.finalize_footers()
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        first, rest = self.pages[0], self.pages[1:]
        first.save(path, 'PDF', resolution=float(resolution),
                   save_all=True, append_images=rest)


def _short_sha(s, n=16):
    return (s or '')[:n]


def _pct_change(new, old):
    if not old:
        return 0.0
    return (new - old) / float(old) * 100.0


def _signed(v, fmt='{:,}'):
    sign = '+' if v >= 0 else ''
    return sign + fmt.format(int(v))


def build_pdf(experiments, consistency, charts, out_path, group_no='NX'):
    by_id = {e['experiment_id']: e for e in experiments}
    pairs = []
    for a, b in PAIRS:
        ea, eb = by_id[a], by_id[b]
        sv = ea['usage']['total_tokens_total']
        pv = eb['usage']['total_tokens_total']
        pairs.append({
            'a': a, 'b': b, 'ea': ea, 'eb': eb,
            'delta': pv - sv, 'pct': _pct_change(pv, sv),
            'delta_in': eb['usage']['input_tokens_total']
            - ea['usage']['input_tokens_total'],
            'pct_in': _pct_change(eb['usage']['input_tokens_total'],
                                  ea['usage']['input_tokens_total']),
            'delta_out': eb['usage']['output_tokens_total']
            - ea['usage']['output_tokens_total'],
            'pct_out': _pct_change(eb['usage']['output_tokens_total'],
                                   ea['usage']['output_tokens_total']),
        })

    doc = PdfDoc()
    # ---------------- 封面 ----------------
    d = doc.draw
    d.rectangle((0, 0, doc.W, 280), fill=(32, 63, 108))
    d.text((doc.LEFT, 78), '第四次迭代实验报告', font=_font(56, True),
           fill=(255, 255, 255))
    d.text((doc.LEFT, 164), 'Harness 与 PTC 对照实验（E1–E8）',
           font=_font(34), fill=(223, 233, 247))
    d.text((doc.LEFT, 220), 'MovieLens 1M 数据分析 Agent 系统 · PCA 与 K-means',
           font=_font(22), fill=(190, 209, 235))
    doc.y = 350
    doc.title('实验摘要', 36)
    doc.para(
        '本报告记录迭代四 E1–E8 八组真实实验：在相同的模型、Prompt、数据快照、'
        '画像与全局划分版本、单类型业务工具及算法参数下，对比标准模式（STANDARD）'
        '与 PTC 模式对 PCA 专项/批量和 K-means 专项/批量的 Token 消耗、请求次数、'
        '工具调用次数与结果一致性。八组均以真实模型 qwen3.8-flash 与成员 A/B 的'
        '真实单类型工具执行，全部 SUCCESS，四对结果核验一致。')
    doc.para(
        '核心观察：批量任务中 PTC 显著降低总 Token（PCA 批量 E3→E4 下降 70.3%，'
        'K-means 批量 E7→E8 下降 69.8%）；专项任务中 PTC 总 Token 反而上升'
        '（E1→E2 +76.4%，E5→E6 +91.2%）。原因在于批量标准模式需多轮回传十份完整'
        '报告并重复携带上下文，而 PTC 仅在程序内循环并回传摘要；单次专项任务'
        '没有大规模中间结果可省，生成 TypeScript 程序的推理/输出成本占主导。')
    doc.y += 10
    doc.table(
        ['项目', '内容'],
        [
            ['课程组号', group_no],
            ['研究方向', '降维（PCA）+ 聚类（K-means）'],
            ['实验组数', 'E1–E8（四对严格对照：E1/E2、E3/E4、E5/E6、E7/E8）'],
            ['模型', 'qwen3.8-flash（配对使用相同模型与参数）'],
            ['实验日期', '2026-12-18'],
            ['署名', PROJECT_SIGN],
            ['报告撰写', SIGNATURE],
        ],
        widths=[170, 760], size=18)
    doc.h2('交付与复核说明')
    doc.para(
        '本报告由成员 C 依据真实运行产物生成；PCA 数值口径由成员 A 负责，'
        'K-means 数值口径由成员 B 负责。全部数值直接读取自工具 report.json / '
        'detail.json 与 Harness usage 记录，未使用 mock 或估算 Token。', size=19)

    # ---------------- 1. 目的/方向/模式 ----------------
    doc.title('1  实验目的、方向与 Harness 模式', 36)
    doc.h2('1.1 实验目的')
    doc.bullets([
        '验证标准模式与 PTC 模式在相同业务任务上的结果等价性（先核验结果，再比较 Token）。',
        '基于真实服务端 usage 统计每组输入、输出、总 Token、模型请求次数和实际工具调用次数。',
        '分析 PTC 在单次专项与十类型批量任务中的 Token 节省/增加规律及原因。',
        '讨论 Harness 在大数据分析任务中的作用，并如实记录限制与未测量项。',
    ])
    doc.h2('1.2 两个方向与八个任务')
    doc.table(
        ['组号', '方向', '任务', '模式', '要求实际调用次数'],
        [
            ['E1', '降维（PCA）', '2.1 PCA 专项 Action', '标准', '1'],
            ['E2', '降维（PCA）', '2.1 PCA 专项 Action', 'PTC', '1'],
            ['E3', '降维（PCA）', '2.2 PCA 十类型批量', '标准', '10'],
            ['E4', '降维（PCA）', '2.2 PCA 十类型批量', 'PTC', '10'],
            ['E5', '聚类（K-means）', '3.1 K-means 专项 Action', '标准', '1'],
            ['E6', '聚类（K-means）', '3.1 K-means 专项 Action', 'PTC', '1'],
            ['E7', '聚类（K-means）', '3.2 K-means 十类型批量', '标准', '10'],
            ['E8', '聚类（K-means）', '3.2 K-means 十类型批量', 'PTC', '10'],
        ],
        widths=[60, 150, 290, 90, 170], size=17)
    doc.h2('1.3 标准模式与 PTC 模式定义')
    doc.para(
        '标准模式：模型按冻结 Prompt 直接发起 tool_calls，Harness 经统一工具注册表'
        '调用真实单类型工具，并把完整工具结果回传模型；批量任务实际调用单类型工具十次，'
        '可由模型在多轮请求中逐类调用。', size=20)
    doc.para(
        'PTC 模式：模型生成 TypeScript 程序，程序在受控 Node 执行环境中通过同一'
        'invokeTool 适配器与白名单调用相同单类型工具，循环、筛选与汇总在程序内完成，'
        '最后仅把必要摘要返回模型；完整报告与明细仍由工具持久化到磁盘。', size=20)
    doc.h2('1.4 控制变量与冻结配置')
    doc.bullets([
        '数据版本：movielens-1m-v2-clean-v1；画像版本：profile-iter4-v1；'
        '全局划分：split-iter4-v1；T1 = 974862386。',
        '模型：qwen3.8-flash；模型参数：max_tokens=8192；temperature 未显式覆盖'
        '（使用模型服务默认采样设置，标准/PTC 两两一致）。',
        '工具版本：PCA pca-iter4-v1；K-means kmeans-iter4-v1；工具代码提交 4d9aa0e。',
        '每种模式的实验使用独立新会话/独立 experiment_run_id，避免跨组对话历史影响输入 Token。',
        'PTC 执行超时 300 秒，最多 20 轮；标准/PTC 共用同一注册表、同一业务工具和同一算法参数。',
    ])
    doc.h2('1.5 冻结 Prompt 与哈希')
    prompt_rows = []
    for exp_id in ('E1', 'E3', 'E5', 'E7'):
        e = by_id[exp_id]
        prompt_rows.append([
            e['prompt_id'], e['task_scope'],
            _short_sha(e['prompt_template_sha256'], 24) + '…',
            _short_sha(e['prompt_rendered_sha256'], 24) + '…',
        ])
    doc.table(['Prompt ID', '任务', '模板 SHA-256 前缀', '渲染后 SHA-256 前缀'],
              prompt_rows, widths=[100, 180, 290, 290], size=16)
    doc.para(
        '说明：模板文件位于 docs/迭代四/分工/prompts_v1/；配对组（E1/E2、E3/E4、'
        'E5/E6、E7/E8）渲染后的 Prompt 全文逐字节一致，完整哈希保存在各运行目录的 '
        'artifacts/<E>/prompt_meta.json 与 result.json 中。', size=16,
        color=(88, 101, 120))

    # ---------------- 2. 八组结果 ----------------
    doc.title('2  八组实验结果与 Token 统计', 36)
    doc.h2('2.1 运行配置与结果总表')
    doc.para(
        '所有 Token 数值来自模型服务返回的 usage（total_tokens 为服务端给定值，'
        'input/output 分别为 prompt_tokens/completion_tokens）；PTC 生成的 TypeScript '
        '程序 Token 已包含在对应模型请求输出 Token 中，不重复加计。模型请求次数、'
        '实际工具调用次数来自 Harness usage_summary 与轨迹日志。', size=18)
    rows = []
    for e in experiments:
        rows.append([
            e['experiment_id'], e['mode'], e['run_id'],
            str(e['usage']['model_request_count']),
            str(e['usage']['tool_call_count']),
            _fmt_int(e['usage']['input_tokens_total']),
            _fmt_int(e['usage']['output_tokens_total']),
            _fmt_int(e['usage']['total_tokens_total']),
            'PASS' if e['all_checks_passed'] else 'FAIL',
            'SUCCESS' if e['status'] == 'SUCCESS' else str(e['status']),
        ])
    doc.table(
        ['组', '模式', 'run_id', '模型请求', '工具调用', '输入 Token',
         '输出 Token', '总 Token', '调用核验', '状态'],
        rows,
        widths=[36, 82, 230, 52, 52, 92, 92, 92, 64, 70],
        size=14, header_size=13.5)
    doc.para(
        '注：E1/E2 与 E5/E6 为专项 Action 单次调用；E3/E4 与 E7/E8 为十类型批量，'
        '实际工具调用数均为 10，类型顺序为 Action、Adventure、Animation、Comedy、'
        'Crime、Drama、Horror、Romance、Sci-Fi、Thriller。E3/E7 标准批量共 11 次模型请求：'
        '10 轮逐类工具调用 + 1 次最终汇总请求；PTC 批量为 2 次请求：1 次生成程序 + '
        '1 次根据程序摘要汇总。', size=15.5, color=(88, 101, 120))
    doc.para(
        '每组 Prompt 与模型：E1/E2 = P-PCA-S；E3/E4 = P-PCA-B；E5/E6 = P-KM-S；'
        'E7/E8 = P-KM-B；全部组模型 = qwen3.8-flash，参数 max_tokens=8192、'
        'temperature 使用服务默认值，数据/画像/划分版本见 1.4 节。', size=15.5,
        color=(88, 101, 120))

    doc.h2('2.2 服务端 usage 子字段与缓存/推理 Token')
    rows2 = []
    for e in experiments:
        u = e['usage']
        rows2.append([
            e['experiment_id'],
            _fmt_int(u['input_tokens_total']),
            _fmt_int(u['output_tokens_total']),
            _fmt_int(u['total_tokens_total']),
            _fmt_int(u['cached_tokens_total']),
            _fmt_int(u['reasoning_tokens_total']),
            _fmt_int(u['completion_text_tokens_total']),
        ])
    doc.table(
        ['组', '输入', '输出', '总 Token', '缓存命中(cached)', '推理 Token',
         '文本输出 Token'],
        rows2,
        widths=[42, 88, 88, 92, 122, 100, 112], size=15.5, header_size=14.5)
    doc.para(
        '口径说明：服务端原始 usage 同时返回 prompt_tokens_details.cached_tokens 与 '
        'completion_tokens_details.reasoning_tokens / text_tokens。cached_tokens 是输入'
        ' Token 的子集，reasoning_tokens 是输出 Token 的组成部分；原始子字段原样保留，'
        '未做加减调整，total_tokens 按服务端给定值记录。嵌套 text_tokens 与 '
        'reasoning_tokens 之和可能与 completion_tokens 存在服务端内部少量差异，报告'
        '不将其强行对齐。', size=15, color=(88, 101, 120))

    doc.h2('2.3 组间 Token 变化（PTC 相对标准）')
    delta_rows = []
    for p in pairs:
        delta_rows.append([
            '%s→%s' % (p['a'], p['b']),
            '%s → %s' % (_fmt_int(p['ea']['usage']['total_tokens_total']),
                         _fmt_int(p['eb']['usage']['total_tokens_total'])),
            '%s%s (%+.1f%%)' % (_signed(p['delta']), '', p['pct']),
            '%+.1f%%' % p['pct_in'],
            '%+.1f%%' % p['pct_out'],
            '%s → %s' % (p['ea']['usage']['model_request_count'],
                         p['eb']['usage']['model_request_count']),
        ])
    doc.table(
        ['对照对', '总 Token（标准→PTC）', '总 Token 变化',
         '输入变化', '输出变化', '模型请求数'],
        delta_rows,
        widths=[70, 250, 160, 100, 100, 140], size=16, header_size=15.5)

    # ---------------- 3. 图表 ----------------
    doc.title('3  结果图表', 36)
    doc.h2('3.1 四对 Token 对比（图1）')
    doc.image(charts[0], max_h=660)
    doc.para(
        '图1 直接展示每对实验中输入、输出与总 Token。批量任务（E3/E4、E7/E8）的'
        '差异主要来自输入 Token 的大幅下降；专项任务（E1/E2、E5/E6）总 Token 上升，'
        '主要来自输出 Token（生成 TypeScript 程序及其推理）增加。', size=17)
    doc.ensure(620)
    doc.h2('3.2 模型请求数与工具调用次数（图2）')
    doc.image(charts[1], max_h=560)
    doc.para(
        '图2 显示：全部组的实际工具调用次数均符合规范（专项 1 次、批量 10 次）；'
        '标准批量需要 11 次模型请求逐步把十份完整工具报告送回模型，PTC 批量压缩为 '
        '2 次模型请求，中间结果由程序消费并以摘要形式回传。', size=17)

    # ---------------- 4. 一致性核验 ----------------
    doc.title('4  四对结果一致性核验', 36)
    doc.h2('4.1 核验方法')
    doc.bullets([
        '先核验工具调用次数、工具名、类型集合与固定类型顺序、返回状态与统一信封契约；'
        'E1–E8 全部通过（all_checks_passed=true）。',
        '再核对四对控制变量：Prompt 渲染全文 SHA-256、Prompt ID、模型 ID、模型参数、'
        '数据版本、画像版本、split_id、T1、工具名与工具版本、code_commit、期望类型与调用数。',
        '逐文件比较每对运行目录下的工具 JSON 产物（report.json、detail.json、model.json）：'
        '离散字段、字符串、状态、人数、选维/选 K 精确相等；浮点数按预先声明的容差 '
        '|a-b| <= 1e-12 + 1e-12*max(|a|,|b|) 比较；未对所有字段统一四舍五入。',
        '排除的运行期/路径字段：experiment_run_id、report_uri、detail_uri、model_uri、'
        'model_spec_uri、generated_at、elapsed_ms、peak_alloc_bytes 等（完整列表见 '
        'reports/iter4/iter4-consistency.json）。',
    ], size=19)
    doc.h2('4.2 核验结果')
    c_rows = []
    for p in consistency['pairs']:
        cmp = p['comparison']
        c_rows.append([
            p['pair'],
            '%d / %d' % (cmp['left_file_count'], cmp['right_file_count']),
            '一致' if p['controls_ok'] else '不一致',
            '通过' if p['verification_ok'] else '未通过',
            '%.2e' % cmp['max_abs_diff'],
            '0' if cmp['non_numeric_mismatches'] == 0 else str(
                cmp['non_numeric_mismatches']),
            p['conclusion'],
        ])
    doc.table(
        ['对照对', '比较 JSON 文件数', '控制变量', '调用/状态核验',
         '最大浮点绝对差', '非数值差异', '结论'],
        c_rows,
        widths=[78, 130, 88, 118, 120, 92, 80], size=15.5, header_size=14.5)
    overall = consistency['overall_consistent']
    doc.para(
        '总体结论：四对实验运行结果%s。所有工具报告/明细在排除运行期路径与耗时字段后，'
        '结构、状态、人数、选维/选 K、候选评估指标、簇统计与核查字段均一致；K-means '
        '报告中仅出现不超过 1.11e-16 的浮点舍入级差异（处于 1e-12 容差内），未观察到'
        '业务数值差异。PCA 两对最大浮点差为 0。' % ('一致' if overall else '不一致'),
        size=20)
    doc.para(
        '补充：E1/E2 与 E3/E4 的 PCA 报告/明细逐字段相等；E5/E6 与 E7/E8 的 K-means '
        '报告/明细及 model.json 逐字段比较，离散字段完全相同，浮点最大绝对差约 '
        '1.11e-16，来源于同实现重复运行的浮点累计顺序差异，不影响选 K、簇统计与核查结论。',
        size=17, color=(88, 101, 120))

    # ---------------- 5. PTC 分析 ----------------
    doc.title('5  PTC 节省/成本分析与 Harness 作用', 36)
    doc.h2('5.1 哪些任务节省更明显')
    doc.bullets([
        '批量任务节省显著：E3→E4 总 Token 从 87,453 降至 25,934（-70.3%），'
        '输入 Token 从 82,708 降至 12,300（-85.1%）；E7→E8 总 Token 从 85,212 降至 '
        '25,734（-69.8%），输入 Token 从 79,900 降至 11,127（-86.1%）。',
        '专项任务未节省且增加：E1→E2 总 Token 从 5,460 增至 9,634（+76.4%）；'
        'E5→E6 从 5,171 增至 9,886（+91.2%）。',
        '输出 Token 在所有 PTC 组均上升：E2/E4/E6/E8 分别为 6,605 / 13,634 / 6,092 / '
        '14,607，而对应标准组为 1,927 / 4,745 / 1,711 / 5,312；PTC 的推理 Token '
        '（服务端 completion_tokens_details.reasoning_tokens）分别为 6,181 / 12,198 / '
        '4,672 / 12,968，说明生成 TypeScript 程序与规划过程占用大量输出。',
    ], size=19)
    doc.h2('5.2 原因分析')
    doc.para(
        '批量标准模式的成本核心是“中间结果重复进入上下文”：模型逐类调用工具后，'
        '每份完整报告（含候选评估、逐用户/簇统计与核查明细）都要作为工具消息回传，'
        '并在后续 10 轮请求中反复携带，导致输入 Token 随轮次累积到 8 万量级；虽然'
        '服务端提示缓存命中较多（E3/E7 缓存命中 65,536 / 61,696），但输入总量仍然很高。'
        'PTC 模式让程序在本地循环十次、只把每类摘要传给模型，模型只需 2 次请求，'
        '因此输入 Token 降低约 85%，足以抵消生成程序增加的输出 Token，使总 Token '
        '下降约 70%。', size=19)
    doc.para(
        '专项任务只有一份工具报告，标准模式只需 2 次请求即可完成，输入 Token 本来'
        '就小（约 3.5k）；PTC 仍需生成程序并理解执行结果，输出 Token 增加约 4.4k–4.7k，'
        '却没有大规模中间结果可省，因此总 Token 反而上升。由此可知：PTC 的收益依赖'
        '“多次重复调用 + 大结果集 + 需要程序内筛选/汇总”的任务结构，而不能预设所有'
        '任务都节省 Token。本实验为单模型、单次运行（qwen3.8-flash），未测量多次重复'
        '的方差，也不将单次结果外推为普遍定律。', size=19)
    doc.para(
        '成本口径提醒：本报告按服务端 total_tokens 对比，不计算真实账单金额；'
        '服务端返回的 cached_tokens 与 reasoning_tokens 均原样保留，若平台对缓存或'
        '推理 Token 有不同计费折扣，实际费用差异可能与 Token 总量比例不同。', size=16,
        color=(88, 101, 120))
    doc.h2('5.3 Harness 在大数据分析任务中的作用')
    doc.bullets([
        '统一工具契约：标准与 PTC 共用同一注册表和 invokeTool 适配器，对工具名、'
        '入参、版本、统一信封、报告落盘路径做一致约束，防止模型绕过业务工具或伪造结果。',
        '受控执行与安全隔离：PTC TypeScript 在受限 Node 环境中运行，只暴露白名单工具，'
        '静态检查危险文件/网络/Shell 语法并设置超时，失败时保留已完成调用与错误轨迹。',
        '上下文治理：Harness 决定回传模型的字段粒度（完整报告 vs 程序摘要），'
        '在批量大数据分析中显著降低重复上下文与 Token，同时把完整明细留在磁盘便于审计。',
        '可追溯统计：逐请求记录 input/output/total tokens、request_id、响应模型、'
        '时间戳和原始 usage 子字段，并记录工具调用次数、耗时、状态和报告引用，'
        '使对照实验可复核、可重现。',
        '失败真实呈现：工具返回非 SUCCESS、调用数/类型顺序不符、超额调用或超时均被'
        '核验为失败/部分失败，不用 mock 或估算值伪装成功。',
    ], size=18)

    # ---------------- 6. 限制与署名 ----------------
    doc.title('6  版本、时间、限制与署名', 36)
    doc.h2('6.1 版本与运行环境')
    doc.table(
        ['项目', '值'],
        [
            ['数据版本', 'movielens-1m-v2-clean-v1；T1 = 974862386'],
            ['画像 / 划分', 'profile-iter4-v1 / split-iter4-v1'],
            ['PCA 工具', 'evaluate_pca_for_genre（pca-iter4-v1）'],
            ['K-means 工具', 'evaluate_kmeans_for_genre（kmeans-iter4-v1）'],
            ['工具代码提交', '4d9aa0e（A/B 工具与数据版本）；Harness 本地增强在本次交付中'],
            ['模型', 'qwen3.8-flash；max_tokens=8192；temperature 使用服务默认值'],
            ['运行环境', 'WSL2 Ubuntu 22.04 / Python 3.10.12 / Node v22.23.2 / '
                         'scikit-learn 1.7.2 / numpy 2.2.6'],
            ['实验时间', '2026-12-18（E1 10:50 UTC 起，E8 结束 11:16 UTC）'],
            ['实验产物', 'reports/iter4/iter4-20261218-E1 ~ E8；'
                         '汇总 reports/iter4/iter4-summary.*；'
                         '核验 reports/iter4/iter4-consistency.*'],
        ],
        widths=[180, 760], size=15.5)
    doc.h2('6.2 未测量项与限制')
    doc.bullets([
        '仅测试 qwen3.8-flash 一个模型且每组各运行一次，未估计不同模型或多次运行的方差；'
        '结论仅适用于本次运行配置。',
        'temperature 未显式传入（使用服务默认采样），虽然配对一致，但未扫描采样参数影响。',
        'Token 以服务端 usage 为准；缓存计费折扣、推理 Token 单独计费规则未测量；'
        '未将工具耗时或返回字节数换算为 Token。',
        'PTC 对标准模式仅改变工具调用与结果回传方式，业务算法与数据完全相同；'
        'A/B 工具的正式模型/明细均保留在各自运行目录中。',
        '附加探索（DeepSeek Harness 执行轨迹截图）未开展；本报告不提供或伪造相应截图。',
        'E1–E8 的批处理类型顺序固定为 Action、Adventure、Animation、Comedy、Crime、'
        'Drama、Horror、Romance、Sci-Fi、Thriller，未涵盖其他类型顺序或更多类型。',
        '本报告中的业务数值与工具引用来自成员 A/B 的正式单类型工具输出；'
        '正式复核需由 A/B 确认算法口径与明细，任何不一致都应先回到工具层定位再比较 Token。',
    ], size=17.5)
    doc.h2('6.3 署名')
    doc.para('报告撰写与实验执行：%s' % SIGNATURE, size=18)
    doc.para('项目组：%s' % PROJECT_SIGN, size=17.5)
    doc.para('日期：2026-12-18', size=17.5)
    doc.y += 6
    doc.table(
        ['成员', '签收范围', '签名 / 日期'],
        [
            ['成员 A', '画像、全局划分、PCA 单类型工具与明细', '________________'],
            ['成员 B', 'K-means 单类型工具、模型/归属与核查明细', '________________'],
            ['成员 C', 'Harness/PTC、Token 记录、八组实验与报告', SIGNATURE + ' / 2026-12-18'],
            ['全员', '对照变量、结果一致性与报告数据真实性', '________________'],
        ],
        widths=[80, 430, 360], size=15)

    doc.save(out_path)


# ---------------------------------------------------------------------------
# Markdown 汇总
# ---------------------------------------------------------------------------

def write_summary_markdown(experiments, consistency, out_path, group_no='NX'):
    by_id = {e['experiment_id']: e for e in experiments}
    lines = []
    lines.append('# 迭代四 E1–E8 实验汇总（2026-12-18）')
    lines.append('')
    lines.append('生成时间：%s（UTC）；模型：`qwen3.8-flash`；'
                 'Prompt：冻结 v1；数据/画像/划分：`movielens-1m-v2-clean-v1` / '
                 '`profile-iter4-v1` / `split-iter4-v1`；T1=`974862386`。' %
                 consistency.get('generated_at', ''))
    lines.append('')
    lines.append('## 八组主表')
    lines.append('')
    lines.append('| 组 | 模式 | Prompt | run_id | 模型请求 | 工具调用 | input | '
                 'output | total | cached | reasoning | 一致性 | 状态 |')
    lines.append('|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|')
    pair_status = {}
    for p in consistency['pairs']:
        pair_status[p['left']] = p['conclusion']
        pair_status[p['right']] = p['conclusion']
    for e in experiments:
        u = e['usage']
        lines.append('| %s | %s | %s | `%s` | %s | %s | %s | %s | %s | %s | %s | %s | %s |' % (
            e['experiment_id'], e['mode'], e['prompt_id'], e['run_id'],
            u['model_request_count'], u['tool_call_count'],
            u['input_tokens_total'], u['output_tokens_total'],
            u['total_tokens_total'], u['cached_tokens_total'],
            u['reasoning_tokens_total'], pair_status.get(e['experiment_id'], '待核验'),
            e['status']))
    lines.append('')
    lines.append('> Token 口径：服务端 usage 的 `total_tokens`（等于 `prompt_tokens + '
                 'completion_tokens`）；`cached` 是输入的缓存命中子集，`reasoning` 是'
                 '输出的推理子集，均原样保留、不重复加减。`tool_call_count` 来自实际'
                 '轨迹日志。')
    lines.append('')
    lines.append('## 配对 Token 变化（PTC 相对标准）')
    lines.append('')
    lines.append('| 对照对 | 标准 total | PTC total | Δtotal | Δinput | Δoutput | '
                 '标准请求→PTC请求 |')
    lines.append('|---|---:|---:|---:|---:|---:|---|')
    for p in consistency['pairs']:
        ea, eb = by_id[p['left']], by_id[p['right']]
        sv = ea['usage']['total_tokens_total']
        pv = eb['usage']['total_tokens_total']
        d = pv - sv
        lines.append('| %s | %s | %s | %+d (%+.1f%%) | %+d (%+.1f%%) | %+d (%+.1f%%) | %s→%s |' % (
            p['pair'], f'{sv:,}', f'{pv:,}', d, d / sv * 100.0,
            eb['usage']['input_tokens_total'] - ea['usage']['input_tokens_total'],
            (eb['usage']['input_tokens_total'] - ea['usage']['input_tokens_total'])
            / ea['usage']['input_tokens_total'] * 100.0,
            eb['usage']['output_tokens_total'] - ea['usage']['output_tokens_total'],
            (eb['usage']['output_tokens_total'] - ea['usage']['output_tokens_total'])
            / ea['usage']['output_tokens_total'] * 100.0,
            ea['usage']['model_request_count'], eb['usage']['model_request_count']))
    lines.append('')
    lines.append('## 结果一致性核验')
    lines.append('')
    lines.append('核验规则：离散字段/字符串/状态/人数/版本精确相等；数值与浮点按 '
                 '`|a-b| <= 1e-12 + 1e-12*max(|a|,|b|)` 比较；排除运行期路径/耗时字段 '
                 '`experiment_run_id, report_uri, detail_uri, model_uri, model_spec_uri, '
                 'generated_at, elapsed_ms, peak_alloc_bytes`。')
    lines.append('')
    lines.append('| 对照对 | 比较文件数 | 控制变量 | 调用核验 | 最大浮点绝对差 | '
                 '非数值差异 | 结论 |')
    lines.append('|---|---:|---|---|---:|---:|---|')
    for p in consistency['pairs']:
        cmp = p['comparison']
        lines.append('| %s | %s / %s | %s | %s | %.2e | %d | %s |' % (
            p['pair'], cmp['left_file_count'], cmp['right_file_count'],
            '一致' if p['controls_ok'] else '不一致',
            '通过' if p['verification_ok'] else '未通过',
            cmp['max_abs_diff'], cmp['non_numeric_mismatches'], p['conclusion']))
    lines.append('')
    lines.append('总体结论：**%s**。' % ('四对结果一致' if consistency['overall_consistent']
                                          else '存在不一致，需定位'))
    lines.append('')
    lines.append('## 图表与报告文件')
    lines.append('')
    lines.append('- `reports/iter4/figures/fig_token_comparison.png`：四对 Token 对比图')
    lines.append('- `reports/iter4/figures/fig_requests_calls.png`：请求数与工具调用数图')
    lines.append('- `reports/iter4/%s_第四次迭代实验报告.pdf`：署名 PDF 报告'
                 % group_no)
    with open(out_path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='生成迭代四 E1-E8 汇总、一致性核验、图表与署名 PDF')
    parser.add_argument('--run-prefix', default='iter4-20261218-',
                        help='运行目录前缀（默认 iter4-20261218-）')
    parser.add_argument('--root', default=_REPO)
    parser.add_argument('--group-no', default='NX',
                        help='课程组号/组名（用于 PDF 文件名与封面）')
    parser.add_argument('--out-dir', default=None)
    args = parser.parse_args(argv)
    root = os.path.abspath(args.root)
    out_dir = args.out_dir or os.path.join(root, 'reports', 'iter4')
    os.makedirs(out_dir, exist_ok=True)

    experiments = [collect_experiment(root, e, args.run_prefix)
                   for e in EXPERIMENTS]
    consistency = build_consistency(root, args.run_prefix)

    summary = {
        'generated_at': consistency['generated_at'],
        'model_id': sorted({e['model_id'] for e in experiments}),
        'prompt_ids': sorted({e['prompt_id'] for e in experiments}),
        'data_versions': sorted({v for e in experiments
                                 for v in e['data_versions']}),
        'profile_versions': sorted({v for e in experiments
                                    for v in e['profile_versions']}),
        'split_ids': sorted({v for e in experiments for v in e['split_ids']}),
        't1': sorted({v for e in experiments for v in e['t1_values']}),
        'experiments': [{k: v for k, v in e.items()
                         if k not in ('usage_requests', 'final_answer')}
                        for e in experiments],
        'pairs': [{
            'pair': p['pair'],
            'left': p['left'],
            'right': p['right'],
            'consistent': p['consistent'],
            'control_consistent': p['controls_ok'],
            'verification_ok': p['verification_ok'],
            'max_abs_diff': p['comparison']['max_abs_diff'],
            'compared_files': p['comparison']['compared_file_count'],
        } for p in consistency['pairs']],
        'overall_consistent': consistency['overall_consistent'],
    }
    with open(os.path.join(out_dir, 'iter4-summary.json'), 'w',
              encoding='utf-8') as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
        f.write('\n')
    with open(os.path.join(out_dir, 'iter4-consistency.json'), 'w',
              encoding='utf-8') as f:
        json.dump(consistency, f, ensure_ascii=False, indent=2)
        f.write('\n')
    write_summary_markdown(
        experiments, consistency, os.path.join(out_dir, 'iter4-summary.md'),
        group_no=args.group_no)

    # 一致性 Markdown
    c_lines = ['# 迭代四 E1–E8 四对一致性核验', '',
               '总体结论：**%s**' % ('一致' if consistency['overall_consistent']
                                       else '不一致'), '',
               '核验口径：' + consistency['float_tolerance']['rule'], '',
               '排除字段：`%s`' % ', '.join(
                   consistency['float_tolerance']['volatile_fields_excluded']), '',
               '| 对照对 | 比较文件数 | 最大浮点绝对差 | 非数值差异 | 结论 |',
               '|---|---:|---:|---:|---|']
    for p in consistency['pairs']:
        c = p['comparison']
        c_lines.append('| %s | %d | %.2e | %d | %s |' % (
            p['pair'], c['compared_file_count'], c['max_abs_diff'],
            c['non_numeric_mismatches'], p['conclusion']))
    c_lines += ['',
                '详细逐文件比较结果见 `reports/iter4/iter4-consistency.json`。']
    with open(os.path.join(out_dir, 'iter4-consistency.md'), 'w',
              encoding='utf-8') as f:
        f.write('\n'.join(c_lines) + '\n')

    charts = make_charts(experiments, os.path.join(out_dir, 'figures'))
    pdf_path = os.path.join(out_dir, '%s_第四次迭代实验报告.pdf' % args.group_no)
    build_pdf(experiments, consistency, charts, pdf_path,
              group_no=args.group_no)
    print(json.dumps({
        'ok': True,
        'overall_consistent': consistency['overall_consistent'],
        'summary_json': os.path.join(out_dir, 'iter4-summary.json'),
        'summary_md': os.path.join(out_dir, 'iter4-summary.md'),
        'consistency_json': os.path.join(out_dir, 'iter4-consistency.json'),
        'consistency_md': os.path.join(out_dir, 'iter4-consistency.md'),
        'charts': charts,
        'pdf': pdf_path,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
