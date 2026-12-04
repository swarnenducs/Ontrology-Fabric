"""Compare two result sets for NL-03 (key join + float-tolerant values; alias-tolerant columns)."""
from __future__ import annotations

from collections import Counter
from typing import Any


def _norm_cell(v: Any, *, as_metric: bool = False) -> Any:
    """Normalize a cell. Business keys stay strings (keep zero-padding); metrics use float rounding."""
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        if as_metric:
            return round(float(v), 2)  # percent / money: 2 dp is enough for NL-03
        # Integer-like keys from SQLite (e.g. AGREEMENT_NUM read as int) → digit string
        if isinstance(v, int) or (isinstance(v, float) and v.is_integer()):
            return str(int(v))
        return round(float(v), 2)
    if isinstance(v, str):
        s = v.strip()
        if not as_metric:
            if s.isdigit() or (s.startswith("-") and s[1:].isdigit()):
                return str(int(s))
            return s
        try:
            return round(float(s), 2)
        except ValueError:
            return s
    return str(v)


def _tokens(name: str) -> set[str]:
    return {t for t in name.lower().replace("-", "_").split("_") if len(t) > 1}


def _find_col(wanted: str, columns: list[str], aliases: dict[str, list[str]] | None = None) -> int | None:
    """Resolve a column by exact name, configured alias, substring, or unique token-overlap score."""
    wanted_l = wanted.lower()
    lower = [c.lower() for c in columns]
    if wanted_l in lower:
        return lower.index(wanted_l)
    for alias in (aliases or {}).get(wanted, []) + (aliases or {}).get(wanted_l, []):
        if alias.lower() in lower:
            return lower.index(alias.lower())
    ends = [i for i, c in enumerate(lower) if c.endswith(wanted_l) or wanted_l.endswith(c)]
    if len(ends) == 1:
        return ends[0]
    contains = [i for i, c in enumerate(lower) if wanted_l in c or c in wanted_l]
    if len(contains) == 1:
        return contains[0]
    # CLAIM_FINALISED_AGREEMENT ↔ agreement_number; CLAIM_PROD_NUM ↔ product_number
    wanted_toks = _tokens(wanted)
    synonyms = {"num": {"number", "num", "id"}, "number": {"num", "number", "id"},
                "prod": {"product", "prod"}, "product": {"prod", "product"},
                "desc": {"description", "desc"}, "description": {"desc", "description"}}
    scores: list[tuple[int, int]] = []
    for i, c in enumerate(lower):
        col_toks = _tokens(c)
        expanded = set(col_toks)
        for t in list(col_toks):
            expanded |= synonyms.get(t, set())
        score = len(wanted_toks & expanded)
        # Prefer sharing the distinctive last token (AGREEMENT, PROD, …)
        if wanted_toks and next(iter(reversed(list(wanted_toks)))) in expanded:
            score += 1
        if score:
            scores.append((score, i))
    if not scores:
        return None
    scores.sort(reverse=True)
    if len(scores) == 1 or scores[0][0] > scores[1][0]:
        return scores[0][1]
    return None


def _is_number(v: Any) -> bool:
    if isinstance(v, bool) or v is None:
        return False
    if isinstance(v, (int, float)):
        return True
    if isinstance(v, str):
        try:
            float(v)
            return True
        except ValueError:
            return False
    return False


def _project(columns: list[str], rows: list[list[Any]], keys: list[str],
             value_names: list[str],
             aliases: dict[str, list[str]] | None = None) -> tuple[list[tuple[Any, ...]], str | None]:
    key_idx: list[int] = []
    for k in keys:
        i = _find_col(k, columns, aliases)
        if i is None:
            return [], f"missing key column {k!r} in {columns}"
        key_idx.append(i)

    val_idx: list[int] = []
    for v in value_names:
        i = _find_col(v, columns, aliases)
        if i is not None:
            val_idx.append(i)
            continue
        # Alias fallback: leftover numeric columns not used as keys
        used = set(key_idx) | set(val_idx)
        numeric_cols = []
        for ci, col in enumerate(columns):
            if ci in used:
                continue
            sample = next((row[ci] for row in rows if ci < len(row) and row[ci] is not None), None)
            if sample is not None and _is_number(sample):
                numeric_cols.append(ci)
        if len(numeric_cols) == 1:
            val_idx.append(numeric_cols[0])
        elif len(value_names) == 1 and numeric_cols:
            # Prefer a column whose name shares a token with the wanted value name
            tokens = {t for t in v.lower().replace("-", "_").split("_") if len(t) > 2}
            scored = sorted(
                numeric_cols,
                key=lambda ci: -sum(1 for t in tokens if t in columns[ci].lower()),
            )
            val_idx.append(scored[0])
        else:
            return [], f"missing value column {v!r} in {columns}"

    out = []
    for row in rows:
        key = tuple(_norm_cell(row[i], as_metric=False) if i < len(row) else None for i in key_idx)
        vals = tuple(_norm_cell(row[i], as_metric=True) if i < len(row) else None for i in val_idx)
        out.append(key + vals)
    return out, None


def result_match(
    got_columns: list[str],
    got_rows: list[list[Any]],
    ref_columns: list[str],
    ref_rows: list[list[Any]],
    match_on: list[str],
    *,
    max_rows: int | None = 500,
    match_keys: list[str] | None = None,
    match_aliases: dict[str, list[str]] | None = None,
) -> tuple[bool, str]:
    """Bag equality on ``match_on`` columns.

    When ``match_keys`` is set, those columns are required keys and the remaining ``match_on``
    entries are values that may be matched to aliased numeric columns in the model result.
    """
    if not match_on:
        return False, "no match_on columns configured"
    got_rows = got_rows[:max_rows] if max_rows else got_rows
    ref_rows = ref_rows[:max_rows] if max_rows else ref_rows

    if match_keys:
        keys = list(match_keys)
        values = [c for c in match_on if c not in keys]
        if not values:
            values = [c for c in match_on if c not in keys] or match_on[len(keys):]
    elif len(match_on) >= 2:
        # Heuristic: all but the last column are keys when the last looks like a metric.
        keys, values = match_on[:-1], match_on[-1:]
    else:
        keys, values = match_on, []

    got, err = _project(got_columns, got_rows, keys, values, match_aliases)
    if err:
        return False, err
    ref, err = _project(ref_columns, ref_rows, keys, values, match_aliases)
    if err:
        return False, err

    if Counter(got) == Counter(ref):
        return True, f"matched {len(got)} rows on keys={keys} values={values}"
    only_got = list((Counter(got) - Counter(ref)).elements())[:5]
    only_ref = list((Counter(ref) - Counter(got)).elements())[:5]
    return False, (f"row bags differ (got={len(got)} ref={len(ref)}); "
                   f"sample only_got={only_got!r} only_ref={only_ref!r}")
