"""File-system names built from ids. Ids come from tokens and requests, so they are never used as paths
directly."""
from __future__ import annotations

import hashlib
import re

_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def path_segment(value: str) -> str:
    """A user or session id as one safe directory name: kept when it is plain, otherwise hashed."""
    return value if _SAFE_SEGMENT.match(value) else "h" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:40]
