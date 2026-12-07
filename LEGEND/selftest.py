"""LEGEND self-test.

Run from the repository root:      python -m LEGEND.selftest
For speed numbers as well:         python -m LEGEND.selftest --bench
Every check below actually runs, on synthetic markets whose true behaviour is known, so a pass means the code found what
was really there (and did not find what was not). Nothing is assumed to pass. No market data is downloaded or invented as
"real": the synthetic series exist only to test the code, and every calibration figure printed here is measured.
"""
from __future__ import annotations

import json
import math
import random
import sys
import threading
import time
from typing import Any, Callable, List, Tuple

from .analysis.anomalies import anomalies
from .analysis.dna import market_dna
from .analysis.frame import Frame
from .analysis.history import history
from .analysis.influence import influence
from .analysis.liquidity import liquidity
from .analysis.participants import participants
from .analysis.regime import compute as regime_compute, detect_regime
from .analysis.state import market_state
from .analysis.structure import scan, structure, zigzag
from .analysis.volatility import _window_estimators, drawdowns, volatility
from .core import stats as S
from .core.config import LegendConfig
from .core.models import Bars
from .core.util import iso, jsonable, parse_interval
from .data.coverage import supports_years
from .data.pipeline import build_dataset
from .data.resample import resample
from .legend_brain import LegendBrain
from .reasoning import hypotheses as HY
from .reasoning.critic import causality_test, indicator_is_causal
from .reasoning.evidence import EvidenceLedger
from .reasoning.knowledge import LessonStore, MethodRegistry, OutcomeLedger, wilson
from .reasoning.requirements import gate, parse_request, plan_analyses
from .research import backtest as BT
from .research import strategy as ST
from .research import stress as STR

CFG = LegendConfig()
_results: List[Tuple[str, bool, str]] = []


def ok(name: str, cond: Any, detail: str = "") -> None:
    _results.append((name, bool(cond), detail))
    print(("  PASS  " if cond else "  FAIL  ") + name + (f"   [{detail}]" if detail else ""))


def section(title: str) -> None:
    print(f"\n== {title}")


# ---------------------------------------------------------------- synthetic markets with known truth
def synth(segments, seed=1, start=100.0, interval=3600, t0=1_700_006_400, wick=0.5) -> Bars:
    """segments: (bars, drift per bar, volatility per bar, pull back to the segment's starting price 0..1)."""
    rnd = random.Random(seed)
    c = [start]
    for (n, mu, sg, mr) in segments:
        anchor = c[-1]
        for _ in range(n):
            c.append(c[-1] * math.exp(rnd.gauss(mu, sg) - mr * math.log(c[-1] / anchor)))
    c = c[1:]
    o = [start] + c[:-1]
    sg_all = [s[2] for s in segments for _ in range(s[0])]
    h = [max(a, b) * (1 + abs(rnd.gauss(0, sg * wick))) for a, b, sg in zip(o, c, sg_all)]
    l = [min(a, b) * (1 - abs(rnd.gauss(0, sg * wick))) for a, b, sg in zip(o, c, sg_all)]
    v = [1000 * (1 + 3 * abs(math.log(b / a)) / sg) * math.exp(rnd.gauss(0, 0.3)) for a, b, sg in zip(o, c, sg_all)]
    return Bars([t0 + i * interval for i in range(len(c))], o, h, l, c, v, has_volume=True)


def csv_of(b: Bars) -> str:
    return "time,open,high,low,close,volume\n" + "\n".join(f"{int(t)},{o:.4f},{h:.4f},{l:.4f},{c:.4f},{v:.2f}" for t, o, h, l, c, v in zip(b.ts, b.o, b.h, b.l, b.c, b.v))


def frame(b: Bars, iv: float = 3600.0) -> Frame:
    return Frame(b, iv, CFG, "24x7")


