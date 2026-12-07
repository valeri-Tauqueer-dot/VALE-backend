"""Small helpers: time, hashing, formatting."""
from __future__ import annotations

import hashlib
import math
import time
from datetime import datetime, timezone
from typing import Any, Optional

INTERVALS = {"1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "2h": 7200, "4h": 14400,
             "6h": 21600, "12h": 43200, "1d": 86400, "1w": 604800}
_NAMES = {v: k for k, v in INTERVALS.items()}


def now() -> float:
    return time.time()


def iso(ts: Optional[float]) -> Optional[str]:
    if ts is None or ts != ts:
        return None
    try:
        return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")
    except (OverflowError, OSError, ValueError):
        return None


def interval_name(seconds: Optional[float]) -> Optional[str]:
    if not seconds:
        return None
    s = int(round(seconds))
    if s in _NAMES:
        return _NAMES[s]
    if s % 86400 == 0:
        return f"{s // 86400}d"
    if s % 3600 == 0:
        return f"{s // 3600}h"
    if s % 60 == 0:
        return f"{s // 60}m"
    return f"{s}s"


def parse_interval(text: Any) -> Optional[int]:
    """'4h' -> 14400, '15m' -> 900, '1d' -> 86400. None when it is not an interval."""
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return int(text) if text > 0 else None
    t = str(text).strip().lower().replace(" ", "")
    if t in INTERVALS:
        return INTERVALS[t]
    unit = {"s": 1, "sec": 1, "m": 60, "min": 60, "h": 3600, "hr": 3600, "hour": 3600, "d": 86400, "day": 86400,
            "w": 604800, "wk": 604800, "week": 604800}
    num, i = "", 0
    while i < len(t) and (t[i].isdigit() or t[i] == "."):
        num += t[i]
        i += 1
    u = t[i:] if t[i:] in unit else t[i:].rstrip("s")
    if not num or u not in unit:
        return None
    try:
        v = float(num) * unit[u]
    except ValueError:
        return None
    return int(v) if v > 0 else None


def fingerprint(*parts: Any, n: int = 6) -> str:
    return hashlib.blake2b("\x1f".join(str(p) for p in parts).encode("utf-8", "ignore"), digest_size=n).hexdigest()


def clip(text: Any, n: int = 160) -> str:
    s = str(text)
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def r(x: Any, nd: int = 4) -> Any:
    """Round a float for output; leave everything else alone. NaN and inf become None."""
    if isinstance(x, float):
        return None if (x != x or math.isinf(x)) else round(x, nd)
    return x


def money(x: Optional[float]) -> str:
    if x is None or x != x:
        return "n/a"
    a = abs(x)
    nd = 0 if a >= 1000 else 2 if a >= 1 else 4 if a >= 0.01 else 6
    return f"{x:,.{nd}f}"


def jsonable(x: Any, depth: int = 0) -> Any:
    """Make a result safe for JSON: NaN and inf become None, tuples and sets become lists, keys become text."""
    if depth > 30:
        return None
    if isinstance(x, float):
        return None if (x != x or math.isinf(x)) else x
    if x is None or isinstance(x, (str, int, bool)):
        return x
    if isinstance(x, dict):
        return {str(k): jsonable(v, depth + 1) for k, v in x.items()}
    if isinstance(x, (list, tuple, set, frozenset)):
        return [jsonable(v, depth + 1) for v in x]
    return str(x)
