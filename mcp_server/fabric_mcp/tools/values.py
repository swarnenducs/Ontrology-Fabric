"""Database values -> JSON values for tool outputs."""
from __future__ import annotations

import base64
import math
import uuid
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any


def json_value(v: Any) -> str | int | float | bool | None:
    """Decimals become numbers (float; display precision is ample for prices and amounts), dates and times
    ISO text, binary values base64 text. NaN/inf become None (JSON has no such numbers)."""
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, Decimal):
        return float(v) if v.is_finite() else None
    if isinstance(v, (datetime, date, time)):
        return v.isoformat()
    if isinstance(v, timedelta):
        return v.total_seconds()
    if isinstance(v, (bytes, bytearray, memoryview)):
        return base64.b64encode(bytes(v)).decode("ascii")
    if isinstance(v, uuid.UUID):
        return str(v)
    return str(v)


def json_rows(rows: list[tuple[Any, ...]] | list[list[Any]]) -> list[list[str | int | float | bool | None]]:
    return [[json_value(v) for v in r] for r in rows]
