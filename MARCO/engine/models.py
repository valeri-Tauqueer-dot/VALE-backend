"""
VALE MARCO - Engine Models

File:
    MARCO/engine/models.py

Purpose:
    The epistemic vocabulary of MARCO (MARCO architecture, section 4) and the
    JSON-safe helper every outbound structure passes through.

The eight labels are the heart of MARCO. Every statement MARCO emits carries
exactly one of them, and the ledger refuses to let a statement drift upward
(hypothesis -> fact, scenario -> prediction) without independent evidence:

    FACT           established within a stated context; its basis is attached
    EVIDENCE       observed or sourced information that bears on a claim
    INFERENCE      derived from stated premises by a stated rule
    HYPOTHESIS     a testable proposed explanation, NOT established
    SCENARIO       a conditional possible state under explicit assumptions
    UNCERTAINTY    a known limit on confidence, completeness or interpretation
    CONTRADICTION  material evidence or claims that conflict, unresolved
    UNKNOWN        information not currently established or available
"""

from __future__ import annotations

from typing import Any, Dict


class Label:
    FACT = "FACT"
    EVIDENCE = "EVIDENCE"
    INFERENCE = "INFERENCE"
    HYPOTHESIS = "HYPOTHESIS"
    SCENARIO = "SCENARIO"
    UNCERTAINTY = "UNCERTAINTY"
    CONTRADICTION = "CONTRADICTION"
    UNKNOWN = "UNKNOWN"


ALL_LABELS = tuple(value for key, value in vars(Label).items() if key.isupper())


class Conclusion:
    """How far the evidence actually carries the analysis."""

    SUPPORTED = "SUPPORTED"                      # relevant, independent, fresh-enough evidence agrees
    PARTIALLY_SUPPORTED = "PARTIALLY_SUPPORTED"  # some evidence, with stated limits
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    BLOCKED = "BLOCKED"                          # a material input is missing; no answer is attempted


CONCLUSION_ORDER = (
    Conclusion.BLOCKED,
    Conclusion.INSUFFICIENT_EVIDENCE,
    Conclusion.PARTIALLY_SUPPORTED,
    Conclusion.SUPPORTED,
)


class Reliability:
    """Coarse, heuristic source class. A domain class, NOT a judgement of truth."""

    OFFICIAL = "OFFICIAL"      # government / intergovernmental / university domains
    REFERENCE = "REFERENCE"    # recognised reference or scholarly publishers
    GENERAL = "GENERAL"        # any other web source
    UNKNOWN = "UNKNOWN"        # no usable URL


# Evidence-quality rubric weights. A documented heuristic, NOT a probability.
RELIABILITY_WEIGHT = {
    Reliability.OFFICIAL: 0.90,
    Reliability.REFERENCE: 0.75,
    Reliability.GENERAL: 0.50,
    Reliability.UNKNOWN: 0.30,
}


class Sensitivity:
    TIMELESS = "TIMELESS"
    HISTORICAL = "HISTORICAL"
    CURRENT = "CURRENT"
    FUTURE = "FUTURE"


class Strength:
    STRONG = "STRONG"
    MODERATE = "MODERATE"
    WEAK = "WEAK"
    INSUFFICIENT = "INSUFFICIENT"


def jsonable(value: Any, *, _depth: int = 0, max_depth: int = 9, max_items: int = 300, max_str: int = 800) -> Any:
    """
    Convert ``value`` into plain, bounded JSON-safe data. Never raises.

    MARCO publishes into shared state that other brains and the web layer
    read, so nothing exotic (sets, enums, dataclasses, exceptions, NaN) may
    ever leak out of it.
    """

    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if value == value and value not in (float("inf"), float("-inf")) else None
    if isinstance(value, str):
        return value if len(value) <= max_str else value[:max_str] + "..."
    if _depth >= max_depth:
        return "<truncated>"

    def nxt(item: Any) -> Any:
        return jsonable(item, _depth=_depth + 1, max_depth=max_depth, max_items=max_items, max_str=max_str)

    if isinstance(value, dict):
        out: Dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= max_items:
                out["..."] = f"{len(value) - max_items} more item(s) truncated"
                break
            out[str(key)] = nxt(item)
        return out
    if isinstance(value, (list, tuple)):
        items = [nxt(item) for item in list(value)[:max_items]]
        if len(value) > max_items:
            items.append(f"... {len(value) - max_items} more item(s) truncated")
        return items
    if isinstance(value, (set, frozenset)):
        try:
            ordered = sorted(value, key=str)
        except Exception:
            ordered = list(value)
        return [nxt(item) for item in ordered[:max_items]]
    if any(klass.__name__ == "Enum" for klass in type(value).__mro__):
        return nxt(getattr(value, "value", str(value)))
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict):
        try:
            return nxt(to_dict())
        except Exception:
            pass
    if isinstance(value, BaseException):
        return f"{type(value).__name__}: {value}"[:max_str]
    return str(value)[:max_str]


__all__ = [
    "ALL_LABELS", "CONCLUSION_ORDER", "Conclusion", "Label", "RELIABILITY_WEIGHT",
    "Reliability", "Sensitivity", "Strength", "jsonable",
]
