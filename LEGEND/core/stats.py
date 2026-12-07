"""Numeric primitives. Pure Python, O(n) wherever a rolling window is involved.

NaN means "not defined yet" (for example the first 13 values of a 14-bar average). Inputs must not contain NaN
except as a leading run, which every function skips.
"""
from __future__ import annotations

import math
import random
from bisect import bisect_left, bisect_right, insort
from collections import deque
from typing import Deque, List, Optional, Sequence, Tuple

NAN = float("nan")


def isnan(x: float) -> bool:
    return x != x


def first_valid(x: Sequence[float]) -> int:
    for i, v in enumerate(x):
        if v == v:
            return i
    return len(x)


# ------------------------------------------------------------------ moving averages and bands
def sma(x: Sequence[float], n: int) -> List[float]:
    L, f = len(x), first_valid(x)
    out = [NAN] * L
    if n < 1 or L - f < n:
        return out
    s = 0.0
    for i in range(f, L):
        s += x[i]
        if i - f >= n:
            s -= x[i - n]
        if i - f >= n - 1:
            out[i] = s / n
    return out


def ema(x: Sequence[float], n: int) -> List[float]:
    L, f = len(x), first_valid(x)
    out = [NAN] * L
    if n < 1 or L - f < n:
        return out
    a = 2.0 / (n + 1)
    prev = sum(x[f:f + n]) / n
    out[f + n - 1] = prev
    for i in range(f + n, L):
        prev += a * (x[i] - prev)
        out[i] = prev
    return out


def rma(x: Sequence[float], n: int) -> List[float]:
    """Wilder's smoothing."""
    L, f = len(x), first_valid(x)
    out = [NAN] * L
    if n < 1 or L - f < n:
        return out
    prev = sum(x[f:f + n]) / n
    out[f + n - 1] = prev
    for i in range(f + n, L):
        prev = (prev * (n - 1) + x[i]) / n
        out[i] = prev
    return out


def rolling_std(x: Sequence[float], n: int, ddof: int = 0) -> List[float]:
    L, f = len(x), first_valid(x)
    out = [NAN] * L
    if n < 2 or L - f < n or n - ddof <= 0:
        return out
    m = sum(x[f:]) / (L - f)                       # variance does not change when the data is shifted: centre it
    s = s2 = 0.0
    for i in range(f, L):
        v = x[i] - m
        s += v
        s2 += v * v
        if i - f >= n:
            u = x[i - n] - m
            s -= u
            s2 -= u * u
        if i - f >= n - 1:
            var = (s2 - s * s / n) / (n - ddof)
            out[i] = math.sqrt(var) if var > 0 else 0.0
    return out


def rolling_max(x: Sequence[float], n: int) -> List[float]:
    out = [NAN] * len(x)
    dq: Deque[int] = deque()
    for i, v in enumerate(x):
        while dq and x[dq[-1]] <= v:
            dq.pop()
        dq.append(i)
        if dq[0] <= i - n:
            dq.popleft()
        if i >= n - 1:
            out[i] = x[dq[0]]
    return out


def rolling_min(x: Sequence[float], n: int) -> List[float]:
    out = [NAN] * len(x)
    dq: Deque[int] = deque()
    for i, v in enumerate(x):
        while dq and x[dq[-1]] >= v:
            dq.pop()
        dq.append(i)
        if dq[0] <= i - n:
            dq.popleft()
        if i >= n - 1:
            out[i] = x[dq[0]]
    return out


def rolling_sum(x: Sequence[float], n: int) -> List[float]:
    L, f = len(x), first_valid(x)
    out = [NAN] * L
    s = 0.0
    for i in range(f, L):
        s += x[i]
        if i - f >= n:
            s -= x[i - n]
        if i - f >= n - 1:
            out[i] = s
    return out


def rolling_slope(x: Sequence[float], n: int) -> List[float]:
    """Slope of an ordinary least squares line through the last n values, per bar. O(1) per step."""
    L, f = len(x), first_valid(x)
    out = [NAN] * L
    if n < 2 or L - f < n:
        return out
    sx = sjx = 0.0
    denom = n * (n - 1) * (2 * n - 1) / 6.0 * 1.0 - (n * (n - 1) / 2.0) ** 2 / n   # n * var(index), in the local index
    sii = n * (n - 1) * (2 * n - 1) / 6.0
    si = n * (n - 1) / 2.0
    denom = n * sii - si * si
    for i in range(f, L):
        sx += x[i]
        sjx += i * x[i]
        if i - f >= n:
            sx -= x[i - n]
            sjx -= (i - n) * x[i - n]
        if i - f >= n - 1:
            base = i - n + 1
            sk = sjx - base * sx                  # sum of (j - base) * x_j
            out[i] = (n * sk - si * sx) / denom
    return out


