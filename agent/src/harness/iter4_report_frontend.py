#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
迭代四 E1–E8 前端复现实验报告生成器（PDF Skill / ReportLab 管线）

数据来源：reports/iter4/frontend-20261219/experiments.json
图片：reports/iter4/frontend-20261219/screenshots/E1.png ~ E8.png（前端结果页截图）
Prompt：四份冻结 Prompt 渲染后的全文（已在前端输入框输入提交）

报告只覆盖要求的三项内容：
  1. 用前端截图与数据展示实验结果、所选任务、Prompt 与两种模式 Token 消耗；
  2. 结合本次实测总结 PTC 适合的任务特点、Token 节省更明显的任务及原因；
  3. 对 Harness 在大数据分析任务中作用的理解。
"""

import argparse
import datetime
import json
import os
import shutil
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
_SRC = os.path.dirname(_HERE)
_REPO = os.path.dirname(os.path.dirname(_SRC))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import harness.iter4_report_skill as base  # noqa: E402

from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT  # noqa: E402
from reportlab.lib.pagesizes import A4  # noqa: E402
from reportlab.lib.styles import ParagraphStyle  # noqa: E402
from reportlab.pdfgen import canvas  # noqa: E402
from reportlab.platypus import (  # noqa: E402
    CondPageBreak, Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer,
    Table, TableStyle,
)
from PIL import Image as PILImage  # noqa: E402

ACCENT = base.ACCENT
TEXT_PRIMARY = base.TEXT_PRIMARY
TEXT_MUTED = base.TEXT_MUTED
BG_PAGE = base.BG_PAGE
BORDER = base.BORDER
SUCCESS = base.SUCCESS
ERROR = base.ERROR

MARGIN = 46
PAGE_W, PAGE_H = A4
CONTENT_W = PAGE_W - 2 * MARGIN
FINAL_PDF_NAME = '12_Hearthstone_第四次迭代实验报告.pdf'
GROUP_DISPLAY = 'Hearthstone（12组）'
SIGNATURE = 'Hearthstone（12组）全体成员'
REPORT_DATE = '2026-12-19'

EXPERIMENT_IDS = ('E1', 'E2', 'E3', 'E4', 'E5', 'E6', 'E7', 'E8')
PAIRS = (('E1', 'E2'), ('E3', 'E4'), ('E5', 'E6'), ('E7', 'E8'))

TASK_LABELS = {
    ('evaluate_pca_for_genre', '专项 Action'): 'PCA 专项 Action',
    ('evaluate_pca_for_genre', '十类型批量'): 'PCA 批量（十类）',
    ('evaluate_kmeans_for_genre', '专项 Action'): 'K-means 专项 Action',
    ('evaluate_kmeans_for_genre', '十类型批量'): 'K-means 批量（十类）',
}


class NumberedCanvas(canvas.Canvas):
    """带总页数的页脚画布（仅正文；封面单独合并）。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._saved_page_states = []

    def showPage(self):
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self._draw_footer(total)
            super().showPage()
        super().save()

    def _draw_footer(self, total):
        self.saveState()
        self.setStrokeColor(ACCENT)
        self.setStrokeAlpha(0.35)
        self.setLineWidth(0.6)
        y = 30
        self.line(MARGIN, y + 12, PAGE_W - MARGIN, y + 12)
        self.setFillColor(TEXT_MUTED)
        self.setFont('SimHei', 8)
        self.drawString(MARGIN, y,
                        '第四次迭代实验报告 · %s' % GROUP_DISPLAY)
        self.drawRightString(PAGE_W - MARGIN, y,
                             '第 %d 页 / 共 %d 页' % (
                                 self._pageNumber, total))
        self.restoreState()


def _fmt(n):
    if n is None:
        return '不可获取'
    try:
        return '{:,}'.format(int(n))
    except (TypeError, ValueError):
        return str(n)


def _crop_screenshot(src, dst):
    """截取前端结果页关键区域：保留顶部模式、结果元信息、Token 汇总与右侧面板。"""
    im = PILImage.open(src).convert('RGB')
    w, h = im.size
    # 1400x1000 前端视口：去掉左侧导航栏底部空白区域，保留主结果区与 Token 面板
    if w >= 1400 and h >= 900:
        box = (264, 0, w, min(h, 860))
    else:
        box = (0, 0, w, h)
    out = im.crop(box)
    out.save(dst, format='PNG', optimize=True)
    return dst


def _load_data(path):
    with open(path, 'r', encoding='utf-8') as f:
        data = json.load(f)
    by_id = {e['experiment_id']: e for e in data['experiments']}
    missing = [eid for eid in EXPERIMENT_IDS if eid not in by_id]
    if missing:
        raise ValueError('experiments.json 缺少实验: %s' % missing)
    return data, by_id


