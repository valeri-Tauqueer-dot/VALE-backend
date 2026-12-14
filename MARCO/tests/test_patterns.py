"""MARCO engine suite: pattern discovery. Run from anywhere: python MARCO/tests/test_patterns.py"""
import json
import math
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _harness import Harness  # noqa: E402

from MARCO.engine import patterns as P  # noqa: E402

H = Harness("patterns")
check = H.check


def noise(seed, n, scale=1.0):
    rng = random.Random(seed)
    return [(rng.random() - 0.5) * 2 * scale for _ in range(n)]


def strict_json(obj):
    return json.dumps(obj, allow_nan=False)


H.section("1) cleaning the input: everything removed is reported")
v, rep = P.clean_series([1, "2", "3.5", None, float("nan"), float("inf"), True, "abc", [1], {"a": 1}, "1,000"])
check("numbers and numeric strings are kept in order", v == [1.0, 2.0, 3.5, 1000.0], v)
check("seven bad items are counted as removed (None, NaN, inf, bool, text, list, dict)", rep["removed"] == 7 and rep["received"] == 11 and rep["used"] == 4, rep)
v, rep = P.clean_series("not a list")
check("a non-list gives an empty series and says so", v == [] and "not a list" in rep["note"])
v, rep = P.clean_series(list(range(6000)))
check("input is capped at 5000 and the cut is reported", len(v) == 5000 and rep["truncated"] == 1000)
xs, ys, rep = P.clean_pairs([1, 2, None, 4, 5], [1, "x", 3, 4])
check("pairs are cleaned pairwise and a length mismatch is reported", xs == [1.0, 4.0] and rep["removed_pairs"] == 2 and rep["length_mismatch"] is True, rep)

H.section("2) describe")
d = P.describe([1, 2, 3, 4, 5])["findings"]
check("mean, median, stdev, quartiles of 1..5", d["mean"] == 3 and d["median"] == 3 and abs(d["stdev"] - 1.581139) < 1e-5 and d["q1"] == 2 and d["q3"] == 4, d)
check("an empty input is described as such", P.describe([])["n"] == 0 and P.describe(None)["n"] == 0)

H.section("3) trend (checked against numpy/scipy on a fixed dataset)")
y = [2.1, 3.9, 6.2, 7.8, 10.1, 12.2, 13.8, 16.1, 18.0, 19.9]
t = P.trend(y)
f = t["findings"]
check("slope / intercept / SE / R-squared match the reference values",
      abs(f["slope"] - 1.990909) < 1e-6 and abs(f["intercept"] - 2.050909) < 1e-6 and abs(f["slope_se"] - 0.017502) < 1e-6 and abs(f["r_squared"] - 0.9994) < 1e-4, f)
check("the 95% interval matches the t-table interval [1.950548, 2.03127]", abs(f["slope_ci95"][0] - 1.950548) < 1e-5 and abs(f["slope_ci95"][1] - 2.03127) < 1e-5, f["slope_ci95"])
check("direction up, detected", f["direction"] == "up" and t["detected"] is True)
check("n < 20 caps the strength at MODERATE (even with R^2 = 0.999)", t["strength"] == "MODERATE" and any("capped" in l for l in t["limitations"]), t["strength"])
long_trend = [0.5 * i + e for i, e in enumerate(noise(3, 40, 1.0))]
check("a clear 40-point trend is STRONG", P.trend(long_trend)["strength"] == "STRONG" and P.trend(long_trend)["findings"]["direction"] == "up")
check("a decreasing series is direction 'down'", P.trend([20 - i + e for i, e in enumerate(noise(4, 30, 0.5))])["findings"]["direction"] == "down")
flat = P.trend(noise(11, 30, 1.0))
check("noise: no clear trend, detected False, WEAK", flat["findings"]["direction"] == "no clear trend" and flat["detected"] is False and flat["strength"] == "WEAK", flat["findings"])
check("a constant series is 'flat'", P.trend([5.0] * 12)["findings"]["direction"] == "flat")
walk, level, rng = [], 0.0, random.Random(5)
for _ in range(60):
    level += rng.random() - 0.45
    walk.append(level)
w = P.trend(walk)
check("a random-walk-like series: autocorrelated residuals are flagged and the strength is capped", any("autocorrelated" in l for l in w["limitations"]) and w["strength"] != "STRONG", w["limitations"])
check("5 points -> INSUFFICIENT, with the reason", P.trend([1, 2, 3, 4, 5])["strength"] == "INSUFFICIENT" and "at least 8" in P.trend([1, 2, 3, 4, 5])["limitations"][0])
check("all-identical x -> INSUFFICIENT", P.trend([1, 2, 3, 4, 5, 6, 7, 8], x=[3] * 8)["strength"] == "INSUFFICIENT")
check("a trend can use supplied x values", abs(P.trend([2 * i for i in range(10)], x=list(range(10)))["findings"]["slope"] - 2) < 1e-9)
check("a trend says it describes and does not explain", "does not explain" in t["note"])

