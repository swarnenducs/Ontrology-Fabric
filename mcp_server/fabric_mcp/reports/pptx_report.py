"""PowerPoint report (python-pptx 1.0.2): title slide, one slide per section (tables split over several
slides, native editable charts), a final Definitions & Method slide per request, and the confidentiality
footer plus slide number on every slide."""
from __future__ import annotations

import io

from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
from pptx.enum.text import PP_ALIGN
from pptx.util import Emu, Inches, Pt

from fabric_mcp.reports.common import (
    chart_data,
    check_plan,
    fmt,
    method_lines,
    numeric_columns,
    report_file,
    rows_note,
    subtitle_line,
)
from fabric_mcp.tools.models import ReportDocumentSpec, ReportFile, ReportResult, ReportSection

ROWS_PER_SLIDE = 15
MAX_COLUMNS = 10
DARK = RGBColor(0x1F, 0x2A, 0x44)
GREY = RGBColor(0x59, 0x59, 0x59)
CHART_TYPES = {"bar": XL_CHART_TYPE.COLUMN_CLUSTERED, "line": XL_CHART_TYPE.LINE_MARKERS, "pie": XL_CHART_TYPE.PIE}


class _Deck:
    def __init__(self, footer: str) -> None:
        self.prs = Presentation()
        self.prs.slide_width, self.prs.slide_height = Inches(13.333), Inches(7.5)
        self.footer = footer
        self.blank = self.prs.slide_layouts[6]

    @property
    def width(self) -> Emu:
        return self.prs.slide_width

    def _text(self, slide, left, top, width, height, text: str, size: int, *, bold=False, color=DARK,
              align=PP_ALIGN.LEFT):
        box = slide.shapes.add_textbox(left, top, width, height)
        tf = box.text_frame
        tf.word_wrap = True
        p = tf.paragraphs[0]
        p.alignment = align
        run = p.add_run()
        run.text = text
        run.font.size, run.font.bold, run.font.color.rgb = Pt(size), bold, color
        return box

    def slide(self, heading: str | None = None):
        s = self.prs.slides.add_slide(self.blank)
        if heading:
            self._text(s, Inches(0.5), Inches(0.3), self.width - Inches(1), Inches(0.8), heading, 26, bold=True)
        n = len(self.prs.slides)
        self._text(s, Inches(0.5), Inches(6.95), self.width - Inches(2), Inches(0.4), self.footer, 9, color=GREY)
        self._text(s, self.width - Inches(1.4), Inches(6.95), Inches(0.9), Inches(0.4), str(n), 9, color=GREY,
                   align=PP_ALIGN.RIGHT)
        return s

    def note(self, slide, text: str) -> None:
        self._text(slide, Inches(0.5), Inches(6.5), self.width - Inches(1), Inches(0.4), text, 11, color=GREY)

    def bytes(self) -> bytes:
        buf = io.BytesIO()
        self.prs.save(buf)
        return buf.getvalue()


def _bullets(deck: _Deck, heading: str, items: list[str]) -> None:
    s = deck.slide(heading)
    box = s.shapes.add_textbox(Inches(0.7), Inches(1.3), deck.width - Inches(1.4), Inches(5.0))
    tf = box.text_frame
    tf.word_wrap = True
    for i, item in enumerate(items):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        run = p.add_run()
        run.text = f"• {item}"
        run.font.size, run.font.color.rgb = Pt(18), DARK
        p.space_after = Pt(8)