# ------------------------------------------------------------------ returns and ranges
def log_returns(c: Sequence[float]) -> List[float]:
    out = [NAN] * len(c)
    for i in range(1, len(c)):
        if c[i] > 0 and c[i - 1] > 0:
            out[i] = math.log(c[i] / c[i - 1])
    return out


def pct_returns(c: Sequence[float]) -> List[float]:
    out = [NAN] * len(c)
    for i in range(1, len(c)):
        if c[i - 1] != 0:
            out[i] = c[i] / c[i - 1] - 1.0
    return out


def true_range(h: Sequence[float], l: Sequence[float], c: Sequence[float]) -> List[float]:
    out = [0.0] * len(c)
    if not c:
        return out
    out[0] = h[0] - l[0]
    for i in range(1, len(c)):
        pc = c[i - 1]
        out[i] = max(h[i] - l[i], abs(h[i] - pc), abs(l[i] - pc))
    return out


def atr(h, l, c, n: int = 14) -> List[float]:
    return rma(true_range(h, l, c), n)


def rsi(c: Sequence[float], n: int = 14) -> List[float]:
    L = len(c)
    out = [NAN] * L
    if L <= n:
        return out
    gain = [0.0] * L
    loss = [0.0] * L
    for i in range(1, L):
        d = c[i] - c[i - 1]
        if d > 0:
            gain[i] = d
        else:
            loss[i] = -d
    ag = sum(gain[1:n + 1]) / n
    al = sum(loss[1:n + 1]) / n
    out[n] = 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)
    for i in range(n + 1, L):
        ag = (ag * (n - 1) + gain[i]) / n
        al = (al * (n - 1) + loss[i]) / n
        out[i] = 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)
    return out


def adx(h, l, c, n: int = 14) -> Tuple[List[float], List[float], List[float]]:
    """Wilder's ADX with +DI and -DI."""
    L = len(c)
    nan = [NAN] * L
    if L < 2 * n + 1:
        return list(nan), list(nan), list(nan)
    tr = true_range(h, l, c)
    pdm = [0.0] * L
    mdm = [0.0] * L
    for i in range(1, L):
        up, dn = h[i] - h[i - 1], l[i - 1] - l[i]
        pdm[i] = up if up > dn and up > 0 else 0.0
        mdm[i] = dn if dn > up and dn > 0 else 0.0
    str_ = [NAN] * L
    spdm = [NAN] * L
    smdm = [NAN] * L
    t, p, m = sum(tr[1:n + 1]), sum(pdm[1:n + 1]), sum(mdm[1:n + 1])
    str_[n], spdm[n], smdm[n] = t, p, m
    for i in range(n + 1, L):
        t = t - t / n + tr[i]
        p = p - p / n + pdm[i]
        m = m - m / n + mdm[i]
        str_[i], spdm[i], smdm[i] = t, p, m
    pdi = [NAN] * L
    mdi = [NAN] * L
    dx = [NAN] * L
    for i in range(n, L):
        if str_[i] and str_[i] > 0:
            pdi[i] = 100.0 * spdm[i] / str_[i]
            mdi[i] = 100.0 * smdm[i] / str_[i]
            s = pdi[i] + mdi[i]
            dx[i] = 100.0 * abs(pdi[i] - mdi[i]) / s if s > 0 else 0.0
    out = [NAN] * L
    start = n
    if L - start < n:
        return out, pdi, mdi
    prev = sum(dx[start:start + n]) / n
    out[start + n - 1] = prev
    for i in range(start + n, L):
        prev = (prev * (n - 1) + dx[i]) / n
        out[i] = prev
    return out, pdi, mdi


def macd(c: Sequence[float], fast: int = 12, slow: int = 26, signal: int = 9):
    ef, es = ema(c, fast), ema(c, slow)
    line = [a - b if (a == a and b == b) else NAN for a, b in zip(ef, es)]
    sig = ema(line, signal)
    hist = [a - b if (a == a and b == b) else NAN for a, b in zip(line, sig)]
    return line, sig, hist