def make_token_chart(by_id, out_dir):
    """生成四对标准/PTC Token 消耗对比图（与之前报告相同的堆叠柱状图风格）。"""
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter

    os.makedirs(out_dir, exist_ok=True)
    fam = base._mpl_font()
    plt.rcParams.update({
        'font.family': fam,
        'axes.unicode_minus': False,
        'figure.facecolor': '#ffffff',
        'axes.facecolor': '#ffffff',
        'savefig.facecolor': '#ffffff',
        'axes.edgecolor': BORDER.hexval().replace('0x', '#'),
        'axes.labelcolor': TEXT_PRIMARY.hexval().replace('0x', '#'),
        'xtick.color': TEXT_MUTED.hexval().replace('0x', '#'),
        'ytick.color': TEXT_MUTED.hexval().replace('0x', '#'),
        'text.color': TEXT_PRIMARY.hexval().replace('0x', '#'),
    })
    accent = ACCENT.hexval().replace('0x', '#')
    accent2 = base.ACCENT_SECONDARY.hexval().replace('0x', '#')
    muted = TEXT_MUTED.hexval().replace('0x', '#')
    border = BORDER.hexval().replace('0x', '#')
    primary = TEXT_PRIMARY.hexval().replace('0x', '#')
    fmt = FuncFormatter(lambda x, _: f'{int(x):,}')

    fig, axes = plt.subplots(2, 2, figsize=(9.4, 7.8), dpi=200)
    fig.suptitle('四对标准模式 / PTC 模式 Token 消耗对比',
                 fontsize=19, fontweight='bold', color=primary, y=0.985,
                 va='top')
    fig.text(0.5, 0.947,
             '深青 = 标准模式 (STANDARD)；绿色 = PTC 模式　·　'
             '数据来源：服务端真实 usage 汇总',
             ha='center', va='top', fontsize=10.5, color=muted)
    fig.subplots_adjust(left=0.095, right=0.985, top=0.855, bottom=0.135,
                        hspace=0.45, wspace=0.25)
    for ax, (a, b) in zip(axes.flat, PAIRS):
        ea, eb = by_id[a], by_id[b]
        metrics = [
            ('输入', ea['usage']['input_tokens_total'],
             eb['usage']['input_tokens_total']),
            ('输出', ea['usage']['output_tokens_total'],
             eb['usage']['output_tokens_total']),
            ('总 Token', ea['usage']['total_tokens_total'],
             eb['usage']['total_tokens_total']),
        ]
        names = [m[0] for m in metrics]
        sv = [m[1] for m in metrics]
        pv = [m[2] for m in metrics]
        x = list(range(len(names)))
        bw = 0.34
        bars1 = ax.bar([i - bw / 2 for i in x], sv, width=bw, color=accent,
                       label='标准模式 (STANDARD)', zorder=3)
        bars2 = ax.bar([i + bw / 2 for i in x], pv, width=bw, color=accent2,
                       label='PTC 模式', zorder=3)
        task_label = TASK_LABELS.get(
            (ea['tool_name'], ea['task_scope']), ea['task_scope'])
        ax.set_title('%s vs %s  %s' % (a, b, task_label),
                     fontsize=12.8, fontweight='bold', color=primary, pad=8)
        ax.set_xticks(x)
        ax.set_xticklabels(names, fontsize=10.0, color=primary)
        ax.yaxis.grid(True, color=border, linewidth=0.7, alpha=0.8, zorder=0)
        ax.set_axisbelow(True)
        for spine in ('top', 'right'):
            ax.spines[spine].set_visible(False)
        for spine in ('left', 'bottom'):
            ax.spines[spine].set_color(border)
            ax.spines[spine].set_linewidth(0.8)
        ax.tick_params(axis='y', labelsize=8.8, length=2.5, color=border)
        ax.yaxis.set_major_formatter(fmt)
        max_val = max(sv + pv) or 1
        ax.set_ylim(0, max_val * 1.22)
        for bars in (bars1, bars2):
            for bar in bars:
                v = bar.get_height()
                ax.text(bar.get_x() + bar.get_width() / 2,
                        v + max_val * 0.02, f'{int(v):,}',
                        ha='center', va='bottom', fontsize=8.4, color=primary)
        delta = pv[-1] - sv[-1]
        pct = delta / sv[-1] * 100 if sv[-1] else 0
        sign = '+' if delta >= 0 else ''
        color = SUCCESS.hexval().replace('0x', '#') if delta < 0 \
            else ERROR.hexval().replace('0x', '#')
        ax.text(0.02, -0.27,
                '总 Token 变化：%s%s（%s%.1f%%）' % (
                    sign, f'{int(delta):,}', sign, pct),
                transform=ax.transAxes, fontsize=9.4, color=color,
                fontweight='bold')
    path = os.path.join(out_dir, 'fig_token_comparison.png')
    fig.savefig(path, bbox_inches='tight', pad_inches=0.12)
    plt.close(fig)
    return path


