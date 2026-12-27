"""
VALE COGNITIVE — Reasoning System (blueprint section 3.7)

Reusable reasoning capabilities and structured methods that specialist
brains can invoke. It is a shared capability, not a separate all-purpose boss
brain: MARCO keeps general intelligence, LEGEND keeps trading intelligence,
and every method here is a primitive they call on and then judge for
themselves.

    decompose        structural breakdown of an objective into sub-questions
                     with dependencies (no domain understanding is claimed)
    hypotheses       competing explanations ranked by evidence; reports when
                     the evidence does NOT separate them, and which evidence
                     would
    compare          weighted decision matrix with missing-data handling and a
                     sensitivity check (does the winner survive +/-25% on each
                     weight?)
    assumptions      explicit register; shows which conclusions rest on an
                     assumption that is untested or refuted
    order_events     timeline with missing-date, duplicate and gap detection
    check_causal     temporal consistency of a cause-effect claim. Precedence
                     is necessary for causation, never sufficient.
    trace            every call can be recorded, bounded and auditable

Every result states its method, its assumptions and what it cannot tell you.

Standard library only. Thread-safe.
"""

from __future__ import annotations

import math
import re
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from .contracts import bounded, clamp01, clip, iso, new_id, parse_time

_SPLIT = re.compile(r"\?|;|\bthen\b|\bafter that\b|\band also\b|\bplus\b|\bas well as\b", re.I)
_LIST = re.compile(r"\s*(?:,\s*(?:and\s+)?|\band\b)\s*", re.I)

_KINDS = (
    ("cause", re.compile(r"\b(why|cause[sd]?|reason|because|led to|due to|explain why)\b", re.I)),
    ("decide", re.compile(
        r"\b(should i|should we|i should|we should|recommend|decide|choose|pick|best option|what to do|"
        r"tell me which|which (?:one )?(?:to|should)|plan)\b", re.I)),
    ("compare", re.compile(r"\b(compare|versus|vs\.?|better|worse|difference|between|which (?:is|one))\b", re.I)),
    ("define", re.compile(r"\b(what is|what are|define|meaning of|explain what)\b", re.I)),
    ("evidence", re.compile(r"\b(is it true|verify|check|confirm|evidence|proof|source)\b", re.I)),
    ("procedure", re.compile(r"\b(how (?:do|to|can|does)|steps|build|create|make|implement)\b", re.I)),
)


@dataclass
class SubQuestion:
    id: str
    text: str
    kind: str
    depends_on: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {"id": self.id, "text": self.text, "kind": self.kind, "depends_on": list(self.depends_on)}


class ReasoningTrace:
    """A bounded, auditable record of reasoning steps."""

    def __init__(self, task_id: Optional[str], objective: str, max_steps: int = 100) -> None:
        self.id = new_id("trc")
        self.task_id = task_id
        self.objective = clip(objective, 300)
        self.started_at = iso()
        self.max_steps = max_steps
        self.steps: List[Dict[str, Any]] = []
        self.truncated = False

    def add(self, method: str, inputs: Any, outputs: Any, assumptions: Sequence[str] = (), uncertainty: str = "") -> None:
        if len(self.steps) >= self.max_steps:
            self.truncated = True
            return

        self.steps.append({
            "n": len(self.steps) + 1, "at": iso(), "method": method,
            "inputs": bounded(inputs, depth=2, items=8, text=160),
            "outputs": bounded(outputs, depth=2, items=8, text=160),
            "assumptions": [clip(a, 160) for a in assumptions][:8],
            "uncertainty": clip(uncertainty, 200),
        })

    def to_dict(self) -> Dict[str, Any]:
        return {"id": self.id, "task_id": self.task_id, "objective": self.objective, "started_at": self.started_at,
                "steps": list(self.steps), "truncated": self.truncated}


