"""
VALE LEGEND Confidence Engine.

legend_brain.py's own assess_confidence() says it plainly:
    "LEGEND does not manufacture confidence here.
     A future Confidence Engine will calculate it from evidence."
This file is that piece.

What it does, for one question, once DRIVER's evidence is already
sitting in LEGEND's context (added earlier through
bridge_to_legend.feed_results() or feed_evidence(), which already run
during real chats):

    1. Reads the evidence already gathered - never searches again.
    2. If the free AI helper (Groq) is configured, asks it to read each
       piece and call it BULLISH, BEARISH or NEUTRAL for the question,
       with one short, honest reason.
    3. Turns those readings into one confidence number and an overall
       lean, with a plain, visible formula - not a black box.
    4. Records it through LEGEND's own existing create_hypothesis() and
       assess_confidence() - the same two methods a human would call by
       hand - so it shows up in LEGEND's normal context like anything
       else, nothing new invented underneath it.
    5. Returns a clear, readable report for the user to read and judge
       themselves.

This file does NOT, on purpose, the same as every other analysis module
in VALE:
    - decide what to buy or sell
    - say how much of anything to trade
    - call itself certain

"prediction" and "buy_sell_signal" are always False on the report this
returns - the same flags the rest of VALE's analysis code already uses.
This is a reading of evidence, not advice. Always do your own research;
backtest and paper trade before risking real money.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

MAX_ITEMS_TO_CLASSIFY = 30
ENOUGH_EVIDENCE = 8
MAX_CONFIDENCE = 0.85


def _evidence_text(item: Dict[str, Any]) -> Dict[str, str]:
    payload = item.get("evidence")
    payload = payload if isinstance(payload, dict) else {}

    return {
        "title": (payload.get("title") or item.get("claim") or "").strip(),
        "url": (payload.get("url") or "").strip(),
        "snippet": (payload.get("snippet") or "").strip(),
        "source": (item.get("source") or "").strip(),
    }


def _classify_prompt(question: str, evidence: List[Dict[str, Any]]) -> str:
    lines = [
        "You are reading evidence to judge market sentiment. You are NOT",
        "giving financial advice and must not suggest buying or selling.",
        f'Question/market: "{question}"',
        "",
        "For EACH numbered item below, decide if it reads as BULLISH, BEARISH,",
        "or NEUTRAL for this question, and give one short reason (under 15 words).",
        "",
    ]
    for index, item in enumerate(evidence):
        text = _evidence_text(item)
        lines.append(f"{index}. {text['title'][:140]} - {text['snippet'][:160]}")

    lines += [
        "",
        "Reply with exactly one line per item, in this exact format:",
        "<number>: <BULLISH|BEARISH|NEUTRAL> - <short reason>",
        "Nothing else. No summary line, no recommendation, no buy/sell wording.",
    ]
    return "\n".join(lines)


def _parse_classifications(reply: str, n: int) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    pattern = re.compile(r"^\s*(\d+)\s*[:\-.]\s*(BULLISH|BEARISH|NEUTRAL)\b\s*-?\s*(.*)$", re.IGNORECASE)

    for line in (reply or "").splitlines():
        match = pattern.match(line.strip())
        if not match:
            continue
        index = int(match.group(1))
        if not (0 <= index < n):
            continue
        out.append({
            "index": index,
            "label": match.group(2).upper(),
            "reason": match.group(3).strip()[:200],
        })

    return out


def assess(legend: Any, state: Any, question: str) -> Dict[str, Any]:
    context = legend.create_context(state)
    evidence = context.get("evidence") or []

    report: Dict[str, Any] = {
        "question": question,
        "evidence_count": len(evidence),
        "classified_count": 0,
        "lean": "INSUFFICIENT_EVIDENCE",
        "confidence": None,
        "confidence_label": "UNASSESSED",
        "items": [],
        "summary": "",
        "prediction": False,
        "buy_sell_signal": False,
        "note": (
            "This is a reading of gathered evidence, not trading advice. "
            "Always do your own research; backtest and paper trade before "
            "risking real money."
        ),
    }

    if not evidence:
        report["summary"] = "No evidence has been gathered yet for this question - nothing to assess."
        return report

    classifications: List[Dict[str, Any]] = []
    try:
        from search_engine import ai_helper
        if ai_helper.is_configured():
            work = evidence[:MAX_ITEMS_TO_CLASSIFY]
            reply = ai_helper.ask(_classify_prompt(question, work), max_tokens=600)
            classifications = _parse_classifications(reply, len(work))
    except Exception as error:
        print("CONFIDENCE ENGINE: classification step failed:", type(error).__name__, flush=True)

    by_index = {c["index"]: c for c in classifications}

    items = []
    for item_index, item in enumerate(evidence):
        text = _evidence_text(item)
        match = by_index.get(item_index)
        items.append({
            "title": text["title"],
            "url": text["url"],
            "source": text["source"],
            "label": match["label"] if match else "UNCLASSIFIED",
            "reason": match["reason"] if match else "",
        })

    report["items"] = items

    bullish = sum(1 for c in classifications if c["label"] == "BULLISH")
    bearish = sum(1 for c in classifications if c["label"] == "BEARISH")
    neutral = sum(1 for c in classifications if c["label"] == "NEUTRAL")
    classified_total = bullish + bearish + neutral
    report["classified_count"] = classified_total

    if classified_total == 0:
        report["summary"] = (
            f"Gathered {len(evidence)} piece(s) of evidence, but could not classify them "
            "(no free AI helper configured, or its reply didn't parse) - showing raw "
            "evidence below for you to read yourself."
        )
        return report

    if bullish > bearish:
        lean = "BULLISH"
    elif bearish > bullish:
        lean = "BEARISH"
    else:
        lean = "MIXED"

    agreement = abs(bullish - bearish) / classified_total
    volume_factor = min(1.0, classified_total / ENOUGH_EVIDENCE)
    confidence = round(min(MAX_CONFIDENCE, agreement * volume_factor), 2)

    report["lean"] = lean
    report["confidence"] = confidence

    basis = [c["reason"] for c in classifications if c.get("reason")][:10]
    hyp = legend.create_hypothesis(
        state,
        statement=f'Evidence gathered on "{question}" leans {lean.lower()}.',
        basis=basis,
    )

    if hyp.get("success"):
        assessed = legend.assess_confidence(
            state,
            hyp["hypothesis"]["id"],
            confidence,
            reasons=[
                f"{bullish} bullish, {bearish} bearish, {neutral} neutral "
                f"out of {classified_total} classified item(s)."
            ],
        )
        report["confidence_label"] = assessed.get("label", "UNASSESSED")
        report["hypothesis_id"] = hyp["hypothesis"]["id"]

    report["summary"] = (
        f"Out of {classified_total} classified source(s): {bullish} bullish, "
        f"{bearish} bearish, {neutral} neutral. Lean: {lean}. "
        f"Confidence: {report['confidence_label']} ({confidence})."
    )

    return report