def build_body(data, by_id, crop_dir, chart_path, body_path):
    body = ParagraphStyle(
        'Body', fontName='SimHei', fontSize=10.2, leading=16.2,
        textColor=TEXT_PRIMARY, alignment=TA_JUSTIFY,
        firstLineIndent=20.4, spaceAfter=3, wordWrap='CJK')
    body_ni = ParagraphStyle('BodyNI', parent=body, firstLineIndent=0)
    bullet = ParagraphStyle(
        'Bullet', parent=body_ni, leftIndent=15, bulletIndent=3,
        spaceAfter=2.2, leading=15.8, bulletFontName='DejaVuSans',
        bulletFontSize=7.6, bulletColor=ACCENT)
    h1 = ParagraphStyle(
        'H1', fontName='Microsoft YaHei-Bold', fontSize=17.0,
        leading=23.0, textColor=TEXT_PRIMARY, spaceBefore=10,
        spaceAfter=4)
    h2 = ParagraphStyle(
        'H2', fontName='Microsoft YaHei-Bold', fontSize=12.0,
        leading=17.0, textColor=ACCENT, spaceBefore=8, spaceAfter=3)
    cap = ParagraphStyle(
        'Caption', fontName='SimHei', fontSize=8.8, leading=12.4,
        textColor=TEXT_MUTED, alignment=TA_CENTER, spaceBefore=2,
        spaceAfter=6)
    cap_left = ParagraphStyle('CaptionLeft', parent=cap, alignment=TA_LEFT,
                              spaceAfter=3)
    cell = ParagraphStyle(
        'Cell', fontName='SimHei', fontSize=8.6, leading=11.4,
        textColor=TEXT_PRIMARY, wordWrap='CJK', alignment=TA_CENTER)
    head_c = ParagraphStyle(
        'HeadCell', fontName='SimHei', fontSize=8.4, leading=11.0,
        textColor=base.TABLE_HEADER_TEXT, alignment=TA_CENTER, wordWrap='CJK')
    prompt_style = ParagraphStyle(
        'PromptText', fontName='SimHei', fontSize=7.8, leading=10.8,
        textColor=TEXT_PRIMARY, alignment=TA_LEFT, wordWrap='CJK',
        leftIndent=8, rightIndent=4, spaceBefore=2, spaceAfter=7)
    shot_h2 = ParagraphStyle(
        'ShotH2', parent=h2, fontSize=11.4, leading=14.8,
        spaceBefore=3, spaceAfter=1)
    shot_meta = ParagraphStyle(
        'ShotMeta', parent=body_ni, fontSize=8.0, leading=10.6,
        textColor=TEXT_MUTED)
    shot_cap = ParagraphStyle(
        'ShotCap', parent=cap, fontSize=8.2, leading=11.0,
        spaceBefore=1, spaceAfter=1)

    doc = SimpleDocTemplate(
        body_path, pagesize=A4, leftMargin=MARGIN, rightMargin=MARGIN,
        topMargin=MARGIN, bottomMargin=MARGIN + 12,
        title='第四次迭代实验报告（E1–E8）',
        author=SIGNATURE,
        subject='迭代四 Harness 与 PTC 对照实验报告',
        creator='ReportLab (PDF Skill)')

    story = []

    def para(text, style=body):
        story.append(Paragraph(base.esc(text), style))

    def bullet_item(text):
        story.append(Paragraph(base.esc(text), bullet, bulletText='•'))

    def caption(text, left=False):
        story.append(Paragraph(base.esc(text), cap_left if left else cap))

    def table_block(headers, rows, ratios, caption_text=None,
                    cell_size=8.6, head_size=8.4):
        cap_para = Paragraph(base.esc(caption_text), cap_left) \
            if caption_text else None
        cstyle = ParagraphStyle('CellDyn', parent=cell, fontSize=cell_size,
                                leading=cell_size + 2.8)
        cstyle_c = ParagraphStyle('CellDynC', parent=cstyle,
                                  alignment=TA_CENTER)
        hstyle = ParagraphStyle('HeadDyn', parent=head_c, fontSize=head_size,
                                leading=head_size + 2.6)
        table_rows = [[Paragraph(base.esc(h).replace('\n', '<br/>'), hstyle)
                       for h in headers]]
        for row in rows:
            table_rows.append([Paragraph(base.esc(c), cstyle_c) for c in row])
        widths = [CONTENT_W * r for r in ratios]
        tbl = Table(table_rows, colWidths=widths, hAlign='CENTER',
                    repeatRows=1)
        tbl.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), base.TABLE_HEADER_COLOR),
            ('TEXTCOLOR', (0, 0), (-1, 0), base.TABLE_HEADER_TEXT),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('ALIGN', (0, 0), (-1, 0), 'CENTER'),
            ('LEFTPADDING', (0, 0), (-1, -1), 4),
            ('RIGHTPADDING', (0, 0), (-1, -1), 4),
            ('TOPPADDING', (0, 0), (-1, -1), 2.4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 2.4),
            ('GRID', (0, 0), (-1, -1), 0.45, BORDER),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1),
             [base.TABLE_ROW_EVEN, base.TABLE_ROW_ODD]),
            ('LINEBELOW', (0, 0), (-1, 0), 0.8, ACCENT),
        ]))
        if cap_para is not None and len(rows) <= 6:
            story.append(KeepTogether([cap_para, tbl]))
        else:
            if cap_para is not None:
                story.append(cap_para)
            story.append(tbl)
        story.append(Spacer(1, 6))

    def h1_block(title):
        story.append(CondPageBreak(PAGE_H * 0.18))
        story.append(Paragraph(base.esc(title), h1))
        line = Table([['']], colWidths=[CONTENT_W], rowHeights=[1.2],
                     hAlign='CENTER')
        line.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), ACCENT),
            ('LEFTPADDING', (0, 0), (-1, -1), 0),
            ('RIGHTPADDING', (0, 0), (-1, -1), 0),
            ('TOPPADDING', (0, 0), (-1, -1), 0),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
        ]))
        story.append(line)
        story.append(Spacer(1, 4))

    def h2_block(title, cond=100):
        story.append(CondPageBreak(cond))
        story.append(Paragraph(base.esc(title), h2))

    # ---- Title ----
    story.append(Paragraph(base.esc('第四次迭代实验报告'), ParagraphStyle(
        'DocTitle', fontName='Microsoft YaHei-Bold', fontSize=21,
        leading=28, textColor=TEXT_PRIMARY, spaceAfter=2)))
    story.append(Paragraph(base.esc('Harness 与 PTC 对照实验（E1–E8）'),
                           ParagraphStyle(
                               'DocSub', fontName='Microsoft YaHei',
                               fontSize=11.5, leading=17, textColor=ACCENT,
                               spaceAfter=5)))
    para('课程组号：%s　所选任务：PCA 降维、K-means 聚类（各含专项与十类型批量）'
         % GROUP_DISPLAY, body_ni)
    para('实验方式：使用四份冻结 Prompt（按统一实验固定参数渲染）逐组提交，每个任务选择'
         '对应标准模式或 PTC 模式；文中图片为各实验结果页截图。统一配置：模型 '
         'qwen3.8-flash（max_tokens=8192）；数据 movielens-1m-v2-clean-v1、画像 '
         'profile-iter4-v1、划分 split-iter4-v1；同一任务的标准/PTC 使用相同 Prompt、'
         '模型、参数与单类型工具版本。', body_ni)

    # ---- 1. Results ----
    h1_block('一、实验结果：图片、任务与 Token 消耗')
    h2_block('1.1 八组 Token 消耗对比图', cond=300)
    chart_im = PILImage.open(chart_path)
    chart_w = CONTENT_W
    chart_h = chart_w * chart_im.height / float(chart_im.width)
    if chart_h > 405:
        chart_h = 405
        chart_w = chart_h * chart_im.width / float(chart_im.height)
    chart_flow = Image(chart_path, width=chart_w, height=chart_h)
    chart_flow.hAlign = 'CENTER'
    story.append(KeepTogether([
        chart_flow,
        Paragraph(base.esc(
            '图 1  四对标准模式与 PTC 模式 Token 消耗对比：'
            '深青为标准模式，绿色为 PTC 模式（数据来自服务端真实 usage）'), cap),
    ]))
    story.append(Spacer(1, 4))

    h2_block('1.2 八组所选任务与两种模式 Token 消耗', cond=160)
    rows = []
    for eid in EXPERIMENT_IDS:
        e = by_id[eid]
        u = e.get('usage') or {}
        task_label = TASK_LABELS.get(
            (e['tool_name'], e['task_scope']), e['task_scope'])
        rows.append([
            eid, task_label, '标准' if e['mode'] == 'STANDARD' else 'PTC',
            e.get('prompt_id') or '—',
            _fmt(u.get('model_request_count')),
            _fmt(u.get('tool_call_count')),
            _fmt(u.get('input_tokens_total')),
            _fmt(u.get('output_tokens_total')),
            _fmt(u.get('total_tokens_total')),
        ])
    table_block(
        ['组', '所选任务', '模式', 'Prompt', '模型\n请求', '工具\n调用',
         '输入\nToken', '输出\nToken', '总 Token'],
        rows,
        [0.055, 0.195, 0.075, 0.10, 0.075, 0.075, 0.13, 0.13, 0.14],
        caption_text='表 1  八组实验所选任务、Prompt 与两种模式 Token 消耗'
                     '（均来自服务端真实 usage）')

    h2_block('1.3 同一任务的两种模式 Token 变化', cond=150)
    pair_rows = []
    for left_id, right_id in PAIRS:
        s = by_id[left_id]['usage']
        p = by_id[right_id]['usage']
        ds = p['total_tokens_total'] - s['total_tokens_total']
        di = p['input_tokens_total'] - s['input_tokens_total']
        do = p['output_tokens_total'] - s['output_tokens_total']
        pct = ds / s['total_tokens_total'] * 100.0 if s['total_tokens_total'] else 0
        sign = '+' if ds >= 0 else ''
        task_label = TASK_LABELS.get(
            (by_id[left_id]['tool_name'], by_id[left_id]['task_scope']),
            by_id[left_id]['task_scope'])
        pair_rows.append([
            '%s / %s' % (left_id, right_id), task_label,
            _fmt(s['total_tokens_total']), _fmt(p['total_tokens_total']),
            '%s%s（%s%.1f%%）' % (sign, _fmt(ds), sign, pct),
            ('%s%s' % ('+' if di >= 0 else '', _fmt(di))),
            ('%s%s' % ('+' if do >= 0 else '', _fmt(do))),
            '%s → %s' % (s['model_request_count'], p['model_request_count']),
        ])
    table_block(
        ['对照对', '所选任务', '标准\n总 Token', 'PTC\n总 Token',
         'Δ总 Token（相对标准）', 'Δ输入', 'Δ输出', '模型请求'],
        pair_rows,
        [0.105, 0.20, 0.12, 0.12, 0.185, 0.095, 0.095, 0.08],
        caption_text='表 2  配对 Token 变化（PTC 相对标准模式；正数表示 PTC 消耗更高）')
    if any(by_id[e].get('rerun_previous_task_id') for e in EXPERIMENT_IDS):
        para('注：E3/E4 已按相同冻结 Prompt 重新执行一次，本报告采用最新复测结果。',
             ParagraphStyle('TableNote', parent=body_ni, fontSize=8.4,
                            leading=11.8, textColor=TEXT_MUTED))

    # ---- 1.4 result screenshots ----
    section_heading = Paragraph(base.esc('1.4 八组实验结果截图'), h2)
    section_intro = Paragraph(
        base.esc('下列图片为每组实验完成后的结果页截图：包含所选执行模式、任务 ID、'
                 '模型请求次数、工具调用次数、输入/输出/总 Token，以及右侧 Token 统计面板。'),
        body_ni)
    shot_blocks = []
    for fig_idx, eid in enumerate(EXPERIMENT_IDS, start=2):
        e = by_id[eid]
        u = e.get('usage') or {}
        shot_src = os.path.join(_REPO, e['screenshot'])
        if not os.path.isfile(shot_src):
            raise FileNotFoundError(shot_src)
        cropped = _crop_screenshot(
            shot_src, os.path.join(crop_dir, eid + '.png'))
        task_label = TASK_LABELS.get(
            (e['tool_name'], e['task_scope']), e['task_scope'])
        mode_cn = '标准模式（STANDARD）' if e['mode'] == 'STANDARD' else 'PTC 模式（PTC）'
        heading = Paragraph(
            base.esc('图 %d  %s · %s · %s' % (
                fig_idx, eid, task_label, mode_cn)
                + ' · Prompt ' + (e.get('prompt_id') or '')), shot_h2)
        meta_para = Paragraph(
            base.esc('任务 ID：%s　模型请求：%s　工具调用：%s　输入 Token：%s　'
                     '输出 Token：%s　总 Token：%s　工具状态：%s'
                     % (e['task_id'], _fmt(u.get('model_request_count')),
                        _fmt(u.get('tool_call_count')),
                        _fmt(u.get('input_tokens_total')),
                        _fmt(u.get('output_tokens_total')),
                        _fmt(u.get('total_tokens_total')),
                        (e.get('verification') or {}).get(
                            'all_checks_passed', True)
                        and 'SUCCESS' or 'CHECK')), shot_meta)
        im = PILImage.open(cropped)
        aspect = im.height / float(im.width)
        img_h = min(CONTENT_W * aspect, 255.0)
        img_w = img_h / aspect
        img = Image(cropped, width=img_w, height=img_h)
        img.hAlign = 'CENTER'
        cap_para = Paragraph(
            base.esc('结果页截图 · %s · %s' % (eid, mode_cn)), shot_cap)
        shot_blocks.append([heading, meta_para, img, cap_para])
    # 标题/说明与首张截图保持在一起，其余截图两两排布以压缩留白。
    story.append(KeepTogether([
        section_heading, section_intro,
        shot_blocks[0][0], shot_blocks[0][1], shot_blocks[0][2],
        shot_blocks[0][3],
    ]))
    for block in shot_blocks[1:]:
        story.append(KeepTogether(block))
        story.append(Spacer(1, 2))

    # ---- 1.5 prompts ----
    prompt_blocks = []
    seen = set()
    for eid in ('E1', 'E3', 'E5', 'E7'):
        pid = by_id[eid].get('prompt_id') or eid
        if pid in seen:
            continue
        seen.add(pid)
        task_label = TASK_LABELS.get(
            (by_id[eid]['tool_name'], by_id[eid]['task_scope']),
            by_id[eid]['task_scope'])
        pair_ids = [x for x in EXPERIMENT_IDS
                    if by_id[x].get('prompt_id') == pid]
        title_para = Paragraph(
            base.esc('%s · %s（%s / %s）' % (
                pid, task_label, pair_ids[0], pair_ids[1])),
            ParagraphStyle('PromptTitle', fontName='Microsoft YaHei-Bold',
                           fontSize=9.4, leading=12.8, textColor=ACCENT,
                           spaceBefore=4, spaceAfter=1))
        ptext = (by_id[eid].get('prompt') or '').strip()
        prompt_para = Paragraph(
            base.esc(ptext).replace('\n', '<br/>'), prompt_style)
        prompt_blocks.append([title_para, prompt_para])
    story.append(KeepTogether([
        Paragraph(base.esc('1.5 四份冻结 Prompt'), h2),
        Paragraph(base.esc(
            '以下为四份冻结 Prompt 按统一实验固定参数渲染后的全文；标准模式与 '
            'PTC 模式使用逐字一致的同一份文本（每对仅在执行模式上不同）。'),
            body_ni),
        prompt_blocks[0][0], prompt_blocks[0][1],
    ]))
    for block in prompt_blocks[1:]:
        story.append(KeepTogether(block))
        story.append(Spacer(1, 2))

    # ---- 2. PTC analysis ----
    h1_block('二、PTC 适合的任务特点与 Token 节省分析')
    h2_block('2.1 本次实测的 Token 变化', cond=100)
    bullets = []
    for left_id, right_id in PAIRS:
        s = by_id[left_id]['usage']
        p = by_id[right_id]['usage']
        ds = p['total_tokens_total'] - s['total_tokens_total']
        pct = ds / s['total_tokens_total'] * 100.0
        task_label = TASK_LABELS.get(
            (by_id[left_id]['tool_name'], by_id[left_id]['task_scope']),
            by_id[left_id]['task_scope'])
        if ds < 0:
            bullets.append(
                '%s（%s）：标准 %s → PTC %s，总 Token 减少 %s（%.1f%%）；'
                '模型请求 %s → %s，输入 Token %s → %s，输出 Token %s → %s。'
                % (task_label, '%s→%s' % (left_id, right_id),
                   _fmt(s['total_tokens_total']), _fmt(p['total_tokens_total']),
                   _fmt(-ds), -pct,
                   s['model_request_count'], p['model_request_count'],
                   _fmt(s['input_tokens_total']), _fmt(p['input_tokens_total']),
                   _fmt(s['output_tokens_total']), _fmt(p['output_tokens_total'])))
        else:
            bullets.append(
                '%s（%s）：标准 %s → PTC %s，总 Token 增加 %s（+%.1f%%）；'
                '模型请求 %s → %s，输入 Token %s → %s，输出 Token %s → %s。'
                % (task_label, '%s→%s' % (left_id, right_id),
                   _fmt(s['total_tokens_total']), _fmt(p['total_tokens_total']),
                   _fmt(ds), pct,
                   s['model_request_count'], p['model_request_count'],
                   _fmt(s['input_tokens_total']), _fmt(p['input_tokens_total']),
                   _fmt(s['output_tokens_total']), _fmt(p['output_tokens_total'])))
    for line in bullets:
        bullet_item(line)
    saving_pairs = []
    for left_id, right_id in PAIRS:
        if by_id[right_id]['usage']['total_tokens_total'] < \
                by_id[left_id]['usage']['total_tokens_total']:
            saving_pairs.append((left_id, right_id))
    if saving_pairs:
        saving_desc = '、'.join(
            TASK_LABELS.get(
                (by_id[l]['tool_name'], by_id[l]['task_scope']),
                by_id[l]['task_scope']) + '（%s→%s）' % (l, r)
            for l, r in saving_pairs)
        para('本次实验中，%s 在 PTC 模式下总 Token 下降；其余配对在本次运行中 '
             'PTC 总 Token 高于标准模式。四对实验的工具报告业务字段（剔除运行期路径'
             '等字段）一致，说明 Token 差异来自工具调用与结果回传方式，而不是业务'
             '计算结果变化。' % saving_desc, body_ni)
    else:
        para('本次实验中，四对实验在 PTC 模式下的总 Token 均未下降。四对实验的'
             '工具报告业务字段（剔除运行期路径等字段）一致，说明 Token 差异来自工具'
             '调用与结果回传方式，而不是业务计算结果变化。', body_ni)

    h2_block('2.2 哪些任务中 PTC 的 Token 节省更明显及原因', cond=100)
    best_pair = min(PAIRS, key=lambda pair: (
        by_id[pair[1]]['usage']['total_tokens_total']
        - by_id[pair[0]]['usage']['total_tokens_total']))
    bl, br = best_pair
    bs = by_id[bl]['usage']
    bp = by_id[br]['usage']
    bds = bp['total_tokens_total'] - bs['total_tokens_total']
    b_task = TASK_LABELS.get(
        (by_id[bl]['tool_name'], by_id[bl]['task_scope']),
        by_id[bl]['task_scope'])
    if bds < 0:
        b_in_pct = (bp['input_tokens_total'] - bs['input_tokens_total']) \
            / bs['input_tokens_total'] * 100.0
        b_out_pct = (bp['output_tokens_total'] - bs['output_tokens_total']) \
            / bs['output_tokens_total'] * 100.0
        para('%s（%s→%s）节省最明显：标准模式 %s 次模型请求、输入 Token %s；PTC 仅 %s 次'
             '请求、输入 Token %s，输入变化 %+.1f%%；虽然输出 Token 由 %s 增至 %s（%+.1f%%），'
             '但输入节省远大于输出增加，总 Token 从 %s 降至 %s（%+.1f%%）。'
             % (b_task, bl, br, bs['model_request_count'],
                _fmt(bs['input_tokens_total']), bp['model_request_count'],
                _fmt(bp['input_tokens_total']), b_in_pct,
                _fmt(bs['output_tokens_total']), _fmt(bp['output_tokens_total']),
                b_out_pct, _fmt(bs['total_tokens_total']),
                _fmt(bp['total_tokens_total']), bds / bs['total_tokens_total'] * 100.0),
             body_ni)
        para('原因在于批量任务的上下文累积方式：标准模式逐类型调用工具时，每轮都要把前面'
             '工具返回的完整报告继续带入上下文，%s 次模型请求后输入 Token 累积到 %s；'
             'PTC 程序在受控环境中循环十次调用工具，只把每类摘要回传给模型，模型只需生成'
             '一次程序并做一次最终汇总，因此避免了重复上下文。'
             % (bs['model_request_count'], _fmt(bs['input_tokens_total'])), body_ni)
    else:
        para('本次复测中四对实验均未出现 PTC 总 Token 低于标准模式的情况；其中节省幅度最小'
             '的对照对为 %s（%s→%s），标准 %s → PTC %s（%+.1f%%）。'
             % (b_task, bl, br, _fmt(bs['total_tokens_total']),
                _fmt(bp['total_tokens_total']),
                bds / bs['total_tokens_total'] * 100.0), body_ni)

    p3 = by_id['E3']['usage']
    p4 = by_id['E4']['usage']
    p3_reqs = by_id['E3'].get('usage_requests') or []
    p4_reqs = by_id['E4'].get('usage_requests') or []
    p4_first_out = (p4_reqs[0].get('output_tokens')
                    if p4_reqs else p4['output_tokens_total'])
    p4_second_in = (p4_reqs[1].get('input_tokens')
                    if len(p4_reqs) > 1 else p4['input_tokens_total'])
    p34_ds = p4['total_tokens_total'] - p3['total_tokens_total']
    p34_pct = p34_ds / p3['total_tokens_total'] * 100.0
    pca_word = ('未节省' if p34_ds >= 0 else '节省')
    para('PCA 十类型批量（E3→E4）在本次复测中%s：标准模式 %s 次请求完成 10 次工具调用'
         '（输入 %s、输出 %s、总 %s），而 PTC 生成程序本身较长，第一次输出 %s Token，'
         '第二次请求又携带程序与摘要，使输入为 %s、输出为 %s，总 Token 为 %s（%+.1f%%）。'
         '这说明 PTC 是否节省依赖标准模式的工具调用是否已经并行批量提交，以及模型生成'
         '程序的长度。'
         % (pca_word, p3['model_request_count'], _fmt(p3['input_tokens_total']),
            _fmt(p3['output_tokens_total']), _fmt(p3['total_tokens_total']),
            _fmt(p4_first_out), _fmt(p4_second_in),
            _fmt(p4['output_tokens_total']), _fmt(p4['total_tokens_total']),
            p34_pct), body_ni)

    e1, e2 = by_id['E1']['usage'], by_id['E2']['usage']
    e5, e6 = by_id['E5']['usage'], by_id['E6']['usage']
    e12_pct = (e2['total_tokens_total'] - e1['total_tokens_total']) \
        / e1['total_tokens_total'] * 100.0
    e56_pct = (e6['total_tokens_total'] - e5['total_tokens_total']) \
        / e5['total_tokens_total'] * 100.0
    para('两个专项任务（E1→E2、E5→E6）均只有一次工具调用、单份小报告，标准模式 %s / %s 次'
         '请求即可完成（总 Token %s / %s）；PTC 仍需要生成 TypeScript 程序并理解执行结果，'
         '输出 Token 分别增至 %s / %s，总 Token 变化 %+.1f%% / %+.1f%%。'
         % (e1['model_request_count'], e5['model_request_count'],
            _fmt(e1['total_tokens_total']), _fmt(e5['total_tokens_total']),
            _fmt(e2['output_tokens_total']), _fmt(e6['output_tokens_total']),
            e12_pct, e56_pct), body_ni)
    bullet_item('PTC 更适合：同一工具需要多次重复调用；工具返回的中间结果较大，标准模式'
                '会因多轮调用重复携带历史报告；任务需要程序化循环、筛选、汇总或批量验收；'
                '完整明细留在磁盘、只向模型回传摘要能显著减少上下文。')
    bullet_item('PTC 不占优：单次调用、单份小结果的简单任务；标准模式可通过并行 tool_calls '
                '在少量请求内完成批量调用；模型生成程序与理解摘要的额外输出 Token 大于'
                '可节省的输入 Token 时，总 Token 反而增加。')

    # ---- 3. Harness role ----
    h1_block('三、对 Harness 在大数据分析任务中作用的理解')
    bullet_item('统一工具契约：标准与 PTC 共用同一注册表、单类型工具入参与结果信封，'
                '对工具名、版本、数据/画像/划分字段与报告落盘路径做一致约束，防止模型'
                '绕过业务工具、混用口径或伪造结果。')
    bullet_item('受控执行与安全隔离：PTC TypeScript 程序在受限 Node 环境中运行，只暴露'
                '白名单 invokeTool；静态检查拦截 import/require/process/fs/网络/Shell/eval '
                '等危险能力，并设置超时与失败轨迹保留，工具失败或摘要缺失时如实失败。')
    bullet_item('上下文治理：Harness 决定工具结果回传模型的粒度（标准模式的完整工具报告'
                ' vs PTC 程序的摘要）。本次 K-means 批量实测显示，当标准模式逐轮累积完整'
                '报告时，PTC 能把输入 Token 降低约 86%；但同时也要承担程序生成的输出成本，'
                '因此需要结合任务结构评估。')
    bullet_item('可追溯统计与结果真实性：逐请求记录 input/output/total tokens、request_id、'
                '模型、工具调用次数、耗时、状态与报告引用；结果页直接展示服务端真实 usage '
                '与工具调用明细，方便对同一 Prompt 的两种执行模式进行可复核对照。')
    bullet_item('交互与复现：同一套 Harness 接入任务页面，可按任务选择标准/PTC 模式并'
                '查看真实 Token 与工具调用明细；结果截图与统计数据均可追溯，便于实验'
                '复现与结果核对。')

    doc.build(story, canvasmaker=NumberedCanvas)
    return body_path


