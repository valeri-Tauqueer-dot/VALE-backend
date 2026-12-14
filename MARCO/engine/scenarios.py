"""
VALE MARCO - Scenario, Problem, Comparison and Analogy Frameworks

File:
    MARCO/engine/scenarios.py

Purpose (MARCO architecture, sections 3.9, 3.10 and 8.2):
    Give structure to questions that ask "what if", "how do I solve", "compare
    these" or "could that happen again" - WITHOUT inventing the content.

What these frameworks are:
    Scaffolds. MARCO has no language model and no world knowledge, so it
    cannot say what a driver will do, what the best option is, or which theories
    to compare. It can (a) lay out scenarios over drivers and states that the
    question or the caller supplies, (b) frame a problem and list what is
    missing, (c) build a comparison grid for the items that are named, and
    (d) list the dimensions on which a historical analogy must be tested.
    Anything MARCO does not know is returned as a GAP, never filled in.

Scenario rules (architecture section 3.9):
    * a scenario is a conditional possibility, never a prediction or a fact;
    * it states its assumptions, triggers, indicators and horizon;
    * it carries NO probability - none has a defensible basis here;
    * the effect on the subject is shown only if the caller supplied it, and
      then as "supplied by X; not assessed by MARCO".
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

from .evidence import extract_numbers
from .lexicon import DOMAIN_GUIDANCE, GENERIC_GUIDANCE, INTENT_EVIDENCE
from .models import jsonable
from .question import content_terms
from .temporal import extract_dates

MAX_DRIVERS = 6
MAX_SCENARIOS = 9
NO_PROBABILITY = "no probability is given: none has a defensible basis"
NOT_ASSESSED = "not assessed: MARCO has no evidence for the effect; it needs research"


def _clip(value: Any, limit: int = 90) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _gap(kind: str, description: str, how: str, material: bool = False) -> Dict[str, Any]:
    return {"kind": kind, "label": "UNKNOWN", "material": material, "description": description, "how_to_resolve": how}


# ---------------------------------------------------------------------------
# scenarios
# ---------------------------------------------------------------------------


class ScenarioBuilder:
    VERSION = "1.0.0"
    BASIS = "scenario scaffold over the drivers supplied; conditional possibilities, not predictions"

    @staticmethod
    def _drivers(raw: Any) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for item in raw if isinstance(raw, (list, tuple)) else []:
            if isinstance(item, str):
                item = {"name": item}
            if not isinstance(item, dict) or not _clip(item.get("name"), 60):
                continue
            out.append({
                "name": _clip(item.get("name"), 60), "baseline": _clip(item.get("baseline"), 120) or None,
                "alternative": _clip(item.get("alternative"), 120) or None, "stress": _clip(item.get("stress"), 120) or None,
                "effect": _clip(item.get("effect"), 200) or None, "effect_source": _clip(item.get("effect_source"), 60) or None,
                "indicator": _clip(item.get("indicator"), 120) or None,
            })
            if len(out) >= MAX_DRIVERS:
                break
        return out

    def build(self, subject: Optional[str], *, horizon: Optional[str] = None, drivers: Any = None,
              domains: Optional[Iterable[str]] = None) -> Dict[str, Any]:
        subj = _clip(subject, 90) or "the subject of the question"
        gaps: List[Dict[str, Any]] = []
        hz = _clip(horizon, 60)
        if not hz:
            hz = "not stated by the question"
            gaps.append(_gap("SCENARIO_HORIZON_UNSPECIFIED", "the question gives no time horizon, so the scenarios apply to an unspecified period",
                             "state the period the scenarios should cover"))
        cleaned = self._drivers(drivers)
        categories = self.candidate_driver_categories(domains)

        if not cleaned:
            gaps.append(_gap("SCENARIO_DRIVERS_UNSPECIFIED",
                             "no drivers (the factors the outcome depends on) were named, and MARCO has no built-in knowledge from which to choose them",
                             "name the drivers and the states to consider, or supply sources that identify them", material=True))
            return jsonable({"scenarios": [], "gaps": gaps, "candidate_driver_categories": categories, "basis": self.BASIS,
                             "note": "candidate driver categories come from a generic domain checklist; they are not claims about this question"})

        scenarios: List[Dict[str, Any]] = []

        def new(kind: str, title: str, statement: str, assumptions: List[str], triggers: List[str], indicators: List[str],
                effect: Optional[str], source: Optional[str]) -> None:
            if len(scenarios) >= MAX_SCENARIOS:
                return
            scenarios.append({
                "id": f"SC{len(scenarios) + 1}", "kind": kind, "title": title, "statement": statement, "assumptions": assumptions,
                "horizon": hz, "triggers": triggers, "indicators": indicators, "probability": None, "probability_note": NO_PROBABILITY,
                "effect_on_subject": (f"{effect} (supplied by {source or 'the caller'}; not assessed by MARCO)" if effect else NOT_ASSESSED),
            })

        indicator_of = lambda d: d["indicator"] or f"published, dated values of {d['name']}"  # noqa: E731
        base_assumptions = [f"{d['name']}: {d['baseline']}" if d["baseline"] else f"{d['name']}: continues as it currently is (current state not specified here)" for d in cleaned]
        new("BASELINE", "Baseline", f"Baseline scenario for {subj} over {hz}: the drivers stay as listed in the assumptions.",
            base_assumptions, [f"{d['name']} stays near its current state" for d in cleaned], [indicator_of(d) for d in cleaned], None, None)

        built = 0
        for d in cleaned:
            for kind, state in (("ALTERNATIVE", d["alternative"]), ("STRESS", d["stress"])):
                if not state:
                    continue
                built += 1
                new(kind, f"{kind.title()}: {d['name']}", f"{kind.title()} scenario for {subj} over {hz}: {d['name']} is {state}; the other drivers stay as in the baseline.",
                    [f"{d['name']}: {state}", "all other drivers stay as in the baseline"], [f"{d['name']} is observed at, or moving toward: {state}"],
                    [indicator_of(d)], d["effect"], d["effect_source"])
            if not d["alternative"] and not d["stress"]:
                gaps.append(_gap("DRIVER_HAS_NO_STATES", f"no alternative or stress state was given for '{d['name']}', so no scenario can be built on it",
                                 f"state what '{d['name']}' would be in an alternative or a stress case"))
        if built == 0:
            gaps.append(_gap("SCENARIO_ALTERNATIVES_UNSPECIFIED", "only a baseline could be built: no alternative or stress state was supplied for any driver",
                             "supply at least one alternative state for a driver", material=True))
        discriminators = []
        if len(scenarios) > 1:
            discriminators = [f"compare the observed {d['name']} with the state each scenario assumes; the scenario whose assumption is being met is the one unfolding" for d in cleaned]
        return jsonable({"scenarios": scenarios, "gaps": gaps, "discriminating_indicators": discriminators, "candidate_driver_categories": categories,
                         "basis": self.BASIS, "subject": subj, "horizon": hz})

    @staticmethod
    def candidate_driver_categories(domains: Optional[Iterable[str]]) -> List[Dict[str, Any]]:
        out = []
        for domain in list(domains or [])[:3]:
            guide = DOMAIN_GUIDANCE.get(domain)
            if guide:
                out.append({"domain": domain, "categories": list(guide.get("confounders", [])), "origin": "generic domain checklist; not a claim about this question"})
        return out


# ---------------------------------------------------------------------------
# problem solving
# ---------------------------------------------------------------------------

_CONSTRAINT_PATTERNS = (
    ("limit", re.compile(r"\b(?:within|under|below|less\s+than|at\s+most|no\s+more\s+than|up\s+to)\s+([^.,;?]{2,40})", re.I)),
    ("exclusion", re.compile(r"\b(?:without|except|excluding|not\s+using)\s+([^.,;?]{3,60})", re.I)),
    ("requirement", re.compile(r"\b(?:must|have\s+to|need\s+to|has\s+to|only)\s+([^.,;?]{3,60})", re.I)),
    ("deadline", re.compile(r"\b(?:by|before|until)\s+((?:the\s+)?(?:end\s+of\s+)?[A-Za-z0-9][^.,;?]{2,30})", re.I)),
)
_GOAL = re.compile(r"\b(?:want\s+to|need\s+to|trying\s+to|how\s+(?:do|can|should)\s+(?:i|we)|how\s+to|so\s+that|in\s+order\s+to)\s+([a-z][^.,;?]{3,80})", re.I)


class ProblemStructurer:
    VERSION = "1.0.0"
    BASIS = "generic problem-structuring frame (methodology); MARCO does not solve the problem or recommend an option here"

    def structure(self, text: str, domains: Optional[Iterable[str]] = None) -> Dict[str, Any]:
        text = " ".join(str(text or "").split())[:2000]
        terms = content_terms(text)[:3]
        about = ", ".join(terms) if terms else "the problem"

        constraints: List[Dict[str, str]] = []
        for kind, pattern in _CONSTRAINT_PATTERNS:
            for match in pattern.finditer(text):
                constraints.append({"kind": kind, "text": _clip(match.group(0), 80)})
        quantified = [n["raw"] for n in extract_numbers(text) if n["unit"] != "number"][:5] + [d.raw for d in extract_dates(text)][:3]
        goal_match = _GOAL.search(text)
        goal = _clip(goal_match.group(1), 80) if goal_match else None

        missing: List[Dict[str, Any]] = []
        if not goal:
            missing.append({"input": "success criteria", "why": "no goal or outcome was stated, so 'solved' is undefined"})
        if not constraints and not quantified:
            missing.append({"input": "constraints", "why": "no time, budget, rule or exclusion was stated"})
        missing.append({"input": "current state", "why": "measurements or observations of the problem as it stands, with dates and sources"})
        missing.append({"input": "what has already been tried", "why": "options already tried and their results narrow the search"})

        domain_evidence: List[str] = []
        for domain in list(domains or [])[:2]:
            domain_evidence.extend(DOMAIN_GUIDANCE.get(domain, {}).get("evidence_types", [])[:2])
        return jsonable({
            "problem": text[:300], "goal_stated": goal, "constraints_stated": constraints[:8], "quantified_constraints": quantified,
            "decomposition": [
                {"step": 1, "title": "Define success", "prompt": f"What outcome would count as solved for {about}?"},
                {"step": 2, "title": "Establish the current state", "prompt": "What is observed now, with dates and sources?"},
                {"step": 3, "title": "Find root causes", "prompt": "List candidate causes and the evidence for each (see the causal scaffold)"},
                {"step": 4, "title": "List constraints", "prompt": "Time, budget, rules, stakeholders and dependencies"},
                {"step": 5, "title": "Generate options", "prompt": "At least three, including doing nothing"},
                {"step": 6, "title": "Compare options", "prompt": "On the same criteria, with trade-offs made explicit"},
                {"step": 7, "title": "Second-order effects", "prompt": "What else changes if the option works, and who is affected?"},
                {"step": 8, "title": "Indicators and stop conditions", "prompt": "What shows it is working, and what shows it is not?"},
            ],
            "missing_inputs": missing,
            "second_order_prompts": ["who else is affected, and how", "which incentives change", "what happens after a year", "what could this make worse",
                                     "what would be hard to undo"],
            "evidence_needed": list(INTENT_EVIDENCE.get("PROBLEM", [])) + domain_evidence,
            "pitfalls": list(GENERIC_GUIDANCE.get("pitfalls", [])),
            "basis": self.BASIS,
        })


# ---------------------------------------------------------------------------
# comparison
# ---------------------------------------------------------------------------

GENERIC_DIMENSIONS = ["what each one is (definition)", "core assumptions", "evidence in favour", "evidence against or limits", "scope and time horizon"]


class ComparisonFramework:
    VERSION = "1.0.0"
    BASIS = "comparison grid for the items that are named; MARCO does not choose the items and does not fill the grid from memory"

    def build(self, items: Optional[Iterable[str]], domains: Optional[Iterable[str]] = None, evidence: Optional[Iterable[Dict[str, Any]]] = None,
              *, requested_count: Optional[int] = None) -> Dict[str, Any]:
        names = [n for n in (_clip(i, 60) for i in (items or [])) if n][:6]
        gaps: List[Dict[str, Any]] = []
        want = max(2, requested_count or 2)
        if len(names) < want:
            gaps.append(_gap("COMPARE_ITEMS_UNSPECIFIED",
                             f"{want} items were asked for and {len(names)} named; MARCO cannot choose which to compare because it has no built-in world knowledge",
                             "name the items, or supply sources that identify the main candidates", material=True))

        dims: List[str] = []
        for domain in list(domains or [])[:2]:
            dims.extend(DOMAIN_GUIDANCE.get(domain, {}).get("dimensions", []))
        dims = list(dict.fromkeys(dims or GENERIC_DIMENSIONS))[:8]

        mentions: Dict[str, List[str]] = {n: [] for n in names}
        for item in list(evidence or [])[:300]:
            if not isinstance(item, dict) or not item.get("text"):
                continue
            lowered = str(item["text"]).lower()
            for n in names:
                if re.search(rf"\b{re.escape(n.lower())}\b", lowered):
                    mentions[n].append(item.get("id"))
        coverage = {n: {"evidence_mentioning": mentions[n], "count": len(mentions[n]),
                        "status": "MENTIONED" if mentions[n] else "NO_EVIDENCE_MENTIONS_THIS_ITEM"} for n in names}
        counts = [c["count"] for c in coverage.values()]
        lopsided = len(counts) >= 2 and max(counts) >= 3 and max(counts) >= 3 * max(1, min(counts))

        matrix = [{"dimension": d, "cells": {n: {"status": "NOT_RESEARCHED", "note": "this cell is filled only from evidence, never from memory"} for n in names}} for d in dims]
        return jsonable({
            "items": names, "dimensions": dims, "matrix": matrix if names else [], "coverage": coverage, "gaps": gaps,
            "balance_warning": ("the evidence is lopsided: one item is mentioned at least three times as often as another; a fair comparison needs the same dimensions evidenced for every item" if lopsided else None),
            "evidence_needed": list(INTENT_EVIDENCE.get("COMPARE", [])), "basis": self.BASIS,
        })


# ---------------------------------------------------------------------------
# analogy
# ---------------------------------------------------------------------------

ANALOGY_DIMENSIONS = ["institutions", "incentives", "technology", "data quality and measurement", "scale", "policy tools and constraints", "wider context"]


class AnalogyChecklist:
    VERSION = "1.0.0"
    RULE = "similarity is not proof that the same outcome will recur; the differences must be examined as carefully as the similarities"

    def build(self, cases: Optional[Iterable[str]] = None, domains: Optional[Iterable[str]] = None) -> Dict[str, Any]:
        names = [n for n in (_clip(c, 60) for c in (cases or [])) if n][:2]
        a, b = (names + ["the past case", "the present case"])[:2] if len(names) < 2 else names
        dims = list(ANALOGY_DIMENSIONS)
        for domain in list(domains or [])[:2]:
            for extra in DOMAIN_GUIDANCE.get(domain, {}).get("dimensions", []):
                if "differ" in extra and extra not in dims:
                    dims.append(extra)
        return jsonable({
            "cases": [a, b], "rule": self.RULE,
            "dimensions": [{"dimension": d, "prompt": f"How do {a} and {b} differ in {d}?", "status": "NEEDS_EVIDENCE"} for d in dims],
            "where_it_breaks_down": {"status": "NEEDS_INPUT", "prompt": f"Where does the analogy between {a} and {b} stop holding?"},
            "evidence_needed": list(INTENT_EVIDENCE.get("ANALOGY", [])),
            "basis": "analogy checklist (methodology); the analogy is a source of hypotheses, not evidence",
        })


__all__ = ["ANALOGY_DIMENSIONS", "AnalogyChecklist", "ComparisonFramework", "GENERIC_DIMENSIONS", "NOT_ASSESSED", "NO_PROBABILITY",
           "ProblemStructurer", "ScenarioBuilder"]
