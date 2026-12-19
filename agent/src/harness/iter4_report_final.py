#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
迭代四实验报告（精简版，仅包含报告要求声明的内容）

报告内容：
  1. 实验结果的图片展示、八组任务与两种模式 Token 消耗、四份冻结 Prompt；
  2. PTC 适合的任务特点、Token 节省更明显的任务及原因分析；
  3. 对 Harness 在大数据分析任务中作用的理解。

制作管线：PDF Skill（palette.generate → 字体注册/fallback → matplotlib 图表 →
ReportLab 正文 → cover_render 模板 03 封面 → pypdf 合并 → meta.brand / font.check /
pdf_qa.py）。
"""

import argparse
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

import harness.iter4_report as data_mod  # noqa: E402
import harness.iter4_report_skill as base  # noqa: E402

from reportlab.lib import colors  # noqa: E402
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT  # noqa: E402
from reportlab.lib.pagesizes import A4  # noqa: E402
from reportlab.lib.styles import ParagraphStyle  # noqa: E402
from reportlab.pdfgen import canvas  # noqa: E402
from reportlab.platypus import (  # noqa: E402
    CondPageBreak, Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer,
    Table, TableStyle,
)

ACCENT = base.ACCENT
TEXT_PRIMARY = base.TEXT_PRIMARY
TEXT_MUTED = base.TEXT_MUTED
BG_SURFACE = base.BG_SURFACE
BG_PAGE = base.BG_PAGE
ACCENT_SECONDARY = base.ACCENT_SECONDARY
BORDER = base.BORDER
SUCCESS = base.SUCCESS
ERROR = base.ERROR

MARGIN = 54
PAGE_W, PAGE_H = A4
CONTENT_W = PAGE_W - 2 * MARGIN
FINAL_PDF_NAME = '12_Hearthstone_第四次迭代实验报告.pdf'
GROUP_DISPLAY = 'Hearthstone（12组）'
SIGNATURE = 'Hearthstone（12组）全体成员'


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
        y = 34
        self.line(MARGIN, y + 12, PAGE_W - MARGIN, y + 12)
        self.setFillColor(TEXT_MUTED)
        self.setFont('SimHei', 8)
        self.drawString(MARGIN, y,
                        '第四次迭代实验报告 · %s' % GROUP_DISPLAY)
        self.drawRightString(PAGE_W - MARGIN, y,
                             '第 %d 页 / 共 %d 页' % (
                                 self._pageNumber, total))
        self.restoreState()


# ---------------------------------------------------------------------------
# Chart (required image for report requirement 1)
# ---------------------------------------------------------------------------

def make_token_chart(experiments, out_dir):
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
    accent2 = ACCENT_SECONDARY.hexval().replace('0x', '#')
    muted = TEXT_MUTED.hexval().replace('0x', '#')
    border = BORDER.hexval().replace('0x', '#')
    primary = TEXT_PRIMARY.hexval().replace('0x', '#')
    fmt = FuncFormatter(lambda x, _: f'{int(x):,}')
    by_id = {e['experiment_id']: e for e in experiments}
    pairs = [('E1', 'E2'), ('E3', 'E4'), ('E5', 'E6'), ('E7', 'E8')]

    fig, axes = plt.subplots(2, 2, figsize=(9.4, 8.2), dpi=200)
    fig.suptitle('图1  四对标准模式 / PTC 模式 Token 消耗对比',
                 fontsize=20, fontweight='bold', color=primary, y=0.985,
                 va='top')
    fig.text(0.5, 0.947,
             '深青 = 标准模式 (STANDARD)；绿色 = PTC 模式　·　'
             '数据来源：各实验 artifacts/<E>/usage_requests.jsonl 服务端 usage 汇总',
             ha='center', va='top', fontsize=10.8, color=muted)
    fig.subplots_adjust(left=0.095, right=0.985, top=0.855, bottom=0.135,
                        hspace=0.43, wspace=0.25)
    for ax, (a, b) in zip(axes.flat, pairs):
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
        ax.set_title('%s vs %s  %s · %s' % (
            a, b, ea['direction_label'], ea['task_scope']),
            fontsize=13.2, fontweight='bold', color=primary, pad=8)
        ax.set_xticks(x)
        ax.set_xticklabels(names, fontsize=10.4, color=primary)
        ax.yaxis.grid(True, color=border, linewidth=0.7, alpha=0.8, zorder=0)
        ax.set_axisbelow(True)
        for spine in ('top', 'right'):
            ax.spines[spine].set_visible(False)
        for spine in ('left', 'bottom'):
            ax.spines[spine].set_color(border)
            ax.spines[spine].set_linewidth(0.8)
        ax.tick_params(axis='y', labelsize=9.2, length=2.5, color=border)
        ax.yaxis.set_major_formatter(fmt)
        max_val = max(sv + pv) or 1
        ax.set_ylim(0, max_val * 1.20)
        for bars in (bars1, bars2):
            for bar in bars:
                v = bar.get_height()
                ax.text(bar.get_x() + bar.get_width() / 2, v + max_val * 0.02,
                        f'{int(v):,}', ha='center', va='bottom',
                        fontsize=9.0, color=primary)
        delta = pv[-1] - sv[-1]
        pct = delta / sv[-1] * 100 if sv[-1] else 0
        sign = '+' if delta >= 0 else ''
        color = SUCCESS.hexval().replace('0x', '#') if delta < 0 \
            else ERROR.hexval().replace('0x', '#')
        ax.text(0.02, -0.25,
                '总 Token 变化：%s%s（%s%.1f%%）' % (
                    sign, f'{int(delta):,}', sign, pct),
                transform=ax.transAxes, fontsize=10.0, color=color,
                fontweight='bold')
    path = os.path.join(out_dir, 'fig_token_comparison.png')
    fig.savefig(path, bbox_inches='tight', pad_inches=0.12)
    plt.close(fig)
    return path


# ---------------------------------------------------------------------------
# Body PDF (only report-required sections)
# ---------------------------------------------------------------------------

def build_body(experiments, chart, prompts, body_path):
    by_id = {e['experiment_id']: e for e in experiments}

    body = ParagraphStyle(
        'Body', fontName='SimHei', fontSize=10.4, leading=16.6,
        textColor=TEXT_PRIMARY, alignment=TA_JUSTIFY,
        firstLineIndent=20.8, spaceAfter=3, wordWrap='CJK')
    body_ni = ParagraphStyle('BodyNI', parent=body, firstLineIndent=0)
    bullet = ParagraphStyle(
        'Bullet', parent=body_ni, leftIndent=15, bulletIndent=3,
        spaceAfter=2.5, leading=16.2, bulletFontName='DejaVuSans',
        bulletFontSize=7.6, bulletColor=ACCENT)
    h1 = ParagraphStyle(
        'H1', fontName='Microsoft YaHei-Bold', fontSize=17.5,
        leading=23.5, textColor=TEXT_PRIMARY, spaceBefore=12,
        spaceAfter=4)
    h2 = ParagraphStyle(
        'H2', fontName='Microsoft YaHei-Bold', fontSize=12.2,
        leading=17.2, textColor=ACCENT, spaceBefore=9, spaceAfter=3)
    cap = ParagraphStyle(
        'Caption', fontName='SimHei', fontSize=8.8, leading=12.4,
        textColor=TEXT_MUTED, alignment=TA_CENTER, spaceBefore=2,
        spaceAfter=7)
    cap_left = ParagraphStyle('CaptionLeft', parent=cap, alignment=TA_LEFT,
                              spaceAfter=3)
    cell = ParagraphStyle(
        'Cell', fontName='SimHei', fontSize=9.0, leading=12.2,
        textColor=TEXT_PRIMARY, wordWrap='CJK')
    cell_c = ParagraphStyle('CellCenter', parent=cell, alignment=TA_CENTER)
    head_c = ParagraphStyle(
        'HeadCell', fontName='SimHei', fontSize=8.9, leading=12.0,
        textColor=base.TABLE_HEADER_TEXT, alignment=TA_CENTER, wordWrap='CJK')
    prompt_style = ParagraphStyle(
        'PromptText', fontName='SimHei', fontSize=8.6, leading=12.6,
        textColor=TEXT_PRIMARY, alignment=TA_LEFT, wordWrap='CJK',
        leftIndent=8, rightIndent=4, spaceBefore=2, spaceAfter=7)

    doc = SimpleDocTemplate(
        body_path, pagesize=A4, leftMargin=MARGIN, rightMargin=MARGIN,
        topMargin=MARGIN, bottomMargin=MARGIN + 12,
        title='第四次迭代实验报告（E1–E8 Harness/PTC 对照）',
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
                    cell_size=9.0, head_size=8.9):
        cap_para = Paragraph(base.esc(caption_text), cap_left) \
            if caption_text else None
        cstyle = ParagraphStyle('CellDyn', parent=cell, fontSize=cell_size,
                                leading=cell_size + 3.0)
        cstyle_c = ParagraphStyle('CellDynC', parent=cstyle,
                                  alignment=TA_CENTER)
        hstyle = ParagraphStyle('HeadDyn', parent=head_c, fontSize=head_size,
                                leading=head_size + 2.8)
        data = [[Paragraph(base.esc(h).replace('\n', '<br/>'), hstyle)
                 for h in headers]]
        for row in rows:
            data.append([Paragraph(base.esc(c), cstyle_c) for c in row])
        widths = [CONTENT_W * r for r in ratios]
        tbl = Table(data, colWidths=widths, hAlign='CENTER', repeatRows=1)
        tbl.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), base.TABLE_HEADER_COLOR),
            ('TEXTCOLOR', (0, 0), (-1, 0), base.TABLE_HEADER_TEXT),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('ALIGN', (0, 0), (-1, 0), 'CENTER'),
            ('LEFTPADDING', (0, 0), (-1, -1), 5),
            ('RIGHTPADDING', (0, 0), (-1, -1), 5),
            ('TOPPADDING', (0, 0), (-1, -1), 3.2),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 3.2),
            ('GRID', (0, 0), (-1, -1), 0.45, BORDER),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1),
             [base.TABLE_ROW_EVEN, base.TABLE_ROW_ODD]),
            ('LINEBELOW', (0, 0), (-1, 0), 0.8, ACCENT),
        ]))
        if cap_para is not None and len(rows) <= 5:
            story.append(KeepTogether([cap_para, tbl]))
        else:
            if cap_para is not None:
                story.append(cap_para)
            story.append(tbl)
        story.append(Spacer(1, 7))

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

    def h2_block(title, cond=130):
        story.append(CondPageBreak(cond))
        story.append(Paragraph(base.esc(title), h2))

    # ---- Title ----
    story.append(Paragraph(base.esc('第四次迭代实验报告'), ParagraphStyle(
        'DocTitle', fontName='Microsoft YaHei-Bold', fontSize=21,
        leading=28, textColor=TEXT_PRIMARY, spaceAfter=2)))
    story.append(Paragraph(base.esc('Harness 与 PTC 对照实验（E1–E8）'),
                           ParagraphStyle(
                               'DocSub', fontName='Microsoft YaHei',
                               fontSize=12, leading=17, textColor=ACCENT,
                               spaceAfter=5)))
    para('课程组号：%s　所选任务：PCA 降维、K-means 聚类（各含专项与十类型批量）'
         % GROUP_DISPLAY, body_ni)
    para('统一配置：模型 qwen3.8-flash（max_tokens=8192）；数据 movielens-1m-v2-clean-v1、'
         '画像 profile-iter4-v1、划分 split-iter4-v1；同一任务的标准/PTC 使用相同的冻结 '
         'Prompt、模型、参数与单类型工具版本。', body_ni)

    # ---- 1. Results: chart + table + prompts ----
    h1_block('一、实验结果：图片、任务与 Token 消耗')
    h2_block('1.1 八组实验结果图（所选任务与两种模式 Token 消耗）', cond=430)
    from PIL import Image as PILImage
    im = PILImage.open(chart)
    h = min(375, CONTENT_W * im.height / float(im.width))
    w = CONTENT_W if h == 375 or CONTENT_W * im.height / float(im.width) <= 375 \
        else 375 * im.width / float(im.height)
    img = Image(chart, width=w, height=h)
    img.hAlign = 'CENTER'
    story.append(CondPageBreak(h + 30))
    story.append(img)
    caption('图 1  八组实验结果：PCA 与 K-means 的专项/批量任务在标准模式与 PTC 模式下的 '
            '输入、输出与总 Token 消耗（色彩含义见图中说明）')

    h2_block('1.2 八组所选任务与 Token 消耗表', cond=250)
    task_labels = {
        ('evaluate_pca_for_genre', '专项 Action'): 'PCA 专项 Action',
        ('evaluate_pca_for_genre', '十类型批量'): 'PCA 批量（十类）',
        ('evaluate_kmeans_for_genre', '专项 Action'): 'K-means 专项 Action',
        ('evaluate_kmeans_for_genre', '十类型批量'): 'K-means 批量（十类）',
    }
    rows = []
    for e in experiments:
        rows.append([
            e['experiment_id'],
            task_labels.get((e['tool_name'], e['task_scope']),
                            '%s · %s' % (e['direction_label'], e['task_scope'])),
            e['mode'], e['prompt_id'],
            str(e['usage']['model_request_count']),
            data_mod._fmt_int(e['usage']['input_tokens_total']),
            data_mod._fmt_int(e['usage']['output_tokens_total']),
            data_mod._fmt_int(e['usage']['total_tokens_total']),
        ])
    table_block(
        ['组', '所选任务', '模式', 'Prompt', '模型\n请求', '输入\nToken',
         '输出\nToken', '总\nToken'],
        rows,
        [0.06, 0.22, 0.10, 0.11, 0.08, 0.14, 0.14, 0.14],
        caption_text='表 1  八组实验所选任务、Prompt 与两种模式 Token 消耗（服务端真实 usage）',
        cell_size=8.6, head_size=8.4)
    para('说明：E1/E2（P-PCA-S）与 E3/E4（P-PCA-B）分别使用逐字一致的同一 Prompt；'
         'E5/E6（P-KM-S）与 E7/E8（P-KM-B）同理。E3/E7 标准批量每类调用一次、共 11 次模型'
         '请求；PTC 批量在程序中循环调用 10 次、仅 2 次模型请求。', body_ni)

    h2_block('1.3 四个任务使用的 Prompt（标准 / PTC 配对逐字一致）', cond=150)
    prompt_titles = [
        ('P-PCA-S', 'PCA 专项（Action）', 'E1 / E2', 'E1'),
        ('P-PCA-B', 'PCA 十类型批量', 'E3 / E4', 'E3'),
        ('P-KM-S', 'K-means 专项（Action）', 'E5 / E6', 'E5'),
        ('P-KM-B', 'K-means 十类型批量', 'E7 / E8', 'E7'),
    ]
    for pid, task, groups, exp_id in prompt_titles:
        text = prompts[exp_id]
        story.append(CondPageBreak(80))
        para('%s · %s（%s，渲染后 Prompt 全文如下）' % (pid, task, groups), h2)
        story.append(Paragraph(
            base.esc(text).replace('\n', '<br/>'), prompt_style))

    # ---- 2. PTC analysis ----
    h1_block('二、PTC 适合的任务特点与 Token 节省分析')
    h2_block('2.1 哪些任务中的 Token 节省更明显')
    bullet_item(
        '批量任务节省显著：PCA 批量 E3→E4 总 Token 从 87,453 降至 25,934'
        '（-70.3%），输入 Token 从 82,708 降至 12,300（-85.1%）；K-means 批量 '
        'E7→E8 总 Token 从 85,212 降至 25,734（-69.8%），输入 Token 从 79,900 '
        '降至 11,127（-86.1%）。标准批量需 11 次模型请求，PTC 批量仅 2 次。')
    bullet_item(
        '专项任务未节省且增加：PCA 专项 E1→E2 总 Token 从 5,460 增至 9,634'
        '（+76.4%）；K-means 专项 E5→E6 从 5,171 增至 9,886（+91.2%）。')
    bullet_item(
        '输出 Token 在所有 PTC 组均上升：E2/E4/E6/E8 分别为 6,605 / 13,634 / '
        '6,092 / 14,607，而对应标准组为 1,927 / 4,745 / 1,711 / 5,312；PTC 需要'
        '生成 TypeScript 程序并理解执行结果，输出（含推理）Token 明显增加。')
    h2_block('2.2 原因分析：PTC 适合的任务特点')
    para('批量标准模式的成本核心是“中间结果重复进入上下文”：模型逐类调用工具后，'
         '每份完整报告（含候选评估、簇统计及核查明细）都要作为工具消息回传，并在'
         '后续请求中反复携带，导致输入 Token 随轮次累积到 8 万量级；虽然服务端提示'
         '缓存命中较多（E3/E7 缓存命中 65,536 / 61,696），输入总量仍然很高。PTC '
         '模式让程序在本地循环十次、只把每类摘要传给模型，模型只需 2 次请求，因此'
         '输入 Token 降低约 85%，足以抵消生成程序增加的输出 Token，使总 Token '
         '下降约 70%。')
    para('专项任务只有一份工具报告，标准模式只需 2 次请求即可完成，输入 Token 本来'
         '就小（约 3.5k）。PTC 仍需生成程序并理解执行结果，输出 Token 增加约 '
         '4.4k–4.7k，却没有大规模中间结果可省，最终使总 Token 反而上升。')
    bullet_item(
        'PTC 更适合的任务特点：同一工具需要多次重复调用；工具返回的中间结果较大、'
        '需要程序内循环、筛选、汇总或批量校验；把完整明细留在磁盘、只向模型回传'
        '必要摘要能显著减少上下文重复。')
    bullet_item(
        'PTC 不占优的任务特点：单次调用、单份小结果、无需程序化汇总的简单任务；'
        '生成程序本身的输出/推理成本无法被中间结果节省抵消时，总 Token 反而增加。')

    # ---- 3. Harness role ----
    h1_block('三、对 Harness 在大数据分析任务中作用的理解')
    bullet_item(
        '统一工具契约：标准与 PTC 共用同一注册表和 invokeTool 适配器，对工具名、'
        '入参、版本、统一信封与报告落盘路径做一致约束，防止模型绕过业务工具或伪造结果。')
    bullet_item(
        '受控执行与安全隔离：PTC TypeScript 在受限 Node 环境中运行，只暴露白名单'
        '工具，静态检查危险文件/网络/Shell 语法并设置超时，失败时保留已完成调用'
        '与错误轨迹。')
    bullet_item(
        '上下文治理：Harness 决定回传模型的字段粒度（完整报告 vs 程序摘要），在'
        '批量大数据分析中显著降低重复上下文与 Token，同时把完整报告与明细留在'
        '磁盘便于审计。')
    bullet_item(
        '可追溯统计与结果真实性：逐请求记录 input/output/total tokens、request_id、'
        '响应模型、时间戳和原始 usage 子字段，并记录工具调用次数、耗时、状态与'
        '报告引用；工具返回非 SUCCESS、调用数/类型顺序不符或超时均如实呈现，不用 '
        'mock 或估算值伪装成功。')

    doc.build(story, canvasmaker=NumberedCanvas)
    return body_path


# ---------------------------------------------------------------------------
# Cover + merge
# ---------------------------------------------------------------------------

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
        'summary': '本报告用图片与数据展示降维（PCA）和聚类（K-means）两个方向、'
                   '专项与批量两类任务在标准模式与 PTC 模式下的 Token 消耗对比，'
                   '并总结 PTC 适合的任务特点及 Harness 在大数据分析任务中的作用。',
        'meta': '课程组号：%s<br/>署名：%s<br/>日期：2026-12-18' % (
            GROUP_DISPLAY, SIGNATURE),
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
        '/Title': '第四次迭代实验报告（E1–E8 Harness/PTC 对照）',
        '/Author': SIGNATURE,
        '/Subject': '迭代四 Harness 与 PTC 对照实验报告',
        '/Creator': 'ReportLab (PDF Skill)',
    })
    tmp_out = final_path + '.tmp.pdf'
    with open(tmp_out, 'wb') as f:
        writer.write(f)
    os.replace(tmp_out, final_path)
    return final_path


def load_prompts(root, run_prefix):
    prompts = {}
    for exp_id in ('E1', 'E3', 'E5', 'E7'):
        run_dir = data_mod.discover_run_dir(root, exp_id, run_prefix)
        path = os.path.join(run_dir, 'artifacts', exp_id, 'prompt.txt')
        with open(path, 'r', encoding='utf-8') as f:
            prompts[exp_id] = f.read()
    return prompts


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='生成只包含报告要求内容的迭代四实验报告 PDF')
    parser.add_argument('--run-prefix', default='iter4-20261218-')
    parser.add_argument('--root', default=_REPO)
    parser.add_argument('--out-dir', default=None)
    args = parser.parse_args(argv)
    root = os.path.abspath(args.root)
    out_dir = args.out_dir or os.path.join(root, 'reports', 'iter4')
    os.makedirs(out_dir, exist_ok=True)
    base.register_fonts()
    experiments = [data_mod.collect_experiment(root, e, args.run_prefix)
                   for e in data_mod.EXPERIMENTS]
    chart = make_token_chart(experiments, os.path.join(out_dir, 'figures'))
    prompts = load_prompts(root, args.run_prefix)

    tmp = tempfile.mkdtemp(prefix='iter4_pdf_final_')
    try:
        cover_path = os.path.join(tmp, 'cover.pdf')
        body_path = os.path.join(tmp, 'body.pdf')
        build_cover(cover_path)
        build_body(experiments, chart, prompts, body_path)
        final_path = os.path.join(out_dir, FINAL_PDF_NAME)
        merge_cover_body(cover_path, body_path, final_path)
    except Exception:
        print('temp_dir kept:', tmp)
        raise
    else:
        shutil.rmtree(tmp, ignore_errors=True)
    print(json.dumps({
        'ok': True,
        'pdf': final_path,
        'group': GROUP_DISPLAY,
        'chart': chart,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