def bollinger(c: Sequence[float], n: int = 20, k: float = 2.0):
    mid = sma(c, n)
    sd = rolling_std(c, n)
    up = [m + k * s if m == m else NAN for m, s in zip(mid, sd)]
    lo = [m - k * s if m == m else NAN for m, s in zip(mid, sd)]
    bw = [(u - d) / m if (m == m and m != 0) else NAN for u, d, m in zip(up, lo, mid)]
    pb = [(x - d) / (u - d) if (m == m and u != d) else NAN for x, u, d, m in zip(c, up, lo, mid)]
    return mid, up, lo, bw, pb


def efficiency_ratio(c: Sequence[float], n: int = 20) -> List[float]:
    """Kaufman: net movement divided by total movement over n bars. 1 = a straight line, 0 = pure back and forth."""
    L = len(c)
    out = [NAN] * L
    step = [0.0] * L
    for i in range(1, L):
        step[i] = abs(c[i] - c[i - 1])
    tot = rolling_sum(step[1:], n)           # window of n steps ends at i when the shifted index is i-1
    for i in range(n, L):
        t = tot[i - 1]
        if t == t:
            out[i] = abs(c[i] - c[i - n]) / t if t > 0 else 0.0
    return out


# ------------------------------------------------------------------ distribution
def mean(x: Sequence[float]) -> float:
    return sum(x) / len(x) if x else NAN


def stdev(x: Sequence[float], ddof: int = 1) -> float:
    n = len(x)
    if n - ddof <= 0:
        return NAN
    m = sum(x) / n
    return math.sqrt(sum((v - m) ** 2 for v in x) / (n - ddof))


def clean(x: Sequence[float]) -> List[float]:
    return [v for v in x if v == v and not math.isinf(v)]


def quantile(sorted_x: Sequence[float], q: float) -> float:
    n = len(sorted_x)
    if n == 0:
        return NAN
    if n == 1:
        return sorted_x[0]
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, n - 1)
    return sorted_x[lo] + (sorted_x[hi] - sorted_x[lo]) * (pos - lo)


def median(x: Sequence[float]) -> float:
    return quantile(sorted(x), 0.5)


def mad(x: Sequence[float]) -> float:
    m = median(x)
    return median([abs(v - m) for v in x]) if x else NAN


def robust_z(x: Sequence[float]) -> List[float]:
    """(value - median) / (1.4826 * MAD). Does not get fooled by the outliers it is looking for."""
    c = clean(x)
    if len(c) < 8:
        return [NAN] * len(x)
    m, d = median(c), mad(c) * 1.4826
    if d == 0:
        d = stdev(c) or 1.0
    return [(v - m) / d if v == v else NAN for v in x]


def pct_rank(sorted_x: Sequence[float], v: float) -> float:
    return bisect_right(sorted_x, v) / len(sorted_x) if sorted_x else NAN


def trailing_pct_rank(x: Sequence[float], n: int, min_n: int = 20) -> List[float]:
    """Rank (0..1) of each value among the last n values, itself included. Only past data is used."""
    out = [NAN] * len(x)
    win: List[float] = []
    q: Deque[float] = deque()
    for i, v in enumerate(x):
        if v != v:
            continue
        insort(win, v)
        q.append(v)
        if len(q) > n:
            old = q.popleft()
            del win[bisect_left(win, old)]
        if len(win) >= min_n:
            out[i] = bisect_right(win, v) / len(win)
    return out


def skew(x: Sequence[float]) -> float:
    n = len(x)
    if n < 3:
        return NAN
    m = sum(x) / n
    s2 = sum((v - m) ** 2 for v in x) / n
    if s2 == 0:
        return 0.0
    return sum((v - m) ** 3 for v in x) / n / s2 ** 1.5


def kurtosis(x: Sequence[float]) -> float:
    """Excess kurtosis."""
    n = len(x)
    if n < 4:
        return NAN
    m = sum(x) / n
    s2 = sum((v - m) ** 2 for v in x) / n
    if s2 == 0:
        return 0.0
    return sum((v - m) ** 4 for v in x) / n / (s2 * s2) - 3.0


def corr(x: Sequence[float], y: Sequence[float]) -> float:
    n = min(len(x), len(y))
    if n < 3:
        return NAN
    mx, my = sum(x[:n]) / n, sum(y[:n]) / n
    sxx = sum((a - mx) ** 2 for a in x[:n])
    syy = sum((b - my) ** 2 for b in y[:n])
    sxy = sum((a - mx) * (b - my) for a, b in zip(x[:n], y[:n]))
    return sxy / math.sqrt(sxx * syy) if sxx > 0 and syy > 0 else NAN


