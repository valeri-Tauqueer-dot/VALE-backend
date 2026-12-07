"""Stress testing and scenario analysis (method stress@1.0).

Historical stress windows, shocks applied to a hypothetical position, cost shocks, bootstrap simulation and conditional
scenarios from what happened in similar conditions. Simulations and scenarios are not predictions: each states its
assumptions, its sample size and what it cannot represent.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from ..analysis.frame import Frame
from ..analysis.regime import compute as regime_compute
from ..analysis.volatility import drawdowns
from ..core import stats as S
from ..core.config import LegendConfig
from ..core.models import Bars
from ..core.util import iso, r
from . import backtest as BT

METHOD = "stress@1.0"


def historical_windows(b: Bars, fr: Frame) -> Dict[str, Any]:
    n = len(b)
    c = b.c
    out: Dict[str, Any] = {"worst_drawdowns": drawdowns(c, b.ts, 3)["top"]}
    for k in (1, 5, 20):
        if n > k + 5:
            vals = sorted(((c[i] / c[i - k] - 1.0, i) for i in range(k, n)))
            picked: List[Any] = []
            for v, i in vals:
                if all(abs(i - j) > k for _, j in picked):
                    picked.append((v, i))
                if len(picked) >= 3:
                    break
            out[f"worst_{k}_bar_returns"] = [{"return": r(v, 4), "ended": iso(b.ts[i])} for v, i in picked]
    rv = fr.rv(20)
    cand = sorted(((v, i) for i, v in enumerate(rv) if v == v), reverse=True)
    picked2: List[Any] = []
    for v, i in cand:
        if all(abs(i - j) > 20 for _, j in picked2):
            picked2.append((v, i))
        if len(picked2) >= 3:
            break
    out["highest_volatility_windows"] = [{"per_bar_vol": r(v, 5), "ended": iso(b.ts[i])} for v, i in picked2]
    return out


def shock_table(price: float, atr: Optional[float]) -> Dict[str, Any]:
    rows = []
    for pct in (-0.05, -0.10, -0.20, 0.05, 0.10, 0.20):
        rows.append({"instant_move": f"{pct * 100:+.0f}%", "long_position_pnl": f"{pct * 100:+.1f}%", "short_position_pnl": f"{-pct * 100:+.1f}%",
                     "in_atr": r(abs(pct) * price / atr, 1) if atr else None, "price_after": r(price * (1 + pct))})
    return {"rows": rows, "note": "instant gaps that no stop can protect against; a leveraged position loses or gains that percentage times its leverage"}


def cost_shocks(b: Bars, fr: Frame, cfg: LegendConfig, name: str, params: Dict[str, Any], costs: BT.Costs) -> Dict[str, Any]:
    from . import strategy as ST
    pos = ST.positions(name, b, params, True)
    rows = []
    for k in (1, 2, 3, 5):
        m = BT.metrics(BT.simulate(b, pos, costs.scaled(k), fr.atr), b, fr.periods_per_year, cfg)
        rows.append({"cost_multiple": k, "net_return": m.get("net_return"), "sharpe_rf0": m.get("sharpe_rf0"), "trades": m.get("trades")})
    return {"rows": rows, "reading": "if the strategy only works at low costs, it is fragile in real conditions (spreads widen when markets are stressed)"}


def monte_carlo(rets: List[float], cfg: LegendConfig, horizon: Optional[int] = None) -> Dict[str, Any]:
    """Block bootstrap of the strategy's own bar returns: what range of outcomes does THIS sample imply, if the future resembles it?"""
    x = [v for v in rets if v == v]
    n = len(x)
    if n < 100:
        return {"available": False, "reason": "needs at least 100 bars of returns"}
    H = horizon or n
    block = max(5, int(math.sqrt(n)))
    rnd = S.rng(cfg.seed)
    term: List[float] = []
    dds: List[float] = []
    for _ in range(cfg.mc_sims):
        eq, peak, mdd, k = 1.0, 1.0, 0.0, 0
        while k < H:
            s0 = rnd.randrange(0, n - block + 1) if n > block else 0
            for v in x[s0:s0 + block]:
                if k >= H:
                    break
                eq *= (1 + v)
                peak = max(peak, eq)
                mdd = min(mdd, eq / peak - 1.0)
                k += 1
        term.append(eq - 1.0)
        dds.append(mdd)
    term.sort()
    dds.sort()
    return {"available": True, "method": "block bootstrap of the bar returns", "simulations": len(term), "block_bars": block, "horizon_bars": H,
            "terminal_return": {"p5": r(S.quantile(term, 0.05), 4), "median": r(S.quantile(term, 0.5), 4), "p95": r(S.quantile(term, 0.95), 4)},
            "max_drawdown": {"median": r(S.quantile(dds, 0.5), 4), "p95_worst": r(S.quantile(dds, 0.05), 4)},
            "share_of_paths_ending_negative": r(sum(1 for v in term if v < 0) / len(term), 3),
            "assumptions": "the future behaves like this sample, in blocks of consecutive bars",
            "cannot_represent": "events worse than anything in the sample, regime changes, and costs that rise in a crisis",
            "note": "a simulation of this sample, not a prediction of what will happen"}