class HypothesisSet:
    """Competing explanations ranked by the evidence attached to them."""

    def __init__(self, question: str) -> None:
        self.question = question
        self.hypotheses: Dict[str, Dict[str, Any]] = {}
        self.evidence: List[Dict[str, Any]] = []

    def add(self, statement: str, prior: Optional[float] = None) -> str:
        ident = f"H{len(self.hypotheses) + 1}"
        self.hypotheses[ident] = {"id": ident, "statement": clip(statement, 300),
                                  "prior": None if prior is None else clamp01(prior, 0.5)}
        return ident

    def add_evidence(self, content: str, effects: Mapping[str, float], source: str = "unknown", reliability: float = 0.6) -> str:
        """`effects` maps hypothesis id -> weight in [-1, 1] (negative = contradicts)."""

        for ident in effects:
            if ident not in self.hypotheses:
                raise KeyError(f"unknown hypothesis {ident}")

        ident = f"E{len(self.evidence) + 1}"
        self.evidence.append({
            "id": ident, "content": clip(content, 300), "source": source, "reliability": clamp01(reliability, 0.6),
            "effects": {k: max(-1.0, min(1.0, float(v))) for k, v in effects.items()},
        })
        return ident

    def rank(self) -> Dict[str, Any]:
        if not self.hypotheses:
            return {"ranked": [], "decisive": False, "reason": "no hypotheses were supplied"}

        count = len(self.hypotheses)
        scores: Dict[str, float] = {}

        for ident, hyp in self.hypotheses.items():
            prior = hyp["prior"] if hyp["prior"] is not None else 1.0 / count
            prior = min(0.99, max(0.01, prior))
            score = math.log(prior / (1.0 - prior))

            for item in self.evidence:
                score += item["effects"].get(ident, 0.0) * item["reliability"] * 2.0

            scores[ident] = score

        peak = max(scores.values())
        exp = {k: math.exp(v - peak) for k, v in scores.items()}
        total = sum(exp.values())
        ranked = sorted(
            ({"id": k, "statement": self.hypotheses[k]["statement"], "weight": round(v / total, 3),
              "evidence_for": sum(1 for e in self.evidence if e["effects"].get(k, 0) > 0),
              "evidence_against": sum(1 for e in self.evidence if e["effects"].get(k, 0) < 0)}
             for k, v in exp.items()),
            key=lambda row: -row["weight"],
        )

        margin = ranked[0]["weight"] - (ranked[1]["weight"] if len(ranked) > 1 else 0.0)
        informative = sum(1 for e in self.evidence if any(abs(w) > 0 for w in e["effects"].values()))
        decisive = margin >= 0.25 and informative >= 2 and ranked[0]["evidence_for"] >= 1

        discriminating: List[str] = []

        if len(ranked) > 1:
            a, b = ranked[0]["id"], ranked[1]["id"]
            discriminating = [e["id"] for e in self.evidence if abs(e["effects"].get(a, 0) - e["effects"].get(b, 0)) >= 0.4]

        return {
            "question": self.question,
            "ranked": ranked,
            "margin": round(margin, 3),
            "decisive": decisive,
            "discriminating_evidence": discriminating,
            "note": (
                "the leading explanation is clearly ahead" if decisive else
                "the evidence does not clearly separate the explanations"
                + ("" if discriminating else "; no evidence yet distinguishes the top two")
            ),
            "limits": "weights summarise the evidence supplied; they are not probabilities of truth",
        }


class AssumptionRegister:
    def __init__(self) -> None:
        self.items: Dict[str, Dict[str, Any]] = {}

    def add(self, statement: str, supports: Sequence[str] = (), status: str = "UNTESTED") -> str:
        ident = f"A{len(self.items) + 1}"
        self.items[ident] = {"id": ident, "statement": clip(statement, 300), "supports": list(supports),
                             "status": status.upper(), "at": iso()}
        return ident

    def mark(self, ident: str, status: str) -> None:
        if ident not in self.items:
            raise KeyError(ident)

        self.items[ident]["status"] = status.upper()

    def at_risk(self) -> List[Dict[str, Any]]:
        """Conclusions that rest on an assumption that is untested or refuted."""

        risk: Dict[str, List[Dict[str, str]]] = {}

        for item in self.items.values():
            if item["status"] in ("UNTESTED", "REFUTED"):
                for conclusion in item["supports"]:
                    risk.setdefault(conclusion, []).append({"assumption": item["id"], "status": item["status"],
                                                           "statement": item["statement"]})

        return [{"conclusion": c, "rests_on": rows,
                 "severity": "INVALID" if any(r["status"] == "REFUTED" for r in rows) else "UNTESTED"}
                for c, rows in risk.items()]