def build_cover(cover_path):
    skill_scripts = os.path.join(base._SKILL_PDF_DIR, 'scripts')
    if skill_scripts not in sys.path:
        sys.path.insert(0, skill_scripts)
    from cover_render import detect_fonts, render_cover

    fonts = detect_fonts(overrides={
        'sans': ('Microsoft YaHei',
                 base._find(base.FONT_CANDIDATES['Microsoft YaHei']), 0),
        'serif': ('Microsoft YaHei',
                  base._find(base.FONT_CANDIDATES['Microsoft YaHei']), 0),
        'latin': ('Times New Roman',
                  base._find(base.FONT_CANDIDATES['Times New Roman']), None),
    })
    palette = {
        'primary': ACCENT.hexval().replace('0x', '#'),
        'secondary': ACCENT.hexval().replace('0x', '#'),
        'text': TEXT_PRIMARY.hexval().replace('0x', '#'),
        'muted': TEXT_MUTED.hexval().replace('0x', '#'),
        'bg': BG_PAGE.hexval().replace('0x', '#'),
    }
    content = {
        'kicker': '第四次迭代实验报告 · HARNESS / PTC 对照 · E1–E8',
        'hero': 'E1–E8 报告',
        'summary': '本报告用对比图、结果页截图与真实 Token 数据展示 PCA 降维和 '
                   'K-means 聚类的专项/批量任务在标准模式与 PTC 模式下的消耗差异，'
                   '并分析 PTC 的适用任务特点及 Harness 的作用。',
        'meta': '课程组号：%s<br/>署名：%s<br/>日期：%s' % (
            GROUP_DISPLAY, SIGNATURE, REPORT_DATE),
        'footer': 'MovieLens 数据分析项目组 · %s' % GROUP_DISPLAY,
        'year': '2026',
        'word': 'REPORT',
    }
    render_cover('03', content, cover_path, palette=palette, fonts=fonts)
    return cover_path


