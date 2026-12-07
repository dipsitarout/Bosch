"""SYNTHETIC simulators for Use Cases 2 and 4.

BGL was inspected first (see `inspection()`): it records no CPU/memory utilisation and
no service response latency. Everything generated here is therefore labelled SYNTHETIC,
is produced on demand from user parameters and a seed (reproducible), and is never
stored alongside or mixed with the real BGL benchmark.
"""
from __future__ import annotations

import numpy as np

from . import detectors as D

RISK_LEVELS = [(0.8, "CRITICAL"), (0.5, "HIGH"), (0.2, "MEDIUM"), (0.0, "LOW")]


def risk_label(p: float) -> str:
    for thr, lab in RISK_LEVELS:
        if p >= thr:
            return lab
    return "LOW"


def inspection(store) -> dict:
    """Evidence that BGL does not contain resource or latency measurements."""
    t = store.templates
    res_pat = r"(?i)cpu|memory|util|percent|%|load|usage|heap|swap"
    lat_pat = r"(?i)latency|response|microsecond|millisecond|seconds|timeout|delay"
    def rows(pat):
        m = t[t.template.str.contains(pat, regex=True)].sort_values("count", ascending=False).head(12)
        return [{"event_id": r["event_id"], "template": r["template"], "count": int(r["count"])} for _, r in m.iterrows()]
    return {
        "resource": {"matching_templates": rows(res_pat),
                     "conclusion": "No CPU or memory utilisation values are recorded in BGL. Matches are program-image errors, "
                                   "'cpu N' identifiers in kernel messages and memory-controller diagnostic register dumps — not consumption metrics."},
        "latency": {"matching_templates": rows(lat_pat),
                    "conclusion": "No service response-time measurement exists in BGL. The only timing values (E412/E413) are kernel "
                                  "interrupt-handler statistics: non-zero in 0.03% of their records and emitted as system-wide dumps on 3 days. "
                                  "They are not request latency."},
    }