class ReasoningSystem:
    METHODS = ("decompose", "compare", "rank_hypotheses", "order_events", "check_causal")

    def __init__(self, max_traces: int = 200) -> None:
        self._lock = threading.RLock()
        self._traces: "OrderedDict[str, ReasoningTrace]" = OrderedDict()
        self.max_traces = max_traces
        self._stats = {"calls": 0, "errors": 0}

    # ------------------------------------------------------------------
    def trace(self, task_id: Optional[str], objective: str) -> ReasoningTrace:
        trace = ReasoningTrace(task_id, objective)

        with self._lock:
            self._traces[trace.id] = trace

            while len(self._traces) > self.max_traces:
                self._traces.popitem(last=False)

        return trace

    def get_trace(self, trace_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            trace = self._traces.get(trace_id)
            return trace.to_dict() if trace else None

    def hypotheses(self, question: str) -> HypothesisSet:
        return HypothesisSet(question)

    def assumptions(self) -> AssumptionRegister:
        return AssumptionRegister()

    # ------------------------------------------------------------------
    def decompose(self, objective: str, max_parts: int = 8, trace: Optional[ReasoningTrace] = None) -> Dict[str, Any]:
        text = " ".join(str(objective or "").split())
        parts = [re.sub(r"\s+(?:and|or|but)$", "", p.strip(" ,.-"), flags=re.I) for p in _SPLIT.split(text) if p and p.strip(" ,.-")]
        expanded: List[str] = []

        for part in parts:
            # enumerations such as "compare gold, silver and platinum"
            pieces = [p for p in _LIST.split(part) if p.strip()]
            lead = re.match(r"^(.*?\b(?:compare|between|for)\b)\s+(.*)$", part, re.I)

            if len(pieces) >= 3 and lead and len(part) < 160:
                expanded.append(part)
                expanded.extend(f"{lead.group(1)} {item}".strip() for item in _LIST.split(lead.group(2)) if item.strip())
            else:
                expanded.append(part)

        parts = list(dict.fromkeys(expanded))[:max(1, max_parts)] or ([text] if text else [])
        subs: List[SubQuestion] = []

        for index, part in enumerate(parts, 1):
            kind = next((name for name, pattern in _KINDS if pattern.search(part)), "general")
            subs.append(SubQuestion(id=f"S{index}", text=part, kind=kind))

        # A decision depends on everything that gathers facts before it.
        gatherers = [s.id for s in subs if s.kind in ("define", "evidence", "compare", "cause", "general")]

        for sub in subs:
            if sub.kind == "decide":
                sub.depends_on = [g for g in gatherers if g != sub.id]
            elif sub.kind == "compare":
                sub.depends_on = [s.id for s in subs if s.kind == "define" and s.id != sub.id]

        result = {
            "method": "decompose",
            "objective": clip(text, 300),
            "sub_questions": [s.to_dict() for s in subs],
            "order": [s.id for s in self._topological(subs)],
            "limits": "structural decomposition from wording; it does not understand the domain",
        }

        if trace:
            trace.add("decompose", {"objective": text}, {"parts": len(subs)}, uncertainty="structure only")

        return result

    @staticmethod
    def _topological(subs: Sequence[SubQuestion]) -> List[SubQuestion]:
        done: List[SubQuestion] = []
        remaining = list(subs)

        while remaining:
            ready = [s for s in remaining if all(d in {x.id for x in done} for d in s.depends_on)]

            if not ready:                                  # a cycle should not exist, but never loop forever
                done.extend(remaining)
                break

            done.append(ready[0])
            remaining.remove(ready[0])

        return done

    # ------------------------------------------------------------------
    def compare(
        self,
        options: Sequence[str],
        criteria: Sequence[str],
        scores: Mapping[str, Mapping[str, Optional[float]]],
        weights: Optional[Mapping[str, float]] = None,
        trace: Optional[ReasoningTrace] = None,
    ) -> Dict[str, Any]:
        """Weighted decision matrix. Scores are 0..1; None or absent = unknown."""

        options, criteria = list(options), list(criteria)

        if len(options) < 2 or not criteria:
            return {"method": "compare", "error": "at least two options and one criterion are required", "ranked": []}

        raw = {c: max(0.0, float((weights or {}).get(c, 1.0))) for c in criteria}
        total = sum(raw.values()) or 1.0
        norm = {c: w / total for c, w in raw.items()}

        def evaluate(weight_map: Mapping[str, float]) -> Dict[str, Dict[str, Any]]:
            out: Dict[str, Dict[str, Any]] = {}

            for option in options:
                known = {c: scores.get(option, {}).get(c) for c in criteria}
                present = {c: v for c, v in known.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
                weight_known = sum(weight_map[c] for c in present) or 0.0
                value = sum(weight_map[c] * clamp01(v) for c, v in present.items()) / weight_known if weight_known else 0.0
                out[option] = {"score": value, "coverage": weight_known,
                               "missing": [c for c in criteria if c not in present]}

            return out

        base = evaluate(norm)
        ranked = sorted(options, key=lambda o: -base[o]["score"])
        flips: List[str] = []

        for criterion in criteria:
            for factor in (0.75, 1.25):
                perturbed = dict(norm)
                perturbed[criterion] = norm[criterion] * factor
                scale = sum(perturbed.values()) or 1.0
                perturbed = {k: v / scale for k, v in perturbed.items()}
                trial = evaluate(perturbed)

                if max(options, key=lambda o: trial[o]["score"]) != ranked[0]:
                    flips.append(f"{criterion} x{factor}")

        gap = base[ranked[0]]["score"] - base[ranked[1]]["score"]
        any_missing = any(base[o]["missing"] for o in options)

        result = {
            "method": "compare",
            "ranked": [{"option": o, "score": round(base[o]["score"], 3), "coverage": round(base[o]["coverage"], 3),
                        "missing": base[o]["missing"]} for o in ranked],
            "weights": {c: round(w, 3) for c, w in norm.items()},
            "margin": round(gap, 3),
            "robust": not flips and gap >= 0.05,
            "ranking_changes_when": flips,
            "caveats": (["some scores are unknown; options are compared on what is known"] if any_missing else [])
            + (["the top two options are nearly tied"] if gap < 0.05 else []),
            "assumptions": ["criteria are independent", "scores are on a common 0..1 scale", "weights were normalised to sum to 1"],
            "limits": "the ranking is only as good as the scores and weights supplied",
        }

        if trace:
            trace.add("compare", {"options": options, "criteria": criteria}, {"winner": ranked[0], "robust": result["robust"]},
                      assumptions=result["assumptions"])

        return result

    def rank_hypotheses(self, question: str, hypotheses: Sequence[str], evidence: Sequence[Mapping[str, Any]],
                        trace: Optional[ReasoningTrace] = None) -> Dict[str, Any]:
        """Message-friendly wrapper. Evidence items: {content, effects:{H1: w}, source?, reliability?}."""

        hs = HypothesisSet(question)

        for statement in hypotheses:
            hs.add(statement)

        for item in evidence:
            hs.add_evidence(str(item.get("content", "")), dict(item.get("effects") or {}),
                            str(item.get("source", "unknown")), float(item.get("reliability", 0.6)))

        result = hs.rank()
        result["method"] = "rank_hypotheses"

        if trace:
            trace.add("rank_hypotheses", {"question": question, "n": len(hypotheses)},
                      {"decisive": result.get("decisive")}, uncertainty=result.get("note", ""))

        return result

    # ------------------------------------------------------------------
    def order_events(self, events: Sequence[Mapping[str, Any]], gap_threshold_s: Optional[float] = None,
                     trace: Optional[ReasoningTrace] = None) -> Dict[str, Any]:
        dated, undated = [], []

        for event in events:
            moment = parse_time(event.get("at"))
            (dated if moment else undated).append((moment, dict(event)))

        dated.sort(key=lambda pair: pair[0])
        timeline, gaps, duplicates = [], [], []

        for index, (moment, event) in enumerate(dated):
            timeline.append({"id": event.get("id"), "label": clip(event.get("label", ""), 120), "at": iso(moment)})

            if index:
                delta = (moment - dated[index - 1][0]).total_seconds()

                if delta == 0:
                    duplicates.append([dated[index - 1][1].get("id"), event.get("id")])

                if gap_threshold_s and delta > gap_threshold_s:
                    gaps.append({"after": dated[index - 1][1].get("id"), "before": event.get("id"), "seconds": delta})

        result = {
            "method": "order_events",
            "timeline": timeline,
            "undated": [e.get("id") for _, e in undated],
            "simultaneous": duplicates,
            "gaps": gaps,
            "warnings": (["some events have no usable timestamp and cannot be placed"] if undated else []),
            "limits": "ordering uses the timestamps supplied; their accuracy is not checked",
        }

        if trace:
            trace.add("order_events", {"events": len(events)}, {"placed": len(timeline), "undated": len(undated)})

        return result

    def check_causal(self, cause: Mapping[str, Any], effect: Mapping[str, Any], max_lag_s: Optional[float] = None,
                     confounders: Sequence[str] = (), trace: Optional[ReasoningTrace] = None) -> Dict[str, Any]:
        cause_at, effect_at = parse_time(cause.get("at")), parse_time(effect.get("at"))
        reasons: List[str] = []

        if cause_at is None or effect_at is None:
            verdict = "UNDETERMINED"
            reasons.append("one or both events have no usable timestamp")
        elif cause_at >= effect_at:
            verdict = "INCONSISTENT"
            reasons.append("the proposed effect did not happen after the proposed cause")
        else:
            lag = (effect_at - cause_at).total_seconds()

            if max_lag_s is not None and lag > max_lag_s:
                verdict = "WEAK"
                reasons.append(f"the delay ({int(lag)}s) is longer than the plausible lag ({int(max_lag_s)}s)")
            else:
                verdict = "CONSISTENT_IN_TIME"
                reasons.append("the cause precedes the effect within the allowed lag")

        result = {
            "method": "check_causal",
            "verdict": verdict,
            "reasons": reasons,
            "confounders_to_rule_out": [clip(c, 120) for c in confounders],
            "limits": "precedence is necessary for causation but never sufficient; this does not establish cause",
        }

        if trace:
            trace.add("check_causal", {"cause": cause.get("label"), "effect": effect.get("label")}, {"verdict": verdict},
                      uncertainty="precedence only")

        return result

    # ------------------------------------------------------------------
    def invoke(self, method: str, params: Optional[Mapping[str, Any]] = None, *, task_id: Optional[str] = None) -> Dict[str, Any]:
        """Run a method by name (used for message-based calls). Never raises."""

        params = dict(params or {})

        with self._lock:
            self._stats["calls"] += 1

        if method not in self.METHODS:
            return {"ok": False, "error": f"unknown reasoning method '{method}'", "methods": list(self.METHODS)}

        trace = self.trace(task_id, f"{method}: {clip(params.get('objective') or params.get('question') or '', 120)}")

        try:
            handler: Callable[..., Dict[str, Any]] = getattr(self, method)
            result = handler(**params, trace=trace)
            return {"ok": True, "method": method, "result": result, "trace_id": trace.id}
        except TypeError as exc:
            with self._lock:
                self._stats["errors"] += 1
            return {"ok": False, "method": method, "error": f"invalid parameters: {clip(exc, 160)}", "trace_id": trace.id}
        except Exception as exc:
            with self._lock:
                self._stats["errors"] += 1
            return {"ok": False, "method": method, "error": f"{type(exc).__name__}: {clip(exc, 160)}", "trace_id": trace.id}

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            return {**self._stats, "traces_held": len(self._traces), "methods": list(self.METHODS)}


__all__ = ["ReasoningSystem", "ReasoningTrace", "HypothesisSet", "AssumptionRegister", "SubQuestion"]
