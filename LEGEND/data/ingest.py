"""Ingestion: turn whatever the user or a provider supplied into clean columns.

Accepted: CSV / TSV / JSON text, a list of dicts, a list of lists (Binance-style klines), a dict of columns, or a dict
that holds one of those under 'candles', 'data', 'ohlcv', 'klines', 'values' or 'result'.
Nothing is invented: a row that cannot be read is dropped and counted, an assumption is written down as a warning.
"""
from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from ..core.models import Bars
from ..core.util import clip

_SYN = {
    "ts": ("time", "timestamp", "date", "datetime", "opentime", "opentimestamp", "t", "unix", "epoch", "dt", "day",
           "datetimeutc", "timeutc", "period", "starttime", "date_time"),
    "o": ("open", "o", "openprice", "first"),
    "h": ("high", "h", "highprice", "max"),
    "l": ("low", "l", "lowprice", "min"),
    "c": ("close", "c", "closeprice", "adjclose", "last", "price", "settle", "closeadj", "adjustedclose"),
    "v": ("volume", "vol", "v", "volumeusd", "volumebtc", "quantity", "qty", "basevolume", "tickvolume", "turnover", "volumeusdt"),
    "bid": ("bid", "bidprice", "bestbid"),
    "ask": ("ask", "askprice", "bestask", "offer"),
    "oi": ("openinterest", "oi"),
}
_LOOKUP = {name: key for key, names in _SYN.items() for name in names}
_CONTAINERS = ("candles", "data", "ohlcv", "klines", "values", "result", "bars", "prices", "rows")
_MISSING = {"", "-", "null", "none", "nan", "n/a", "na", "undefined"}
_DATE_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d", "%d-%b-%Y",
                 "%b %d, %Y", "%Y%m%d", "%Y%m%d%H%M")


@dataclass
class IngestResult:
    bars: Bars
    rows_in: int = 0
    rows_dropped: int = 0
    issues: Dict[str, int] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    columns: Dict[str, str] = field(default_factory=dict)
    tz_assumed: bool = False
    positional_columns: bool = False
    close_only: bool = False
    error: Optional[str] = None

    def note(self, kind: str, n: int = 1) -> None:
        self.issues[kind] = self.issues.get(kind, 0) + n


