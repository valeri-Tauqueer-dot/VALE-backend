"""MARCO engine suite: temporal reasoner. Run from anywhere: python MARCO/tests/test_temporal.py"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _harness import Harness  # noqa: E402

from MARCO.engine.temporal import (  # noqa: E402
    build_timeline, extract_dates, freshness, parse_datetime, published_from_item,
)

H = Harness("temporal")
check = H.check
UTC = timezone.utc
AS_OF = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)

H.section("1) extracting dates from text")
found = extract_dates("The report of 2026-03-15 was updated on March 20, 2026 and again on 5 April 2026.")
check("three day-precision dates, in order", [(d.iso, d.precision) for d in found] ==
      [("2026-03-15", "day"), ("2026-03-20", "day"), ("2026-04-05", "day")], [d.iso for d in found])
check("a full date is ONE mention (no extra month/year mention)", len(extract_dates("March 15, 2026")) == 1)
check("month + year", [(d.iso, d.precision) for d in extract_dates("Published in March 2026.")] == [("2026-03", "month")])
check("ISO month", [(d.iso, d.precision) for d in extract_dates("the 2026-03 figures")] == [("2026-03", "month")])
check("year with context word", [(d.iso, d.precision) for d in extract_dates("Growth slowed in 1929 and since 2008.")] ==
      [("1929", "year"), ("2008", "year")])
check("ordinals and abbreviations", [d.iso for d in extract_dates("on Sept. 5, 2025 and 1st March 2026 and March 2nd, 2027")] ==
      ["2025-09-05", "2026-03-01", "2027-03-02"])
check("invalid calendar day is rejected (2026-02-30)", extract_dates("due 2026-02-30") == [])
check("invalid calendar day is rejected (February 30, 2026)", extract_dates("on February 30, 2026") == [])
check("a leap day is accepted (2028-02-29)", [d.iso for d in extract_dates("on 2028-02-29")] == ["2028-02-29"])
check("a non-leap 29 February is rejected", extract_dates("on 2027-02-29") == [])
check("years outside 1500-2100 are ignored", extract_dates("in 1200 and in 2500") == [])
check("a bare number with no date context is not a date", extract_dates("There were 1999 cases") == [])
check("empty / None input", extract_dates("") == [] and extract_dates(None) == [])
check("raw text and offsets are kept", extract_dates("see March 20, 2026 now")[0].raw == "March 20, 2026")
check("to_dict is JSON-small", set(found[0].to_dict()) == {"raw", "iso", "precision"})

H.section("2) parsing publication-date fields")
dt, prec = parse_datetime("2026-03-15T10:30:00Z")
check("ISO with Z -> UTC", dt == datetime(2026, 3, 15, 10, 30, tzinfo=UTC) and prec == "day")
dt, _ = parse_datetime("2026-03-15T10:30:00+02:00")
check("offset is converted to UTC", dt == datetime(2026, 3, 15, 8, 30, tzinfo=UTC), dt)
dt, _ = parse_datetime("2026-03-15 10:30:00")
check("a naive time is read as UTC (and stated as the rule)", dt.tzinfo is not None and dt.hour == 10)
dt, _ = parse_datetime(datetime(2026, 3, 15, 23, 0, tzinfo=timezone(timedelta(hours=5))))
check("an aware datetime object is converted", dt == datetime(2026, 3, 15, 18, 0, tzinfo=UTC))
dt, prec = parse_datetime("March 2026")
check("month name -> first of month, precision month", dt == datetime(2026, 3, 1, tzinfo=UTC) and prec == "month")
check("garbage / empty / None / non-date -> None",
      all(parse_datetime(v) is None for v in ("garbage", "", "   ", None, "2026-13-45", 12345)))

check("published_from_item reads known fields", published_from_item({"published": "2026-03-01"})[0].day == 1)
check("published_from_item skips an unusable field and tries the next",
      published_from_item({"published": "n/a", "date": "March 2026"})[1] == "month")
check("published_from_item -> None when there is no date field", published_from_item({"title": "x", "url": "https://a.org"}) is None)

H.section("3) freshness against how time-sensitive the question is")
day = lambda n: AS_OF - timedelta(days=n)  # noqa: E731
check("CURRENT: 1 day old -> FRESH", freshness(day(1), "day", AS_OF, "CURRENT")["class"] == "FRESH")
check("CURRENT: exactly 3 days -> FRESH (boundary)", freshness(day(3), "day", AS_OF, "CURRENT")["class"] == "FRESH")
check("CURRENT: 4 days -> ACCEPTABLE", freshness(day(4), "day", AS_OF, "CURRENT")["class"] == "ACCEPTABLE")
check("CURRENT: exactly 45 days -> ACCEPTABLE (boundary)", freshness(day(45), "day", AS_OF, "CURRENT")["class"] == "ACCEPTABLE")
check("CURRENT: 46 days -> STALE", freshness(day(46), "day", AS_OF, "CURRENT")["class"] == "STALE")
check("FUTURE questions need recent evidence too", freshness(day(200), "day", AS_OF, "FUTURE")["class"] == "STALE")
for sens in ("HISTORICAL", "TIMELESS"):
    f = freshness(day(4000), "day", AS_OF, sens)
    check(f"{sens}: old evidence is NOT penalised, but its age is reported", f["class"] == "NOT_TIME_SENSITIVE" and f["age_days"] == 4000.0, f)
for sens in ("CURRENT", "FUTURE", "HISTORICAL", "TIMELESS"):
    f = freshness(None, "day", AS_OF, sens)
    check(f"{sens}: undated evidence is UNDATED, never fresh", f["class"] == "UNDATED" and f["age_days"] is None, f)
check("UNDATED says it is not assumed recent", "NOT assumed recent" in freshness(None, "day", AS_OF, "CURRENT")["basis"])

H.section("4) coarse dates never look fresher than they can prove")
y = freshness(datetime(2026, 1, 1, tzinfo=UTC), "year", AS_OF, "CURRENT")
check("year-only date 2026 for a CURRENT question -> STALE (oldest reading used)", y["class"] == "STALE" and y["age_days_max"] == 334.0, y)
check("year-only: both bounds are reported", y["age_days_min"] == 0.0 and y["age_days_max"] > y["age_days_min"])
m = freshness(datetime(2026, 11, 1, tzinfo=UTC), "month", AS_OF, "CURRENT")
check("month-only date November 2026 -> ACCEPTABLE", m["class"] == "ACCEPTABLE", m)
check("a coarse date says so in its basis", "oldest reading" in m["basis"])
m2 = freshness(datetime(2026, 12, 1, tzinfo=UTC), "month", AS_OF + timedelta(hours=12), "CURRENT")
check("month-only date December 2026, asked on 1 Dec -> FRESH (even the oldest reading is fresh)", m2["class"] == "FRESH", m2)

H.section("5) a publication date in the future is not trusted")
fut = freshness(AS_OF + timedelta(days=30), "day", AS_OF, "CURRENT")
check("future-dated publication -> FUTURE_DATED, age unknown", fut["class"] == "FUTURE_DATED" and fut["age_days"] is None, fut)
check("future-dated is never FRESH under any sensitivity",
      all(freshness(AS_OF + timedelta(days=30), "day", AS_OF, s)["class"] == "FUTURE_DATED" for s in ("CURRENT", "FUTURE", "HISTORICAL", "TIMELESS")))
check("a few hours ahead is tolerated (time zones)", freshness(AS_OF + timedelta(hours=5), "day", AS_OF, "CURRENT")["class"] == "FRESH")

H.section("6) timelines")
evidence = [
    {"id": "E2", "source_id": "S2", "text": "Rates were cut on 2026-03-20.", "dates": [d.to_dict() for d in extract_dates("on 2026-03-20")]},
    {"id": "E1", "source_id": "S1", "text": "In 2008 the crisis began.", "dates": [d.to_dict() for d in extract_dates("in 2008")]},
    {"id": "E3", "source_id": "S3", "text": "No date in this sentence.", "dates": []},
    {"id": "E4", "source_id": "S3", "text": "Target for 2031.", "dates": [d.to_dict() for d in extract_dates("by 2031")]},
]
sources = {"S1": {"published": "2026-11-20T00:00:00+00:00", "published_precision": "day", "title": "A"}, "S2": {}, "S3": {"title": "undated"}}
tl = build_timeline(evidence, sources, AS_OF)
dates = [e["date"] for e in tl["events"]]
check("events are in time order", dates == sorted(dates), dates)
check("as-of and UTC are stated", tl["timezone"] == "UTC" and tl["as_of"].startswith("2026-12-01"))
check("evidence without any date is listed, not dropped", tl["undated_evidence"] == ["E3"], tl["undated_evidence"])
check("dates inside text are labelled 'mentioned'", all(e["kind"] in ("date_mentioned_in_evidence", "source_publication") for e in tl["events"]))
check("a source's own publication date is a separate kind", any(e["kind"] == "source_publication" and e["source_id"] == "S1" for e in tl["events"]))
check("a date later than as-of is flagged as future-dated", [e["date"] for e in tl["future_dated_mentions"]] == ["2031"], tl["future_dated_mentions"])
check("the timeline explains it does not guess event vs publication dates", "does not infer" in tl["note"])
check("empty input gives an empty, honest timeline", build_timeline([], {}, AS_OF)["events"] == [])

raise SystemExit(H.finish())