# ===================================================================== UC2
def simulate_resources(seed: int = 42, duration_min: int = 480, initial_cpu: float = 35.0, initial_mem: float = 45.0,
                       growth_rate: float = 15.0, growth_start_min: int = 120, spike_intensity: float = 15.0,
                       spike_rate_per_hour: float = 2.0, noise: float = 2.0, degradation_threshold: float = 90.0,
                       baseline_min: int = 60, horizon_min: int = 30) -> dict:
    """Memory grows by `growth_rate` %-points/hour after `growth_start_min` (leak-like);
    CPU grows at 60% of that rate. Resource pressure = 0.4·CPU + 0.6·memory.
    The simulated degradation point is where the noise-free pressure crosses the threshold."""
    rng = np.random.default_rng(seed)
    n = duration_min
    t = np.arange(n)
    ramp = np.clip(t - growth_start_min, 0, None) / 60.0
    cpu_true = initial_cpu + 0.6 * growth_rate * ramp
    mem_true = initial_mem + growth_rate * ramp
    spikes = np.zeros(n)
    k = rng.poisson(spike_rate_per_hour * n / 60)
    for s in rng.integers(0, n, k):
        d = int(rng.integers(1, 4))
        spikes[s: s + d] += spike_intensity * rng.uniform(0.6, 1.0)
    cpu = np.clip(cpu_true + spikes + rng.normal(0, noise, n), 0, 100)
    mem = np.clip(mem_true + 0.3 * spikes + rng.normal(0, noise * 0.5, n), 0, 100)
    press = 0.4 * cpu + 0.6 * mem
    press_true = 0.4 * cpu_true + 0.6 * mem_true
    cross = np.where(press_true >= degradation_threshold)[0]
    degr = int(cross[0]) if len(cross) else None

    # ---- online detection (each step uses data <= t)
    b = slice(0, baseline_min)
    med, mad = np.median(press[b]), np.median(np.abs(press[b] - np.median(press[b])))
    scale = max(D.MAD_K * mad, 0.5)
    ew = D.ewma(press, 0.2)
    z = (ew - med) / scale
    zraw = (press - med) / scale
    sl, tstat = D.slope(ew, 30)
    trend = (sl > 0) & (tstat > 4)
    cs, cflag = D.cusum(np.clip(z, -5, 10), 1.0, 8.0)       # on the smoothed series: spikes alone do not trigger
    cflag[:baseline_min] = False
    sustained = D.persistence(z > 3, 10)
    p_exc = np.zeros(n)
    eta = np.full(n, np.nan)
    for i in range(baseline_min, n):
        f = D.holt_forecast(ew[max(0, i - 60): i + 1], horizon_min, 0.3, 0.1)
        if f["available"]:
            p_exc[i] = float(D.prob_exceed(f["point"], f["sd"], degradation_threshold).max())
            hit = np.where(f["point"] >= degradation_threshold)[0]
            eta[i] = hit[0] + 1 if len(hit) else np.nan
    warning = (trend & sustained) | (p_exc >= 0.5)
    warning[:baseline_min] = False
    det = D.first_true(warning)
    # onset estimate: hinge-regression breakpoint on the raw pressure, using only data up to the warning
    cp_first = D.breakpoint_estimate(press, baseline_min // 2, det + 1) if det is not None else None
    fan = None
    if det is not None:
        f = D.holt_forecast(ew[max(0, det - 60): det + 1], 120, 0.3, 0.1)
        fan = [{"minute": det + h + 1, "point": round(float(f["point"][h]), 2), "lo80": round(float(f["lo80"][h]), 2),
                "hi80": round(float(f["hi80"][h]), 2), "lo95": round(float(f["lo95"][h]), 2), "hi95": round(float(f["hi95"][h]), 2)}
               for h in range(min(120, n - det - 1))]
    series = [{"minute": int(i), "cpu": round(float(cpu[i]), 2), "memory": round(float(mem[i]), 2),
               "pressure": round(float(press[i]), 2), "pressure_ewma": round(float(ew[i]), 2),
               "baseline": round(float(med), 2), "z": round(float(z[i]), 2), "slope_per_h": round(float(sl[i] * 60), 2) if np.isfinite(sl[i]) else None,
               "cusum": round(float(cs[i]), 2), "trend": bool(trend[i]), "sustained": bool(sustained[i]),
               "change_point": bool(cflag[i]), "p_exceed": round(float(p_exc[i]), 3), "risk": risk_label(p_exc[i]),
               "minutes_to_threshold": None if not np.isfinite(eta[i]) else int(eta[i]), "warning": bool(warning[i])}
              for i in range(n)]
    lead = (degr - det) if (det is not None and degr is not None) else None
    at = series[det] if det is not None else None
    return {
        "data_origin": "SYNTHETIC", "label": "SYNTHETIC RESOURCE SCENARIO — NOT OBSERVED IN BGL DATA", "use_case": 2,
        "parameters": dict(seed=seed, duration_min=duration_min, initial_cpu=initial_cpu, initial_mem=initial_mem,
                           growth_rate=growth_rate, growth_start_min=growth_start_min, spike_intensity=spike_intensity,
                           spike_rate_per_hour=spike_rate_per_hour, noise=noise, degradation_threshold=degradation_threshold,
                           baseline_min=baseline_min, horizon_min=horizon_min),
        "model": {"pressure": "0.4·CPU + 0.6·memory", "growth": "memory +growth_rate %-pts/h, CPU +0.6·growth_rate %-pts/h after growth start",
                  "detectors": ["baseline median/MAD over the first baseline_min minutes", "EWMA (α=0.2) robust z", "rolling 30-min OLS slope t-stat > 4 (trend)",
                                "upper CUSUM k=1.0 h=8 on EWMA z (change-point signal)", "hinge (segmented) regression on raw pressure up to the warning (change-point onset estimate)", "persistence: z>3 for 10 min (sustained)",
                                f"Holt linear forecast, {horizon_min}-min horizon, Gaussian 80/95% intervals"],
                  "warning_rule": "trend AND sustained, OR P(pressure > threshold within horizon) >= 0.5"},
        "series": series, "forecast_fan": fan,
        "events": {"growth_start_min": growth_start_min, "change_point_estimate_min": cp_first, "detection_min": det,
                   "degradation_min": degr, "lead_minutes": lead},
        "at_detection": at,
        "explanation": _uc2_explain(det, degr, lead, at, cp_first, growth_start_min, degradation_threshold, horizon_min),
        "recommendation": _uc2_rec(at, lead),
        "uncertainty": ("Prediction intervals come from Holt's method with residual variance from the last hour; they widen with the horizon. "
                        "P(exceed) assumes Gaussian forecast errors. Spikes inflate the residual variance and therefore the interval width. "
                        "These numbers describe the SYNTHETIC scenario only and say nothing about real BGL performance."),
    }


def _uc2_explain(det, degr, lead, at, cp, gs, thr, hz):
    if det is None:
        return "No warning: resource pressure never showed a sustained trend nor a credible forecast to cross the threshold."
    s = (f"Growth began at minute {gs}; the segmented-regression change-point estimate places the shift at minute {cp}. "
         f"At minute {det} pressure (EWMA {at['pressure_ewma']}%) was {at['z']}σ above its baseline {at['baseline']}% with a rising slope "
         f"({at['slope_per_h']} %-pts/h), and the forecast gave P(cross {thr}% within {hz} min) = {at['p_exceed']:.0%}.")
    if degr is not None and lead is not None:
        s += (f" The simulated degradation point is minute {degr}: the warning came {lead} min earlier." if lead > 0
              else f" The warning came {-lead} min AFTER the simulated degradation point.")
    return s


def _uc2_rec(at, lead):
    if at is None:
        return {"priority": "P3", "action": "No action required.", "reason": "No abnormal resource trend detected."}
    return {"priority": "P1" if at["risk"] in ("HIGH", "CRITICAL") else "P2",
            "action": "Identify the process with growing memory/CPU (leak suspicion); schedule a controlled restart or scale-out before the "
                      "forecast crossing time; throttle new work on the affected host.",
            "reason": f"Sustained upward trend with {at['risk']} risk of reaching the degradation threshold.",
            "label": "SIMULATED — recommendation for the synthetic scenario"}


# ===================================================================== UC4
STATES = ["NORMAL", "LATENCY INCREASE", "WARNING", "HIGH RISK", "SIMULATED DEGRADATION"]


def simulate_latency(seed: int = 11, duration_min: int = 240, base_p50_ms: float = 120.0, requests_per_min: int = 400,
                     degradation_start_min: int = 120, growth_pct_per_min: float = 1.5, tail_widening: float = 0.004,
                     base_error_rate: float = 0.005, noise: float = 0.05, outage_p99_ms: float = 1500.0,
                     baseline_min: int = 60, horizon_min: int = 15) -> dict:
    rng = np.random.default_rng(seed)
    n = duration_min
    t = np.arange(n)
    after = np.clip(t - degradation_start_min, 0, None)
    med = base_p50_ms * (1 + growth_pct_per_min / 100) ** after * np.exp(rng.normal(0, noise, n))
    sig = 0.35 + tail_widening * after
    p50, p95, p99, err = (np.zeros(n) for _ in range(4))
    for i in range(n):
        s = rng.lognormal(np.log(med[i]), sig[i], requests_per_min)
        p50[i], p95[i], p99[i] = np.percentile(s, [50, 95, 99])
        rate = base_error_rate + 0.25 / (1 + np.exp(-(np.log(p99[i]) - np.log(outage_p99_ms)) * 4))
        err[i] = rng.binomial(requests_per_min, min(rate, 1)) / requests_per_min
    true_p99 = base_p50_ms * (1 + growth_pct_per_min / 100) ** after * np.exp(2.326 * sig)
    cross = np.where(true_p99 >= outage_p99_ms)[0]
    degr = int(cross[0]) if len(cross) else None

    lp = np.log(p95)
    b = slice(0, baseline_min)
    bmed = np.median(lp[b]); bscale = max(D.MAD_K * np.median(np.abs(lp[b] - bmed)), 0.02)
    ew = D.ewma(lp, 0.25)
    z = (ew - bmed) / bscale
    zraw = (lp - bmed) / bscale
    roc = np.r_[0, np.diff(ew)]
    acc = D.ewma(np.r_[0, np.diff(roc)], 0.2)
    cs, cflag = D.cusum(np.clip(zraw, -5, 10), 0.5, 8.0)
    cflag[:baseline_min] = False
    corr = np.full(n, np.nan)
    for i in range(30, n):
        a_, e_ = p95[i - 30: i + 1], err[i - 30: i + 1]
        if a_.std() > 0 and e_.std() > 0:
            corr[i] = np.corrcoef(a_, e_)[0, 1]
    lp99 = np.log(p99)
    p_exc = np.zeros(n)
    for i in range(baseline_min, n):
        f = D.holt_forecast(D.ewma(lp99[max(0, i - 45): i + 1], 0.3), horizon_min, 0.3, 0.1)
        if f["available"]:
            p_exc[i] = float(D.prob_exceed(f["point"], f["sd"], np.log(outage_p99_ms)).max())
    increase = D.persistence(z > 1.5, 5) | (cflag & (z > 1))
    warning = D.persistence(z > 3, 5)
    high = (p_exc >= 0.5) & warning
    degraded = D.persistence(p99 >= outage_p99_ms, 3)
    state = np.zeros(n, int)
    for i in range(baseline_min, n):
        state[i] = 4 if degraded[i] else 3 if high[i] else 2 if warning[i] else 1 if increase[i] else 0
    first = {s: D.first_true(state == k) for k, s in enumerate(STATES) if k > 0}
    series = [{"minute": int(i), "p50": round(float(p50[i]), 1), "p95": round(float(p95[i]), 1), "p99": round(float(p99[i]), 1),
               "error_rate": round(float(err[i]), 4), "baseline_p95": round(float(np.exp(bmed)), 1),
               "z": round(float(z[i]), 2), "cusum": round(float(cs[i]), 2), "acceleration": round(float(acc[i]), 5),
               "latency_error_corr": None if not np.isfinite(corr[i]) else round(float(corr[i]), 3),
               "p_exceed": round(float(p_exc[i]), 3), "state": STATES[state[i]]} for i in range(n)]
    det = first.get("WARNING")
    lead = (degr - det) if (det is not None and degr is not None) else None
    return {
        "data_origin": "SYNTHETIC", "label": "SYNTHETIC LATENCY SCENARIO — NOT OBSERVED IN BGL DATA", "use_case": 4,
        "parameters": dict(seed=seed, duration_min=duration_min, base_p50_ms=base_p50_ms, requests_per_min=requests_per_min,
                           degradation_start_min=degradation_start_min, growth_pct_per_min=growth_pct_per_min,
                           tail_widening=tail_widening, base_error_rate=base_error_rate, noise=noise,
                           outage_p99_ms=outage_p99_ms, baseline_min=baseline_min, horizon_min=horizon_min),
        "model": {"latency": "per-minute lognormal request latencies; median grows geometrically and the tail widens after degradation start",
                  "errors": "error probability rises logistically as p99 approaches the outage threshold",
                  "detectors": ["rolling baseline: median/MAD of log p95 over the first baseline_min minutes", "EWMA (α=0.25) robust z",
                                "upper CUSUM k=0.5 h=8 (change point)", "acceleration = EWMA of 2nd difference of smoothed log p95",
                                "30-min rolling Pearson correlation latency ↔ error rate", f"Holt forecast of log p99, {horizon_min}-min horizon"],
                  "states": {"LATENCY INCREASE": "EWMA robust z > 1.5 for 5 consecutive minutes, or a CUSUM change point with z > 1",
                             "WARNING": "EWMA robust z > 3 for 5 consecutive minutes",
                             "HIGH RISK": "WARNING and P(p99 > outage threshold within horizon) >= 0.5",
                             "SIMULATED DEGRADATION": "observed p99 >= outage threshold for 3 consecutive minutes"}},
        "series": series, "first_entry": first,
        "events": {"degradation_start_min": degradation_start_min, "simulated_degradation_min": degr, "warning_min": det, "lead_minutes": lead},
        "explanation": _uc4_explain(first, degr, lead, series, outage_p99_ms),
        "recommendation": {"priority": "P1" if lead and lead > 0 else "P2",
                           "action": "Shed or rate-limit non-critical traffic, scale the service tier, and check the dependency whose error rate "
                                     "co-moves with latency before p99 crosses the outage threshold.",
                           "reason": "Latency rose beyond its robust baseline with confirmed persistence and a forecast crossing.",
                           "label": "SIMULATED — recommendation for the synthetic scenario"},
        "uncertainty": ("Percentiles are estimated from a finite sample of requests per minute, so p99 is noisy at low request rates. "
                        "Forecast probabilities assume Gaussian errors on log-latency. All values are SYNTHETIC; none come from BGL."),
    }


def _uc4_explain(first, degr, lead, series, thr):
    parts = []
    for s in STATES[1:]:
        m = first.get(s)
        if m is not None:
            parts.append(f"{s} at minute {m} (p95 {series[m]['p95']} ms, p99 {series[m]['p99']} ms)")
    s = "Progression: NORMAL → " + " → ".join(parts) + "." if parts else "Latency stayed NORMAL."
    if lead is not None:
        s += (f" The WARNING state was reached {lead} min before the simulated degradation point (p99 ≥ {thr:.0f} ms)."
              if lead > 0 else f" The WARNING came {-lead} min after the simulated degradation point.")
    return s