def acf(x: Sequence[float], lag: int) -> float:
    n = len(x)
    if lag < 1 or n <= lag + 2:
        return NAN
    m = sum(x) / n
    den = sum((v - m) ** 2 for v in x)
    if den == 0:
        return NAN
    return sum((x[i] - m) * (x[i - lag] - m) for i in range(lag, n)) / den


def ols(x: Sequence[float], y: Sequence[float]):
    """Returns (slope, intercept, r2, t_stat_of_slope)."""
    n = min(len(x), len(y))
    if n < 3:
        return NAN, NAN, NAN, NAN
    mx, my = sum(x[:n]) / n, sum(y[:n]) / n
    sxx = sum((a - mx) ** 2 for a in x[:n])
    if sxx == 0:
        return NAN, NAN, NAN, NAN
    sxy = sum((a - mx) * (b - my) for a, b in zip(x[:n], y[:n]))
    slope = sxy / sxx
    icpt = my - slope * mx
    sse = sum((b - (icpt + slope * a)) ** 2 for a, b in zip(x[:n], y[:n]))
    syy = sum((b - my) ** 2 for b in y[:n])
    r2 = 1 - sse / syy if syy > 0 else NAN
    se = math.sqrt(sse / (n - 2) / sxx) if n > 2 and sse >= 0 else NAN
    return slope, icpt, r2, (slope / se if se and se == se and se > 0 else NAN)


def variance_ratio(r: Sequence[float], k: int) -> Tuple[float, float]:
    """Lo-MacKinlay variance ratio and its z statistic. VR above 1 leans to trending, below 1 to mean reversion."""
    n = len(r)
    if k < 2 or n < 4 * k:
        return NAN, NAN
    m = sum(r) / n
    var1 = sum((v - m) ** 2 for v in r) / (n - 1)
    if var1 == 0:
        return NAN, NAN
    s = [0.0] * (n + 1)
    for i, v in enumerate(r):
        s[i + 1] = s[i] + v
    rk = [s[i + k] - s[i] for i in range(n - k + 1)]
    vark = sum((v - k * m) ** 2 for v in rk) / (len(rk) - 1) / k
    vr = vark / var1
    se = math.sqrt(2.0 * (2 * k - 1) * (k - 1) / (3.0 * k * n))
    return vr, (vr - 1.0) / se if se > 0 else NAN


def hurst_rs(x: Sequence[float]) -> float:
    """Rescaled-range Hurst exponent. Around 0.5 is a random walk, above is persistent, below is mean reverting."""
    n = len(x)
    if n < 64:
        return NAN
    sizes, k = [], 8
    while k <= n // 2:
        sizes.append(k)
        k *= 2
    pts: List[Tuple[float, float]] = []
    for size in sizes:
        rs_vals = []
        for start in range(0, n - size + 1, size):
            seg = x[start:start + size]
            m = sum(seg) / size
            dev, cum, hi, lo = 0.0, 0.0, -1e300, 1e300
            for v in seg:
                cum += v - m
                hi, lo = max(hi, cum), min(lo, cum)
                dev += (v - m) ** 2
            sd = math.sqrt(dev / size)
            if sd > 0:
                rs_vals.append((hi - lo) / sd)
        if rs_vals:
            pts.append((math.log(size), math.log(sum(rs_vals) / len(rs_vals))))
    if len(pts) < 3:
        return NAN
    slope, _, _, _ = ols([p[0] for p in pts], [p[1] for p in pts])
    return slope


def ar1_halflife(x: Sequence[float]) -> Tuple[float, float]:
    """phi of x_t on x_{t-1} and the half-life of a deviation (in bars) if 0 < phi < 1."""
    if len(x) < 30:
        return NAN, NAN
    slope, _, _, _ = ols(x[:-1], x[1:])
    if slope != slope:
        return NAN, NAN
    return slope, (-math.log(2) / math.log(slope) if 0 < slope < 1 else NAN)


def chi2_sf_1df(x: float) -> float:
    return math.erfc(math.sqrt(max(x, 0.0) / 2.0))


def norm_sf(z: float) -> float:
    return 0.5 * math.erfc(z / math.sqrt(2.0))


def rng(seed: int) -> random.Random:
    return random.Random(seed)


def bootstrap_indices(r: random.Random, n: int, size: int, block: int = 1) -> List[int]:
    out: List[int] = []
    if block <= 1:
        return [r.randrange(n) for _ in range(size)]
    while len(out) < size:
        s = r.randrange(n)
        out.extend((s + j) % n for j in range(block))
    return out[:size]
