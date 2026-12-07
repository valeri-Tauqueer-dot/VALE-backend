"""One call from raw payload to a qualified Dataset: ingest, validate, measure coverage. Nothing is invented on the way."""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from ..core.config import LegendConfig
from ..core.models import Bars, Dataset, bars_hash
from ..core.util import fingerprint, interval_name
from .coverage import coverage_of
from .ingest import find_candle_text, parse_payload
from .validate import validate


def build_dataset(payload: Any, cfg: LegendConfig, now: Optional[float] = None, instrument: Optional[str] = None,
                  interval_hint: Optional[float] = None, source: str = "user_supplied",
                  source_known: bool = True) -> Tuple[Optional[Dataset], Dict[str, Any]]:
    """Returns (dataset or None, report). The report always says what happened, including why there is no dataset."""
    res = parse_payload(payload, cfg.max_bars_total)
    info: Dict[str, Any] = {"rows_in": res.rows_in, "rows_dropped": res.rows_dropped, "columns": res.columns,
                            "warnings": list(res.warnings), "issues": dict(res.issues)}
    if res.error or len(res.bars) == 0:
        info["error"] = res.error or "no valid candles could be read from the data"
        return None, info
    cl, rep = validate(res.bars, cfg, now, interval_hint, source_known, res.positional_columns, res.tz_assumed)
    if len(cl) > cfg.max_bars_total:
        cl = cl.tail(cfg.max_bars_total)
        info["warnings"].append(f"Only the newest {cfg.max_bars_total} candles are kept.")
    interval = rep.get("interval_s")
    ds = Dataset(id="", bars=cl, instrument=instrument, interval_s=interval, calendar=rep.get("calendar", "UNKNOWN"),
                 source=source, retrieved_at=now, content_hash=bars_hash(cl),
                 transformations=["parsed", "sorted", "duplicates removed", "impossible rows removed (counted, never repaired)"],
                 warnings=info["warnings"], quality=rep, freshness=rep.get("freshness", {}))
    ds.id = "ds-" + fingerprint(ds.content_hash, instrument, source, n=5)
    ds.coverage = coverage_of(ds)
    info["rating"] = rep.get("rating")
    info["interval"] = interval_name(interval)
    if rep.get("rating") == "UNUSABLE":
        info["error"] = "; ".join(rep.get("limitations", [])) or "the data is unusable"
        return None, info
    return ds, info


def candle_text_in(message: str) -> Optional[str]:
    """Candle rows pasted inside a longer message, or None."""
    try:
        return find_candle_text(message)
    except Exception:
        return None