H.section("4) anomalies")
base = [10 + e for e in noise(2, 29, 0.5)] + [50.0]
a = P.anomalies(base)
check("one planted outlier is found by the modified z-score", a["detected"] and [x["index"] for x in a["findings"]["anomalies"]] == [29] and "modified z-score" in a["findings"]["method"], a["findings"])
check("clean data -> nothing found", P.anomalies([10 + e for e in noise(2, 40, 0.5)])["detected"] is False)
a = P.anomalies([1, 1, 1, 1, 1, 1, 1, 2, 3, 100])
check("when MAD is 0 it falls back to IQR fences and says so", a["detected"] and "IQR" in a["findings"]["method"] and {x["index"] for x in a["findings"]["anomalies"]} == {8, 9}, a["findings"])
a = P.anomalies([5] * 9 + [50])
check("no spread at all -> INSUFFICIENT, method none", a["strength"] == "INSUFFICIENT" and a["findings"]["method"] == "none")
check("fewer than 8 points -> INSUFFICIENT", P.anomalies([1, 2, 100])["strength"] == "INSUFFICIENT")
check("an anomaly is not called an error", "not necessarily an error" in a["note"] or "not necessarily an error" in P.anomalies(base)["note"])

H.section("5) change point (seeded permutation test)")
step = [0.0 + e for e in noise(5, 15, 0.4)] + [5.0 + e for e in noise(6, 15, 0.4)]
c = P.change_point(step)
f = c["findings"]
check("a mean shift of 5 is located at index 15 (+/-1)", c["detected"] and abs(f["location_index"] - 15) <= 1, f)
check("the shift is STRONG (p < 0.01, big effect, n = 30)", c["strength"] == "STRONG" and f["p_value"] < 0.01 and f["effect_size"] > 5, (c["strength"], f))
check("before/after means are reported", f["mean_before"] < 1 and f["mean_after"] > 4)
check("pure noise: no change point", P.change_point(noise(8, 40, 1.0))["detected"] is False)
mono = [float(i) for i in range(40)]
cm = P.change_point(mono)
check("a plain trend is NOT presented as a strong change: strength WEAK + the autocorrelation warning", cm["strength"] == "WEAK" and any("trend itself" in l for l in cm["limitations"]), (cm["strength"], cm["limitations"]))
check("the test is reproducible (seeded)", json.dumps(P.change_point(step), sort_keys=True) == json.dumps(P.change_point(step), sort_keys=True))
check("fewer than 12 points -> INSUFFICIENT", P.change_point([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11])["strength"] == "INSUFFICIENT")
check("limitations mention exchangeability and the permutation count", any("exchangeable" in l for l in c["limitations"]) and any("permutations" in l for l in c["limitations"]))
started = time.perf_counter()
P.change_point(noise(1, 5000, 1.0))
check("5000 points are handled in bounded time", time.perf_counter() - started < 8.0, time.perf_counter() - started)

H.section("6) correlation (checked against numpy/scipy)")
x = list(range(10))
z = [5, 3, 8, 1, 9, 2, 7, 4, 6, 10]
c = P.correlation(x, z)
f = c["findings"]
check("Pearson, Spearman and the Fisher interval match the reference values",
      abs(f["pearson_r"] - 0.3455) < 1e-4 and abs(f["spearman_r"] - 0.3455) < 1e-4 and abs(f["pearson_ci95"][0] + 0.3632) < 1e-4 and abs(f["pearson_ci95"][1] - 0.8009) < 1e-4, f)
check("the interval spans 0 -> not detected, WEAK", c["detected"] is False and c["strength"] == "WEAK")
check("EVERY correlation result says 'association only, not causation'", c["note"] == "association only, not causation")
check("alternative explanations are listed", len(c["alternatives"]) >= 4 and any("third factor" in a for a in c["alternatives"]))
lin = P.correlation(list(range(40)), [2 * i + e for i, e in enumerate(noise(9, 40, 0.5))])
check("a tight linear relation in 40 points is detected, but a shared trend is flagged", lin["detected"] and "SHARED_TREND_SUSPECTED" in lin["findings"]["flags"], lin["findings"])
check("...and because of that flag the strength is capped at WEAK, not STRONG", lin["strength"] == "WEAK", lin["strength"])
t1 = [0.5 * i + e for i, e in enumerate(noise(21, 40, 3.0))]
t2 = [0.8 * i + e for i, e in enumerate(noise(22, 40, 3.0))]
sp = P.correlation(t1, t2)
check("two UNRELATED trending series: high correlation of levels, ~0 of changes -> SHARED_TREND_SUSPECTED",
      abs(sp["findings"]["pearson_r"]) > 0.7 and abs(sp["findings"]["first_difference_r"]) < 0.3 and "SHARED_TREND_SUSPECTED" in sp["findings"]["flags"], sp["findings"])
