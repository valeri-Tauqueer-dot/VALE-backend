"""LEGEND: VALE's specialist market and trading intelligence.

LEGEND understands markets from real, qualified data: market state and structure, regimes, volatility and risk, liquidity,
participant proxies, a conditional behaviour profile (Market DNA), historical coverage and analogues, anomalies, influence,
competing hypotheses, evidence and contradictions, strategy research, backtesting and stress tests. It is not a BUY/SELL
predictor: it reports what is known, inferred, hypothesised and missing, and it declines to conclude when critical data is
absent, stale or unusable. It never certifies its own claims; material claims are packaged for MCVL.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from typing import Any, Callable, Dict, List, Optional, Tuple

from vale_brain_interface import VALEBrainInterface

from .analysis.anomalies import anomalies as run_anomalies
from .analysis.dna import market_dna
from .analysis.frame import Frame
from .analysis.history import history as run_history
from .analysis.influence import influence as run_influence
from .analysis.liquidity import liquidity as run_liquidity
from .analysis.participants import participants as run_participants
from .analysis.regime import detect_regime
from .analysis.state import market_state
from .analysis.structure import compare_timeframes, structure as run_structure
from .analysis.volatility import volatility as run_volatility
from .core.config import LegendConfig
from .core.models import Dataset
from .core.telemetry import Telemetry
from .core.util import clip, fingerprint, interval_name, iso, jsonable, r
from .data.pipeline import build_dataset, candle_text_in
from .data.resample import resample
from .reasoning import hypotheses as HY
from .reasoning.critic import causality_test, decision_quality, self_critique
from .reasoning.evidence import STRENGTH_TABLE, EvidenceLedger, contradictions, uncertainty_register
from .reasoning.knowledge import LessonStore, MethodRegistry, OutcomeLedger
from .reasoning.requirements import MarketRequest, gate, parse_request, plan_analyses
from .reasoning.timeline import Timeline
from .research import backtest as BT
from .research import strategy as ST
from .research import stress as STR

MEDIA_MARKER = "=== VALE MEDIA CONTEXT ==="
_KEYS = ("user_request", "user_input", "message", "request", "query")
_HTF = (900, 3600, 14400, 86400, 604800)
_ORDER = ("state", "structure", "regime", "volatility", "liquidity", "participants", "dna", "history", "anomalies", "influence", "backtest", "stress")


def _mono() -> int:
    return time.perf_counter_ns()


class _LRU:
    """A small least-recently-used cache bounded by entry count and by total weight (bars held), so a few huge datasets cannot exhaust memory."""

    def __init__(self, cap: int, max_weight: int = 0) -> None:
        self.cap, self.max_weight = max(2, cap), max_weight
        self.d: "OrderedDict[Any, Tuple[Any, int]]" = OrderedDict()
        self.weight = 0

    def get(self, k: Any) -> Any:
        if k in self.d:
            self.d.move_to_end(k)
            return self.d[k][0]
        return None

    def put(self, k: Any, v: Any, weight: int = 1) -> None:
        if k in self.d:
            self.weight -= self.d[k][1]
        self.d[k] = (v, weight)
        self.weight += weight
        self.d.move_to_end(k)
        while len(self.d) > self.cap or (self.max_weight and self.weight > self.max_weight and len(self.d) > 1):
            _, (_, w) = self.d.popitem(last=False)
            self.weight -= w

    def clear(self) -> None:
        self.d.clear()
        self.weight = 0

    def __len__(self) -> int:
        return len(self.d)


class LegendBrain(VALEBrainInterface):
    VERSION = "1.0.0"
    ROLE = "MARKET_AND_TRADING_INTELLIGENCE"
    ARCHITECTURE_STAGE = "LEGEND_COMPLETE"
    RULES = (
        "No fake or fabricated market data.",
        "No invented evidence, sources, timestamps, capabilities or live-data claims.",
        "No invented confidence scores or unsupported signals.",
        "LEGEND is not a BUY/SELL prediction machine.",
        "Hypotheses stay distinct from facts.",
        "Manipulation is investigated only from observable evidence; hidden intent is never asserted.",
        "Missing, stale or contradictory critical information blocks strong conclusions.",
        "A historical pattern is not assumed to repeat.",
        "A backtest is not a guarantee of future performance.",
        "No blind profit optimisation: risk discipline, consistency and capital come first.",
        "LEGEND does not certify its own claims: verification belongs to MCVL.",
        "No test or performance claim is made unless it was actually run.",
    )

    def __init__(self, connector: Any = None, config: Optional[LegendConfig] = None) -> None:
        super().__init__(brain_name="LEGEND", connector=connector)
        self.version = self.VERSION
        self.cfg = config or LegendConfig.from_env()
        self.lock = threading.RLock()
        self.telemetry = Telemetry()
        self.timeline = Timeline(self.cfg.timeline_max)
        self.lessons = LessonStore(self.cfg.lessons_max)
        self.outcomes = OutcomeLedger()
        self.methods = MethodRegistry()
        for name, ver in (("regime", "1.0"), ("structure", "1.1"), ("volatility", "1.0"), ("liquidity", "1.0"), ("participants", "1.0"), ("dna", "1.0"),
                          ("history", "1.0"), ("anomalies", "1.0"), ("influence", "1.0"), ("hypotheses", "1.0"), ("backtest", "1.0"), ("stress", "1.0")):
            self.methods.register(name, ver)
        self._providers: Dict[str, Callable[[Dict[str, Any]], Any]] = {}
        self._ds_cache = _LRU(self.cfg.cache_size, max_weight=300_000)          # datasets: at most about 300,000 bars held in total
        self._an_cache = _LRU(max(4, self.cfg.cache_size // 2), max_weight=400_000)
        self._la_cache = _LRU(self.cfg.cache_size)

    # ================================================================== providers (none are built in)
    def register_provider(self, name: str, fn: Callable[[Dict[str, Any]], Any]) -> None:
        """A provider takes a request dict (instrument, timeframe, bars) and returns candle data. LEGEND never invents a feed."""
        if not callable(fn):
            raise TypeError("a provider must be callable")
        self._providers[str(name)] = fn

    def providers(self) -> List[str]:
        return sorted(self._providers)

    # ================================================================== request intake
    @staticmethod
    def _get(state: Any, key: str, default: Any = None) -> Any:
        g = getattr(state, "get", None)
        if callable(g):
            try:
                return g(key, default)
            except Exception:
                return default
        return default

    def _request_text(self, state: Any) -> str:
        for k in _KEYS:
            v = self._get(state, k)
            if isinstance(v, str) and v.strip():
                return v.strip()
        v = getattr(state, "user_message", "")
        return v.strip() if isinstance(v, str) else ""

    def _shared_inputs(self, state: Any) -> Dict[str, Any]:
        keys = ("market_request", "market_data", "ohlcv", "candles", "instrument", "asset", "asset_class", "timeframe", "context_events", "other_markets", "heroic_result")
        return {k: self._get(state, k) for k in keys if self._get(state, k) is not None}

    @staticmethod
    def _split_media(raw: str) -> Tuple[str, bool]:
        if MEDIA_MARKER in raw:
            head, _, _ = raw.partition(MEDIA_MARKER)
            return head.strip(), True
        return raw.strip(), False

    def _payload(self, text: str, shared: Dict[str, Any], req: MarketRequest, pasted: Optional[str] = None) -> Tuple[Any, str]:
        """Where candle data may come from: the request, shared state, the message itself or a registered provider. Never made up."""
        mr = shared.get("market_request") if isinstance(shared.get("market_request"), dict) else {}
        for src, key in ((mr, "data"), (mr, "candles"), (mr, "ohlcv"), (shared, "market_data"), (shared, "ohlcv"), (shared, "candles")):
            v = src.get(key) if isinstance(src, dict) else None
            if v not in (None, "", [], {}):
                return v, str(mr.get("source") or ("user_supplied" if src is mr else "shared_state"))
        if pasted:
            return pasted, "pasted_in_message"
        if self.cfg.allow_providers and self._providers and req.instrument:
            for name, fn in self._providers.items():
                try:
                    v = fn({"instrument": req.instrument, "timeframe": (req.timeframes or [None])[0], "bars": self.cfg.max_bars_think})
                except Exception as exc:
                    self.telemetry.error(f"provider:{name}", exc)
                    continue
                if v not in (None, "", [], {}):
                    return v, f"provider:{name}"
        return None, ""

    # ================================================================== datasets and frames
    def _dataset(self, payload: Any, source: str, req: MarketRequest, now: float) -> Tuple[Optional[Dataset], Dict[str, Any]]:
        sig = fingerprint(str(payload)[:400], str(payload)[-400:], len(str(payload)), req.instrument, source, int(now // 60), (req.timeframes or [0])[0])
        hit = self._ds_cache.get(sig)
        if hit is not None:
            self.telemetry.count("dataset_cache_hits")
            return hit
        hint = (req.timeframes or [None])[0]
        res = build_dataset(payload, self.cfg, now=now, instrument=req.instrument, interval_hint=hint, source=source, source_known=source != "pasted_in_message")
        self._ds_cache.put(sig, res, len(res[0].bars) if res[0] is not None else 1)
        return res

    def _frames(self, ds: Dataset) -> Tuple[Frame, Dict[str, Frame]]:
        key = ("frames", ds.id)
        hit = self._an_cache.get(key)
        if hit is not None:
            return hit
        iv = ds.interval_s or 3600.0
        base_bars = ds.bars.tail(self.cfg.max_bars_think) if len(ds.bars) > self.cfg.max_bars_think else ds.bars
        base = Frame(base_bars, iv, self.cfg, ds.calendar)
        higher: Dict[str, Frame] = {}
        if ds.interval_s:
            for tgt in _HTF:
                if tgt > iv and tgt % int(iv) == 0 and len(higher) < 2 and len(base_bars) // (tgt // int(iv)) >= 80:
                    hb, _ = resample(base_bars, iv, tgt)
                    if len(hb) >= 80:
                        higher[interval_name(tgt) or str(tgt)] = Frame(hb, float(tgt), self.cfg, ds.calendar)
        self._an_cache.put(key, (base, higher), len(base.bars) + sum(len(f.bars) for f in higher.values()))
        return base, higher

    # ================================================================== the analysis run
    def _engine(self, name: str, fn: Callable[[], Tuple[Dict[str, Any], List[Dict[str, Any]]]], ledger: EvidenceLedger, tf: str, errors: List[str]) -> Dict[str, Any]:
        t0 = _mono()
        try:
            out, obs = fn()
            ledger.add_all(obs, tf)
        except Exception as exc:                          # one engine failing never takes LEGEND down
            self.telemetry.error(f"engine:{name}", exc)
            errors.append(f"{name}: {type(exc).__name__}")
            out = {"available": False, "unavailable": [f"the {name} analysis failed and was skipped"], "engine_error": True}
        self.telemetry.observe(f"engine:{name}", _mono() - t0)
        return out

    def _backtest_args(self, text: str, mr: Dict[str, Any]) -> Tuple[str, Optional[Dict[str, Any]], BT.Costs, bool]:
        import re
        name = str(mr.get("strategy") or ST.pick(text))
        if name not in ST.STRATEGIES:
            name = ST.pick(text)
        params = mr.get("parameters") if isinstance(mr.get("parameters"), dict) else None
        m = re.search(r"\b(\d{1,3})\s*[/\-]\s*(\d{1,3})\b", text or "")
        if params is None and m and name == "ma_cross" and int(m.group(1)) < int(m.group(2)):
            params = {"fast": int(m.group(1)), "slow": int(m.group(2))}
        def num(k: str, d: float) -> float:
            try:
                return float(mr.get(k, d))
            except (TypeError, ValueError):
                return d
        costs = BT.Costs(num("fee_bps", 5.0), num("spread_bps", 2.0), num("slippage_bps", 2.0), (num("stop_atr", 0.0) or None))
        long_only = not bool(re.search(r"\b(short|long[- ]and[- ]short|both directions)\b", text or "", re.I))
        return name, params, costs, long_only

    def _analyse(self, ds: Dataset, req: MarketRequest, plan: List[str], shared: Dict[str, Any], text: str) -> Dict[str, Any]:
        """The expensive part. Deterministic for a given dataset, plan and settings, so it is cached."""
        mr = shared.get("market_request") if isinstance(shared.get("market_request"), dict) else {}
        ev_sig = fingerprint(str(req.events)[:500], str(sorted((shared.get("other_markets") or {}).keys()))[:200]) if (req.events or shared.get("other_markets")) else ""
        bt_args = self._backtest_args(text, mr) if ("backtest" in plan or "stress" in plan) else None
        key = ("analysis", ds.id, tuple(plan), req.years_requested, ev_sig, str(bt_args[:3]) if bt_args else "")
        hit = self._an_cache.get(key)
        if hit is not None:
            self.telemetry.count("analysis_cache_hits")
            return {**hit, "cache": "hit"}
        base, higher = self._frames(ds)
        L = EvidenceLedger(ds)
        errors: List[str] = []
        A: Dict[str, Any] = {}
        tf = base.name
        wants_long = [p for p in plan if p in ("dna", "history")]
        long_fr = base
        if wants_long and len(ds.bars) > len(base.bars):
            long_fr = Frame(ds.bars.tail(20000), ds.interval_s or 3600.0, self.cfg, ds.calendar)
        eng: Dict[str, Callable[[], Tuple[Dict[str, Any], List[Dict[str, Any]]]]] = {
            "state": lambda: market_state(base), "structure": lambda: run_structure(base), "regime": lambda: detect_regime(base),
            "volatility": lambda: run_volatility(base, A.get("structure")), "liquidity": lambda: run_liquidity(base),
            "participants": lambda: run_participants(base), "dna": lambda: market_dna(long_fr),
            "history": lambda: run_history(ds, long_fr, self.cfg, req.years_requested),
            "anomalies": lambda: run_anomalies(base, ((ds.quality or {}).get("outliers") or {}).get("bad_tick_suspects", 0) or 0),
            "influence": lambda: run_influence(base, self.cfg, req.events, {k: v for k, v in (shared.get("other_markets") or {}).items() if isinstance(v, Frame)} if isinstance(shared.get("other_markets"), dict) else None)}
        for name in _ORDER:
            if name in plan and name in eng:
                A[name] = self._engine(name, eng[name], L, tf, errors)
        HT: Dict[str, Dict[str, Any]] = {}
        for hname, hfr in higher.items():
            if any(p in plan for p in ("structure", "regime")):
                HT[hname] = {"structure": self._engine(f"structure@{hname}", lambda f=hfr: run_structure(f), L, hname, errors),
                             "regime": self._engine(f"regime@{hname}", lambda f=hfr: detect_regime(f), L, hname, errors)}
        if bt_args and "backtest" in plan:
            name, params, costs, long_only = bt_args
            A["backtest"] = self._engine("backtest", lambda: (BT.run(base.bars, base, self.cfg, name, params, costs, long_only, optimise=params is None), []), L, tf, errors)
            bt = A["backtest"]
            if bt.get("available"):
                m = bt["metrics"]
                L.add({"kind": "backtest", "text": f"Backtest of {name} ({', '.join(f'{k} {v}' for k, v in bt['chosen_parameters'].items())}): net return {m['net_return'] * 100:.1f}% over {m['bars']} bars, {m['trades']} trades, max drawdown {m['max_drawdown'] * 100:.1f}%, after costs; "
                                                   f"buy and hold {bt['baseline_buy_and_hold']['net_return'] * 100:.1f}%. Conditional research on past data, not a forecast.", "role": "FACT", "method": BT.METHOD, "value": m}, tf)
        if "stress" in plan:
            A["stress"] = self._engine("stress", lambda: (STR.run(base.bars, base, self.cfg, A.get("backtest")), []), L, tf, errors)
            sc, mc = (A["stress"].get("scenarios") or {}), (A["stress"].get("monte_carlo") or {})
            if sc.get("available"):
                s_ = sc["scenarios"]
                L.add({"kind": "stress_scenarios", "text": f"After similar conditions ({sc['condition']}), the next {sc['horizon_bars']} bars ranged from {s_['adverse']['return'] * 100:.1f}% (10th percentile) through {s_['neutral']['return'] * 100:.1f}% (median) to {s_['favourable']['return'] * 100:.1f}% (90th percentile), "
                                                          f"from {sc['matching_bars']} matching bars that behave like about {sc['effective_independent_samples']} independent samples. What happened before, not a prediction.", "role": "FACT", "method": STR.METHOD, "value": sc}, tf)
            if mc.get("available"):
                L.add({"kind": "monte_carlo", "text": f"A {mc['simulations']}-path block bootstrap of this sample gives a median drawdown of {abs(mc['max_drawdown']['median']) * 100:.0f}% and a worst-5% drawdown of {abs(mc['max_drawdown']['p95_worst']) * 100:.0f}%. "
                                                      "A simulation of this sample, not a prediction.", "role": "FACT", "method": STR.METHOD, "value": mc}, tf)
            worst = ((A["stress"].get("historical") or {}).get("worst_drawdowns") or [None])[0]
            if worst:
                L.add({"kind": "stress_history", "text": f"The deepest fall in this sample was {abs(worst['depth']) * 100:.1f}% (peak {worst['peak'][:10]}, trough {worst['trough'][:10]}).", "role": "FACT", "method": STR.METHOD, "value": worst}, tf)
        structs = {tf: A.get("structure") or {}}
        structs.update({k: v["structure"] for k, v in HT.items()})
        regimes = {tf: A.get("regime") or {}}
        regimes.update({k: v["regime"] for k, v in HT.items()})
        tf_conf = compare_timeframes({k: v for k, v in structs.items() if v.get("available")})
        bundle: Dict[str, Any] = {"A": A, "HT": HT, "ledger": L, "errors": errors, "tf": tf, "tf_conflicts": tf_conf, "structs": structs, "regimes": regimes,
                                  "n_bars": len(base.bars), "timeframes": [tf] + list(higher), "base": base, "bt_args": bt_args}
        self._an_cache.put(key, bundle, len(base.bars))
        return {**bundle, "cache": "miss"}

    # ================================================================== reasoning over the analyses
    def _reason(self, ds: Dataset, req: MarketRequest, g: Dict[str, Any], b: Dict[str, Any], plan: List[str]) -> Dict[str, Any]:
        A, L, base = b["A"], b["ledger"], b["base"]
        hyps: List[Dict[str, Any]] = []
        lead: Dict[str, Any] = {"leading": None, "reading": "No hypothesis test was requested for this question.", "no_hypothesis_ahead": True}
        hypothesis_plan = "structure" in plan and "regime" in plan
        if hypothesis_plan and (A.get("regime") or {}).get("available") and (A.get("state") or {}).get("available", True):
            sig = HY.gather(A, b["HT"], base, ds.quality or {}, ds.freshness or {})
            hyps = HY.generate(sig, L, b["n_bars"], bool(b["tf_conflicts"]))
            lead = HY.lead(hyps, bool(g["conclusion_allowed"]))
        contras = contradictions(b["structs"], b["regimes"], A.get("state"), hyps, b["tf_conflicts"], L)
        unc = uncertainty_register(ds, g, hyps, contras, A, len(b["timeframes"]))
        return {"hypotheses": hyps, "lead": lead, "contradictions": contras, "uncertainty": unc}

    def _look_ahead(self, ds: Dataset) -> Dict[str, Any]:
        hit = self._la_cache.get(ds.id)
        if hit is None:
            hit = causality_test(ds.bars, ds.interval_s, self.cfg, ds.calendar)
            self._la_cache.put(ds.id, hit)
        return hit

    # ================================================================== composing the answer
    def _limitations(self, ds: Optional[Dataset], g: Dict[str, Any], b: Optional[Dict[str, Any]]) -> List[str]:
        out: List[str] = []
        bt = (b or {}).get("A", {}).get("backtest") if b else None
        if bt and bt.get("available"):
            out += [f"Backtest: {x}." for x in bt.get("flags", [])]
            reading = (bt.get("out_of_sample") or {}).get("reading")
            if reading and not reading.startswith("performance held"):
                out.append(f"Backtest: {reading}.")
            if (bt.get("random_timing") or {}).get("reading", "").startswith("the result is within"):
                out.append("Backtest: the result is within what random timing produces, so it does not show skill.")
        if ds is not None:
            out += list((ds.quality or {}).get("limitations", []))
            fr = ds.freshness or {}
            if fr.get("fresh") is False:
                out.append(str(fr.get("statement")))
        out += [x["text"] for x in g.get("degraded", [])]
        for name, why in (g.get("blocked_analyses") or {}).items():
            out.append(f"{name} analysis was not run: {why}.")
        if b:
            out += [f"The {e.split(':')[0]} analysis failed and was skipped." for e in b["errors"]]
            for k, a in b["A"].items():
                for lim in (a.get("limitations") or []) if isinstance(a, dict) else []:
                    if lim not in out:
                        out.append(lim)
        return list(dict.fromkeys(out))

    def _assessment(self, ds: Dataset, req: MarketRequest, g: Dict[str, Any], b: Dict[str, Any], rs: Dict[str, Any], limits: List[str]) -> Dict[str, Any]:
        A, L = b["A"], b["ledger"]
        inst = req.instrument or ds.instrument or "the instrument"
        facts = self._facts(L, b)
        risk: Dict[str, Any] = {}
        vol = A.get("volatility") or {}
        if vol.get("available"):
            risk = {"drawdown_now": (vol.get("drawdown") or {}).get("current"), "volatility_rank": vol.get("rank_vs_last_500"), "tail_risk": (vol.get("tail_risk") or {}).get("levels", {}).get("95")}
        inval = (A.get("structure") or {}).get("invalidation_levels") if (A.get("structure") or {}).get("available") else None
        lead = rs["lead"]
        comp = [{"id": h["id"], "title": h["title"], "status": h["status"], "strength": h["strength"], "balance": h["balance"]["text"]} for h in rs["hypotheses"]]
        basis = f"{len(ds.bars):,} {interval_name(ds.interval_s) or ''} candles of {inst}, {iso(ds.bars.ts[0])[:10]} to {iso(ds.bars.ts[-1])[:10]} (data quality {ds.quality.get('rating')}; {(ds.freshness or {}).get('statement', 'freshness unknown')})"
        focus = self._focus(req, rs)
        parts = [f"Based on {basis}."]
        if facts:
            parts.append(" ".join(f["text"] for f in facts[:2]))
        if focus:
            parts.append(focus["text"])
        if rs["hypotheses"]:
            parts.append(lead["reading"])
        if limits:
            parts.append("Main limits: " + "; ".join(clip(x, 110) for x in limits[:2]) + ".")
        parts.append("This describes the evidence in this data. It is not a forecast and has not been independently verified.")
        text = " ".join(parts)
        return {"type": "EVIDENCE_ASSESSMENT", "text": text, "basis": basis, "what_the_data_shows": facts, "leading_explanation": lead, "competing_explanations": comp,
                "question_focus": focus, "risk": risk, "invalidation_levels": inval, "limits": limits[:6], "not_a_forecast": True, "decision_note": ("LEGEND does not give buy or sell calls; this is the evidence and the risk." if req.decision_language else None)}

    _FACT_KINDS = {"structure": ("structure", "structure_break", "major_structure"), "regime": ("regime", "volatility_regime"),
                   "volatility": ("realised_vol", "vol_clustering", "drawdown", "max_drawdown", "tail_risk"),
                   "liquidity": ("spread_estimate", "quoted_spread", "volume_rank", "amihud", "thin_moves", "gaps"),
                   "participants": ("volume_concentration", "up_down_volume", "obv_divergence", "effort_result"),
                   "dna": ("dna_persistence", "dna_mean_reversion", "dna_volatility", "dna_tails", "dna_shock", "dna_calendar", "dna_stability"),
                   "history": ("coverage_claim", "coverage", "analogues"), "anomalies": ("manipulation_hypothesis", "anomaly_counts", "failed_breakouts"),
                   "influence": ("event_windows", "cross_market"), "backtest": ("backtest",), "stress": ("stress_scenarios", "monte_carlo", "stress_history")}

    def _facts(self, L: EvidenceLedger, b: Dict[str, Any]) -> List[Dict[str, Any]]:
        """The observations that answer the question, spread across the analyses it asked for (at most two each)."""
        ran = [k for k in _ORDER if k in b["A"] and k != "state"]
        primary = [k for k in ran if not (k == "regime" and ("backtest" in ran or "stress" in ran))]
        order = [k for k in ("backtest", "stress", "history", "anomalies", "influence") if k in primary] + [k for k in primary if k not in ("backtest", "stress", "history", "anomalies", "influence")]
        out: List[Dict[str, Any]] = []
        for k in order:
            taken = 0
            for kind in self._FACT_KINDS.get(k, ()):
                if kind == "coverage" and L.ids("coverage_claim"):
                    continue
                for i in L.ids(kind)[:1]:
                    if taken < 2:
                        it = L.get(i)
                        out.append({"id": it["id"], "text": it["text"]})
                        taken += 1
        return out[:7]

    @staticmethod
    def _voice(ds: Dataset, req: MarketRequest, ass: Dict[str, Any], limit: int = 560) -> str:
        """A short spoken version: whole sentences only, in priority order, always ending with the honest closing line."""
        inst = req.instrument or ds.instrument or "this market"
        closing = "This is the evidence, not a forecast, and it is not independently verified."
        first = f"On {len(ds.bars):,} {interval_name(ds.interval_s) or ''} candles of {inst} up to {iso(ds.bars.ts[-1])[:10]} (data quality {ds.quality.get('rating')}):"
        if req.decision_language:
            first = "I don't give buy or sell calls, but here is the evidence. " + first
        focus = (ass.get("question_focus") or {}).get("text")
        facts = [f["text"] for f in ass.get("what_the_data_shows", [])]
        lead = (ass.get("leading_explanation") or {}).get("reading") if ass.get("competing_explanations") else None
        limit0 = (ass.get("limits") or [None])[0]
        end = lambda t: t if t.rstrip()[-1:] in ".!?" else t.rstrip() + "."
        pieces = [end(x) for x in (focus, lead, facts[0] if facts else None, facts[1] if len(facts) > 1 else None, f"Main limit: {limit0}" if limit0 else None) if x]
        out = first
        for piece in pieces:
            if len(out) + 1 + len(piece) + 1 + len(closing) <= limit:
                out += " " + piece
        return out + " " + closing

    @staticmethod
    def _focus(req: MarketRequest, rs: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """If the question asks about a bearish or bullish phase, report the evidence for that specific direction."""
        import re
        t = req.text or ""
        bear = bool(re.search(r"\b(bear(ish)?|downtrend|sell-?off|crash|decline|downside|fall(ing)?|drop(ping)?)\b", t, re.I))
        bull = bool(re.search(r"\b(bull(ish)?|uptrend|rally|upside|rising|rise|breakout)\b", t, re.I))
        if bear == bull:
            return None
        want = -1 if bear else 1
        word = "bearish" if bear else "bullish"
        hyps = rs["hypotheses"]
        if not any(h["id"] in ("CONTINUATION", "REVERSAL") for h in hyps):
            return {"direction": word, "hypothesis": None, "text": f"On the question of a {word} phase: no prior trend direction could be established from this data, so that hypothesis could not be framed or tested."}
        up_title = next((h for h in hyps if h["id"] in ("CONTINUATION", "REVERSAL")), None)
        prior_up = ("uptrend" in up_title["title"].lower() or "up" in up_title["title"].lower().split("break")[0]) and "turning up" not in up_title["title"].lower() if up_title["id"] == "CONTINUATION" else "turning down" in up_title["title"].lower()
        prior = 1 if prior_up else -1
        hid = "CONTINUATION" if prior == want else "REVERSAL"
        h = next((x for x in hyps if x["id"] == hid), None)
        if not h:
            return None
        return {"direction": word, "hypothesis": hid, "status": h["status"], "strength": h["strength"], "balance": h["balance"]["text"],
                "text": f"On the question of a {word} phase, the relevant explanation is '{h['title']}': {h['status']} ({h['balance']['text']})."}

    def _verification(self, ds: Dataset, b: Dict[str, Any], rs: Dict[str, Any]) -> Dict[str, Any]:
        L = b["ledger"]
        claims = []
        lead = next((h for h in rs["hypotheses"] if h["id"] == rs["lead"].get("leading")), None)
        if lead:
            claims.append({"id": "V1", "claim": lead["statement"], "kind": "hypothesis", "evidence": sorted({ref for c in lead["checks"] if c["result"] == "SUPPORTS" for ref in c["refs"]}),
                           "verify_by": "recompute the supporting checks from the raw data hash and compare"})
        for kind in ("structure", "regime", "realised_vol", "drawdown"):
            for i in L.ids(kind)[:1]:
                claims.append({"id": f"V{len(claims) + 1}", "claim": L.get(i)["text"], "kind": "observation", "evidence": [i], "verify_by": "recompute with an independent implementation"})
        return {"route": "MCVL", "status": "NOT_VERIFIED", "claims": claims, "dataset": {"id": ds.id, "content_hash": ds.content_hash, "source": ds.source},
                "note": "LEGEND does not certify its own claims. These are packaged for independent verification."}

    # HEROIC defines what must be accomplished; LEGEND performs the market part and reports back task by task
    _TASK_RULES = (("qualify", "data"), ("market data", "data"), ("structure", "structure"), ("regime", "regime"), ("liquidity", "liquidity"), ("volatil", "volatility"),
                   ("histor", "history"), ("analog", "history"), ("hypothes", "hypotheses"), ("challenge", "critique"), ("participant", "participants"),
                   ("institution", "participants"), ("manipul", "anomalies"), ("anomal", "anomalies"), ("influence", "influence"), ("backtest", "backtest"),
                   ("strateg", "backtest"), ("stress", "stress"), ("scenario", "stress"), ("behaviour", "dna"), ("behavior", "dna"), ("dna", "dna"))

    def _mission_tasks(self, shared: Dict[str, Any]) -> List[Dict[str, Any]]:
        hr = shared.get("heroic_result")
        tasks = hr.get("tasks") if isinstance(hr, dict) else None
        out: List[Dict[str, Any]] = []
        for t in tasks if isinstance(tasks, list) else []:
            if not isinstance(t, dict) or str(t.get("target", "")).upper() != "LEGEND":
                continue
            name = str(t.get("name") or "")
            low = name.lower()
            what: List[str] = []
            for kw, a in self._TASK_RULES:
                if kw in low and a not in what:
                    what.append(a)
            out.append({"task": str(t.get("id") or ""), "name": name, "analyses": what, "mandatory": bool(t.get("mandatory", True))})
        return out

    @staticmethod
    def _extend_plan(plan: List[str], mission: List[Dict[str, Any]]) -> List[str]:
        want = set(plan)
        for spec in mission:
            for a in spec["analyses"]:
                if a in _ORDER:
                    want.add(a)
                if a == "hypotheses":
                    want |= {"structure", "regime"}
        return [k for k in _ORDER if k in want]

    def _task_reports(self, mission: List[Dict[str, Any]], ds: Optional[Dataset], g: Dict[str, Any], b: Optional[Dict[str, Any]], rs: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """One report per task HEROIC assigned, in the form HEROIC's report_task_result accepts. A task is reported done only if its analysis really ran."""
        reps: List[Dict[str, Any]] = []
        for spec in mission:
            ok, why, summ = True, "", []
            if ds is None:
                ok, why = False, ("no market data was supplied" if not spec["analyses"] or "data" in spec["analyses"] else "no market data to analyse")
            elif not spec["analyses"]:
                ok, why = False, "LEGEND has no analysis that matches this task"
            else:
                L: EvidenceLedger = b["ledger"]
                for a in spec["analyses"]:
                    if a == "data":
                        rating = (ds.quality or {}).get("rating")
                        if rating == "UNUSABLE":
                            ok, why = False, "the data is unusable"
                        else:
                            summ.append(f"data rated {rating}, {len(ds.bars)} bars, {(ds.freshness or {}).get('statement', 'freshness unknown')}")
                    elif a == "critique":
                        summ.append("self-critique and contradiction check completed")
                    elif a == "hypotheses":
                        if rs and rs["hypotheses"]:
                            summ.append(rs["lead"]["reading"])
                        else:
                            ok, why = False, "hypotheses need the structure and regime analyses, which could not run"
                    else:
                        an = b["A"].get(a)
                        if an and an.get("available", True) and not an.get("engine_error"):
                            ids = [i for kind in self._FACT_KINDS.get(a, ()) for i in L.ids(kind)[:1]]
                            summ.append(L.get(ids[0])["text"] if ids else f"{a} analysis completed")
                        else:
                            ok = False
                            why = (g.get("blocked_analyses") or {}).get(a) or "; ".join((an or {}).get("unavailable", [])) or f"the {a} analysis did not run"
            reps.append({"task": spec["task"], "name": spec["name"], "success": bool(ok), "summary": clip(" ".join(summ), 480) if ok else "", "failure": "" if ok else clip(why, 180),
                         "brain": "LEGEND", "mandatory": spec["mandatory"]})
        return reps

    # ================================================================== the run (no state needed)
    def _run(self, text: str, shared: Dict[str, Any], now: Optional[float] = None, media: bool = False) -> Dict[str, Any]:
        now = time.time() if now is None else now
        t0 = _mono()
        timing: Dict[str, float] = {}
        mark = lambda k, a: timing.__setitem__(k, round((_mono() - a) / 1e6, 3))
        text = (text or "")[:8_000_000]
        pasted = candle_text_in(text) if len(text) >= 60 else None
        question = (text.replace(pasted, " ") if pasted else text).strip()[:4000]      # the words of the question, without the pasted candles
        has_payload = bool(pasted) or self._shared_has_data(shared)
        req = parse_request(question, shared, has_data=has_payload)
        mission = self._mission_tasks(shared)
        if mission and not req.is_market:
            req.is_market = True                                    # HEROIC assigned market tasks to LEGEND: that is what the mission is about
        base_res: Dict[str, Any] = {"brain": self.brain_name, "version": self.VERSION, "role": self.ROLE, "architecture_stage": self.ARCHITECTURE_STAGE, "request": req.brief(), "rules": list(self.RULES)}
        if not req.is_market:
            g = gate(req, None, [])
            self.timeline.add("not_market_request", clip(question, 100))
            return {**base_res, "status": "NOT_A_MARKET_REQUEST", "market_analysis_ready": None, "missing_information": [], "gate": g, "conclusion": None, "data": None,
                    "capabilities": self.capabilities(), "timing_ms": {"total": round((_mono() - t0) / 1e6, 3)}, "principle": "LEGEND stays quiet when a question is not a market-analysis request."}
        ds, dinfo, source = None, {}, ""
        payload, source = self._payload(question, shared, req, pasted)
        if payload is not None:
            ts = _mono()
            ds, dinfo = self._dataset(payload, source, req, now)
            mark("data", ts)
        if ds is not None and not req.instrument and ds.instrument:
            req.instrument = ds.instrument
        plan = self._extend_plan(plan_analyses(req, ds), mission)
        g = gate(req, ds, plan, dinfo.get("error") if ds is None else None)
        self.timeline.add("request", f"{', '.join(req.kinds) or 'general'} on {req.instrument or 'unspecified instrument'}", plan=plan)
        res: Dict[str, Any] = {**base_res, "market_analysis_ready": g["market_analysis_ready"], "missing_information": g["missing_information"], "gate": g,
                               "plan": plan, "mission": ({"mission_id": (shared.get("heroic_result") or {}).get("mission_id"), "tasks_assigned": len(mission)} if mission else None),
                               "data": ds.summary() if ds is not None else {"available": False, "reason": dinfo.get("error") or "no market data was supplied", "ingest": dinfo or None}}
        if ds is None:
            limits = self._limitations(None, g, None)
            crit = self_critique({"n_bars": 0, "timeframes": [], "analyses": [], "decision_language": req.decision_language, "single_source": False})
            res.update({"status": "NEEDS_DATA", "task_reports": self._task_reports(mission, None, g, None, None), "conclusion": None, "analyses": {}, "hypotheses": [], "limitations": limits, "self_critique": crit,
                        "uncertainty": uncertainty_register(None, g, [], [], {}, 0), "contradictions": [],
                        "principle": "LEGEND will not manufacture a market conclusion when critical information is unavailable.", "capabilities": self.capabilities()})
            res["decision_quality"] = decision_quality({"rating": None, "hypotheses": [], "provenance_complete": True, "uncertainty_count": len(res["uncertainty"]), "limitations_count": len(limits),
                                                        "has_limits": True, "verification_ready": False, "final_text": ""})
            res["timing_ms"] = {**timing, "total": round((_mono() - t0) / 1e6, 3)}
            self.timeline.add("blocked", "no usable market data: " + ", ".join(g["missing_information"]))
            return res
        ta = _mono()
        b = self._analyse(ds, req, g["runnable"] or plan, shared, question)
        mark("analysis", ta)
        tr = _mono()
        rs = self._reason(ds, req, g, b, plan)
        mark("reasoning", tr)
        la = self._look_ahead(ds)
        limits = self._limitations(ds, g, b)
        L: EvidenceLedger = b["ledger"]
        verification = self._verification(ds, b, rs)
        ass = self._assessment(ds, req, g, b, rs, limits) if g["market_analysis_ready"] else None
        tests = sum(((((b["A"].get("dna") or {}).get("calendar_effects") or {}).get(k) or {}).get("tested", 0)) for k in ("hour_of_day", "weekday"))
        crit = self_critique({"n_bars": len(ds.bars), "span_years": (ds.bars.ts[-1] - ds.bars.ts[0]) / (365.25 * 86400), "timeframes": b["timeframes"], "analyses": list(b["A"]),
                              "hypotheses": rs["hypotheses"], "leading": rs["lead"].get("leading"), "contradictions": rs["contradictions"], "tests_run": tests, "backtest": b["A"].get("backtest"),
                              "min_trades": self.cfg.min_trades, "rating": (ds.quality or {}).get("rating"), "look_ahead": la, "decision_language": req.decision_language, "single_source": True})
        dq = decision_quality({"rating": (ds.quality or {}).get("rating"), "hypotheses": rs["hypotheses"], "provenance_complete": all(x.get("chain") or x.get("kind") == "external_evidence" for x in L.items),
                               "uncertainty_count": len(rs["uncertainty"]), "limitations_count": len(limits), "has_limits": bool(limits or rs["uncertainty"]),
                               "contradictions_reported": True, "verification_ready": bool(verification["claims"]), "final_text": (ass or {}).get("text", ""), "look_ahead": la})
        if g["market_analysis_ready"] is False:
            status = "ANALYSIS_BLOCKED"
        elif g["degraded"] or limits or not g["conclusion_allowed"]:
            status = "ANALYSIS_LIMITED"
        else:
            status = "ANALYSIS_READY"
        res.update({"status": status, "task_reports": self._task_reports(mission, ds, g, b, rs), "conclusion": ({"type": ass["type"], "text": ass["text"], "not_a_forecast": True} if (ass and g["conclusion_allowed"]) else None), "assessment": ass,
                    "analyses": {k: v for k, v in b["A"].items()}, "higher_timeframes": {k: {"structure": (v["structure"].get("trend_structure") if v["structure"].get("available") else None),
                                                                                        "regime": (v["regime"].get("current") if v["regime"].get("available") else None)} for k, v in b["HT"].items()},
                    "timeframe_conflicts": b["tf_conflicts"], "hypotheses": rs["hypotheses"], "leading": rs["lead"], "contradictions": rs["contradictions"], "uncertainty": rs["uncertainty"],
                    "evidence": {"ledger": [{**{k: v for k, v in x.items() if k not in ("chain", "value")}, "dataset": (x.get("chain") or {}).get("dataset")} for x in L.items][:80], "provenance_chain": L.items[0].get("chain") if L.items else None,
                                 "strength_table": STRENGTH_TABLE, "count": len(L.items)},
                    "limitations": limits, "self_critique": crit, "decision_quality": dq, "look_ahead_check": la, "verification": verification,
                    "engine_errors": b["errors"], "capabilities": self.capabilities(), "cache": b["cache"],
                    "principle": "LEGEND describes evidence and risk; it does not predict the next price or issue buy or sell calls."})
        if self.cfg.speak and ass and g["conclusion_allowed"]:
            res["voice"] = self._voice(ds, req, ass)
        self.timeline.add("assessment", clip(rs["lead"]["reading"], 160), refs=[x["id"] for x in L.items[:3]], status=status)
        res["timeline"] = self.timeline.tail(12)
        res["timing_ms"] = {**timing, "total": round((_mono() - t0) / 1e6, 3)}
        return res

    @staticmethod
    def _shared_has_data(shared: Dict[str, Any]) -> bool:
        mr = shared.get("market_request") if isinstance(shared.get("market_request"), dict) else {}
        vals = [mr.get(k) for k in ("data", "candles", "ohlcv")] + [shared.get(k) for k in ("market_data", "ohlcv", "candles")]
        return any(v not in (None, "", [], {}) for v in vals)

    # ================================================================== the brain interface
    def think(self, state: Any) -> Dict[str, Any]:
        if state is None:
            raise ValueError("LEGEND.think() requires a VALEBrainState")
        t0 = _mono()
        try:
            raw = self._request_text(state)
            text, media = self._split_media(raw)
            with self.lock:
                result = jsonable(self._run(text, self._shared_inputs(state), None, media))
            self.telemetry.count("think")
            self.telemetry.ok()
            self._publish(state, result)
        except Exception as exc:
            self.telemetry.error("think", exc)
            result = self._error_result(exc)
        finally:
            self.telemetry.observe("think", _mono() - t0)
        return result

    def analyze(self, text: str = "", data: Any = None, instrument: Optional[str] = None, timeframe: Any = None, events: Optional[List[Dict[str, Any]]] = None,
                now: Optional[float] = None, **market_request: Any) -> Dict[str, Any]:
        """Programmatic entry point, no brain state needed. Same analysis, same honesty."""
        mr: Dict[str, Any] = dict(market_request)
        if data is not None:
            mr["data"] = data
        if events:
            mr["events"] = events
        shared: Dict[str, Any] = {"market_request": mr}
        if instrument:
            shared["instrument"] = instrument
        if timeframe is not None:
            shared["timeframe"] = timeframe
        t0 = _mono()
        try:
            with self.lock:
                out = jsonable(self._run(text, shared, now))
            self.telemetry.count("analyze")
            self.telemetry.ok()
            return out
        except Exception as exc:
            self.telemetry.error("analyze", exc)
            return self._error_result(exc)
        finally:
            self.telemetry.observe("analyze", _mono() - t0)

    def _publish(self, state: Any, res: Dict[str, Any]) -> None:
        try:
            state.set("legend_status", res.get("status"))
            state.set("legend_result", res)
            state.set("legend_context", {"instrument": (res.get("request") or {}).get("instrument"), "plan": res.get("plan"), "market_analysis_ready": res.get("market_analysis_ready")})
            if res.get("status") != "NOT_A_MARKET_REQUEST":
                self.contribute(state, kind="legend_core_assessment", content=res, confidence=0.0, importance=0.9, metadata={"architecture_stage": self.ARCHITECTURE_STAGE})
            state.event("legend_analysis_completed", "LEGEND", payload={"market_analysis_ready": res.get("market_analysis_ready"), "missing_count": len(res.get("missing_information") or []),
                                                                         "status": res.get("status")})
        except Exception as exc:                          # publishing must never break the analysis
            self.telemetry.error("publish", exc)

    def _error_result(self, exc: BaseException) -> Dict[str, Any]:
        return {"brain": self.brain_name, "version": self.VERSION, "status": "ERROR", "market_analysis_ready": False, "missing_information": [], "conclusion": None,
                "error": f"{type(exc).__name__}: {str(exc)[:160]}", "principle": "LEGEND returns no market conclusion when its own analysis fails.", "request": None}

    def receive_message(self, message: str, state: Any, source_brain: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        payload = payload if isinstance(payload, dict) else {}
        cmd = str(payload.get("type") or payload.get("command") or "").lower()
        base: Dict[str, Any] = {"brain": self.brain_name, "received": True, "from": source_brain, "message": message, "command": cmd or None}
        if not cmd:
            return {**base, "ok": True, "note": "message recorded; no command was given"}
        if cmd in ("analyze", "analyse", "market_request"):
            res = self.analyze(str(payload.get("question") or message or ""), data=payload.get("data"), instrument=payload.get("instrument"), timeframe=payload.get("timeframe"),
                               events=payload.get("events"))
            return {**base, "ok": True, "result": res}
        if cmd == "status":
            return {**base, "ok": True, "health": self.health()}
        if cmd == "outcome_summary":
            return {**base, "ok": True, "outcomes": self.outcomes.summary()}
        return {**base, "ok": False, "error": f"unknown command '{cmd}'"}

    def add_evidence(self, state: Any, claim: str, source: str, evidence: Any = None, supports: Optional[bool] = None, quality: Optional[float] = None,
                     relevance: Optional[float] = None, timestamp: Optional[str] = None, **_: Any) -> Dict[str, Any]:
        """Evidence from outside the candles (for example from DRIVER's web research). Kept per conversation, labelled as reported and unverified."""
        try:
            if not claim or not source:
                return {"success": False, "error": "evidence needs a claim and a source"}
            items = self._get(state, "legend_external_evidence") or []
            if not isinstance(items, list):
                items = []
            item = {"id": f"X{len(items) + 1}", "kind": "external_evidence", "claim": clip(claim, 300), "source": clip(source, 200), "supports": supports, "quality": quality,
                    "relevance": relevance, "timestamp": timestamp, "status": "REPORTED_NOT_VERIFIED", "payload": evidence if isinstance(evidence, (str, int, float, bool, dict, list)) else None}
            items.append(item)
            state.set("legend_external_evidence", items[-50:])
            return {"success": True, "evidence": item}
        except Exception as exc:
            self.telemetry.error("add_evidence", exc)
            return {"success": False, "error": f"{type(exc).__name__}"}

    # ================================================================== controlled learning interfaces
    def record_hypothesis(self, result: Dict[str, Any]) -> Optional[str]:
        """Record the leading directional hypothesis of an analysis, for later scoring. Called by the owner's evaluation process, never automatically."""
        try:
            lid = ((result or {}).get("leading") or {}).get("leading")
            if lid not in ("CONTINUATION", "REVERSAL"):
                return None
            h = next(x for x in result["hypotheses"] if x["id"] == lid)
            sig_dir = 1 if "up" in h["title"].lower() and "turning down" not in h["title"].lower() else -1
            data = result["data"]
            lvl = None
            iv = (result.get("analyses", {}).get("structure") or {}).get("invalidation_levels") or {}
            lvl = iv.get("if_uptrend_is_wrong_below") if sig_dir > 0 else iv.get("if_downtrend_is_wrong_above")
            last_ts = time.mktime(time.strptime(data["as_of"][:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone if data.get("as_of") else time.time()
            price = ((result["analyses"].get("state") or {}).get("last_close")) or 0.0
            return self.outcomes.record(lid, (result.get("request") or {}).get("instrument"), h["statement"], sig_dir, HY.EXPIRY_BARS, lvl, last_ts, price, self.methods.active())
        except Exception as exc:
            self.telemetry.error("record_hypothesis", exc)
            return None

    def score_outcomes(self, data: Any) -> Dict[str, Any]:
        """Score open recorded hypotheses against later candles supplied by the caller."""
        ds, info = build_dataset(data, self.cfg, now=None, source="outcome_scoring")
        if ds is None:
            return {"scored": False, "reason": info.get("error")}
        return {"scored": True, "moved": self.outcomes.score(ds.bars), "summary": self.outcomes.summary()}

    def export_knowledge(self) -> Dict[str, Any]:
        return jsonable({"lessons": self.lessons.export(), "outcomes": self.outcomes.export(), "methods": self.methods.methods, "method_history": self.methods.history})

    def import_knowledge(self, blob: Dict[str, Any]) -> Dict[str, int]:
        blob = blob if isinstance(blob, dict) else {}
        return {"lessons": self.lessons.load(blob.get("lessons") or []), "outcomes": self.outcomes.load(blob.get("outcomes") or [])}

    # ================================================================== identity, capabilities, health, contract
    def identity(self) -> Dict[str, Any]:
        return {**super().identity(), "role": self.ROLE, "version": self.VERSION, "architecture_stage": self.ARCHITECTURE_STAGE,
                "principle": "Understand the market; do not merely predict its next move.", "rules": list(self.RULES)}

    def capabilities(self) -> Dict[str, bool]:                    # True only for what is implemented and tested; never for a feed that does not exist
        return {"market_data_intelligence": True, "market_state": True, "market_structure": True, "regime_detection": True, "volatility_and_risk": True,
                "liquidity_estimates": True, "participant_proxies": True, "market_dna": True, "historical_coverage_and_analogues": True, "anomaly_analysis": True,
                "influence_mapping": True, "hypothesis_testing": True, "evidence_and_contradictions": True, "self_critique": True, "strategy_research": True,
                "backtesting": True, "stress_testing": True, "outcome_learning": True, "mcvl_packaging": True,
                "live_data_feed": bool(self._providers), "llm_research": False, "order_execution": False, "buy_sell_signals": False}

    def health(self) -> Dict[str, Any]:
        t = self.telemetry
        errs = t.recent_errors(60)
        return {"brain": self.brain_name, "version": self.VERSION, "live": True, "ready": True, "status": "DEGRADED" if errs >= 5 else "OK",
                "errors_last_minute": errs, "error_total": t.error_count, "last_ok": t.last_ok or None, "recent_errors": list(t.errors)[-3:],
                "latency": {"think": t.stats("think"), "analyze": t.stats("analyze")}, "counters": dict(t.counters),
                "caches": {"datasets": len(self._ds_cache), "analyses": len(self._an_cache), "look_ahead": len(self._la_cache)},
                "providers": self.providers(), "timeline_events": len(self.timeline), "lessons": len(self.lessons), "methods": self.methods.active()}

    def contract(self) -> Dict[str, Any]:
        return {"brain": self.brain_name, "version": self.VERSION, "interface": ["think", "receive_message", "identity", "capabilities", "health", "contract", "add_evidence", "analyze"],
                "reads_state": list(_KEYS) + ["market_request", "market_data", "ohlcv", "candles", "instrument", "asset", "asset_class", "timeframe", "context_events", "other_markets", "heroic_result"],
                "writes_state": ["legend_status", "legend_result", "legend_context", "legend_external_evidence"],
                "contribution_kind": "legend_core_assessment", "event": "legend_analysis_completed",
                "result_keys": ["status", "market_analysis_ready", "missing_information", "gate", "data", "analyses", "hypotheses", "leading", "contradictions", "uncertainty", "limitations",
                                "self_critique", "decision_quality", "verification", "conclusion", "voice", "task_reports", "mission"],
                "task_reports": "one entry per task HEROIC assigned to LEGEND: {task, success, summary, failure}; pass task, success, summary and failure to HEROIC.report_task_result",
                "missing_information_codes": ["instrument", "market_data", "timeframe", "data_timestamp", "fresh_market_data", "price_history", "volume", "history_depth", "context_events"],
                "guarantees": ["no market data is invented", "no buy or sell call", "no confidence percentage", "blocked conclusions stay blocked", "claims are packaged for MCVL, not self-certified"]}

    def reset(self) -> None:
        with self.lock:
            self._ds_cache.clear()
            self._an_cache.clear()
            self._la_cache.clear()
            self.timeline.clear()

    def audit(self, result: Dict[str, Any]) -> List[str]:
        """Check one result against LEGEND's own rules. Returns the violations found (empty means none)."""
        v: List[str] = []
        txt = ((result.get("assessment") or {}).get("text") or "") + " " + str(result.get("voice") or "")
        from .reasoning.critic import _FORBIDDEN
        if _FORBIDDEN.search(txt):
            v.append("forbidden_output: a buy/sell instruction, forecast or confidence figure appears in the text")
        if result.get("market_analysis_ready") is False and result.get("conclusion"):
            v.append("blocked_conclusion_issued: a conclusion was given although readiness is False")
        if result.get("status") == "NEEDS_DATA" and result.get("analyses"):
            v.append("fabricated_analysis: analyses exist although no data was supplied")
        for h in result.get("hypotheses") or []:
            if h.get("status") == "SUPPORTED" and h["balance"]["tested"] < 4:
                v.append(f"unsupported_hypothesis: {h['id']} is SUPPORTED on fewer than 4 testable checks")
            if h.get("strength") in ("STRONG", "MODERATE") and not h.get("independent_confirmation"):
                v.append(f"uncapped_strength: {h['id']} has {h['strength']} evidence without independent confirmation")
        if "%" in str((result.get("leading") or {}).get("reading", "")) and "confidence" in str((result.get("leading") or {}).get("reading", "")).lower():
            v.append("invented_confidence: a confidence percentage appears")
        return v