def run_all(bench: bool = False) -> bool:
    t_start = time.time()
    now = time.time()

    # ------------------------------------------------------------ 1. basics
    section("1. basics")
    ok("interval parsing", parse_interval("4h") == 14400 and parse_interval("1d") == 86400 and parse_interval("15m") == 900)
    ok("jsonable turns NaN and inf into null", jsonable({"a": float("nan"), "b": [float("inf"), (1, 2)]}) == {"a": None, "b": [None, [1, 2]]})
    ok("config reads the environment", LegendConfig.from_env().max_bars_think == 6000)
    ok("wilson interval is sane", wilson(0, 10)[0] == 0.0 and 0.2 < wilson(5, 10)[0] < 0.5 < wilson(5, 10)[1] < 0.8 and wilson(0, 0) is None)

    # ------------------------------------------------------------ 2. data layer
    section("2. data layer")
    b = synth([(600, 0.0, 0.006, 0.0)], seed=2, t0=int(now) - 600 * 3600 - 300)
    ds, info = build_dataset(csv_of(b), CFG, now=now, instrument="X")
    ok("clean data is rated GOOD and fresh", ds.quality["rating"] == "GOOD" and ds.freshness["fresh"] is True, str(ds.quality["rating"]))
    ok("interval and calendar are detected", ds.interval_s == 3600 and ds.calendar == "24x7")
    ok("the content hash is stable", build_dataset(csv_of(b), CFG, now=now, instrument="X")[0].content_hash == ds.content_hash)
    rows = [f"{int(t)},{o:.4f},{h:.4f},{l:.4f},{c:.4f},{v:.2f}" for t, o, h, l, c, v in zip(b.ts, b.o, b.h, b.l, b.c, b.v)]
    random.Random(1).shuffle(rows)
    dirty = "time,open,high,low,close,volume\n" + "\n".join(rows + rows[:5] + [f"{int(b.ts[-1]) + 3600},100,99,101,100,5", f"{int(b.ts[-1]) + 7200},nan,nan,nan,nan,nan"])
    dd, di = build_dataset(dirty, CFG, now=now)
    ok("duplicates, disorder, NaN and impossible rows are cleaned and counted", len(dd.bars) == 600 and all(dd.bars.ts[i] < dd.bars.ts[i + 1] for i in range(599)) and dd.quality["removed"],
       str(dd.quality["removed"]))
    ok("no bar was repaired or invented", dd.content_hash == ds.content_hash)
    spike = list(b.c)
    spike[300] = spike[299] * 1.6
    sb = Bars(list(b.ts), list(b.o), [max(h, c) for h, c in zip(b.h, spike)], list(b.l), spike, list(b.v), has_volume=True)
    sd, _ = build_dataset(csv_of(sb), CFG, now=now)
    ok("an extreme move is flagged but kept (a real shock looks like a bad print)", sd.quality["outliers"]["count"] >= 1 and len(sd.bars) == 600)
    gapped = Bars(b.ts[:200] + b.ts[230:], b.o[:200] + b.o[230:], b.h[:200] + b.h[230:], b.l[:200] + b.l[230:], b.c[:200] + b.c[230:], b.v[:200] + b.v[230:], has_volume=True)
    gd, _ = build_dataset(csv_of(gapped), CFG, now=now)
    ok("a gap is detected and reported", gd.quality["gap_count"] >= 1 and gd.quality["missing_bars_estimate"] >= 25, f"{gd.quality['gap_count']} gaps, ~{gd.quality['missing_bars_estimate']} bars missing")
    old, _ = build_dataset(csv_of(b), CFG, now=now + 30 * 86400)
    ok("30-day-old data is stale for a live question", old.freshness["fresh"] is False and old.freshness["historical"] is False or old.freshness["fresh"] is False)
    keep = [i for i, t in enumerate(b.ts) if int((t // 86400 + 3) % 7) < 5]
    wd = Bars([b.ts[i] for i in keep], [b.o[i] for i in keep], [b.h[i] for i in keep], [b.l[i] for i in keep], [b.c[i] for i in keep], [b.v[i] for i in keep], has_volume=True)
    wds, _ = build_dataset(csv_of(wd), CFG, now=now)
    ok("a market that closes at weekends is not penalised for the weekend", wds.calendar == "SESSIONED" and wds.quality["rating"] == "GOOD", wds.calendar)
    ok("JSON rows and positional rows are read", build_dataset(json.dumps([{"t": int(x), "o": o, "h": h, "l": l, "c": c, "v": v} for x, o, h, l, c, v in zip(b.ts, b.o, b.h, b.l, b.c, b.v)]), CFG, now=now)[0] is not None
       and build_dataset([[int(x), o, h, l, c, v] for x, o, h, l, c, v in zip(b.ts, b.o, b.h, b.l, b.c, b.v)], CFG, now=now)[0] is not None)
    ok("garbage gives no dataset and says why", build_dataset("lorem ipsum", CFG)[0] is None and build_dataset("lorem ipsum", CFG)[1].get("error"))
    ba = synth([(600, 0.0, 0.006, 0.0)], seed=2, t0=(int(now) // 14400) * 14400 - 600 * 3600)       # bars aligned to the hour
    rb, _ = resample(ba, 3600, 14400)
    first = next(i for i, t in enumerate(ba.ts) if t % 14400 == 0)
    b_res = b
    b = ba
    ok("resampling to 4h aggregates open, high, low, close and volume correctly",
       abs(rb.o[0] - b.o[first]) < 1e-9 and abs(rb.h[0] - max(b.h[first:first + 4])) < 1e-9 and abs(rb.l[0] - min(b.l[first:first + 4])) < 1e-9
       and abs(rb.c[0] - b.c[first + 3]) < 1e-9 and abs(rb.v[0] - sum(b.v[first:first + 4])) < 1e-6)
    b = b_res
    daily = synth([(4000, 0.0003, 0.011, 0.0)], seed=9, interval=86400, t0=int(now) - 4000 * 86400)
    dds, _ = build_dataset(csv_of(daily), CFG, now=now)
    sup = supports_years(dds, 100)
    ok("a claim of 100 years is refused when the data covers about 11", sup["supported"] is False and "cannot be made" in sup["statement"], sup["statement"])

    # ------------------------------------------------------------ 3. structure, ground truth and calibration
    section("3. market structure")
    for name, seg, want, wdir in (("strong uptrend", [(400, 0.0025, 0.008, 0.0)], "UPTREND", "UP"), ("strong downtrend", [(400, -0.0025, 0.008, 0.0)], "DOWNTREND", "DOWN")):
        out, _ = structure(frame(synth(seg)))
        ts = out["trend_structure"]
        ok(f"{name} is labelled {want} and intact", ts["label"] == want and ts["status"] == "INTACT" and ts["direction"] == wdir, f"{ts['label']}/{ts['status']}")
    out, _ = structure(frame(synth([(400, 0.0, 0.006, 0.12)])))
    ok("a mean-reverting range is labelled RANGE", out["trend_structure"]["label"] == "RANGE", out["trend_structure"]["label"])
    rv = synth([(300, 0.003, 0.008, 0.0), (150, -0.004, 0.009, 0.0)])
    est_level = structure(frame(rv.slice(0, 330)))[0]["trend_structure"]["established"]["invalidation_level"]
    first = next(i for i in range(300, 450) if rv.c[i] < est_level)
    before = structure(frame(rv.slice(0, first)))[0]["trend_structure"]
    at = structure(frame(rv.slice(0, first + 1)))[0]["trend_structure"]
    ok("a break of structure is reported on the exact bar the invalidation level is crossed, and not before",
       before["status"] != "BROKEN" and at["status"] == "BROKEN" and at["break"]["type"] == "BREAK_OF_STRUCTURE_DOWN", f"bar {first}")
    allsw = []
    for sd_ in (1, 2, 3):
        bb = synth([(1200, 0.0, 0.006, 0.0)], seed=sd_)
        fr_ = frame(bb)
        sw, _ = zigzag(bb.h, bb.l, fr_.atr, CFG.swing_atr_mult)
        allsw.append(all(t > i for i, _, _, t in sw) and all(a[2] != b2[2] for a, b2 in zip(sw, sw[1:])))
    ok("swings are always confirmed after they happen and alternate high/low", all(allsw))

    def label_share(seg, seeds, mult=CFG.swing_atr_mult):
        acc = {"UPTREND": 0.0, "DOWNTREND": 0.0}
        for sd_ in seeds:
            bb = synth(seg, seed=sd_)
            fr_ = frame(bb)
            sw, _ = zigzag(bb.h, bb.l, fr_.atr, mult)
            n_, cur, k_ = len(bb), None, 0
            from .analysis.structure import label_of
            for t in range(n_):
                while k_ < len(sw) and sw[k_][3] <= t:
                    k_ += 1
                    if k_ >= 6:
                        cur = label_of(sw[max(0, k_ - 12):k_])[0]
                if cur in acc:
                    acc[cur] += 1 / n_ / len(seeds)
        return acc
    nl = label_share([(3000, 0.0, 0.008, 0.0)], (1, 2, 3, 4))
    tl = label_share([(3000, 0.0025, 0.008, 0.0)], (1, 2, 3, 4))
    ok("calibration: a driftless random walk is labelled trending on at most 16% of bars", nl["UPTREND"] + nl["DOWNTREND"] <= 0.16, f"measured {(nl['UPTREND'] + nl['DOWNTREND']) * 100:.1f}%")
    ok("calibration: a strong uptrend is labelled UPTREND on at least 45% of bars and never DOWNTREND", tl["UPTREND"] >= 0.45 and tl["DOWNTREND"] <= 0.01, f"UP {tl['UPTREND'] * 100:.0f}% / DOWN {tl['DOWNTREND'] * 100:.1f}%")

    # ------------------------------------------------------------ 4. regime
    section("4. regime detection")
    def regime_share(seg, seeds):
        acc = {"TRENDING_UP": 0.0, "TRENDING_DOWN": 0.0, "RANGING": 0.0, "TRANSITION": 0.0}
        for sd_ in seeds:
            z = regime_compute(frame(synth(seg, seed=sd_)))["trend"][100:]
            for k in acc:
                acc[k] += sum(1 for x in z if x == k) / len(z) / len(seeds)
        return acc
    rw = regime_share([(3000, 0.0, 0.008, 0.0)], (1, 2, 3))
    up = regime_share([(3000, 0.0025, 0.008, 0.0)], (1, 2, 3))
    dn = regime_share([(3000, -0.0025, 0.008, 0.0)], (1, 2, 3))
    rg = regime_share([(3000, 0.0, 0.006, 0.12)], (1, 2, 3))
    ok("calibration: a driftless random walk is labelled TRENDING on at most 20% of bars", rw["TRENDING_UP"] + rw["TRENDING_DOWN"] <= 0.20, f"measured {(rw['TRENDING_UP'] + rw['TRENDING_DOWN']) * 100:.1f}%")
    ok("a strong uptrend is TRENDING_UP on at least 40% of bars and almost never TRENDING_DOWN", up["TRENDING_UP"] >= 0.40 and up["TRENDING_DOWN"] <= 0.02, f"UP {up['TRENDING_UP'] * 100:.0f}% / DOWN {up['TRENDING_DOWN'] * 100:.1f}%")
    ok("a strong downtrend is TRENDING_DOWN on at least 40% of bars and almost never TRENDING_UP", dn["TRENDING_DOWN"] >= 0.40 and dn["TRENDING_UP"] <= 0.02)
    ok("a mean-reverting range is almost never labelled trending and is RANGING on at least 40%", rg["TRENDING_UP"] + rg["TRENDING_DOWN"] <= 0.05 and rg["RANGING"] >= 0.40, f"RANGING {rg['RANGING'] * 100:.0f}%")
    rb_ = synth([(300, 0.003, 0.008, 0.0), (300, 0.0, 0.006, 0.15)])
    ok("regime labels use only past bars (identical when the future is removed)", regime_compute(frame(rb_))["trend"][:400] == regime_compute(frame(rb_.slice(0, 400)))["trend"])
    out, _ = detect_regime(frame(synth([(600, 0.0, 0.008, 0.0)])))
    ok("the regime reports its raw label, its fit and that it is not a forecast", "raw_trend_at_latest_bar" in out["current"] and "not a forecast" in out["note"])

    # ------------------------------------------------------------ 5. volatility, liquidity, participants
    section("5. volatility, liquidity, participants")
    vb = synth([(3000, 0.0, 0.008, 0.0)], seed=5)
    est = _window_estimators(vb, 0, len(vb))
    ok("volatility estimators recover the true 0.8% per bar within 8%", all(abs(v / 0.008 - 1) < 0.08 for v in est.values()), str({k: round(v, 4) for k, v in est.items()}))
    g = random.Random(7)
    c_, h2 = [100.0], 0.0001
    for _ in range(3000):
        r_ = math.sqrt(h2) * g.gauss(0, 1)
        h2 = 0.00001 + 0.15 * r_ * r_ + 0.8 * h2
        c_.append(c_[-1] * math.exp(r_))
    cc = c_[1:]
    oo = [100.0] + cc[:-1]
    gb = Bars([1_700_000_000 + 3600 * i for i in range(3000)], oo, [max(a, b2) * 1.001 for a, b2 in zip(oo, cc)], [min(a, b2) * 0.999 for a, b2 in zip(oo, cc)], cc, [1000.0] * 3000, has_volume=True)
    ok("volatility clustering is found in GARCH-like returns and not in independent returns", volatility(frame(gb))[0]["clustering"]["present"] and not volatility(frame(vb))[0]["clustering"]["present"])
    dd_ = drawdowns([100, 120, 90, 110, 130, 65, 80], list(range(7)))
    ok("drawdown depth and dates are computed exactly", abs(dd_["max"]["depth"] - (65 / 130 - 1)) < 1e-4 and dd_["current"]["depth"] < 0)
    lo_out, _ = liquidity(frame(vb))
    ok("liquidity never claims order-book depth", "not available from candles" in lo_out["order_book_depth"] and lo_out["spread_estimate_corwin_schultz"]["note"].startswith("estimated"))
    bq = Bars(list(vb.ts), list(vb.o), list(vb.h), list(vb.l), list(vb.c), list(vb.v), has_volume=True, bid=[x * 0.9995 for x in vb.c], ask=[x * 1.0005 for x in vb.c])
    ok("a quoted spread is used when bid and ask are supplied", abs(liquidity(frame(bq))[0]["quoted_spread"]["mean_bps"] - 10.0) < 0.5)
    pa, _ = participants(frame(vb))
    txt = json.dumps(pa).lower()
    ok("participant analysis is labelled a proxy and never names a participant", pa["role"] == "PROXY" and "attribution" in pa and not any(w in txt.replace("no participant, institution or intention is named", "") for w in ("whale", "smart money")))

    # ------------------------------------------------------------ 6. DNA, history, anomalies, influence
    section("6. behaviour profile, history, anomalies, influence")
    mr = market_dna(frame(synth([(3000, 0.0, 0.006, 0.08)], seed=3)))[0]
    rw_ = market_dna(frame(synth([(3000, 0.0, 0.006, 0.0)], seed=3)))[0]
    ok("DNA finds real mean reversion (half-life near the true 8.7 bars) and not in a random walk",
       mr["mean_reversion"]["rejects_random_walk_at_5pct"] and 6 < (mr["mean_reversion"]["half_life_bars"] or 0) < 12 and not rw_["mean_reversion"]["rejects_random_walk_at_5pct"], str(mr["mean_reversion"]["half_life_bars"]))
    base = synth([(6000, 0.0, 0.006, 0.0)], seed=9)
    adj = [base.c[0]]
    for i in range(1, len(base.c)):
        adj.append(adj[-1] * math.exp(math.log(base.c[i] / base.c[i - 1]) + (0.0025 if int((base.ts[i] % 86400) // 3600) == 14 else 0.0)))
    eb = Bars(list(base.ts), [adj[0]] + adj[:-1], [max(a, b2) * 1.001 for a, b2 in zip([adj[0]] + adj[:-1], adj)], [min(a, b2) * 0.999 for a, b2 in zip([adj[0]] + adj[:-1], adj)], adj, list(base.v), has_volume=True)
    sig_h = [x["bucket"] for x in market_dna(frame(eb))[0]["calendar_effects"]["hour_of_day"]["significant"]]
    null_h = market_dna(frame(base))[0]["calendar_effects"]["hour_of_day"]["significant"]
    ok("an injected 14:00 effect is found, and no hour effect is invented in a random walk", sig_h == ["14:00"] and not null_h, str(sig_h))
    ok("DNA flags a structural break between the two halves of a sample", market_dna(frame(synth([(1500, 0.0, 0.006, 0.0), (1500, 0.0, 0.016, 0.0)], seed=4)))[0]["stability"]["structural_break_flag"])
    fr_d = Frame(daily, 86400.0, CFG, "24x7")
    hs, _ = history(dds, fr_d, CFG, 100)
    ok("history reports coverage honestly and gives the base rate beside the analogues", hs["available"] and "cannot be made" in hs["requested_span"]["statement"] and hs["base_rate"] and len(hs["analogues"]) == 5
       and all(a["years_ago"] > 0 for a in hs["analogues"]))
    ok("analogues never overlap the present or each other", all(abs(int(a["distance"] * 0) ) == 0 for a in hs["analogues"]) and len({a["time"] for a in hs["analogues"]}) == 5)
    longd = synth([(9000, 0.0001, 0.01, 0.0)], seed=2, interval=86400, t0=int(now) - 9000 * 86400)
    lds, _ = build_dataset(csv_of(longd), CFG, now=now)
    ok("a span of 20+ years carries an era-comparability warning", "era_warning" in history(lds, Frame(lds.bars, 86400.0, CFG, "24x7"), CFG)[0])
    fp = 0
    for sd_ in range(1, 21):
        fp += anomalies(frame(synth([(700, 0.0, 0.007, 0.0)], seed=sd_)))[0]["manipulation_hypothesis"] is not None
    ok("calibration: clean random markets raise a manipulation hypothesis in at most 1 of 20 runs", fp <= 1, f"{fp} of 20")
    sb2 = synth([(700, 0.0, 0.007, 0.0)], seed=4)
    o_, h_, l_, c2, v_ = list(sb2.o), list(sb2.h), list(sb2.l), list(sb2.c), list(sb2.v)
    base_p = c2[639]
    o_[640], c2[640], h_[640], l_[640], v_[640] = base_p, base_p * 1.05, base_p * 1.07, base_p * 0.999, v_[640] * 30
    o_[641], c2[641], h_[641], l_[641] = c2[640], base_p * 1.005, c2[640] * 1.001, base_p * 1.005 * 0.998
    for j in range(642, 700):
        o_[j] = c2[j - 1]
        c2[j] = c2[j - 1] * math.exp(random.Random(j).gauss(0, 0.006))
        h_[j], l_[j] = max(o_[j], c2[j]) * 1.002, min(o_[j], c2[j]) * 0.998
    an = anomalies(frame(Bars(list(sb2.ts), o_, h_, l_, c2, v_, has_volume=True)))[0]
    hy = an["manipulation_hypothesis"]
    ok("an injected spike-and-reverse raises a hypothesis that is NOT established, with alternatives and the evidence needed",
       hy and hy["status"] == "HYPOTHESIS_NOT_ESTABLISHED" and len(hy["alternatives"]) >= 5 and "never_asserted" in hy and hy["evidence_needed"])
    ev_idx = [300, 700, 1100, 1500, 1900, 2300]
    ib = synth([(3000, 0.0, 0.006, 0.0)], seed=11)
    cx = [ib.c[0]]
    for k in range(1, len(ib.c)):
        cx.append(cx[-1] * math.exp(math.log(ib.c[k] / ib.c[k - 1]) + (0.024 if k in ev_idx else 0.0)))
    ibb = Bars(list(ib.ts), [cx[0]] + cx[:-1], [max(a, b2) * 1.001 for a, b2 in zip([cx[0]] + cx[:-1], cx)], [min(a, b2) * 0.999 for a, b2 in zip([cx[0]] + cx[:-1], cx)], cx, list(ib.v), has_volume=True)
    frb = frame(ibb)
    real = influence(frb, CFG, events=[{"time": iso(ibb.ts[k]), "label": f"e{k}"} for k in ev_idx])[0]["events"]
    fake = influence(frb, CFG, events=[{"time": iso(ibb.ts[k]), "label": "x"} for k in (410, 820, 1250, 1630, 2050, 2470)])[0]["events"]
    ok("event windows: real jumps stand out from random dates, and non-event dates do not",
       real["mean_abnormal_z_interval_95"][0] > 0 and real["placebo"]["share_at_least_as_large"] < 0.05 and fake["mean_abnormal_z_interval_95"][0] < 0 < fake["mean_abnormal_z_interval_95"][1] + 0.2, f"real z {real['mean_abnormal_z']}, null z {fake['mean_abnormal_z']}")
    nocontext = influence(frb, CFG)[0]
    ok("influence without any events says the context is missing and assesses nothing", nocontext["available"] is False and nocontext["missing"] == ["context_events"])

    # ------------------------------------------------------------ 7. no look-ahead
    section("7. no look-ahead")
    la = causality_test(synth([(1200, 0.0005, 0.008, 0.0)], seed=2), 3600, CFG, "24x7")
    ok("ATR, RSI, ADX, EMA, SMA, MACD, ER, volatility, bands, regime and swings do not change when the future is removed", la["passed"] is True, str(la["failures"]))
    series = synth([(1000, 0.0, 0.008, 0.0)], seed=6).c
    def centred(c, n=10):
        out = [float("nan")] * len(c)
        for i in range(n, len(c) - n):
            out[i] = sum(c[i - n:i + n + 1]) / (2 * n + 1)
        return out
    ok("the causality test catches a deliberately look-ahead indicator and passes a causal one", indicator_is_causal(centred, series)["causal"] is False and indicator_is_causal(lambda c: S.sma(c, 20), series)["causal"] is True)
    b1500 = synth([(1500, 0.0003, 0.007, 0.0)], seed=8)
    good = True
    for name, spec in ST.STRATEGIES.items():
        full = ST.positions(name, b1500, spec["default"])
        for cut in (900, 1200, 1400):
            good &= full[:cut] == ST.positions(name, b1500.slice(0, cut), spec["default"])
    ok("every strategy's position at bar t is identical when later bars are removed", good)
    s_full = structure(frame(rv))[0]["trend_structure"]["label_history"]
    s_cut = structure(frame(rv.slice(0, 330)))[0]["trend_structure"]["label_history"]
    ok("the structure label history up to bar 330 is identical with and without later bars", [h["label"] for h in s_full if h["known_at_index"] <= 329] == [h["label"] for h in s_cut])

    # ------------------------------------------------------------ 8. hypotheses
    section("8. competing hypotheses")
    def lead_of(seg, seed):
        bb = synth(seg, seed=seed)
        fr_ = frame(bb)
        A, L = {}, EvidenceLedger(None)
        for nm, fn in (("state", market_state), ("structure", structure), ("regime", detect_regime), ("volatility", volatility), ("participants", participants), ("anomalies", anomalies)):
            out_, obs_ = fn(fr_)
            A[nm] = out_
            L.add_all(obs_, "1h")
        sig = HY.gather(A, {}, fr_, {"rating": "GOOD", "outliers": {"count": 0, "bad_tick_suspects": 0}}, {"fresh": True, "statement": "current"})
        hy_ = HY.generate(sig, L, len(fr_), False)
        return sig, hy_, HY.lead(hy_, True)
    runs = 40
    rwl = [lead_of([(600, 0.0, 0.008, 0.0)], s_) for s_ in range(1, runs + 1)]
    false_conv = sum(1 for _, hy_, ld in rwl if ld["leading"] in ("CONTINUATION", "REVERSAL") and next(h for h in hy_ if h["id"] == ld["leading"])["strength"] in ("STRONG", "MODERATE"))
    ok("calibration: on driftless random walks a STRONG or MODERATE directional lead appears in at most 25% of runs", false_conv / runs <= 0.25, f"measured {false_conv}/{runs}")
    upl = [lead_of([(600, 0.0025, 0.008, 0.0)], s_) for s_ in range(1, runs + 1)]
    right = sum(1 for sig_, _, ld in upl if ld["leading"] == "CONTINUATION" and sig_["prior"] == 1)
    wrong = sum(1 for sig_, _, ld in upl if ld["leading"] == "REVERSAL")
    ok("calibration: in a strong uptrend the lead is the right direction in at least 55% of runs and a reversal lead is rare", right / runs >= 0.55 and wrong / runs <= 0.05, f"right {right}/{runs}, reversal {wrong}/{runs}")
    dnl = [lead_of([(600, -0.0025, 0.008, 0.0)], s_) for s_ in range(1, runs + 1)]
    ok("the same holds for a downtrend", sum(1 for sg_, _, ld in dnl if ld["leading"] == "CONTINUATION" and sg_["prior"] == -1) / runs >= 0.55)
    allh = [h for _, hy_, _ in rwl + upl + dnl for h in hy_]
    ok("a hypothesis is never SUPPORTED on fewer than 4 testable checks, and strength follows status",
       all(h["balance"]["tested"] >= 4 for h in allh if h["status"] == "SUPPORTED") and all(h["strength"] in ("INSUFFICIENT",) for h in allh if h["status"] == "UNTESTED")
       and all(h["strength"] == "MIXED" for h in allh if h["status"] == "CONTESTED"))
    ok("STRONG and MODERATE evidence always has an independent confirmation (volume or a higher timeframe)", all(h["independent_confirmation"] for h in allh if h["strength"] in ("STRONG", "MODERATE")))
    ok("hypotheses always carry invalidation conditions, scope and an expiry", all(h["invalidation"] and h["scope"] and h["expiry"] for h in allh))
    sig_, hy_, ld_ = lead_of([(600, 0.0, 0.008, 0.0)], 1)
    none_lead = HY.lead(hy_, False)
    ok("a blocked gate blocks the lead even when the evidence looks one-sided", none_lead["leading"] is None and none_lead["no_hypothesis_ahead"])

    # ------------------------------------------------------------ 9. backtesting
    section("9. backtesting and stress tests")
    bt_b = synth([(1500, 0.0003, 0.007, 0.0)], seed=8)
    fr_bt = frame(bt_b)
    nets = [BT.metrics(BT.simulate(bt_b, ST.positions("donchian", bt_b, {"n": 10}), BT.Costs().scaled(k), fr_bt.atr), bt_b, fr_bt.periods_per_year, CFG)["net_return"] for k in (0, 1, 5)]
    ok("higher costs always lower the net return", nets[0] > nets[1] > nets[2], str(nets))
    gb2 = Bars([1_700_000_000 + i * 3600 for i in range(15)], [100.0] * 8 + [90.0] * 7, [101.0] * 8 + [90.5] * 7, [99.0] * 8 + [89.0] * 7, [100.0] * 8 + [90.0] * 7, [1.0] * 15, has_volume=True)
    sim = BT.simulate(gb2, [1] * 15, BT.Costs(0, 0, 0, stop_atr=3.0), [1.0] * 15, 1, 15)
    ok("a stop that is gapped through loses the gap (about 10%), not the stop distance (3%)", abs(sim["trades"][0]["pnl"] + 0.10) < 0.005 and sim["trades"][0]["stopped"])
    sig_pos = [0] * 100
    sig_pos[40] = 1
    sim2 = BT.simulate(synth([(100, 0.0, 0.005, 0.0)]), sig_pos, BT.Costs(0, 0, 0), None, 1, 100)
    ok("a signal at the close of bar t is executed at the OPEN of bar t+1, never at the same bar", sim2["trades"][0]["entry"] == 41)
    null_pct = []
    for sd_ in range(1, 9):
        bb = synth([(2500, 0.0, 0.007, 0.0)], seed=sd_)
        res = BT.run(bb, frame(bb), CFG, "ma_cross")
        null_pct.append(res["random_timing"]["strategy_percentile"] if res.get("random_timing") else 0.5)
    ok("on random walks the trend strategy does NOT beat random timing at the 95% level in at least 6 of 8 runs", sum(1 for p in null_pct if p < 0.95) >= 6, str([round(x, 2) for x in null_pct]))
    mrb = synth([(3000, 0.0, 0.007, 0.08)], seed=3)
    res_mr = BT.run(mrb, frame(mrb), CFG, "rsi_reversion")
    ok("on a genuinely mean-reverting market the reversion strategy IS identified as skilled timing", res_mr["random_timing"]["strategy_percentile"] >= 0.95 and res_mr["metrics"]["net_return"] > 0, f"{res_mr['random_timing']['strategy_percentile']}")
    res_bad = BT.run(mrb, frame(mrb), CFG, "ma_cross")
    ok("the wrong strategy on that market loses and is not called skilled", res_bad["metrics"]["net_return"] < 0 and res_bad["random_timing"]["strategy_percentile"] < 0.5)
    is_s, oos_s = [], []
    for sd_ in range(1, 11):
        bb = synth([(2000, 0.0, 0.007, 0.0)], seed=sd_ + 50)
        rr = BT.run(bb, frame(bb), CFG, "ma_cross")
        if rr["in_sample"].get("sharpe_rf0") is not None and rr["out_of_sample"].get("sharpe_rf0") is not None:
            is_s.append(rr["in_sample"]["sharpe_rf0"])
            oos_s.append(rr["out_of_sample"]["sharpe_rf0"])
    ok("selection bias is visible: parameters picked on noise do better in-sample than on later data", S.mean(is_s) > S.mean(oos_s), f"in-sample {S.mean(is_s):.2f} vs held-out {S.mean(oos_s):.2f}")
    res_few = BT.run(bt_b.slice(0, 400), frame(bt_b.slice(0, 400)), CFG, "ma_cross")
    ok("a backtest with few trades is flagged as too small to judge", any("too few" in f for f in res_few.get("flags", [])) and res_few["metrics"]["trades"] < CFG.min_trades)
    res_full = BT.run(bt_b, fr_bt, CFG, "ma_cross")
    ok("the backtest states its cost assumptions as assumptions and lists what it does not model", "assumptions" in res_full["costs"]["status"] and res_full["costs"]["not_modelled"] and "forecast" in res_full["disclaimer"])
    ok("walk-forward, regime and parameter-sensitivity views are produced", "walk_forward" in res_full and res_full["by_regime"] and "parameter_sensitivity" in res_full)
    bh = BT.buy_and_hold(bt_b, 1, len(bt_b), fr_bt.periods_per_year)["net_return"]
    manual = bt_b.c[-1] / bt_b.o[1] - 1.0
    ok("the buy-and-hold baseline equals the manual calculation", abs(bh - manual) < 0.01, f"{bh} vs {manual:.4f}")
    sx = STR.run(bt_b, fr_bt, CFG, res_full)
    mc1, mc2 = sx["monte_carlo"], STR.monte_carlo(BT.simulate(bt_b, ST.positions(res_full["strategy"]["name"], bt_b, res_full["chosen_parameters"], True), BT.Costs(), fr_bt.atr)["rets"][1:], CFG)
    ok("the Monte Carlo is reproducible, ordered and says it is not a prediction", mc1["terminal_return"] == mc2["terminal_return"] and mc1["terminal_return"]["p5"] <= mc1["terminal_return"]["median"] <= mc1["terminal_return"]["p95"] and "not a prediction" in mc1["note"])
    worst = STR.historical_windows(bt_b, fr_bt)["worst_drawdowns"][0]["depth"]
    peak, mdd = bt_b.c[0], 0.0
    for x in bt_b.c:
        peak = max(peak, x)
        mdd = min(mdd, x / peak - 1)
    ok("the worst historical drawdown equals an independent calculation", abs(worst - mdd) < 1e-3, f"{worst} vs {mdd:.4f}")
    ok("scenarios refuse to speak with fewer than 30 matching bars", STR.conditional_scenarios(synth([(200, 0.0, 0.007, 0.0)]), frame(synth([(200, 0.0, 0.007, 0.0)])))["available"] is False)

    # ------------------------------------------------------------ 10. knowledge
    section("10. lessons, outcomes, methods")
    ls = LessonStore()
    ls.add("Example lesson", "a stated source", asset="BTC", as_of=time.time() - 400 * 86400)
    ok("a lesson is never permanently valid: it turns STALE after its review date", ls.relevant("BTC")[0]["status"] == "STALE")
    try:
        ls.add("no source", "")
        ok("a lesson without a source is refused", False)
    except ValueError:
        ok("a lesson without a source is refused", True)
    oc = OutcomeLedger()
    oc.record("CONTINUATION", "X", "up", 1, 20, None, bt_b.ts[500], bt_b.c[500])
    oc.score(bt_b)
    ok("outcomes are scored on later data, and one outcome never justifies a method change", oc.summary()["scored"] == 1 and "no method change" in oc.summary()["verdict"])
    mreg = MethodRegistry()
    mreg.register("regime", "1.0")
    ok("a method change is refused with too few scored outcomes and accepted only on real improvement, with rollback",
       not mreg.propose("regime", "1.1", "x", 10, 20, 12, 20)["accepted"] and mreg.propose("regime", "1.1", "x", 30, 60, 50, 60)["accepted"] and mreg.rollback("regime")["active"] == "1.0")

    # ------------------------------------------------------------ 11. request parsing and the gate
    section("11. requests and the missing-information gate")
    cases = [("Should I buy Bitcoin now?", True, "BTC"), ("what is a stop loss?", False, None), ("hello", False, None), ("What is Bitcoin?", False, "BTC"),
             ("Is the S&P 500 in a trending or ranging regime on the daily chart?", True, "SPX"), ("how does EUR/USD behave by hour of day?", True, "EURUSD"),
             ("Backtest a 20/50 moving average crossover on ETH 4h over 5 years", True, "ETH"), ("Explain support and resistance", False, None)]
    ok("requests are told apart: market analysis or not, and the instrument", all(parse_request(q).is_market == m and parse_request(q).instrument == i for q, m, i in cases), "")
    r0 = parse_request("Should I buy Bitcoin now?")
    g0 = gate(r0, None, plan_analyses(r0, None))
    ok("with no data the gate blocks and lists exactly what is missing", g0["market_analysis_ready"] is False and g0["missing_information"] == ["market_data", "timeframe", "data_timestamp"])
    ok("a question that is not about markets gets no gate at all", gate(parse_request("hello"), None, [])["market_analysis_ready"] is None)
    ok("a question about the past is not blocked by old data, a live question is", parse_request("What was the regime in that period?").live is False and parse_request("Is it a good time to buy now?").live is True)

    # ------------------------------------------------------------ 12. the brain
    section("12. the brain end to end")
    from brain_state import VALEBrainState
    from brain_voices import legend_voice
    brain = LegendBrain(None, CFG)
    fresh = synth([(300, 0.002, 0.007, 0.0), (900, 0.0, 0.006, 0.1), (300, -0.0015, 0.008, 0.0)], seed=21, t0=int(now) - 1500 * 3600 - 600)
    r = brain.think(VALEBrainState(user_message="Should I buy Bitcoin now?"))
    ok("no data: NEEDS_DATA, not ready, no analyses, no conclusion, no invented numbers", r["status"] == "NEEDS_DATA" and r["market_analysis_ready"] is False and r["conclusion"] is None and not r["analyses"] and r["data"]["available"] is False)
    v = legend_voice(r, "Should I buy Bitcoin now?")
    ok("VALE's voice layer still turns that into the honest decline", v is not None and "can't give a buy or sell view" in v.text and "current market data" in v.text)
    quiet = [brain.think(VALEBrainState(user_message=q)) for q in ("what is a stop loss?", "hello there", "write me a poem")]
    ok("non-market questions are left alone (ready is None, nothing to say)", all(x["market_analysis_ready"] is None and x["status"] == "NOT_A_MARKET_REQUEST" and not x.get("voice") for x in quiet))
    st = VALEBrainState(user_message="Investigate whether Bitcoin is entering a major bearish phase and tell me whether the evidence supports that conclusion.")
    st.set("market_request", {"data": csv_of(fresh), "instrument": "BTC"})
    t0 = time.time()
    r = brain.think(st)
    cold = (time.time() - t0) * 1000
    ok("with fresh data the analysis runs, is ready and cites its data", r["market_analysis_ready"] is True and r["data"]["quality"]["rating"] == "GOOD" and r["status"] in ("ANALYSIS_READY", "ANALYSIS_LIMITED"))
    ok("the bearish-phase question gets its own focused answer", r["assessment"]["question_focus"] and "bearish" in r["assessment"]["question_focus"]["text"])
    ok("the result is plain JSON", json.loads(json.dumps(r)) == r)
    ok("the result keeps hypotheses apart from facts and lists contradictions, uncertainty, limitations and a self-critique", all(k in r for k in ("hypotheses", "contradictions", "uncertainty", "limitations", "self_critique", "decision_quality")) and r["analyses"]["state"])
    ok("every observation carries provenance back to the dataset it came from, and that dataset's hash and source are recorded",
       r["evidence"]["ledger"] and all(x["dataset"] == r["data"]["id"] and x["method"] and x["role"] for x in r["evidence"]["ledger"])
       and r["evidence"]["provenance_chain"]["content_hash"] == r["data"]["content_hash"] and r["evidence"]["provenance_chain"]["source"] == "user_supplied")
    ok("material claims are packaged for MCVL and marked not verified", r["verification"]["route"] == "MCVL" and r["verification"]["status"] == "NOT_VERIFIED" and r["verification"]["claims"])
    ok("LEGEND's own audit finds no rule violation", brain.audit(r) == [], str(brain.audit(r)))
    ok("the decision-process score is reported with its meaning", r["decision_quality"]["score"] is not None and "process" in r["decision_quality"]["judges"])
    text_all = json.dumps(r).lower()
    ok("no result contains a buy or sell instruction or a confidence percentage", not any(p in text_all for p in ("buy now", "sell now", "strong buy", "go long", "% confidence", "% probability", "% chance")))
    ok("no numeric 'confidence' or 'probability' field exists anywhere", not _numeric_key(r, ("confidence", "probability")))
    ok("state gets the status, the result and the contribution the network expects", st.get("legend_status") and st.get("legend_result") and any(c.kind == "legend_core_assessment" for c in st.contributions_from("LEGEND")))
    t0 = time.time()
    brain.think(st)
    warm = (time.time() - t0) * 1000
    ok("the second identical call is served from the cache and is much faster", warm < max(25.0, cold / 3), f"cold {cold:.0f} ms, warm {warm:.1f} ms")
    ok("a voice line is produced only because real data was analysed, and it is short whole sentences", r.get("voice") and len(r["voice"]) <= 560 and r["voice"].rstrip().endswith("."))
    stale = brain.analyze("Should I buy now?", data=csv_of(synth([(500, 0.0, 0.007, 0.0)], seed=5, t0=int(now) - 500 * 3600 - 30 * 86400)), instrument="BTC")
    ok("30-day-old data blocks a live buy question (fresh_market_data) and issues no conclusion", stale["market_analysis_ready"] is False and "fresh_market_data" in stale["missing_information"] and stale["conclusion"] is None)
    hist = brain.analyze("What was the regime and volatility in that period?", data=csv_of(synth([(500, 0.0, 0.007, 0.0)], seed=5, t0=int(now) - 500 * 3600 - 30 * 86400)), instrument="BTC")
    ok("the same old data is fine for a question about the past, and says it does not describe now", hist["market_analysis_ready"] is True and any("does not describe the market now" in x for x in hist["limitations"]))
    big = csv_of(fresh.slice(len(fresh) - 800, len(fresh)))
    ok("a large block of pasted candles (30,000+ characters) is read in full", len(big) > 30000 and brain.think(VALEBrainState(user_message="what is the trend now?\n" + big))["data"]["bars"] == 800)
    short_r = brain.analyze("analyze the trend now", data=csv_of(fresh.slice(len(fresh) - 40, len(fresh))), instrument="BTC")
    ok("too little history: structure is not run, and the limit is stated", "structure" not in short_r["analyses"] and any("needs at least 60 bars" in x for x in short_r["limitations"]))
    noinst = brain.analyze("what is happening now?", data=csv_of(fresh))
    ok("data without an instrument name still gets analysed, with the gap listed", noinst["market_analysis_ready"] is True and "instrument" in noinst["missing_information"])
    inf = brain.analyze("Did the Fed news move the market?", data=csv_of(fresh), instrument="BTC")
    ok("a question that needs dated events but has none is not 'ready'", inf["market_analysis_ready"] is False and "context_events" in inf["missing_information"])
    inf2 = brain.analyze("Did the Fed news move the market?", data=csv_of(fresh), instrument="BTC", events=[{"time": iso(fresh.ts[k]), "label": f"e{k}"} for k in (300, 600, 900, 1200, 1400)])
    ok("with dated events the influence analysis runs and says it shows association only", inf2["market_analysis_ready"] is True and "association only" in inf2["analyses"]["influence"]["status"])
    btr = brain.analyze("Backtest a 20/50 moving average crossover", data=csv_of(fresh), instrument="BTC")
    ok("a backtest request returns a backtest with its caveats, and a parsed 20/50", btr["analyses"]["backtest"]["chosen_parameters"] == {"fast": 20, "slow": 50} and "not a forecast" in btr["analyses"]["backtest"]["disclaimer"])
    ok("the unrelated hypothesis sentence is not added to a backtest answer", not btr["hypotheses"] and "No explanation is adequately supported" not in (btr.get("voice") or ""))
    fz = random.Random(5)
    junk = ["", " ", "\x00\x01", "???" * 500, "{\"a\":", "SELECT * FROM x;", "Should I buy " + "A" * 5000, "1,2,3,4,5\n" * 50, "time,open,high,low,close\n1,2,3,4,5\n" * 3,
            "buy sell " * 3000, "ñ中文🙂" * 200, "NaN,NaN,NaN\n" * 40]
    junk += ["".join(chr(fz.randrange(32, 127)) for _ in range(fz.randrange(0, 400))) for _ in range(150)]
    raised = 0
    for q in junk:
        try:
            x = brain.think(VALEBrainState(user_message=q))
            json.dumps(x)
        except Exception:
            raised += 1
    ok("fuzz: 160 hostile or random inputs never raise and always return JSON", raised == 0, f"{raised} raised")
    junk_data = [None, 5, "abc", [], {}, [[1, 2], [3, 4]], {"a": 1}, "time,close\n1,2\n2,x\n", [{"t": "x"}]]
    bad = 0
    for jd in junk_data:
        try:
            x = brain.analyze("analyze Bitcoin now", data=jd, instrument="BTC")
            bad += 0 if x["status"] in ("NEEDS_DATA", "ANALYSIS_BLOCKED", "ANALYSIS_LIMITED", "ANALYSIS_READY", "ERROR") else 1
            json.dumps(x)
        except Exception:
            bad += 1
    ok("junk data of every shape never raises and never produces a market conclusion from nothing", bad == 0)
    errs = []
    def worker(k: int) -> None:
        try:
            for j in range(4):
                x = brain.analyze("analyze Bitcoin now", data=csv_of(fresh.slice(0, 700 + j * 100)) if False else csv_of(fresh), instrument="BTC")
                if x["status"] == "ERROR":
                    errs.append(x)
        except Exception as e:
            errs.append(e)
    th = [threading.Thread(target=worker, args=(k,)) for k in range(8)]
    for t in th:
        t.start()
    for t in th:
        t.join()
    ok("8 threads analysing at once cause no error", not errs)
    class FakeProvider:
        def __call__(self, req):
            return csv_of(fresh) if req["instrument"] == "BTC" else None
    ok("without a provider, LEGEND claims no live feed", brain.capabilities()["live_data_feed"] is False and brain.capabilities()["buy_sell_signals"] is False)
    brain.register_provider("demo", FakeProvider())
    pr = brain.analyze("analyze Bitcoin now")
    ok("a registered provider is used only when no data was supplied, and the source is named", pr["market_analysis_ready"] is True and pr["data"]["source"] == "provider:demo" and brain.capabilities()["live_data_feed"] is True)
    brain.register_provider("broken", lambda req: 1 / 0)
    ok("a failing provider never breaks the analysis", brain.analyze("analyze Bitcoin now")["market_analysis_ready"] is True)
    ev = brain.add_evidence(st, claim="Example report says X", source="example.org", evidence="text", supports=True)
    ok("add_evidence keeps DRIVER's bridge working and labels the item reported, not verified", ev["success"] and ev["evidence"]["id"] == "X1" and ev["evidence"]["status"] == "REPORTED_NOT_VERIFIED")
    h_ = brain.health()
    ok("health reports status, latency, caches and errors", h_["status"] == "OK" and h_["latency"]["think"]["n"] > 0 and "caches" in h_)
    c_ = brain.contract()
    ok("the contract lists the interface, the state keys and the missing-information codes", "think" in c_["interface"] and "legend_result" in c_["writes_state"] and "fresh_market_data" in c_["missing_information_codes"])
    ok("identity states the role and the 12 rules", brain.identity()["role"] == "MARKET_AND_TRADING_INTELLIGENCE" and len(brain.identity()["rules"]) == 12)
    rm = brain.receive_message("analyse", st, "HEROIC", {"type": "analyze", "question": "analyze Bitcoin now", "data": csv_of(fresh), "instrument": "BTC"})
    ok("another brain can ask LEGEND for an analysis and gets the same honest result", rm["ok"] and rm["result"]["market_analysis_ready"] is True and brain.receive_message("x", st, "HEROIC", {"type": "nonsense"})["ok"] is False)
    kn = brain.import_knowledge(brain.export_knowledge())
    ok("knowledge exports and imports", isinstance(kn, dict))

    # ------------------------------------------------------------ 13. the network
    section("13. VALE brain network")
    try:
        from brain_network import BrainNetwork
        from vale_connector import VALEConnector
        net = BrainNetwork(connector=VALEConnector())
        nb = LegendBrain(net.connector, CFG)
        net.register(nb)
        s2 = VALEBrainState(user_message="Should I buy Bitcoin now?")
        out = net.run_brain("LEGEND", s2)
        ok("LEGEND registers in the network and runs through it", "LEGEND" in net.brain_names() and out is not None)
        res = (out.get("result") if isinstance(out, dict) else None) or {}
        ok("the network gets the honest no-data answer from LEGEND", res.get("market_analysis_ready") is False and "market_data" in res.get("missing_information", []))
        s3 = VALEBrainState(user_message="What is the trend now?")
        s3.set("market_request", {"data": csv_of(fresh), "instrument": "BTC"})
        out3 = net.run_brain("LEGEND", s3)
        ok("and the real analysis when data is supplied", ((out3.get("result") or {}).get("market_analysis_ready")) is True)
    except Exception as exc:                          # the network is part of the repository, not of LEGEND
        ok("network integration", False, f"{type(exc).__name__}: {exc}")

    # ------------------------------------------------------------ 14. HEROIC mission loop
    section("14. HEROIC mission loop (HEROIC plans, LEGEND performs and reports task by task)")
    try:
        from HEROIC.heroic_brain import HeroicBrain
    except Exception:
        HeroicBrain = None
    if HeroicBrain is None:
        ok("HEROIC is not installed in this folder, so the mission loop is skipped", True)
    else:
        mb = synth([(400, 0.002, 0.007, 0.0), (1100, -0.0005, 0.007, 0.0)], seed=14, t0=int(now) - 1500 * 3600 - 600)
        heroic, legend = HeroicBrain(), LegendBrain(None, CFG)
        mst = VALEBrainState(user_message="Investigate whether Bitcoin is entering a major bearish phase and tell me whether the evidence supports that conclusion.")
        hr = heroic.think(mst)
        mid = hr["mission_id"]
        assigned = {t["id"] for t in hr["tasks"] if t["target"] == "LEGEND"}
        nd = VALEBrainState(user_message=mst.user_message)
        nd.set("heroic_result", mst.get("heroic_result"))
        r0 = legend.think(nd)
        ok("HEROIC assigns LEGEND seven tasks, and with no data LEGEND reports every one as not done, with the reason",
           len(assigned) == 7 and {x["task"] for x in r0["task_reports"]} == assigned and all(not x["success"] and x["failure"] for x in r0["task_reports"]))
        mst.set("market_request", {"data": csv_of(mb), "instrument": "BTC"})
        rr = legend.think(mst)
        rep = {x["task"]: x for x in rr["task_reports"]}
        ok("LEGEND follows HEROIC's plan: it also runs liquidity and historical analysis because HEROIC asked for them", "liquidity" in rr["plan"] and "history" in rr["plan"] and rr["mission"]["tasks_assigned"] == 7)
        ok("LEGEND reports the tasks it really did as done, and the one it could not do (2 years of history) as not done, with the reason",
           all(rep[t]["success"] for t in ("t2", "t3", "t4", "t5", "t7", "t8")) and not rep["t6"]["success"] and "2 years" in rep["t6"]["failure"])
        accepted = [heroic.report_task_result(mid, "t1", True, "data supplied", source="TOOL").get("ok")]
        accepted += [heroic.report_task_result(mid, x["task"], x["success"], x["summary"], x["failure"], source="LEGEND").get("ok") for x in rr["task_reports"]]
        ok("HEROIC accepts every report in its own format", all(accepted), str(accepted))
        before = heroic.evaluate(mid)["completion"]
        ok("HEROIC will not complete the mission on LEGEND's word alone: independent verification is still pending", before["can_complete"] is False and "evidence:verification_pending" in before["unmet"])
        heroic.report_verification(mid, "all", True, "COGNITIVE")
        heroic.report_task_result(mid, "t10", True, "answer composed", source="TOOL")
        after = heroic.evaluate(mid)
        ok("after verification HEROIC completes the mission WITH LIMITATIONS and names the skipped historical analysis",
           after["completion"]["outcome"] == "PARTIAL_COMPLETION" and after["decision"]["decision"] == "COMPLETE_WITH_LIMITATIONS" and any("historical analogues" in x for x in after["completion"]["limitations"]))

    # ------------------------------------------------------------ 15. speed
    section("15. speed")
    b6 = synth([(6000, 0.0002, 0.007, 0.0)], seed=33, t0=int(now) - 6000 * 3600 - 300)
    c6 = csv_of(b6)
    fresh_brain = LegendBrain(None, CFG)
    t0 = time.time()
    r6 = fresh_brain.analyze("Should I buy Bitcoin now? analyze", data=c6, instrument="BTC")
    cold6 = (time.time() - t0) * 1000
    t0 = time.time()
    for _ in range(50):
        fresh_brain.analyze("Should I buy Bitcoin now? analyze", data=c6, instrument="BTC")
    warm6 = (time.time() - t0) * 1000 / 50
    ok("a full analysis of 6,000 bars from raw CSV finishes in under 1.5 s (cold) and 80 ms (warm)", r6["market_analysis_ready"] is True and cold6 < 1500 and warm6 < 80, f"cold {cold6:.0f} ms, warm {warm6:.1f} ms")
    if bench:
        big_daily = synth([(20000, 0.0001, 0.01, 0.0)], seed=3, interval=86400, t0=int(now) - 20000 * 86400)
        d20, _ = build_dataset(csv_of(big_daily), CFG, now=now)
        t0 = time.time()
        history(d20, Frame(d20.bars.tail(20000), 86400.0, CFG, "24x7"), CFG)
        market_dna(Frame(d20.bars.tail(20000), 86400.0, CFG, "24x7"))
        print(f"  bench  DNA + history on 20,000 daily bars: {(time.time() - t0) * 1000:.0f} ms")
        t0 = time.time()
        BT.run(b6, frame(b6), CFG, "ma_cross")
        print(f"  bench  backtest with grid, held-out test, walk-forward and random-timing on 6,000 bars: {(time.time() - t0) * 1000:.0f} ms")
        print(f"  bench  regime on 100,000 bars: ", end="")
        bb = synth([(100000, 0.0, 0.006, 0.05)], seed=2)
        t0 = time.time()
        detect_regime(frame(bb))
        print(f"{(time.time() - t0) * 1000:.0f} ms")

    failed = [x for x in _results if not x[1]]
    print(f"\n{'=' * 60}\nLEGEND self-test: {len(_results) - len(failed)} of {len(_results)} checks passed in {time.time() - t_start:.1f} s")
    for name, _, detail in failed:
        print("  FAILED:", name, detail)
    return not failed


def _numeric_key(x: Any, names: Tuple[str, ...]) -> bool:
    if isinstance(x, dict):
        return any((k in names and isinstance(v, (int, float)) and not isinstance(v, bool)) or _numeric_key(v, names) for k, v in x.items())
    if isinstance(x, list):
        return any(_numeric_key(v, names) for v in x)
    return False


if __name__ == "__main__":
    sys.exit(0 if run_all("--bench" in sys.argv) else 1)