def _table(deck: _Deck, sec: ReportSection, res: ReportResult, max_rows: int) -> None:
    cols = res.columns[:MAX_COLUMNS]
    rows = res.rows[:max_rows]
    chunks = [rows[i:i + ROWS_PER_SLIDE] for i in range(0, len(rows), ROWS_PER_SLIDE)] or [[]]
    for n, chunk in enumerate(chunks):
        heading = sec.heading if len(chunks) == 1 else f"{sec.heading} ({n + 1}/{len(chunks)})"
        s = deck.slide(heading)
        frame = s.shapes.add_table(len(chunk) + 1, len(cols), Inches(0.5), Inches(1.2), deck.width - Inches(1),
                                   Inches(0.3) * (len(chunk) + 1))
        t = frame.table
        for j, c in enumerate(cols):
            t.cell(0, j).text = c
        for i, row in enumerate(chunk, start=1):
            for j in range(len(cols)):
                t.cell(i, j).text = fmt(row[j])
        numeric = numeric_columns(res)
        for i in range(len(chunk) + 1):
            for j in range(len(cols)):
                for p in t.cell(i, j).text_frame.paragraphs:
                    if j in numeric:
                        p.alignment = PP_ALIGN.RIGHT
                    for r in p.runs:
                        r.font.size = Pt(10)
        notes = [x for x in (rows_note(res, len(rows)) if n == len(chunks) - 1 else None,
                             f"{len(res.columns) - MAX_COLUMNS} more columns are in the PDF report."
                             if len(res.columns) > MAX_COLUMNS and n == 0 else None) if x]
        if notes:
            deck.note(s, " ".join(notes))


def _chart(deck: _Deck, sec: ReportSection, res: ReportResult) -> None:
    assert sec.chart is not None and sec.chart.x is not None
    data = chart_data(res, sec.chart.x, sec.chart.y)
    cd = CategoryChartData()
    cd.categories = data.categories
    for name, values in data.series:
        cd.add_series(name, values)
    s = deck.slide(sec.heading)
    chart = s.shapes.add_chart(CHART_TYPES[sec.chart.type], Inches(0.7), Inches(1.2), deck.width - Inches(1.4),
                               Inches(5.2), cd).chart
    chart.has_title = False  # the slide heading names the chart
    if sec.chart.type != "pie":
        chart.plots[0].vary_by_categories = False  # one colour per series, not per bar
        labels = chart.value_axis.tick_labels
        labels.number_format, labels.number_format_is_linked = "#,##0", False
    chart.has_legend = sec.chart.type == "pie" or len(data.series) > 1
    if chart.has_legend:
        chart.legend.position, chart.legend.include_in_layout = XL_LEGEND_POSITION.BOTTOM, False
    if data.shown < data.total:
        deck.note(s, f"Chart shows the first {data.shown} of {data.total:,} rows.")


def build_pptx(spec: ReportDocumentSpec, results: list[ReportResult], *, data_mode: str, footer: str,
               max_table_rows: int) -> ReportFile:
    by_id = check_plan(spec, results)
    deck = _Deck(footer)

    s = deck.slide()
    deck._text(s, Inches(0.8), Inches(2.4), deck.width - Inches(1.6), Inches(1.4), spec.title, 40, bold=True)
    deck._text(s, Inches(0.8), Inches(3.9), deck.width - Inches(1.6), Inches(0.8), subtitle_line(spec, data_mode), 16,
               color=GREY)

    for sec in spec.sections:
        if sec.kind == "text":
            s = deck.slide(sec.heading)
            deck._text(s, Inches(0.7), Inches(1.3), deck.width - Inches(1.4), Inches(5.0), sec.text or "", 18)
        elif sec.kind == "bullets":
            _bullets(deck, sec.heading, sec.bullets)
        elif sec.kind == "table":
            _table(deck, sec, by_id[sec.request_id or ""], max_table_rows)
        else:
            _chart(deck, sec, by_id[sec.request_id or ""])

    for entry in spec.definitions_and_method:
        s = deck.slide("Definitions & Method")
        lines = method_lines(entry)
        frame = s.shapes.add_table(len(lines), 2, Inches(0.5), Inches(1.2), deck.width - Inches(1), Inches(0.4) * len(lines))
        t = frame.table
        t.first_row = False  # label/value rows, no header row
        t.columns[0].width = Inches(2.2)
        t.columns[1].width = deck.width - Inches(1) - Inches(2.2)
        for i, (label, value) in enumerate(lines):
            t.cell(i, 0).text, t.cell(i, 1).text = label, value
            for j in (0, 1):
                for p in t.cell(i, j).text_frame.paragraphs:
                    for r in p.runs:
                        r.font.size, r.font.bold = Pt(12), j == 0

    content = deck.bytes()
    return report_file("pptx", spec.title, content, len(deck.prs.slides))