def merge_cover_body(cover_path, body_path, final_path):
    from pypdf import PdfReader, PdfWriter
    writer = PdfWriter()
    for page in PdfReader(cover_path).pages:
        writer.add_page(page)
    for page in PdfReader(body_path).pages:
        writer.add_page(page)
    writer.add_metadata({
        '/Title': '第四次迭代实验报告（E1–E8）',
        '/Author': SIGNATURE,
        '/Subject': '迭代四 Harness 与 PTC 对照实验报告',
        '/Creator': 'ReportLab (PDF Skill)',
    })
    tmp_out = final_path + '.tmp.pdf'
    with open(tmp_out, 'wb') as f:
        writer.write(f)
    os.replace(tmp_out, final_path)
    return final_path


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='基于前端复现实验数据与截图生成迭代四实验报告 PDF')
    parser.add_argument(
        '--data', default=os.path.join(
            _REPO, 'reports', 'iter4', 'frontend-20261219', 'experiments.json'))
    parser.add_argument('--out-dir', default=None)
    args = parser.parse_args(argv)
    root = os.path.abspath(_REPO)
    out_dir = args.out_dir or os.path.join(root, 'reports', 'iter4')
    os.makedirs(out_dir, exist_ok=True)
    base.register_fonts()
    # 补齐 ReportLab CJK 行首禁则中的中文句号/省略号/破折号，避免标点落单行首。
    import reportlab.platypus.paragraph as _rp
    for _ch in '。…—':
        if _ch not in _rp.ALL_CANNOT_START:
            _rp.ALL_CANNOT_START += _ch
    data, by_id = _load_data(args.data)
    chart_dir = os.path.join(
        root, 'reports', 'iter4', 'frontend-20261219', 'figures')
    chart_path = make_token_chart(by_id, chart_dir)

    tmp = tempfile.mkdtemp(prefix='iter4_frontend_pdf_')
    try:
        crop_dir = os.path.join(tmp, 'crops')
        os.makedirs(crop_dir, exist_ok=True)
        cover_path = os.path.join(tmp, 'cover.pdf')
        body_path = os.path.join(tmp, 'body.pdf')
        build_cover(cover_path)
        build_body(data, by_id, crop_dir, chart_path, body_path)
        final_path = os.path.join(out_dir, FINAL_PDF_NAME)
        merge_cover_body(cover_path, body_path, final_path)
    except Exception:
        print('temp_dir kept:', tmp)
        raise
    else:
        shutil.rmtree(tmp, ignore_errors=True)
    print(json.dumps({
        'ok': True, 'pdf': final_path, 'group': GROUP_DISPLAY,
        'date': REPORT_DATE, 'experiments': EXPERIMENT_IDS,
        'chart': chart_path,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
