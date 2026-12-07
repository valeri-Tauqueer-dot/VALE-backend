"""What is being asked, what data it needs, and the missing-information gate.

The gate decides whether a strong conclusion may be drawn at all. Missing, stale or unusable critical data blocks it. The
codes it produces (instrument, market_data, timeframe, data_timestamp, plus price_history, volume, history_depth,
context_events, fresh_market_data) are read by VALE's answer builder, so their names are kept stable.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

from ..core.models import Dataset
from ..core.util import parse_interval

# ---------------------------------------------------------------- instruments
_ALIASES = {
    "BTC": ("btc", "bitcoin", "xbt", "btcusd", "btcusdt"), "ETH": ("eth", "ethereum", "ether", "ethusd", "ethusdt"),
    "SOL": ("sol", "solana"), "XRP": ("xrp", "ripple"), "BNB": ("bnb",), "DOGE": ("doge", "dogecoin"), "ADA": ("ada", "cardano"),
    "AVAX": ("avax",), "LINK": ("chainlink",), "LTC": ("ltc", "litecoin"), "DOT": ("polkadot",), "MATIC": ("matic", "polygon"),
    "XAU": ("gold", "xauusd", "xau"), "XAG": ("silver", "xagusd"), "WTI": ("wti", "crude", "crude oil", "oil"), "BRENT": ("brent",),
    "NATGAS": ("natural gas", "natgas"), "COPPER": ("copper",),
    "SPX": ("s&p 500", "s&p500", "sp500", "s&p", "spx", "spy"), "NDX": ("nasdaq", "ndx", "qqq", "nasdaq 100"), "DJI": ("dow jones", "dow", "djia"),
    "NIFTY": ("nifty", "nifty 50", "nifty50"), "BANKNIFTY": ("banknifty", "bank nifty"), "SENSEX": ("sensex",),
    "DXY": ("dxy", "dollar index"), "VIX": ("vix",),
}
_CLASS = {"BTC": "crypto", "ETH": "crypto", "SOL": "crypto", "XRP": "crypto", "BNB": "crypto", "DOGE": "crypto", "ADA": "crypto", "AVAX": "crypto",
          "LINK": "crypto", "LTC": "crypto", "DOT": "crypto", "MATIC": "crypto", "XAU": "commodity", "XAG": "commodity", "WTI": "commodity",
          "BRENT": "commodity", "NATGAS": "commodity", "COPPER": "commodity", "SPX": "index", "NDX": "index", "DJI": "index", "NIFTY": "index",
          "BANKNIFTY": "index", "SENSEX": "index", "DXY": "index", "VIX": "index"}
_LOOKUP = sorted(((a, k) for k, v in _ALIASES.items() for a in v), key=lambda x: -len(x[0]))
_CCY = {"USD", "EUR", "GBP", "JPY", "CHF", "AUD", "NZD", "CAD", "INR", "CNY", "SGD", "HKD", "MXN", "ZAR", "TRY", "SEK", "NOK"}
_FX = re.compile(r"\b([A-Za-z]{3})\s?[/\-]?\s?([A-Za-z]{3})\b")
_CASHTAG = re.compile(r"(?<![A-Za-z0-9])\$([A-Za-z]{1,6})\b")
_STOPWORDS = {"THE", "AND", "FOR", "ARE", "BUY", "SELL", "NOW", "CAN", "YOU", "ALL", "ANY", "NEW", "TOP", "LOW", "HIGH", "OPEN", "CLOSE", "RSI", "ATR"}

# ---------------------------------------------------------------- what is asked
KINDS = {
    "DIRECTION": r"\b(should i (buy|sell|short|trade|enter|exit|hold)|buy or sell|good time to (buy|sell)|price (target|prediction)|predict|forecast|will .{0,40}(go up|go down|rise|fall|pump|dump|moon|crash|drop)|trade setup|entry point|signals?)\b",
    "STATE": r"\b(analy[sz]e|analysis|what('?s| is) (happening|going on)|market (state|view|outlook|conditions?)|how is .{0,30} (doing|looking)|outlook|overview|current(ly)?)\b",
    "STRUCTURE": r"\b(trend|support|resistance|structure|breakout|break ?down|higher high|lower low|swing|range[- ]bound|key levels?|chart pattern)\b",
    "REGIME": r"\b(regime|bull(ish)? (market|phase|run)|bear(ish)? (market|phase)|major (bear|bull)|trending or (ranging|sideways)|sideways|phase)\b",
    "VOLATILITY": r"\b(volatil\w*|risk|drawdown|value at risk|\bvar\b|atr|how (risky|wild)|tail risk)\b",
    "LIQUIDITY": r"\b(liquidity|spread|slippage|order ?book|thin market|market depth)\b",
    "PARTICIPANTS": r"\b(whales?|institution\w*|smart money|accumulat\w+|distribut\w+|retail|positioning|who is (buying|selling)|big players)\b",
    "DNA": r"\b(dna|personality|behave|behaviour|behavior|seasonal\w*|hour of (the )?day|day of (the )?week|tendenc\w+|characteristics|how does .{0,30} usually)\b",
    "HISTORY": r"\b(histor\w+|analog\w*|similar to|like (19|20)\d\d|last time|cycles?|\d+\s*years?|decades?|long[- ]term data|since (19|20)\d\d)\b",
    "ANOMALY": r"\b(manipulat\w+|pump(ed)?|dump(ed)?|spoof\w*|wash trad\w+|stop hunt\w*|rigged|fake (move|breakout)|suspicious)\b",
    "INFLUENCE": r"\b(because of|why did|caused by|impact of|effect of|news|fed|fomc|interest rates?|inflation|cpi|etf|regulation|halving|earnings)\b",
    "STRATEGY": r"\b(strateg\w+|trading system|moving average cross\w*|rule[- ]based)\b",
    "BACKTEST": r"\b(back-?test\w*|sharpe|win rate|profit factor|walk[- ]forward|out[- ]of[- ]sample)\b",
    "STRESS": r"\b(stress[- ]test\w*|monte carlo|scenarios?|worst case|what if)\b",
}
_KIND_RE = {k: re.compile(v, re.I) for k, v in KINDS.items()}
_EDU = re.compile(r"^\s*(what('?s| is| are| does)|define|explain|how (does|do|is|are)|why (is|are|do|does)|difference between|meaning of)\b", re.I)
_HIST_HINT = re.compile(r"\b((in|during|back in|since|from)\s+(19|20)\d\d|histor(y|ical)\b|back-?test|last (year|decade|month|week)|over the (past|last) \d+ years|that period|back then|at that time|"
                        r"what (was|were)|how (was|were|did)|(was|were|had|did|happened)\b)", re.I)
_LIVE = re.compile(r"\b(now|today|currently|right now|at the moment|this week|latest|these days|entering|is .{0,25}(going|about|set) to)\b", re.I)
_YEARS = re.compile(r"\b(\d{1,3})\s*(?:\+)?\s*(?:years?|yrs?)\b", re.I)
_TF = re.compile(r"\b(\d{1,3})\s*[- ]?\s*(m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days|w|wk|week|weeks)\b(?!\s*(?:ago|old))", re.I)
_TF_WORDS = {"hourly": 3600, "daily": 86400, "weekly": 604800, "intraday": None, "15m": 900, "4h": 14400, "1h": 3600, "1d": 86400, "1w": 604800}
_DECISION = re.compile(KINDS["DIRECTION"], re.I)


@dataclass
class MarketRequest:
    text: str = ""
    is_market: bool = False
    kinds: List[str] = field(default_factory=list)
    instrument: Optional[str] = None
    asset_class: Optional[str] = None
    timeframes: List[int] = field(default_factory=list)
    decision_language: bool = False
    live: bool = True
    years_requested: Optional[float] = None
    events: List[Dict[str, Any]] = field(default_factory=list)
    explicit: Dict[str, Any] = field(default_factory=dict)
    education_only: bool = False

    def brief(self) -> Dict[str, Any]:
        return {"is_market_request": self.is_market, "kinds": self.kinds, "instrument": self.instrument, "asset_class": self.asset_class,
                "timeframes_s": self.timeframes, "decision_language": self.decision_language, "live_question": self.live,
                "years_requested": self.years_requested, "education_only": self.education_only}


def find_instrument(text: str) -> Optional[str]:
    t = " " + re.sub(r"\s+", " ", (text or "").lower()) + " "
    for alias, key in _LOOKUP:
        if re.search(r"(?<![a-z0-9])" + re.escape(alias) + r"(?![a-z0-9])", t):
            return key
    m = _CASHTAG.search(text or "")
    if m:
        return m.group(1).upper()
    for m in _FX.finditer(text or ""):
        a, b = m.group(1).upper(), m.group(2).upper()
        if a in _CCY and b in _CCY and a != b:
            return a + b
    return None


def _norm_instrument(x: Any) -> Optional[str]:
    if not x:
        return None
    s = str(x).strip()
    f = find_instrument(s)
    return f or (s.upper()[:20] if s else None)


def parse_request(text: str, shared: Optional[Dict[str, Any]] = None, has_data: bool = False) -> MarketRequest:
    shared = shared or {}
    text = text or ""
    req = MarketRequest(text=text)
    mr = shared.get("market_request")
    mr = mr if isinstance(mr, dict) else {}
    req.explicit = {k: v for k, v in mr.items() if v is not None}
    kinds = [k for k, rx in _KIND_RE.items() if rx.search(text)]
    req.decision_language = bool(_DECISION.search(text))
    req.kinds = kinds
    req.instrument = (_norm_instrument(mr.get("instrument") or mr.get("asset") or mr.get("symbol")) or _norm_instrument(shared.get("instrument"))
                      or _norm_instrument(shared.get("asset")) or find_instrument(text))
    req.asset_class = str(mr.get("asset_class") or shared.get("asset_class") or _CLASS.get(req.instrument or "", "") or "") or None
    tfs: List[int] = []
    for src in (mr.get("timeframe"), shared.get("timeframe")):
        v = parse_interval(src) if src is not None else None
        if v:
            tfs.append(v)
    for m in _TF.finditer(text):
        v = parse_interval(m.group(1) + m.group(2))
        if v and v not in tfs:
            tfs.append(v)
    for w, v in _TF_WORDS.items():
        if v and re.search(r"\b" + w + r"\b", text, re.I) and v not in tfs:
            tfs.append(v)
    req.timeframes = tfs
    ym = _YEARS.search(text)
    if ym and ("HISTORY" in kinds or re.search(r"histor|data|back|since|over", text, re.I)):
        req.years_requested = float(ym.group(1))
    ev = mr.get("events") or shared.get("context_events")
    req.events = [e for e in ev if isinstance(e, dict)] if isinstance(ev, list) else []
    req.education_only = bool(_EDU.match(text)) and not req.decision_language and not has_data and not mr and not (kinds and req.instrument)
    analysis_intent = bool(kinds) or req.decision_language or bool(mr) or has_data
    req.is_market = bool(analysis_intent and not req.education_only and (req.instrument or has_data or mr or req.decision_language or kinds))
    if req.education_only:
        req.is_market = False
    # a question is about the market NOW only if it says so (now, today, currently, entering...) or asks for a buy/sell view;
    # a question about supplied data ("what is the trend in this data?") describes that data, and its age is reported as a limit
    req.live = bool((req.decision_language or _LIVE.search(text)) and not _HIST_HINT.search(text))
    return req


# ---------------------------------------------------------------- analysis plan
def plan_analyses(req: MarketRequest, ds: Optional[Dataset]) -> List[str]:
    """The smallest set of analyses that answers the question and that the data can support."""
    k = set(req.kinds)
    plan: List[str] = ["state"]
    broad = (not k) or bool(k & {"DIRECTION", "STATE", "REGIME"}) or req.decision_language
    if broad or "STRUCTURE" in k:
        plan.append("structure")
    if broad or "REGIME" in k or "STRUCTURE" in k:
        plan.append("regime")
    if broad or "VOLATILITY" in k:
        plan.append("volatility")
    for name, kind in (("liquidity", "LIQUIDITY"), ("participants", "PARTICIPANTS"), ("dna", "DNA"), ("history", "HISTORY"),
                       ("anomalies", "ANOMALY"), ("influence", "INFLUENCE")):
        if kind in k:
            plan.append(name)
    if "ANOMALY" in k and "liquidity" not in plan:
        plan.append("liquidity")
    if "HISTORY" in k and "dna" not in plan and ds is not None and len(ds.bars) >= 500:
        plan.append("dna")
    if k & {"STRATEGY", "BACKTEST"}:
        plan.append("backtest")
    if "STRESS" in k:
        plan.append("stress")
    if k & {"STRATEGY", "BACKTEST", "STRESS"} and "regime" not in plan:
        plan.append("regime")
    seen: Set[str] = set()
    return [p for p in plan if not (p in seen or seen.add(p))]


# ---------------------------------------------------------------- the gate
_NEEDS = {"state": ("bars", 30), "structure": ("bars", 60), "regime": ("bars", 120), "volatility": ("bars", 30), "liquidity": ("volume", 50),
          "participants": ("volume", 50), "dna": ("bars", 500), "history": ("bars", 750), "anomalies": ("bars", 60), "influence": ("context", 0),
          "backtest": ("bars", 250), "stress": ("bars", 250)}


def gate(req: MarketRequest, ds: Optional[Dataset], plan: List[str], data_error: Optional[str] = None) -> Dict[str, Any]:
    """Returns the missing-information report. 'ready' is None for a request that is not about the market."""
    if not req.is_market:
        return {"market_analysis_ready": None, "missing_information": [], "blocking": [], "degraded": [], "runnable": [], "blocked_analyses": {},
                "conclusion_allowed": False, "reason": "this is not a request for market analysis"}
    missing: List[str] = []
    blocking: List[Dict[str, Any]] = []
    degraded: List[Dict[str, Any]] = []
    needs_instrument = bool(req.decision_language or ds is None or {"DIRECTION", "STATE", "REGIME"} & set(req.kinds))
    inst = req.instrument or (ds.instrument if ds is not None else None)
    if not inst and needs_instrument:
        missing.append("instrument")
        item = {"code": "instrument", "severity": "CRITICAL" if ds is None else "MATERIAL", "text": "It is not clear which instrument is meant."}
        (blocking if ds is None else degraded).append(item)
    runnable: List[str] = []
    blocked: Dict[str, str] = {}
    if ds is None:
        missing.append("market_data")
        blocking.append({"code": "market_data", "severity": "CRITICAL", "text": data_error or "No market data (candles with a source and timestamps) is available."})
        if not req.timeframes:
            missing.append("timeframe")
            blocking.append({"code": "timeframe", "severity": "MATERIAL", "text": "No timeframe was stated or found in data."})
        missing.append("data_timestamp")
        blocking.append({"code": "data_timestamp", "severity": "CRITICAL", "text": "Without data there is no timestamp to say how current it is."})
        if "INFLUENCE" in req.kinds and not req.events:
            missing.append("context_events")
        return {"market_analysis_ready": False, "missing_information": missing, "blocking": blocking, "degraded": degraded, "runnable": [],
                "blocked_analyses": {p: "no market data" for p in plan if p != "state"}, "conclusion_allowed": False,
                "reason": "no usable market data"}
    n = len(ds.bars)
    q = ds.quality or {}
    for p in plan:
        need, v = _NEEDS.get(p, ("bars", 0))
        if need == "bars" and n < v:
            blocked[p] = f"needs at least {v} bars, found {n}"
        elif need == "volume" and not (ds.bars.has_volume and n >= v):
            blocked[p] = "needs volume and at least %d bars" % v
        elif need == "context" and not req.events:
            blocked[p] = "no dated events were supplied"
        elif p == "history" and (ds.bars.ts[-1] - ds.bars.ts[0]) < 2 * 365.25 * 86400:
            blocked[p] = "needs at least 2 years of data"
        elif p in ("structure", "liquidity", "anomalies") and ds.bars.close_only:
            blocked[p] = "needs highs and lows (only closes were supplied)"
        else:
            runnable.append(p)
    support = {"state"} | ({"regime"} if ("backtest" in plan or "stress" in plan) else set())
    primary = [p for p in plan if p not in support] or plan[:1]
    if "state" in blocked and not any(p in runnable for p in primary):
        missing.append("price_history")
        blocking.append({"code": "price_history", "severity": "CRITICAL", "text": f"Too little price history: {n} bars."})
    elif primary and not any(p in runnable for p in primary):
        # every analysis the question is really about is blocked: the question cannot be answered from what was supplied
        for p in primary:
            code = {"influence": "context_events", "dna": "history_depth", "history": "history_depth", "liquidity": "volume", "participants": "volume"}.get(p, "price_history")
            if code not in missing:
                missing.append(code)
        blocking.append({"code": "unanswerable", "severity": "CRITICAL", "text": "The analysis this question needs cannot run: " + "; ".join(f"{p}: {blocked.get(p, 'not available')}" for p in primary)})
    for p, why in blocked.items():
        if p in ("liquidity", "participants") and "volume" in why:
            if "volume" not in missing:
                missing.append("volume")
            degraded.append({"code": "volume", "severity": "MATERIAL", "text": f"{p} analysis needs volume, which was not supplied."})
        elif p in ("dna", "history"):
            if "history_depth" not in missing:
                missing.append("history_depth")
            degraded.append({"code": "history_depth", "severity": "MATERIAL", "text": f"{p} analysis: {why}."})
        elif p == "influence":
            if "context_events" not in missing:
                missing.append("context_events")
            degraded.append({"code": "context_events", "severity": "MATERIAL", "text": "Influence analysis needs dated events or other markets; none were supplied."})
        elif p not in ("state", "structure", "regime", "volatility"):
            degraded.append({"code": p, "severity": "MATERIAL", "text": f"{p}: {why}."})
    for p in ("structure", "regime"):
        if p in blocked and p in plan:
            degraded.append({"code": "price_history" if "bars" in blocked[p] else p, "severity": "MATERIAL", "text": f"{p}: {blocked[p]}."})
    fr = ds.freshness or {}
    if req.live and fr.get("fresh") is False:
        missing.append("fresh_market_data")
        blocking.append({"code": "fresh_market_data", "severity": "CRITICAL", "text": fr.get("statement", "The data is not current.")})
    elif req.live and fr.get("fresh") is None:
        missing.append("data_timestamp")
        blocking.append({"code": "data_timestamp", "severity": "MATERIAL", "text": "There is no reference time to say how current the data is."})
    if not ds.interval_s and not req.timeframes:
        missing.append("timeframe")
        blocking.append({"code": "timeframe", "severity": "MATERIAL", "text": "The timeframe of the data could not be determined."})
    rating = q.get("rating")
    if rating == "POOR":
        degraded.append({"code": "data_quality", "severity": "MATERIAL", "text": "Data quality is POOR; conclusions are limited."})
    crit = [b for b in blocking if b["severity"] == "CRITICAL"]
    ready = not crit and bool(runnable)
    return {"market_analysis_ready": ready, "missing_information": list(dict.fromkeys(missing)), "blocking": blocking, "degraded": degraded,
            "runnable": runnable, "blocked_analyses": blocked, "conclusion_allowed": bool(ready and rating in ("GOOD", "FAIR")),
            "reason": "ready" if ready else "a critical condition blocks a strong conclusion"}
