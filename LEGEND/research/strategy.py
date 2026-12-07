"""Strategy hypotheses (method strategy@1.0): written rules that turn past prices into a desired position.

A strategy is a hypothesis about when a rule might work, stated with its entry, exit, invalidation and holding logic. The
position at the close of bar t uses only bars up to t, and is executed at the NEXT bar's open. This is research: it is kept
apart from personal trade instructions and from any automatic execution.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List

from ..core import stats as S
from ..core.models import Bars

METHOD = "strategy@1.0"


def _ma_cross(b: Bars, p: Dict[str, Any], long_only: bool) -> List[int]:
    f, s = S.sma(b.c, p["fast"]), S.sma(b.c, p["slow"])
    out = [0] * len(b)
    for i in range(len(b)):
        if f[i] == f[i] and s[i] == s[i]:
            out[i] = 1 if f[i] > s[i] else (0 if long_only else -1)
    return out


def _donchian(b: Bars, p: Dict[str, Any], long_only: bool) -> List[int]:
    n = p["n"]
    hh = S.rolling_max(b.h if not b.close_only else b.c, n)
    ll = S.rolling_min(b.l if not b.close_only else b.c, max(2, n // 2))
    out = [0] * len(b)
    cur = 0
    for i in range(1, len(b)):
        up, dn = hh[i - 1], ll[i - 1]
        if up == up and b.c[i] > up:
            cur = 1
        elif dn == dn and b.c[i] < dn:
            cur = 0 if long_only else -1
        out[i] = cur
    return out


def _rsi_rev(b: Bars, p: Dict[str, Any], long_only: bool) -> List[int]:
    rs = S.rsi(b.c, p["n"])
    out = [0] * len(b)
    cur = 0
    for i in range(len(b)):
        v = rs[i]
        if v != v:
            continue
        if cur == 0 and v < p["lo"]:
            cur = 1
        elif cur == 0 and v > p["hi"] and not long_only:
            cur = -1
        elif cur == 1 and v > 50:
            cur = 0
        elif cur == -1 and v < 50:
            cur = 0
        out[i] = cur
    return out


def _boll_rev(b: Bars, p: Dict[str, Any], long_only: bool) -> List[int]:
    bb = S.bollinger(b.c, p["n"], p["k"])
    mid, up, lo = bb[0], bb[1], bb[2]
    out = [0] * len(b)
    cur = 0
    for i in range(len(b)):
        if mid[i] != mid[i]:
            continue
        if cur == 0 and b.c[i] < lo[i]:
            cur = 1
        elif cur == 0 and b.c[i] > up[i] and not long_only:
            cur = -1
        elif cur == 1 and b.c[i] > mid[i]:
            cur = 0
        elif cur == -1 and b.c[i] < mid[i]:
            cur = 0
        out[i] = cur
    return out


STRATEGIES: Dict[str, Dict[str, Any]] = {
    "ma_cross": {"fn": _ma_cross, "default": {"fast": 20, "slow": 50}, "grid": [{"fast": f, "slow": s} for f in (10, 20, 30) for s in (50, 100, 200)],
                 "logic": {"entry": "hold a long position while the fast moving average is above the slow one", "exit": "flat when the fast average falls below the slow one",
                           "holds_for": "until the averages cross back", "idea": "trends persist long enough to follow",
                           "invalidated_when": "the market is a range (many crossovers that lose money) or costs exceed the average trend gain"}},
    "donchian": {"fn": _donchian, "default": {"n": 20}, "grid": [{"n": n} for n in (10, 20, 40, 55)],
                 "logic": {"entry": "go long when the close exceeds the highest high of the previous n bars", "exit": "flat when the close falls below the lowest low of the previous n/2 bars",
                           "holds_for": "until the exit level is broken", "idea": "breakouts to new highs continue",
                           "invalidated_when": "breakouts keep failing (range-bound or mean-reverting market)"}},
    "rsi_reversion": {"fn": _rsi_rev, "default": {"n": 14, "lo": 30, "hi": 70}, "grid": [{"n": n, "lo": lo, "hi": 100 - lo} for n in (7, 14, 21) for lo in (20, 30)],
                      "logic": {"entry": "go long when RSI drops below the low level", "exit": "flat when RSI recovers above 50",
                                "holds_for": "until RSI crosses 50", "idea": "short-term oversold moves partly reverse",
                                "invalidated_when": "a strong trend keeps pushing RSI to extremes (the move does not revert)"}},
    "bollinger_reversion": {"fn": _boll_rev, "default": {"n": 20, "k": 2.0}, "grid": [{"n": n, "k": k} for n in (20, 40) for k in (1.5, 2.0, 2.5)],
                            "logic": {"entry": "go long when the close falls below the lower Bollinger band", "exit": "flat when the close returns to the middle band",
                                      "holds_for": "until the close reaches the middle band", "idea": "stretched prices revert to their average",
                                      "invalidated_when": "volatility expands and price trends through the band"}},
}
ALIASES = {"moving average": "ma_cross", "moving average cross": "ma_cross", "ma cross": "ma_cross", "crossover": "ma_cross", "cross": "ma_cross", "golden cross": "ma_cross",
           "donchian": "donchian", "breakout": "donchian", "channel": "donchian", "rsi": "rsi_reversion", "oversold": "rsi_reversion", "mean reversion": "rsi_reversion",
           "bollinger": "bollinger_reversion"}


def pick(text: str) -> str:
    t = (text or "").lower()
    for k in sorted(ALIASES, key=len, reverse=True):
        if k in t:
            return ALIASES[k]
    return "ma_cross"


def positions(name: str, b: Bars, params: Dict[str, Any], long_only: bool = True) -> List[int]:
    """Desired position (1 long, 0 flat, -1 short) at the close of each bar, using only that bar and earlier ones."""
    return STRATEGIES[name]["fn"](b, params, long_only)


def describe(name: str, params: Dict[str, Any]) -> Dict[str, Any]:
    return {"name": name, "params": params, "method": METHOD, **STRATEGIES[name]["logic"],
            "execution": "decided at a bar's close and executed at the next bar's open", "scope": "research on past data, not a trade instruction"}
