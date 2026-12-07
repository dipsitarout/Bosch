"""Statistical detectors shared by the use-case modules.

All detectors are causal: the value at index t only uses observations <= t
(baselines use observations strictly before t), so they can run online.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

MAD_K = 1.4826  # MAD -> sigma for a normal distribution


def rolling_baseline(x: np.ndarray, window: int, min_periods: int | None = None) -> dict:
    """Trailing baseline over the previous `window` points (current point excluded)."""
    s = pd.Series(x, dtype=float).shift(1)
    mp = min_periods or max(3, window // 4)
    r = s.rolling(window, min_periods=mp)
    med = r.median()
    mad = (s - med).abs().rolling(window, min_periods=mp).median()   # approx. rolling MAD
    return {"mean": r.mean().values, "std": r.std().values, "median": med.values, "mad": mad.values}


def robust_scale(mad: np.ndarray, std: np.ndarray, floor: float) -> np.ndarray:
    """MAD-based sigma; falls back to std when MAD is 0 (sparse counts), then to `floor`."""
    s = MAD_K * mad
    s = np.where((s > 0) & np.isfinite(s), s, std)
    return np.where((s > 0) & np.isfinite(s), np.maximum(s, floor), floor)


def robust_z(x, median, scale):
    return (np.asarray(x, float) - median) / scale


def ewma(x: np.ndarray, alpha: float) -> np.ndarray:
    return pd.Series(x, dtype=float).ewm(alpha=alpha, adjust=False).mean().values


def ewma_limits(center: np.ndarray, sigma: np.ndarray, alpha: float, L: float = 3.0) -> np.ndarray:
    """Asymptotic EWMA upper control limit: center + L*sigma*sqrt(alpha/(2-alpha))."""
    return center + L * sigma * np.sqrt(alpha / (2 - alpha))


def cusum(z: np.ndarray, k: float = 0.5, h: float = 5.0) -> tuple[np.ndarray, np.ndarray]:
    """One-sided upper CUSUM on standardized residuals (Page, 1954).
    Returns (statistic, change-point flag). After a signal the statistic resets."""
    S = np.zeros(len(z))
    flag = np.zeros(len(z), bool)
    s = 0.0
    for i, v in enumerate(np.nan_to_num(z)):
        s = max(0.0, s + v - k)
        if s > h:
            flag[i] = True
            S[i] = s
            s = 0.0
        else:
            S[i] = s
    return S, flag


def change_start(stat: np.ndarray, flag: np.ndarray) -> list[int]:
    """For each CUSUM signal, the estimated change onset = last index the statistic was 0."""
    out = []
    for i in np.where(flag)[0]:
        j = i
        while j > 0 and stat[j - 1] > 0:
            j -= 1
        out.append(int(j))
    return out


def breakpoint_estimate(y: np.ndarray, lo: int, hi: int, min_seg: int = 10) -> int | None:
    """Least-squares onset of a ramp: model y = a for t < k, a + b(t-k) for t >= k (hinge regression).
    Returns the k in [lo, hi) minimising SSE on y[:hi]. Robust to autocorrelation unlike CUSUM backtracking."""
    y = np.asarray(y, float)[:hi]
    t = np.arange(len(y), dtype=float)
    if hi - lo < min_seg or len(y) < 2 * min_seg:
        return None
    best, best_k = np.inf, None
    for k in range(max(lo, min_seg), hi - min_seg + 1):
        X = np.column_stack([np.ones_like(t), np.maximum(t - k, 0)])
        coef, res, *_ = np.linalg.lstsq(X, y, rcond=None)
        sse = float(np.sum((y - X @ coef) ** 2))
        if coef[1] > 0 and sse < best:
            best, best_k = sse, k
    return best_k


def persistence(flag: np.ndarray, k: int) -> np.ndarray:
    """True where `flag` has been true for the last k consecutive points."""
    c = np.zeros(len(flag), int)
    run = 0
    for i, f in enumerate(flag):
        run = run + 1 if f else 0
        c[i] = run
    return c >= k


def hysteresis(score: np.ndarray, on: float, off: float) -> np.ndarray:
    """Alarm switches ON when score >= on and only OFF when score < off (off < on)."""
    state = False
    out = np.zeros(len(score), bool)
    for i, v in enumerate(np.nan_to_num(score)):
        if not state and v >= on:
            state = True
        elif state and v < off:
            state = False
        out[i] = state
    return out


def slope(x: np.ndarray, window: int) -> tuple[np.ndarray, np.ndarray]:
    """Rolling OLS slope and its t-statistic over the trailing `window` points."""
    n = len(x)
    b = np.full(n, np.nan)
    t = np.full(n, np.nan)
    tt = np.arange(window, dtype=float)
    tc = tt - tt.mean()
    sxx = (tc ** 2).sum()
    for i in range(window - 1, n):
        y = np.asarray(x[i - window + 1: i + 1], float)
        bi = (tc * (y - y.mean())).sum() / sxx
        resid = y - (y.mean() + bi * tc)
        se = np.sqrt((resid ** 2).sum() / max(window - 2, 1) / sxx)
        b[i] = bi
        t[i] = bi / se if se > 0 else (np.inf if bi > 0 else 0.0)
    return b, t


def first_true(flag: np.ndarray, start: int = 0, end: int | None = None):
    idx = np.where(flag[start:end])[0]
    return int(idx[0] + start) if len(idx) else None


def holt_forecast(y: np.ndarray, steps: int, alpha: float = 0.3, beta: float = 0.1) -> dict:
    """Holt's linear trend method with empirical prediction intervals.

    Interval: point forecast ± z * sigma_h, sigma_h from in-sample one-step residuals
    scaled by the Holt h-step variance factor (Hyndman et al., Forecasting: P&P, 8.7).
    """
    y = np.asarray(y, float)
    if len(y) < 5:
        return {"available": False, "reason": "fewer than 5 observations"}
    level, trend = y[0], y[1] - y[0]
    resid = []
    for v in y[1:]:
        pred = level + trend
        resid.append(v - pred)
        new_level = alpha * v + (1 - alpha) * (level + trend)
        trend = beta * (new_level - level) + (1 - beta) * trend
        level = new_level
    sigma = float(np.std(resid[-60:], ddof=1)) if len(resid) > 2 else 0.0
    h = np.arange(1, steps + 1)
    point = level + h * trend
    var_factor = 1 + (h - 1) * (alpha ** 2 + alpha * beta * h + beta ** 2 * h * (2 * h - 1) / 6)
    sd = sigma * np.sqrt(var_factor)
    return {"available": True, "point": point, "lo80": point - 1.2816 * sd, "hi80": point + 1.2816 * sd,
            "lo95": point - 1.96 * sd, "hi95": point + 1.96 * sd, "sd": sd, "level": level, "trend": trend,
            "sigma": sigma}


def prob_exceed(point: np.ndarray, sd: np.ndarray, threshold: float) -> np.ndarray:
    """P(value > threshold) under the Gaussian forecast distribution."""
    from scipy.stats import norm
    sd = np.where(sd > 0, sd, 1e-9)
    return 1 - norm.cdf((threshold - point) / sd)
