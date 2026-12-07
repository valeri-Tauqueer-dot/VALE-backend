"""Historical coverage, measured and never assumed."""
from __future__ import annotations

from typing import Any, Dict, Optional

from ..core.models import Dataset
from ..core.util import interval_name, iso

_YEAR = 365.25 * 86400.0


def coverage_of(ds: Dataset) -> Dict[str, Any]:
    b = ds.bars
    if len(b) == 0:
        return {"bars": 0, "span_years": 0.0, "statement": "There is no data."}
    span = b.ts[-1] - b.ts[0]
    fields = ["time", "open", "high", "low", "close"] if not b.close_only else ["time", "close"]
    if b.has_volume:
        fields.append("volume")
    if b.bid and b.ask:
        fields += ["bid", "ask"]
    if b.oi:
        fields.append("open_interest")
    years = span / _YEAR
    return {"instrument": ds.instrument, "interval": interval_name(ds.interval_s), "bars": len(b), "start": iso(b.ts[0]),
            "end": iso(b.ts[-1]), "span_years": round(years, 3), "fields": fields,
            "completeness": ds.quality.get("completeness"), "calendar": ds.calendar,
            "statement": f"{years:.2f} years of {interval_name(ds.interval_s) or 'unknown-interval'} data, {iso(b.ts[0])[:10]} to {iso(b.ts[-1])[:10]}"}


def supports_years(ds: Dataset, years: float) -> Dict[str, Any]:
    """Can this dataset back a claim about N years of history? Only if it actually spans N years."""
    have = (ds.bars.ts[-1] - ds.bars.ts[0]) / _YEAR if len(ds.bars) > 1 else 0.0
    ok = have >= years * 0.98
    return {"requested_years": years, "available_years": round(have, 3), "supported": ok,
            "statement": (f"The data spans {have:.2f} years, which covers the {years:g} requested." if ok else
                          f"The data spans only {have:.2f} years. A claim about {years:g} years cannot be made from it.")}
