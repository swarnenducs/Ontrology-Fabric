"""What the PPTX and PDF reports share: checking the plan against the results, formatting values, the
Definitions & Method content and the confidentiality footer (plan.md §10, report tools)."""
from __future__ import annotations

import base64
import hashlib
import re
from dataclasses import dataclass
from datetime import date

from fabric_mcp.tools.models import MethodEntry, ReportDocumentSpec, ReportFile, ReportResult, Scalar

MAX_CHART_POINTS = 25  # categories plotted; the table section shows the rest
DATA_MODE_LABEL = {"local_mirror": "Synthetic data (local mirror), not real Fabric data", "fabric": "Fabric Gold layer"}
CONTENT_TYPES = {"pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                 "pdf": "application/pdf"}


class ReportInputError(ValueError):
    """The document plan does not fit the results it was given (shown to the caller)."""


@dataclass(frozen=True)
class ChartData:
    categories: list[str]
    series: list[tuple[str, list[float | None]]]
    shown: int
    total: int


def check_plan(spec: ReportDocumentSpec, results: list[ReportResult]) -> dict[str, ReportResult]:
    """Every table/chart section points at a supplied result; chart columns exist and are numeric."""
    by_id: dict[str, ReportResult] = {}
    for r in results:
        if r.request_id in by_id:
            raise ReportInputError(f"result {r.request_id} was given twice")
        by_id[r.request_id] = r
    for s in spec.sections:
        if s.kind not in ("table", "chart"):
            continue
        res = by_id.get(s.request_id or "")
        if res is None:
            raise ReportInputError(f"section '{s.heading}' needs result {s.request_id}, which was not supplied")
        if s.kind == "chart":
            chart = s.chart
            assert chart is not None  # the model guarantees it
            if chart.x not in res.columns:
                raise ReportInputError(f"chart '{s.heading}': x column {chart.x!r} is not in result {res.request_id}")
            if not chart.y:
                raise ReportInputError(f"chart '{s.heading}' needs at least one y column")
            for y in chart.y:
                if y not in res.columns:
                    raise ReportInputError(f"chart '{s.heading}': y column {y!r} is not in result {res.request_id}")
                i = res.columns.index(y)
                if any(not _is_number(row[i]) for row in res.rows if row[i] is not None):
                    raise ReportInputError(f"chart '{s.heading}': column {y!r} is not numeric")
            if chart.type == "pie" and len(chart.y) != 1:
                raise ReportInputError(f"pie chart '{s.heading}' takes exactly one y column")
    return by_id


def _is_number(v: Scalar) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def fmt(v: Scalar) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "Yes" if v else "No"
    if isinstance(v, float):
        return f"{v:,.2f}"
    return str(v)


def chart_data(res: ReportResult, x: str, ys: list[str]) -> ChartData:
    xi = res.columns.index(x)
    rows = res.rows[:MAX_CHART_POINTS]
    series = [(y, [float(r[res.columns.index(y)]) if r[res.columns.index(y)] is not None else None for r in rows])
              for y in ys]
    return ChartData(categories=[fmt(r[xi]) for r in rows], series=series, shown=len(rows), total=len(res.rows))


def numeric_columns(res: ReportResult) -> set[int]:
    """Columns whose non-empty values are all numbers (right-aligned in tables)."""
    return {j for j in range(len(res.columns))
            if any(r[j] is not None for r in res.rows) and all(r[j] is None or _is_number(r[j]) for r in res.rows)}


def total_rows(res: ReportResult) -> int:
    return res.row_count if res.row_count is not None else len(res.rows)


def rows_note(res: ReportResult, shown: int) -> str | None:
    total = total_rows(res)
    if shown < total or res.truncated:
        more = " (the query hit its row cap)" if res.truncated else ""
        return f"Showing {shown:,} of {total:,} rows{more}."
    return None


def method_lines(entry: MethodEntry) -> list[tuple[str, str]]:
    """Label/value pairs of one Definitions & Method entry, in display order."""
    out = [("Question", entry.question), ("Request id", entry.request_id)]
    for label, values in (("Objects", entry.objects), ("Formulas", entry.formulas), ("Filters", entry.filters)):
        out.append((label, "; ".join(values) if values else "none"))
    out.append(("As of", entry.as_of or "not stated"))
    out.append(("Data", DATA_MODE_LABEL.get(entry.data_mode or "", entry.data_mode or "not stated")))
    return out


def subtitle_line(spec: ReportDocumentSpec, data_mode: str) -> str:
    parts = [p for p in (spec.subtitle, f"Generated {date.today().isoformat()}", DATA_MODE_LABEL.get(data_mode)) if p]
    return "  |  ".join(parts)


def file_name(title: str, ext: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9]+", "_", title).strip("_")[:60] or "report"
    return f"{stem}_{date.today().isoformat()}.{ext}"


def report_file(fmt_: str, title: str, content: bytes, pages: int) -> ReportFile:
    return ReportFile(format=fmt_, file_name=file_name(title, fmt_), content_type=CONTENT_TYPES[fmt_],
                      size_bytes=len(content), sha256=hashlib.sha256(content).hexdigest(), pages=pages,
                      content_base64=base64.b64encode(content).decode("ascii"))
