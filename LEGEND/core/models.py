"""LEGEND records: columnar bars and datasets."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .util import fingerprint, interval_name, iso


@dataclass(slots=True)
class Bars:
    ts: List[float]
    o: List[float]
    h: List[float]
    l: List[float]
    c: List[float]
    v: List[float]
    bid: Optional[List[float]] = None
    ask: Optional[List[float]] = None
    oi: Optional[List[float]] = None
    close_only: bool = False          # only closes were supplied: o, h and l copy the close
    has_volume: bool = False

    def __len__(self) -> int:
        return len(self.ts)

    def slice(self, a: int, b: int) -> "Bars":
        return Bars(self.ts[a:b], self.o[a:b], self.h[a:b], self.l[a:b], self.c[a:b], self.v[a:b],
                    self.bid[a:b] if self.bid else None, self.ask[a:b] if self.ask else None,
                    self.oi[a:b] if self.oi else None, self.close_only, self.has_volume)

    def tail(self, n: int) -> "Bars":
        return self if n >= len(self) else self.slice(len(self) - n, len(self))

    @staticmethod
    def empty() -> "Bars":
        return Bars([], [], [], [], [], [])


@dataclass
class Dataset:
    id: str
    bars: Bars
    instrument: Optional[str] = None
    interval_s: Optional[float] = None
    calendar: str = "UNKNOWN"                   # 24x7 | SESSIONED | UNKNOWN
    source: str = "user_supplied"
    retrieved_at: Optional[float] = None
    content_hash: str = ""
    transformations: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    quality: Dict[str, Any] = field(default_factory=dict)
    coverage: Dict[str, Any] = field(default_factory=dict)
    freshness: Dict[str, Any] = field(default_factory=dict)

    @property
    def as_of(self) -> Optional[float]:
        return self.bars.ts[-1] if len(self.bars) else None

    def summary(self) -> Dict[str, Any]:
        return {"id": self.id, "instrument": self.instrument, "interval": interval_name(self.interval_s),
                "bars": len(self.bars), "calendar": self.calendar, "source": self.source,
                "as_of": iso(self.as_of), "content_hash": self.content_hash,
                "quality": {k: self.quality.get(k) for k in ("rating", "score", "limitations", "usable_for") if k in self.quality},
                "coverage": self.coverage, "freshness": self.freshness, "warnings": list(self.warnings),
                "transformations": list(self.transformations)}


def bars_hash(b: Bars) -> str:
    n = len(b)
    if n == 0:
        return fingerprint("empty")
    step = max(1, n // 64)
    pts = [(b.ts[i], b.c[i], b.v[i]) for i in range(0, n, step)]
    return fingerprint(n, b.ts[0], b.ts[-1], b.c[0], b.c[-1], sum(b.c), sum(b.v), pts, n=8)
