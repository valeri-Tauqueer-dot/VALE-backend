"""Backtesting with bias controls (method backtest@1.0).

Next-bar-open execution, point-in-time signals (each decision uses only past bars), fees, spread and slippage on every trade,
conservative stops, a held-out test period, walk-forward evaluation, a random-timing baseline and a parameter-sensitivity
view. Every result is conditional research evidence on past data and says so. The default costs are ASSUMPTIONS, stated in
the output and adjustable; they are not observed data.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from ..analysis.frame import Frame
from ..analysis.regime import compute as regime_compute
from ..core import stats as S
from ..core.config import LegendConfig
from ..core.models import Bars
from ..core.util import iso, r
from . import strategy as ST

METHOD = "backtest@1.0"


@dataclass(frozen=True)
class Costs:
    fee_bps: float = 5.0          # per side, assumption
    spread_bps: float = 2.0       # full spread; half is paid per side, assumption
    slippage_bps: float = 2.0     # per side, assumption
    stop_atr: Optional[float] = None

    def per_side(self) -> float:
        return (self.fee_bps + self.spread_bps / 2.0 + self.slippage_bps) / 1e4

    def scaled(self, k: float) -> "Costs":
        return Costs(self.fee_bps * k, self.spread_bps * k, self.slippage_bps * k, self.stop_atr)

    def describe(self) -> Dict[str, Any]:
        return {"fee_bps_per_side": self.fee_bps, "spread_bps": self.spread_bps, "slippage_bps_per_side": self.slippage_bps, "stop_atr": self.stop_atr,
                "total_bps_per_side": round(self.per_side() * 1e4, 2),
                "status": "assumptions, not observed data; override them with the venue's real costs",
                "not_modelled": ["funding or borrow cost for shorts", "market impact of large orders", "partial fills", "taxes"]}


def simulate(b: Bars, pos: List[int], costs: Costs, atr: Optional[List[float]] = None, lo: int = 1, hi: Optional[int] = None) -> Dict[str, Any]:
    """Bar-by-bar simulation on bars lo..hi-1. Position pos[i-1] is held during bar i (from its open to the next open)."""
    n = len(b)
    hi = n if hi is None else min(hi, n)
    o, h, l, c = b.o, b.h, b.l, b.c
    ps = costs.per_side()
    rets = [0.0] * n
    gross = [0.0] * n
    held, entry_px, stop, latch = 0, 0.0, None, 0
    trades: List[Dict[str, Any]] = []
    acc, t_open = 1.0, 0
    for i in range(max(lo, 1), hi):
        want = pos[i - 1]
        if latch and want == latch:
            want = 0
        elif want != latch:
            latch = 0
        cost = 0.0
        if want != held:
            if held != 0:
                acc *= (1 - ps)
                trades.append({"entry": t_open, "exit": i, "dir": held, "pnl": acc - 1.0, "bars": i - t_open, "stopped": False})
                cost += ps
            if want != 0:
                cost += ps
                acc, t_open, entry_px = 1.0 - ps, i, o[i]
                stop = None
                if costs.stop_atr and atr is not None and atr[i - 1] == atr[i - 1]:
                    stop = entry_px - want * costs.stop_atr * atr[i - 1]
            held = want
        nxt = o[i + 1] if i + 1 < n else c[i]
        x = nxt
        stopped = False
        if held != 0 and stop is not None:
            if held > 0 and l[i] <= stop:
                x, stopped = min(stop, o[i]), True
            elif held < 0 and h[i] >= stop:
                x, stopped = max(stop, o[i]), True
        g = held * (x / o[i] - 1.0) if held else 0.0
        gross[i] = g
        rets[i] = g - cost
        acc *= (1.0 + g)
        if stopped:
            acc *= (1 - ps)
            rets[i] -= ps
            trades.append({"entry": t_open, "exit": i, "dir": held, "pnl": acc - 1.0, "bars": i - t_open + 1, "stopped": True})
            latch, held, stop = held, 0, None
    if held != 0:
        trades.append({"entry": t_open, "exit": hi - 1, "dir": held, "pnl": acc - 1.0, "bars": hi - t_open, "stopped": False, "open": True})
    return {"rets": rets, "gross": gross, "trades": trades, "lo": max(lo, 1), "hi": hi}


def metrics(sim: Dict[str, Any], b: Bars, ppy: float, cfg: LegendConfig) -> Dict[str, Any]:
    lo, hi = sim["lo"], sim["hi"]
    rr = sim["rets"][lo:hi]
    gg = sim["gross"][lo:hi]
    nb = len(rr)
    if nb < 5:
        return {"available": False, "reason": "too few bars"}
    eq, peak, mdd = 1.0, 1.0, 0.0
    for x in rr:
        eq *= (1 + x)
        peak = max(peak, eq)
        mdd = min(mdd, eq / peak - 1.0)
    geq = 1.0
    for x in gg:
        geq *= (1 + x)
    sd = S.stdev(rr, 1)
    years = (b.ts[hi - 1] - b.ts[lo]) / (365.25 * 86400.0) if hi - 1 > lo else 0.0
    tr = [t for t in sim["trades"] if not t.get("open")]
    pn = [t["pnl"] for t in tr]
    wins, losses = [x for x in pn if x > 0], [x for x in pn if x <= 0]
    expo = sum(1 for x in sim["gross"][lo:hi] if x != 0.0) / nb
    m = {"net_return": r(eq - 1.0, 4), "gross_return": r(geq - 1.0, 4), "cost_drag": r(geq - eq, 4), "max_drawdown": r(mdd, 4),
         "annualised_volatility": r(sd * math.sqrt(ppy), 4) if sd == sd and ppy == ppy else None,
         "sharpe_rf0": r(S.mean(rr) / sd * math.sqrt(ppy), 2) if sd and ppy == ppy else None, "exposure": r(expo, 3), "bars": nb,
         "cagr": r(eq ** (1 / years) - 1.0, 4) if years >= 1.0 and eq > 0 else None, "years": r(years, 2),
         "trades": len(tr), "win_rate": r(len(wins) / len(tr), 3) if tr else None,
         "profit_factor": r(sum(wins) / abs(sum(losses)), 2) if losses and sum(losses) < 0 else None,
         "expectancy_per_trade": r(S.mean(pn), 5) if pn else None, "avg_bars_held": r(S.mean([t["bars"] for t in tr]), 1) if tr else None,
         "stopped_out": sum(1 for t in tr if t["stopped"])}
    if len(pn) >= 3:
        sdp = S.stdev(pn, 1)
        m["trade_t_stat"] = r(S.mean(pn) / (sdp / math.sqrt(len(pn))), 2) if sdp and sdp > 0 else None
    m["flags"] = ([f"only {len(tr)} trades: too few to tell skill from luck"] if len(tr) < cfg.min_trades else []) + \
                 (["covers less than a year"] if years < 1.0 else [])
    return m


def _objective(m: Dict[str, Any]) -> float:
    if not m.get("sharpe_rf0") and m.get("sharpe_rf0") != 0:
        return -9.0
    return m["sharpe_rf0"] if m.get("trades", 0) >= 5 else -5.0


def buy_and_hold(b: Bars, lo: int, hi: int, ppy: float) -> Dict[str, Any]:
    rr = [(b.o[i + 1] if i + 1 < len(b) else b.c[i]) / b.o[i] - 1.0 for i in range(max(lo, 1), hi)]
    eq, peak, mdd = 1.0, 1.0, 0.0
    for x in rr:
        eq *= (1 + x)
        peak = max(peak, eq)
        mdd = min(mdd, eq / peak - 1.0)
    sd = S.stdev(rr, 1) if len(rr) > 2 else float("nan")
    return {"net_return": r(eq - 1.0, 4), "max_drawdown": r(mdd, 4), "sharpe_rf0": r(S.mean(rr) / sd * math.sqrt(ppy), 2) if sd and sd == sd and ppy == ppy else None}


def random_timing(b: Bars, sim: Dict[str, Any], costs: Costs, cfg: LegendConfig, actual_net: float) -> Optional[Dict[str, Any]]:
    """Same number of trades, same holding times, random start dates, same costs: where does the strategy sit among them?"""
    tr = [t for t in sim["trades"] if not t.get("open") and t["dir"] > 0]
    if len(tr) < 5:
        return None
    rnd = S.rng(cfg.seed)
    n = len(b)
    lo_ = [math.log(x) for x in b.o]
    ps = costs.per_side()
    holds = [max(1, t["bars"]) for t in tr]
    outs: List[float] = []
    for _ in range(cfg.mc_sims):
        tot = 0.0
        for hd in holds:
            i = rnd.randrange(1, max(2, n - hd - 1))
            j = min(n - 1, i + hd)
            tot += math.log(max(1e-9, math.exp(lo_[j] - lo_[i]) * (1 - ps) * (1 - ps)))
        outs.append(math.exp(tot) - 1.0)
    outs.sort()
    pct = sum(1 for x in outs if x < actual_net) / len(outs)
    return {"simulations": len(outs), "strategy_net_return": r(actual_net, 4), "random_median": r(S.quantile(outs, 0.5), 4),
            "random_p95": r(S.quantile(outs, 0.95), 4), "strategy_percentile": r(pct, 3),
            "reading": ("the result is in the top 5% of random timing: some evidence of real timing skill" if pct >= 0.95 else
                        "the result is within what random timing produces: it does not show skill") if pct is not None else "",
            "note": "same number of long trades, same holding times, random dates, same costs"}


def _by_regime(b: Bars, sim: Dict[str, Any], fr: Frame) -> Dict[str, Any]:
    lab = regime_compute(fr)["trend"]
    agg: Dict[str, Dict[str, float]] = {}
    for i in range(sim["lo"], sim["hi"]):
        k = lab[i - 1] or "UNKNOWN"
        a = agg.setdefault(k, {"bars": 0, "sum": 0.0, "exposed": 0})
        a["bars"] += 1
        a["sum"] += sim["rets"][i]
        a["exposed"] += 1 if sim["gross"][i] != 0 else 0
    tot = sum(a["bars"] for a in agg.values()) or 1
    return {k: {"bars": int(a["bars"]), "share_of_time": r(a["bars"] / tot, 3), "net_return_sum_pct": r(a["sum"] * 100, 2),
                "bars_exposed": int(a["exposed"]), "reliable": a["bars"] >= 100} for k, a in agg.items()}


def run(b: Bars, fr: Frame, cfg: LegendConfig, name: str = "ma_cross", params: Optional[Dict[str, Any]] = None, costs: Optional[Costs] = None,
        long_only: bool = True, optimise: bool = True) -> Dict[str, Any]:
    """The full evaluation: in-sample choice on the first 70%, held-out test on the last 30%, walk-forward, baselines, regimes, sensitivity."""
    n = len(b)
    costs = costs or Costs()
    ppy = fr.periods_per_year
    out: Dict[str, Any] = {"method": METHOD, "available": False, "strategy": ST.describe(name, params or ST.STRATEGIES[name]["default"]), "costs": costs.describe(),
                           "bias_controls": ["each decision uses only bars up to the decision bar", "execution at the next bar's open", "fees, spread and slippage on every trade",
                                             "stops are filled at the stop or at a gap-through open, whichever is worse", "parameters are chosen on earlier data and judged on later data",
                                             "no data from after the decision time is used anywhere"],
                           "disclaimer": "conditional research on past data; it is not a forecast and not a trade instruction"}
    if n < 250:
        return {**out, "reason": f"needs at least 250 bars, found {n}"}
    atr = fr.atr
    cut = int(n * 0.7)
    grid = ST.STRATEGIES[name]["grid"] if optimise else [params or ST.STRATEGIES[name]["default"]]
    if params and params not in grid:
        grid = grid + [params]
    posmap = [(g, ST.positions(name, b, g, long_only)) for g in grid]
    scored: List[Tuple[float, Dict[str, Any], Dict[str, Any]]] = []
    for g, ps_ in posmap:
        m_is = metrics(simulate(b, ps_, costs, atr, 1, cut), b, ppy, cfg)
        scored.append((_objective(m_is) if m_is.get("bars") else -9.0, g, m_is))
    scored.sort(key=lambda x: -x[0])
    chosen = (params if (params and not optimise) else scored[0][1])
    pos = next(p for g, p in posmap if g == chosen)
    out["parameter_count"] = len(chosen)
    out["chosen_parameters"] = chosen
    sim_is = simulate(b, pos, costs, atr, 1, cut)
    sim_oos = simulate(b, pos, costs, atr, cut, n)
    sim_all = simulate(b, pos, costs, atr, 1, n)
    m_is, m_oos, m_all = metrics(sim_is, b, ppy, cfg), metrics(sim_oos, b, ppy, cfg), metrics(sim_all, b, ppy, cfg)
    out.update({"available": True, "metrics": m_all, "in_sample": {**m_is, "period": [iso(b.ts[1]), iso(b.ts[cut - 1])]},
                "out_of_sample": {**m_oos, "period": [iso(b.ts[cut]), iso(b.ts[n - 1])]}})
    if m_is.get("sharpe_rf0") is not None and m_oos.get("sharpe_rf0") is not None and m_is["sharpe_rf0"] > 0:
        out["out_of_sample"]["degradation"] = r(1.0 - m_oos["sharpe_rf0"] / m_is["sharpe_rf0"], 2)
        out["out_of_sample"]["reading"] = ("performance held up on the later data" if out["out_of_sample"]["degradation"] <= 0.3 else
                                           "performance fell on the later data; the in-sample result was probably flattered" if out["out_of_sample"]["degradation"] <= 0.5 else
                                           "performance collapsed on the later data: the strategy looks fitted to the past")
    out["baseline_buy_and_hold"] = buy_and_hold(b, 1, n, ppy)
    out["random_timing"] = random_timing(b, sim_all, costs, cfg, (m_all.get("net_return") or 0.0))
    out["by_regime"] = _by_regime(b, sim_all, fr)
    # parameter sensitivity: how does the objective vary across the grid on the in-sample period?
    if len(scored) >= 3:
        vals = sorted(x[0] for x in scored if x[0] > -5)
        if vals:
            best = max(vals)
            out["parameter_sensitivity"] = {"grid_size": len(scored), "best_sharpe": r(best, 2), "median_sharpe": r(S.median(vals), 2), "worst_sharpe": r(min(vals), 2),
                                            "reading": "fragile: the typical neighbouring setting does much worse than the best one" if S.median(vals) < 0.5 * best else
                                                       "reasonably stable across nearby settings"}
    # walk-forward: choose parameters on a trailing window, trade the next window, repeat
    if optimise and n >= 800:
        tr_len, te_len = int(n * 0.5), int(n * 0.125)
        folds, start, stitched = [], 1, []
        while start + tr_len + te_len <= n and len(folds) < 6:
            a0, a1, a2 = start, start + tr_len, start + tr_len + te_len
            best = max(((_objective(metrics(simulate(b, ps_, costs, atr, a0, a1), b, ppy, cfg)), g, ps_) for g, ps_ in posmap), key=lambda x: x[0])
            sim_f = simulate(b, best[2], costs, atr, a1, a2)
            mf = metrics(sim_f, b, ppy, cfg)
            stitched += sim_f["rets"][a1:a2]
            folds.append({"train": [iso(b.ts[a0]), iso(b.ts[a1 - 1])], "test": [iso(b.ts[a1]), iso(b.ts[a2 - 1])], "chosen": best[1],
                          "test_net_return": mf.get("net_return"), "test_sharpe": mf.get("sharpe_rf0"), "test_trades": mf.get("trades")})
            start += te_len
        if folds:
            eq, peak, mdd = 1.0, 1.0, 0.0
            for x in stitched:
                eq *= (1 + x)
                peak = max(peak, eq)
                mdd = min(mdd, eq / peak - 1.0)
            sd = S.stdev(stitched, 1)
            same = len({str(sorted(f["chosen"].items())) for f in folds})
            out["walk_forward"] = {"folds": folds, "stitched_net_return": r(eq - 1.0, 4), "stitched_max_drawdown": r(mdd, 4),
                                   "stitched_sharpe_rf0": r(S.mean(stitched) / sd * math.sqrt(ppy), 2) if sd and ppy == ppy else None,
                                   "distinct_parameter_sets": same, "reading": "parameters changed from fold to fold: the best setting is not stable" if same > len(folds) / 2 + 1 else "parameter choice was fairly stable across folds"}
    flags = list(m_all.get("flags", []))
    if m_all.get("cost_drag") and (m_all.get("gross_return") or 0) > 0 and (m_all["cost_drag"] / max(1e-9, m_all["gross_return"])) > 0.5:
        flags.append("costs take more than half of the gross profit")
    out["flags"] = flags
    return out