def conditional_scenarios(b: Bars, fr: Frame, horizon: int = 20) -> Dict[str, Any]:
    """What followed in the past when the regime and volatility looked like now? Empirical frequencies with sample sizes, no probabilities."""
    n = len(b)
    z = regime_compute(fr)
    lab, vol = z["trend"], z["vol"]
    t = n - 1
    if lab[t] is None or vol[t] is None:
        return {"available": False, "reason": "the regime is not defined yet"}
    c = b.c
    idx = [i for i in range(60, n - horizon) if lab[i] == lab[t] and vol[i] == vol[t]]
    if len(idx) < 30:
        return {"available": False, "reason": f"only {len(idx)} earlier bars had the same regime and volatility; at least 30 are needed"}
    fw = sorted(c[i + horizon] / c[i] - 1.0 for i in idx)
    base = sorted(c[i + horizon] / c[i] - 1.0 for i in range(60, n - horizon))
    eff = max(1, len(idx) // horizon)
    q = lambda arr, p: S.quantile(arr, p)
    px = c[-1]
    return {"available": True, "method": METHOD, "condition": f"{lab[t].replace('_', ' ').lower()} regime with {vol[t].lower()} volatility", "horizon_bars": horizon,
            "matching_bars": len(idx), "effective_independent_samples": eff,
            "scenarios": {"adverse": {"definition": "the 10th percentile of what followed", "return": r(q(fw, 0.1), 4), "price": r(px * (1 + q(fw, 0.1)))},
                          "neutral": {"definition": "the median of what followed", "return": r(q(fw, 0.5), 4), "price": r(px * (1 + q(fw, 0.5)))},
                          "favourable": {"definition": "the 90th percentile of what followed", "return": r(q(fw, 0.9), 4), "price": r(px * (1 + q(fw, 0.9)))}},
            "share_positive": r(sum(1 for v in fw if v > 0) / len(fw), 3), "base_rate": {"median": r(q(base, 0.5), 4), "share_positive": r(sum(1 for v in base if v > 0) / len(base), 3), "n": len(base)},
            "caution": f"consecutive bars overlap, so the {len(idx)} matches behave like about {eff} independent samples. These are what happened in similar past conditions, not predictions, and none carries a probability."}


def run(b: Bars, fr: Frame, cfg: LegendConfig, bt: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    out: Dict[str, Any] = {"method": METHOD, "available": True, "disclaimer": "stress tests and simulations describe how a sample or a rule behaves under stated assumptions; they are not predictions"}
    out["historical"] = historical_windows(b, fr)
    atr = fr.atr[-1] if fr.atr and fr.atr[-1] == fr.atr[-1] else None
    out["shocks"] = shock_table(b.c[-1], atr)
    out["scenarios"] = conditional_scenarios(b, fr)
    if bt and bt.get("available"):
        name = bt["strategy"]["name"]
        params = bt["chosen_parameters"]
        out["cost_shocks"] = cost_shocks(b, fr, cfg, name, params, BT.Costs())
        from . import strategy as ST
        sim = BT.simulate(b, ST.positions(name, b, params, True), BT.Costs(), fr.atr)
        out["monte_carlo"] = monte_carlo(sim["rets"][1:], cfg)
    else:
        out["monte_carlo"] = monte_carlo([x for x in fr.ret if x == x], cfg)
        out["monte_carlo"]["of"] = "buy and hold of the instrument itself"
    return out