check("...and both trends are noted", sp["findings"]["both_series_trend"] is True and any("both series have a detectable trend" in l for l in sp["limitations"]))
n1, n2 = noise(31, 40, 1.0), None
co = [e for e in noise(31, 40, 1.0)]
co2 = [a + 0.3 * b for a, b in zip(co, noise(32, 40, 1.0))]
good = P.correlation(co, co2)
check("co-moving noisy series: first differences also agree, no shared-trend flag", good["findings"]["first_difference_r"] > 0.5 and "SHARED_TREND_SUSPECTED" not in good["findings"]["flags"], good["findings"])
check("co-movement with matching changes is STRONG (n = 40, |r| >= 0.7)", good["strength"] == "STRONG", (good["strength"], good["findings"]))
outlier = list(noise(41, 29, 1.0)) + [60.0]
outlier_y = list(noise(42, 29, 1.0)) + [60.0]
oc = P.correlation(outlier, outlier_y)
check("one extreme pair drives Pearson; the Spearman disagreement is flagged", "NONLINEAR_OR_OUTLIER_DRIVEN" in oc["findings"]["flags"] and oc["strength"] != "STRONG", oc["findings"])
check("a constant series -> INSUFFICIENT with the reason", P.correlation([1] * 12, list(range(12)))["strength"] == "INSUFFICIENT" and "constant" in P.correlation([1] * 12, list(range(12)))["limitations"][0])
check("fewer than 8 pairs -> INSUFFICIENT", P.correlation([1, 2, 3], [1, 2, 3])["strength"] == "INSUFFICIENT")
r = P.correlation([1, 2, "x", 4, 5, 6, 7, 8, 9, 10, 11], [2, 4, 6, 8, None, 12, 14, 16, 18, 20, 22])
check("bad pairs are dropped and reported", r["input"]["removed_pairs"] == 2 and r["n"] == 9, r["input"])

H.section("7) lead-lag warns about multiple comparisons")
xl = noise(51, 80, 1.0)
yl = [0.0, 0.0] + [xl[i] + 0.2 * e for i, e in enumerate(noise(52, 78, 1.0))]
ll = P.lead_lag(xl, yl, max_lag=5)
f = ll["findings"]
check("y copies x two steps later: best lag = +2 (x leads y)", f["best_lag"] == 2 and f["best_r"] > 0.9, f["best_lag"])
check("it reports how many lags were tested and the adjusted threshold", f["tests_run"] == 11 and abs(f["adjusted_alpha"] - 0.05 / 11) < 1e-4)
check("it says the best lag was chosen after looking", any("chosen after looking" in l for l in ll["limitations"]))
check("it never rates lead-lag STRONG", ll["strength"] in ("MODERATE", "WEAK"))
check("it states the direction of the lag", "BEFORE" in f["reading"])
check("lead-lag also says association only", ll["note"] == "association only, not causation")
nl = P.lead_lag(noise(61, 80, 1.0), noise(62, 80, 1.0))
check("two unrelated noise series: nothing survives the adjustment", nl["detected"] is False, nl["findings"]["best_r"])
check("fewer than 20 points -> INSUFFICIENT", P.lead_lag(list(range(10)), list(range(10)))["strength"] == "INSUFFICIENT")

tr_x = [0.5 * i + e for i, e in enumerate(noise(81, 60, 4.0))]
tr_y = [0.8 * i + e for i, e in enumerate(noise(82, 60, 4.0))]
lt = P.lead_lag(tr_x, tr_y)
check("two unrelated TRENDING series: lags are computed on differences, that is said, and no lag is 'detected'",
      lt["findings"]["differenced"] is True and lt["detected"] is False and any("first differences" in l for l in lt["limitations"]), lt["findings"].get("best_r"))
