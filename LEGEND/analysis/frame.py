"""Frame: one timeframe of one dataset, with every indicator computed once and cached."""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Tuple

from ..core import stats as S
from ..core.config import LegendConfig
from ..core.models import Bars
from ..core.util import interval_name


class Frame:
    def __init__(self, bars: Bars, interval_s: float, cfg: LegendConfig, calendar: str = "UNKNOWN", name: str = "") -> None:
        self.bars, self.interval_s, self.cfg, self.calendar = bars, interval_s, cfg, calendar
        self.name = name or (interval_name(interval_s) or "?")
        self._c: Dict[Any, Any] = {}

    def __len__(self) -> int:
        return len(self.bars)

    def _get(self, key: Any, fn: Callable[[], Any]) -> Any:
        v = self._c.get(key)
        if v is None:
            v = self._c[key] = fn()
        return v

    # ---- series
    @property
    def tr(self) -> List[float]:
        b = self.bars
        return self._get("tr", lambda: S.true_range(b.h, b.l, b.c))

    @property
    def atr(self) -> List[float]:
        b = self.bars
        return self._get("atr", lambda: S.rma(self.tr, self.cfg.atr_n))

    @property
    def ret(self) -> List[float]:
        return self._get("ret", lambda: S.log_returns(self.bars.c))

    def sma(self, n: int) -> List[float]:
        return self._get(("sma", n), lambda: S.sma(self.bars.c, n))

    def ema(self, n: int) -> List[float]:
        return self._get(("ema", n), lambda: S.ema(self.bars.c, n))

    @property
    def rsi(self) -> List[float]:
        return self._get("rsi", lambda: S.rsi(self.bars.c, 14))

    @property
    def adx(self) -> Tuple[List[float], List[float], List[float]]:
        b = self.bars
        return self._get("adx", lambda: S.adx(b.h, b.l, b.c, 14))

    @property
    def macd(self):
        return self._get("macd", lambda: S.macd(self.bars.c))

    @property
    def boll(self):
        return self._get("boll", lambda: S.bollinger(self.bars.c, 20, 2.0))

    @property
    def er(self) -> List[float]:
        return self._get("er", lambda: S.efficiency_ratio(self.bars.c, 20))

    def rv(self, n: int = 20) -> List[float]:
        return self._get(("rv", n), lambda: S.rolling_std(self.ret, n, ddof=1))

    def donchian(self, n: int = 20):
        b = self.bars
        return self._get(("don", n), lambda: (S.rolling_max(b.h, n), S.rolling_min(b.l, n)))

    @property
    def periods_per_year(self) -> float:
        i = self.interval_s or 0
        if not i:
            return float("nan")
        if self.calendar == "24x7":
            return 31_557_600.0 / i
        if i >= 7 * 86400:
            return 52.0
        if i >= 86400:
            return 252.0
        ts = self.bars.ts
        days: Dict[int, int] = {}
        for t in ts[-2000:]:
            days[int(t // 86400)] = days.get(int(t // 86400), 0) + 1
        per_day = S.median(list(days.values())) if days else 1.0
        return 252.0 * per_day