def _norm(name: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def _num(cell: Any) -> Optional[float]:
    if cell is None:
        return None
    if isinstance(cell, bool):
        return None
    if isinstance(cell, (int, float)):
        f = float(cell)
        return f if f == f and f not in (float("inf"), float("-inf")) else None
    s = str(cell).strip().strip('"').strip("'")
    try:
        f = float(s)
        return f if f == f and f not in (float("inf"), float("-inf")) else None
    except ValueError:
        pass
    if s.lower() in _MISSING:
        return None
    s = s.replace("$", "").replace("€", "").replace("£", "").replace("₹", "").replace(" ", "")
    pct = s.endswith("%")
    if pct:
        s = s[:-1]
    if "," in s and "." in s:
        s = s.replace(",", "") if s.rfind(".") > s.rfind(",") else s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", "") if re.fullmatch(r"-?\d{1,3}(,\d{3})+", s) else s.replace(",", ".")
    try:
        f = float(s)
    except ValueError:
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


def _epoch(f: float) -> Optional[float]:
    a = abs(f)
    if a < 3e9:
        return f
    if a < 3e12:
        return f / 1e3
    if a < 3e15:
        return f / 1e6
    if a < 3e18:
        return f / 1e9
    return None


def _detect_slash_order(samples: List[str]) -> str:
    """For dd/mm/yyyy versus mm/dd/yyyy: look at the whole column, not one value."""
    first_gt12 = second_gt12 = False
    for s in samples:
        m = re.match(r"^\s*(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})", s)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            first_gt12 |= a > 12
            second_gt12 |= b > 12
    if first_gt12 and not second_gt12:
        return "dmy"
    if second_gt12 and not first_gt12:
        return "mdy"
    return "ambiguous" if (not first_gt12 and not second_gt12) else "mixed"


class _TsParser:
    def __init__(self, samples: List[Any], res: IngestResult) -> None:
        self.res = res
        strs = [str(s) for s in samples[:200] if s is not None]
        nums = [_num(s) for s in samples[:200]]
        nums = [x for x in nums if x is not None]
        self.excel = bool(nums) and len(nums) >= 0.9 * len(strs) and all(20000 <= x <= 80000 for x in nums)
        self.slash = _detect_slash_order([s for s in strs if re.search(r"\d[/\-.]\d", s) and not re.match(r"^\d{4}[-/]", s)])
        if self.slash == "ambiguous":
            res.warnings.append("Dates like 03/04/2024 are ambiguous; month first was assumed.")
        elif self.slash == "mixed":
            res.warnings.append("Date formats are mixed in one column; some rows may be misread.")

    def parse(self, cell: Any) -> Optional[float]:
        if cell is None:
            return None
        if isinstance(cell, datetime):
            return (cell if cell.tzinfo else cell.replace(tzinfo=timezone.utc)).timestamp()
        f: Optional[float] = None
        if isinstance(cell, str):
            s0 = cell.strip()
            try:
                f = float(s0)
            except ValueError:
                f = None
            if f is not None and len(s0) in (8, 12) and s0.isdigit():
                f = None                                           # 20240131 is a date, not an epoch
        else:
            f = _num(cell)
        if f is not None:
            if self.excel:
                return (f - 25569.0) * 86400.0
            return _epoch(f)
        s = str(cell).strip().strip('"')
        if not s or s.lower() in _MISSING:
            return None
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00").replace("z", "+00:00"))
            if dt.tzinfo is None:
                self.res.tz_assumed = True
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            pass
        fmts: Tuple[str, ...] = _DATE_FORMATS
        if re.match(r"^\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4}", s):
            order = ("%d{0}%m{0}%Y", "%d{0}%m{0}%y") if self.slash == "dmy" else ("%m{0}%d{0}%Y", "%m{0}%d{0}%y")
            sep = re.search(r"[/\-.]", s).group(0)  # type: ignore[union-attr]
            fmts = tuple(o.format(sep) + t for o in order for t in ("", " %H:%M", " %H:%M:%S"))
        for fmt in fmts:
            try:
                dt = datetime.strptime(s, fmt)
                self.res.tz_assumed = True
                return dt.replace(tzinfo=timezone.utc).timestamp()
            except ValueError:
                continue
        return None


def _to_table(payload: Any, depth: int = 0) -> Tuple[Optional[List[str]], List[List[Any]], Optional[str]]:
    """Normalise every accepted shape to (header or None, rows, error)."""
    if depth > 3:
        return None, [], "payload is nested too deeply"
    if payload is None:
        return None, [], "no data was supplied"
    if isinstance(payload, (bytes, bytearray)):
        payload = payload.decode("utf-8", "ignore")
    if isinstance(payload, str):
        text = payload.strip()
        if not text:
            return None, [], "the data text is empty"
        if text[0] in "[{":
            try:
                return _to_table(json.loads(text), depth + 1)
            except (ValueError, RecursionError):
                pass
        lines = [ln for ln in text.splitlines() if ln.strip()]
        sample = lines[: min(8, len(lines))]
        counts = {d: [ln.count(d) for ln in sample] for d in (",", ";", "\t", "|")}
        best = max(counts, key=lambda d: (min(counts[d]) > 0 and len(set(counts[d])) == 1, min(counts[d])))
        if min(counts[best]) == 0:
            best = ","
        rows = [r for r in csv.reader(io.StringIO("\n".join(lines)), delimiter=best) if any(c.strip() for c in r)]
        if not rows:
            return None, [], "no rows could be read"
        first = rows[0]
        is_header = any(re.search(r"[A-Za-z]", c) and _num(c) is None and not re.match(r"^\d{4}-\d{2}-\d{2}", c.strip()) for c in first)
        return (first, rows[1:], None) if is_header else (None, rows, None)
    if isinstance(payload, dict):
        for key in _CONTAINERS:
            if key in payload and isinstance(payload[key], (list, dict, str)):
                return _to_table(payload[key], depth + 1)
        cols = {k: v for k, v in payload.items() if isinstance(v, (list, tuple))}
        if cols:
            names = list(cols)
            n = min(len(v) for v in cols.values())
            return names, [[cols[k][i] for k in names] for i in range(n)], None
        return None, [], "a dictionary was supplied but no candle list was found in it"
    if isinstance(payload, (list, tuple)):
        if not payload:
            return None, [], "the candle list is empty"
        if isinstance(payload[0], dict):
            names: List[str] = []
            for row in payload[:50]:
                for k in row:
                    if k not in names:
                        names.append(k)
            return names, [[row.get(k) for k in names] for row in payload], None
        if isinstance(payload[0], (list, tuple)):
            first = payload[0]
            if all(isinstance(c, str) and _num(c) is None for c in first):
                return list(first), [list(r) for r in payload[1:]], None
            return None, [list(r) for r in payload], None
        return None, [[x] for x in payload], None
    return None, [], f"unsupported data type: {type(payload).__name__}"


def parse_payload(payload: Any, max_rows: int = 250000) -> IngestResult:
    res = IngestResult(bars=Bars.empty())
    header, rows, err = _to_table(payload)
    if err:
        res.error = err
        return res
    res.rows_in = len(rows)
    if not rows:
        res.error = "no data rows were found"
        return res
    ncols = max(len(r) for r in rows[:50])
    idx: Dict[str, int] = {}
    if header:
        for i, name in enumerate(header):
            key = _LOOKUP.get(_norm(name))
            if key and key not in idx:
                idx[key] = i
                res.columns[key] = str(name)
        if "c" not in idx and "ts" not in idx and ncols >= 2:
            header = None
    if not header:
        res.positional_columns = True
        if ncols >= 6:
            idx = {"ts": 0, "o": 1, "h": 2, "l": 3, "c": 4, "v": 5}
        elif ncols == 5:
            idx = {"ts": 0, "o": 1, "h": 2, "l": 3, "c": 4}
        elif ncols == 2:
            idx = {"ts": 0, "c": 1}
        else:
            res.error = f"cannot tell which column is which ({ncols} columns and no header)"
            return res
        res.warnings.append("There was no header, so the column order timestamp, open, high, low, close, volume was assumed.")
        res.columns = {k: f"column {v + 1}" for k, v in idx.items()}
    if "ts" not in idx:
        res.error = "no timestamp column was found"
        return res
    if "c" not in idx:
        res.error = "no close price column was found"
        return res
    tsp = _TsParser([r[idx["ts"]] if idx["ts"] < len(r) else None for r in rows[:200]], res)
    close_only = not ({"o", "h", "l"} <= set(idx))
    res.close_only = close_only
    if close_only:
        res.warnings.append("Only closing prices were supplied, so highs, lows and ranges are not available.")
    T, O, H, L, C, V = [], [], [], [], [], []
    BID: List[float] = []
    ASK: List[float] = []
    OI: List[float] = []
    has_bid, has_ask, has_oi = "bid" in idx, "ask" in idx, "oi" in idx
    vol_missing = 0

    def cell(row: List[Any], key: str) -> Any:
        j = idx.get(key)
        return row[j] if j is not None and j < len(row) else None

    for row in rows[:max_rows * 2]:
        t = tsp.parse(cell(row, "ts"))
        c = _num(cell(row, "c"))
        if t is None or c is None:
            res.note("unreadable_rows")
            continue
        if close_only:
            o = h = l = c
        else:
            o, h, l = _num(cell(row, "o")), _num(cell(row, "h")), _num(cell(row, "l"))
            if o is None or h is None or l is None:
                res.note("incomplete_rows")
                continue
        v = _num(cell(row, "v")) if "v" in idx else None
        if v is None:
            vol_missing += 1
            v = 0.0
        T.append(t); O.append(o); H.append(h); L.append(l); C.append(c); V.append(v)
        if has_bid: BID.append(_num(cell(row, "bid")) or float("nan"))
        if has_ask: ASK.append(_num(cell(row, "ask")) or float("nan"))
        if has_oi: OI.append(_num(cell(row, "oi")) or float("nan"))
    res.rows_dropped = res.rows_in - len(T)
    if not T:
        res.error = "no valid candles could be read from the data"
        return res
    if len(T) > max_rows:
        res.warnings.append(f"Only the newest {max_rows} of {len(T)} candles are kept.")
    has_vol = "v" in idx and vol_missing < 0.5 * len(T) and any(x > 0 for x in V)
    res.bars = Bars(T, O, H, L, C, V, BID or None, ASK or None, OI or None, close_only, has_vol)
    if not has_vol:
        res.warnings.append("No usable volume was supplied, so volume-based analysis is not available.")
    if res.tz_assumed:
        res.warnings.append("The timestamps carry no time zone, so UTC was assumed.")
    if res.rows_dropped:
        res.warnings.append(f"{res.rows_dropped} of {res.rows_in} rows could not be used and were dropped.")
    return res


def find_candle_text(text: str, min_rows: int = 20) -> Optional[str]:
    """Find a block of candle-like CSV rows inside a longer message (for example pasted by the user)."""
    if not text or len(text) < 200:
        return None
    lines = text.splitlines()
    best: List[str] = []
    cur: List[str] = []
    for ln in lines:
        s = ln.strip()
        numeric = len(re.findall(r"-?\d[\d,]*\.?\d*", s))
        sep = max(s.count(","), s.count(";"), s.count("\t"))
        if (numeric >= 4 and sep >= 3) or (cur and re.search(r"(?i)open.*high.*low.*close", s)):
            cur.append(s)
        else:
            if len(cur) > len(best):
                best = cur
            cur = []
    if len(cur) > len(best):
        best = cur
    if len(best) < min_rows:
        return None
    # keep the header line just above the block when there is one
    start = lines.index(best[0]) if best[0] in lines else 0
    if start > 0 and re.search(r"(?i)(open|high|low|close)", lines[start - 1]):
        best = [lines[start - 1].strip()] + best
    return "\n".join(best)
