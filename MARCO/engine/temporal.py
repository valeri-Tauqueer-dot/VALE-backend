"""
VALE MARCO - Temporal Reasoner

File:
    MARCO/engine/temporal.py

Purpose (MARCO architecture, section 3.7):
    Understand ordering and age, and keep "historical fact" apart from
    "current state". Make the date and time-zone context explicit whenever
    it is material.

Rules this module enforces:
    * old information is never treated as current: every piece of evidence
      is classed FRESH / ACCEPTABLE / STALE / UNDATED against how time
      sensitive the QUESTION is;
    * an undated source is reported UNDATED - never assumed recent - and a
      publication date in the future is reported FUTURE_DATED and not trusted;
    * a date found inside a text is reported as "mentioned", not guessed to
      be the event date or the publication date;
    * every timeline states its as-of moment and that all times are UTC.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional

from .models import Sensitivity

MONTHS = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3, "april": 4, "apr": 4, "may": 5,
    "june": 6, "jun": 6, "july": 7, "jul": 7, "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
}
_M = "(?:" + "|".join(sorted(MONTHS, key=len, reverse=True)) + ")"

_ISO_DAY = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_MDY = re.compile(rf"\b({_M})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", re.I)
_DMY = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_M})\.?,?\s+(\d{{4}})\b", re.I)
_MY = re.compile(rf"\b({_M})\.?,?\s+(\d{{4}})\b", re.I)
_ISO_MONTH = re.compile(r"\b(\d{4})-(\d{2})\b(?!-\d)")
_YEAR_CTX = re.compile(r"(?:\b(?:in|since|by|during|from|until|before|after|of|circa|c\.|year|through|to)\s+|\()(\d{4})\b", re.I)

MIN_YEAR, MAX_YEAR = 1500, 2100


@dataclass(frozen=True)
class DateMention:
    raw: str
    iso: str
    precision: str            # day | month | year
    year: int
    month: Optional[int]
    day: Optional[int]
    start: int
    end: int

    def sort_key(self):
        return (self.year, self.month or 0, self.day or 0)

    def to_dict(self) -> Dict[str, Any]:
        return {"raw": self.raw, "iso": self.iso, "precision": self.precision}


def _valid(year: int, month: Optional[int], day: Optional[int]) -> bool:
    if not (MIN_YEAR <= year <= MAX_YEAR):
        return False
    if month is not None and not (1 <= month <= 12):
        return False
    if day is not None:
        if month is None or not (1 <= day <= calendar.monthrange(year, month)[1]):
            return False
    return True


def extract_dates(text: str) -> List[DateMention]:
    """All dates mentioned in ``text``, in order, without overlaps."""

    if not text:
        return []

    found: List[DateMention] = []
    taken: List[tuple] = []

    def free(start: int, end: int) -> bool:
        return all(end <= s or start >= e for s, e in taken)

    def add(match, year, month, day, precision, span=None):
        start, end = span if span else match.span()
        if not _valid(year, month, day) or not free(start, end):
            return
        iso = f"{year:04d}" + (f"-{month:02d}" if month else "") + (f"-{day:02d}" if day else "")
        taken.append((start, end))
        found.append(DateMention(text[start:end], iso, precision, year, month, day, start, end))

    for m in _ISO_DAY.finditer(text):
        add(m, int(m.group(1)), int(m.group(2)), int(m.group(3)), "day")
    for m in _MDY.finditer(text):
        add(m, int(m.group(3)), MONTHS[m.group(1).lower().rstrip(".")], int(m.group(2)), "day")
    for m in _DMY.finditer(text):
        add(m, int(m.group(3)), MONTHS[m.group(2).lower().rstrip(".")], int(m.group(1)), "day")
    for m in _MY.finditer(text):
        add(m, int(m.group(2)), MONTHS[m.group(1).lower().rstrip(".")], None, "month")
    for m in _ISO_MONTH.finditer(text):
        add(m, int(m.group(1)), int(m.group(2)), None, "month")
    for m in _YEAR_CTX.finditer(text):
        add(m, int(m.group(1)), None, None, "year", span=m.span(1))

    return sorted(found, key=lambda d: d.start)


def parse_datetime(value: Any) -> Optional[tuple]:
    """Parse a publication-date field into ``(utc datetime, precision)``; None if unusable."""

    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc), "day"
    text = str(value).strip()
    if not text:
        return None
    try:
        iso = text.replace("Z", "+00:00")
        if re.match(r"^\d{4}-\d{2}-\d{2}", iso):
            dt = datetime.fromisoformat(iso)
            dt = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc), "day"
    except ValueError:
        pass
    mentions = extract_dates(text)
    if mentions:
        m = mentions[0]
        return datetime(m.year, m.month or 1, m.day or 1, tzinfo=timezone.utc), m.precision
    return None


def published_from_item(item: Dict[str, Any]) -> Optional[tuple]:
    """Look for an explicit publication-date field on a search result."""

    for key in ("published", "published_date", "publishedDate", "published_at", "date", "datePublished"):
        if key in item:
            parsed = parse_datetime(item[key])
            if parsed:
                return parsed
    return None


def freshness(published: Optional[datetime], precision: str, as_of: datetime, sensitivity: str) -> Dict[str, Any]:
    """
    Classify one piece of evidence against how time-sensitive the question is.

    CURRENT / FUTURE questions need recent evidence; HISTORICAL / TIMELESS
    questions do not, so age is reported but not penalised.

    A coarse date (month or year only) cannot prove that evidence is recent.
    The class therefore uses the OLDEST moment the date could mean ("2026" is
    read as 1 January 2026), so MARCO never treats evidence as fresher than it
    can show. Both bounds are reported (``age_days_min`` / ``age_days_max``).
    """

    if published is None:
        return {"class": "UNDATED", "age_days": None, "age_days_min": None, "age_days_max": None,
                "basis": "no publication date was found; the age of this evidence is unknown and is NOT assumed recent"}

    earliest = published
    if earliest > as_of + timedelta(days=1):
        # A publication date in the future cannot be right (typo, wrong clock, scheduled page). It is not trusted.
        return {"class": "FUTURE_DATED", "age_days": None, "age_days_min": None, "age_days_max": None,
                "basis": "the publication date is later than the as-of moment, so the date is not credible; treated like UNDATED"}
    if precision == "year":
        latest = datetime(published.year, 12, 31, 23, 59, 59, tzinfo=timezone.utc)
    elif precision == "month":
        latest = datetime(published.year, published.month, calendar.monthrange(published.year, published.month)[1], 23, 59, 59, tzinfo=timezone.utc)
    else:
        latest = published.replace(hour=23, minute=59, second=59) if (published.hour, published.minute, published.second) == (0, 0, 0) else published

    age_max = max(0.0, (as_of - earliest).total_seconds() / 86400.0)
    age_min = max(0.0, (as_of - min(latest, as_of)).total_seconds() / 86400.0)
    bounds = {"age_days": round(age_max, 1), "age_days_min": round(age_min, 1), "age_days_max": round(age_max, 1)}

    if sensitivity in (Sensitivity.HISTORICAL, Sensitivity.TIMELESS):
        return {"class": "NOT_TIME_SENSITIVE", **bounds,
                "basis": f"the question is {sensitivity.lower()}; age is reported, not penalised"}

    if age_max <= 3:
        cls = "FRESH"
    elif age_max <= 45:
        cls = "ACCEPTABLE"
    else:
        cls = "STALE"
    coarse = "" if precision == "day" else f" (the date is only precise to the {precision}; the oldest reading is used)"
    return {"class": cls, **bounds,
            "basis": f"question is {sensitivity.lower()}: fresh <= 3 days, acceptable <= 45 days; evidence is up to {round(age_max, 1)} days old{coarse}"}


def build_timeline(evidence: Iterable[Dict[str, Any]], sources: Dict[str, Dict[str, Any]], as_of: datetime) -> Dict[str, Any]:
    """
    Order what the evidence says about time. Dates found in text are labelled
    "mentioned": MARCO does not guess whether they are event or publication dates.
    """

    events: List[Dict[str, Any]] = []
    undated: List[str] = []

    for item in evidence:
        dates = item.get("dates") or []
        if not dates:
            undated.append(item["id"])
        for d in dates:
            events.append({
                "date": d["iso"], "precision": d["precision"], "kind": "date_mentioned_in_evidence",
                "evidence_id": item["id"], "source_id": item.get("source_id"),
                "context": (item.get("text") or "")[:160],
            })

    for source_id, source in sources.items():
        if source.get("published"):
            events.append({
                "date": source["published"][:10], "precision": source.get("published_precision", "day"),
                "kind": "source_publication", "evidence_id": None, "source_id": source_id,
                "context": source.get("title", "")[:160],
            })

    events.sort(key=lambda e: (e["date"], e["kind"]))
    future = [e for e in events if e["date"] > as_of.strftime("%Y-%m-%d")[: len(e["date"])] and e["kind"] != "source_publication"]

    return {
        "as_of": as_of.isoformat(),
        "timezone": "UTC",
        "events": events,
        "undated_evidence": undated,
        "future_dated_mentions": future,
        "note": ("dates inside evidence are 'mentioned' dates; MARCO does not infer whether they are event dates or "
                 "publication dates. All times are UTC."),
    }


__all__ = ["DateMention", "build_timeline", "extract_dates", "freshness", "parse_datetime", "published_from_item"]