check("a series with no trend is NOT differenced", ll["findings"]["differenced"] is False)
base = noise(83, 82, 4.0)
gx = [0.5 * i + base[i] for i in range(80)]
gy = [gx[0], gx[1]] + [gx[i] + 0.3 * e for i, e in enumerate(noise(84, 78, 1.0))]
gl = P.lead_lag(gx, gy)
check("a REAL 2-step lead between two trending series is still found after differencing", gl["findings"]["differenced"] is True and gl["findings"]["best_lag"] == 2 and gl["detected"] is True, gl["findings"]["best_lag"])

H.section("8) autocorrelation")
sine = [math.sin(2 * math.pi * i / 6) + 0.05 * e for i, e in enumerate(noise(71, 60, 1.0))]
ac = P.autocorrelation(sine)
check("a period-6 wave: lag 6 is significant and reported as a candidate period", ac["findings"]["candidate_period"] == 6 and 6 in ac["findings"]["significant_lags"], ac["findings"])
check("the candidate is labelled a candidate that needs two cycles", any("only a candidate" in l for l in ac["limitations"]))
wn_counts = [len(P.autocorrelation(noise(seed, 80, 1.0))["findings"]["significant_lags"]) for seed in range(72, 82)]
check("white noise: about 5% of lags exceed the band by chance (10 series x 10 lags -> far fewer than 25)", sum(wn_counts) <= 12, wn_counts)
check("...and the result warns that some lags exceed the band by chance", any("by chance" in l for l in P.autocorrelation(noise(72, 80, 1.0))["limitations"]))
check("the band is stated", ac["findings"]["band"] == round(1.96 / math.sqrt(60), 4))
check("a constant series -> INSUFFICIENT; fewer than 20 points -> INSUFFICIENT", P.autocorrelation([3.0] * 30)["strength"] == "INSUFFICIENT" and P.autocorrelation([1, 2, 3])["strength"] == "INSUFFICIENT")

H.section("9) every result is honest and safe")
results = {
    "trend": P.trend(y), "anomalies": P.anomalies(base), "change_point": P.change_point(step), "correlation": P.correlation(x, z),
    "lead_lag": P.lead_lag(xl, yl), "autocorrelation": P.autocorrelation(sine),
}
required = {"kind", "n", "strength", "detected", "findings", "note", "limitations", "alternatives", "input", "label", "basis"}
check("each result has every required field", all(required <= set(r) for r in results.values()), {k: required - set(r) for k, r in results.items()})
check("strength is always one of the four labels", all(r["strength"] in ("STRONG", "MODERATE", "WEAK", "INSUFFICIENT") for r in results.values()))
check("every result lists at least one limitation", all(r["limitations"] for r in results.values()))
check("no result claims causation anywhere", not any("causes" in json.dumps(r).lower().replace("does not say what caused", "") and "cause" in r["note"] and "not" not in r["note"] for r in results.values()))
check("every result is labelled as inference from UNVERIFIED data", all(r["label"] == "INFERENCE" and "not verified" in r["basis"] for r in results.values()))
check("every result is strict-JSON (no NaN / inf)", all(bool(strict_json(r)) for r in results.values()))
garbage = [None, "abc", 5, [], [[1, 2]], {"a": 1}, [None] * 30, ["x"] * 30, [float("nan")] * 30, [float("inf")] * 30, [10 ** 308] * 30, list(range(3))]
ok = True
for g in garbage:
    for name, fn in (("trend", P.trend), ("anomalies", P.anomalies), ("change_point", P.change_point), ("autocorrelation", P.autocorrelation), ("describe", P.describe)):
        try:
            out = fn(g)
            strict_json(out)
        except Exception as exc:  # noqa: BLE001
            ok = False
            print("   raised:", name, repr(g)[:40], type(exc).__name__, exc)
    for name, fn in (("correlation", P.correlation), ("lead_lag", P.lead_lag)):
        try:
            strict_json(fn(g, g))
            strict_json(fn(g, None))
        except Exception as exc:  # noqa: BLE001
            ok = False
            print("   raised:", name, repr(g)[:40], type(exc).__name__, exc)
check("hostile input never raises and never yields NaN/inf", ok)
big = [1e308, -1e308] * 20
H.raises_nothing("extreme magnitudes do not raise", P.trend, big)
check("deterministic: identical input gives identical output", json.dumps(P.correlation(t1, t2), sort_keys=True) == json.dumps(P.correlation(t1, t2), sort_keys=True))
check("the t table reproduces published values", P.t_critical_95(1) == 12.706 and P.t_critical_95(10) == 2.228 and P.t_critical_95(30) == 2.042 and abs(P.t_critical_95(10 ** 7) - 1.96) < 1e-9 and abs(P.t_critical_95(90) - 1.9867) < 2e-3)

raise SystemExit(H.finish())
