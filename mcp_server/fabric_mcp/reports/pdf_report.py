"""PDF report (reportlab 5.1.3): A4 landscape, title, sections (every result row in tables that repeat
their header on each page, vector charts), Definitions & Method at the end, and the confidentiality footer
plus page number on every page."""
from __future__ import annotations

import io
from xml.sax.saxutils import escape

from reportlab.graphics.charts.barcharts import VerticalBarChart
from reportlab.graphics.charts.legends import Legend
from reportlab.graphics.charts.linecharts import HorizontalLineChart
from reportlab.graphics.charts.piecharts import Pie
from reportlab.graphics.shapes import Drawing
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import KeepTogether, LongTable, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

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

PAGE = landscape(A4)
MARGIN = 1.5 * cm
PALETTE = [colors.HexColor(c) for c in ("#2F5597", "#C55A11", "#548235", "#7030A0", "#BF9000", "#00808C")]

_styles = getSampleStyleSheet()
H1 = ParagraphStyle("h1", parent=_styles["Title"], fontSize=24, leading=28, alignment=0)
H2 = ParagraphStyle("h2", parent=_styles["Heading2"], fontSize=15, leading=19, spaceBefore=10, spaceAfter=6)
BODY = ParagraphStyle("body", parent=_styles["BodyText"], fontSize=10.5, leading=14)
SMALL = ParagraphStyle("small", parent=BODY, fontSize=8.5, leading=10.5, textColor=colors.HexColor("#595959"))
CELL = ParagraphStyle("cell", parent=BODY, fontSize=7.5, leading=9)
CELL_NUM = ParagraphStyle("cellnum", parent=CELL, alignment=2)  # right-aligned numbers
CELL_HEAD = ParagraphStyle("cellhead", parent=CELL, fontName="Helvetica-Bold", textColor=colors.white)


def _p(text: str, style: ParagraphStyle) -> Paragraph:
    return Paragraph(escape(text), style)


def _grid(header_bg=colors.HexColor("#1F2A44")) -> TableStyle:
    return TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), header_bg),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#BFBFBF")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F2F2F2")]),
        ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
    ])


def _table(sec: ReportSection, res: ReportResult) -> list:
    width = PAGE[0] - 2 * MARGIN
    numeric = numeric_columns(res)
    data = [[_p(c, CELL_HEAD) for c in res.columns]] + [
        [_p(fmt(v), CELL_NUM if j in numeric else CELL) for j, v in enumerate(row)] for row in res.rows]
    t = LongTable(data, colWidths=[width / len(res.columns)] * len(res.columns), repeatRows=1)
    t.setStyle(_grid())
    out = [_p(sec.heading, H2), t]
    if note := rows_note(res, len(res.rows)):
        out.append(_p(note, SMALL))
    return out


def _chart(sec: ReportSection, res: ReportResult) -> list:
    assert sec.chart is not None and sec.chart.x is not None
    data = chart_data(res, sec.chart.x, sec.chart.y)
    w, h = PAGE[0] - 2 * MARGIN, 11 * cm
    d = Drawing(w, h)
    values = [[v if v is not None else 0 for v in vals] for _, vals in data.series]
    if sec.chart.type == "pie":
        c = Pie()
        c.x, c.y, c.width, c.height = w / 2 - 4 * cm, 1 * cm, 8 * cm, 8 * cm
        c.data, c.labels = values[0], data.categories
        for i in range(len(values[0])):
            c.slices[i].fillColor = PALETTE[i % len(PALETTE)]
        c.sideLabels = True
    else:
        c = VerticalBarChart() if sec.chart.type == "bar" else HorizontalLineChart()
        c.x, c.y, c.width, c.height = 1.8 * cm, 2.2 * cm, w - 3 * cm, h - 3.2 * cm
        c.data = values
        c.categoryAxis.categoryNames = data.categories
        c.categoryAxis.labels.angle, c.categoryAxis.labels.boxAnchor, c.categoryAxis.labels.fontSize = 30, "ne", 7
        c.valueAxis.labels.fontSize = 7
        c.valueAxis.labelTextFormat = lambda v: f"{v:,.0f}"
        c.valueAxis.valueMin = min(0, min((v for s in values for v in s), default=0))
        for i in range(len(values)):
            if sec.chart.type == "bar":
                c.bars[i].fillColor = PALETTE[i % len(PALETTE)]
            else:
                c.lines[i].strokeColor, c.lines[i].strokeWidth = PALETTE[i % len(PALETTE)], 1.5
        if len(values) > 1:
            legend = Legend()
            legend.x, legend.y, legend.fontSize = w - 6 * cm, h - 0.3 * cm, 8
            legend.colorNamePairs = [(PALETTE[i % len(PALETTE)], name) for i, (name, _) in enumerate(data.series)]
            d.add(legend)
    d.add(c)
    out = [_p(sec.heading, H2), d]
    if data.shown < data.total:
        out.append(_p(f"Chart shows the first {data.shown} of {data.total:,} rows.", SMALL))
    return [KeepTogether(out)]


def build_pdf(spec: ReportDocumentSpec, results: list[ReportResult], *, data_mode: str, footer: str,
              compress: bool = True) -> ReportFile:
    """``compress=False`` leaves page streams readable (tests check the text without a PDF reader)."""
    by_id = check_plan(spec, results)
    pages = {"n": 0}

    def on_page(canvas, doc) -> None:
        pages["n"] = doc.page
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.HexColor("#595959"))
        canvas.drawString(MARGIN, 0.8 * cm, footer)
        canvas.drawRightString(PAGE[0] - MARGIN, 0.8 * cm, f"Page {doc.page}")
        canvas.restoreState()

    story: list = [_p(spec.title, H1), _p(subtitle_line(spec, data_mode), SMALL), Spacer(1, 0.6 * cm)]
    for sec in spec.sections:
        if sec.kind == "text":
            story += [_p(sec.heading, H2), _p(sec.text or "", BODY)]
        elif sec.kind == "bullets":
            story += [_p(sec.heading, H2)] + [_p(f"• {b}", BODY) for b in sec.bullets]
        elif sec.kind == "table":
            story += _table(sec, by_id[sec.request_id or ""])
        else:
            story += _chart(sec, by_id[sec.request_id or ""])
        story.append(Spacer(1, 0.4 * cm))

    story += [PageBreak(), _p("Definitions & Method", H1)]
    for entry in spec.definitions_and_method:
        rows = [[_p(label, CELL_HEAD), _p(value, CELL)] for label, value in method_lines(entry)]
        t = Table(rows, colWidths=[4 * cm, PAGE[0] - 2 * MARGIN - 4 * cm])
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#1F2A44")),
            ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#BFBFBF")), ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]))
        story += [Spacer(1, 0.3 * cm), KeepTogether([t])]

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=PAGE, leftMargin=MARGIN, rightMargin=MARGIN, topMargin=MARGIN,
                            bottomMargin=1.6 * cm, title=spec.title, author="Gold Layer Assistant",
                            pageCompression=1 if compress else 0)
    doc.build(story, onFirstPage=on_page, onLaterPages=on_page)
    return report_file("pdf", spec.title, buf.getvalue(), pages["n"])
