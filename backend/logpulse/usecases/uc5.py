"""USE CASE 5 — Normal periodic spikes versus genuine anomalies.

Real BGL evidence (inspected): hourly event volume follows a weak working-hours cycle
(lower 01:00–04:00, higher 08:00–17:00 LLNL time, lower at weekends; ACF at 24 h ≈ 0.11).
No template recurs on a strict schedule. Therefore:
  * the main analysis runs on the REAL hourly timeline with a seasonal baseline learned on
    the discovery period (STL decomposition + hour-of-day × weekday/weekend profile);
  * a clean periodic example is offered separately and labelled SYNTHETIC.

Detectors compared (identical data):
  NAIVE       robust z of log-count vs trailing 24 h median, single point >= 3 -> alarm
  CONTEXTUAL  robust z of the SEASONAL RESIDUAL (trailing 7-day MAD) with
              persistence (2 consecutive hours) or extreme single point (z >= 6), and
              hysteresis (switch on at 3.5, off below 1.5); CUSUM marks persistent shifts.
Validation (evaluation period, not used for fitting): an alarm hour that contains no alert
record is counted as a false positive (proxy ground truth, stated as such).
"""
from __future__ import annotations

import json
from functools import lru_cache

import numpy as np
import pandas as pd
from statsmodels.tsa.seasonal import STL

from ..config import PROCESSED_DIR, REPORT_DIR
from ..store import iso
from . import detectors as D

H_US = 3_600_000_000
LOCAL_OFFSET_H = -7   # LLNL local time (PDT) for hour-of-day profiling; PST weeks shift by 1 h at most

P = dict(naive_z=3.0, on=3.5, off=1.5, extreme=6.0, persist=2, base_days=7)


def _hourly_series():
    m = pd.read_parquet(PROCESSED_DIR / "minute_counts.parquet")
    h = m.groupby(m.minute // 60)[["total", "alerts", "nonalert_err"]].sum()
    idx = np.arange(h.index.min(), h.index.max() + 1)
    return h.reindex(idx, fill_value=0)


def detect(y_log: np.ndarray, expected: np.ndarray, hod: np.ndarray, p=P) -> dict:
    """Run naive vs contextual detection on log-counts given an expected (seasonal) value."""
    n = len(y_log)
    nb = 24
    bl = D.rolling_baseline(y_log, nb)
    nz = D.robust_z(y_log, bl["median"], D.robust_scale(bl["mad"], bl["std"], 0.3))
    nz = np.where(np.isfinite(nz), nz, 0)
    naive = nz >= p["naive_z"]
    resid = y_log - expected
    rb = D.rolling_baseline(resid, p["base_days"] * 24)
    rz = D.robust_z(resid, rb["median"], D.robust_scale(rb["mad"], rb["std"], 0.3))
    rz = np.where(np.isfinite(rz), rz, 0)
    cand = rz >= p["on"]
    confirmed = D.persistence(cand, p["persist"]) | (rz >= p["extreme"])
    hyst = D.hysteresis(np.where(confirmed, rz, np.minimum(rz, p["on"] - 1e-6)), p["on"], p["off"])
    contextual = hyst & (rz >= p["off"])
    cs, cflag = D.cusum(np.clip(rz, -5, 8), 0.5, 6.0)
    ew = D.ewma(rz, 0.3)
    return {"naive_z": nz, "naive": naive, "residual": resid, "residual_z": rz, "candidate": cand,
            "confirmed": confirmed, "contextual": contextual, "cusum": cs, "change_point": cflag, "ewma_z": ew}


def build_profile(store) -> dict:
    h = _hourly_series()
    hours = h.index.values
    y = np.log1p(h.total.values.astype(float))
    disc_end_h = store.summary["discovery_end_us"] // H_US
    disc = hours < disc_end_h
    stl = STL(y[disc], period=24, robust=True).fit()
    seas, trend, resid = stl.seasonal, stl.trend, stl.resid
    strength = float(max(0.0, 1 - np.var(resid) / np.var(seas + resid)))
    local = pd.to_datetime(hours * 3600, unit="s") + pd.Timedelta(hours=LOCAL_OFFSET_H)
    hod = local.hour.values
    wkend = (local.dayofweek.values >= 5).astype(int)
    prof = pd.DataFrame({"hod": hod[disc], "wk": wkend[disc], "s": seas}).groupby(["hod", "wk"]).s.median()
    seasonal = np.array([prof.get((a, b), 0.0) for a, b in zip(hod, wkend)])
    # level: trailing 7-day median of the deseasonalised series (causal)
    level = pd.Series(y - seasonal).shift(1).rolling(24 * 7, min_periods=24).median().bfill().values
    expected = level + seasonal
    # Parameter selection on the DISCOVERY period only (stated rule, reproducible):
    # highest precision vs alert-hours among configs whose recall >= 50% of the naive detector's.
    alerts_all = h.alerts.values
    grid = []
    naive_d = detect(y, expected, hod, P)["naive"] & disc
    naive_rec = (naive_d & (alerts_all > 0)).sum() / max((disc & (alerts_all > 0)).sum(), 1)
    for on in (2.0, 2.5, 3.0, 3.5):
        for off in (1.0, 1.5):
            for per in (1, 2):
                prm = dict(P, on=on, off=off, persist=per, extreme=5.0)
                a_ = detect(y, expected, hod, prm)["contextual"] & disc
                prec = (a_ & (alerts_all > 0)).sum() / max(a_.sum(), 1)
                rec = (a_ & (alerts_all > 0)).sum() / max((disc & (alerts_all > 0)).sum(), 1)
                grid.append({"on": on, "off": off, "persist": per, "precision": float(prec), "recall": float(rec), "alarms": int(a_.sum())})
    ok = [g for g in grid if g["recall"] >= 0.5 * naive_rec] or grid
    best = max(ok, key=lambda g: (g["precision"], g["recall"]))
    P.update(on=best["on"], off=best["off"], persist=best["persist"], extreme=5.0)
    det = detect(y, expected, hod, P)
    yser = pd.Series(y)
    acf = {str(l): float(yser.autocorr(l)) for l in (24, 168)}

    alerts = h.alerts.values
    ev = ~disc
    def val(alarm):
        a = alarm & ev
        fp = a & (alerts == 0)
        days = ev.sum() / 24
        return {"alarm_hours": int(a.sum()), "alarms_per_day": float(a.sum() / days),
                "false_positive_hours": int(fp.sum()), "false_positives_per_day": float(fp.sum() / days),
                "precision_vs_alert_hours": float((a & (alerts > 0)).sum() / max(a.sum(), 1)),
                "recall_of_alert_hours": float((a & (alerts > 0)).sum() / max((ev & (alerts > 0)).sum(), 1))}
    vn, vc = val(det["naive"]), val(det["contextual"])
    explained = det["naive"] & ev & (np.abs(det["residual_z"]) < 2)
    report = {
        "data_origin": "REAL",
        "seasonality_evidence": {"stl_seasonal_strength": strength, "acf": acf,
                                 "hour_of_day_profile": [float(prof.get((hh, 0), 0)) for hh in range(24)],
                                 "weekend_profile": [float(prof.get((hh, 1), 0)) for hh in range(24)],
                                 "interpretation": ("Weak but real diurnal cycle (working-hours activity). Seasonal strength "
                                                    f"{strength:.2f} on a 0–1 scale; a strength below 0.3 means the cycle explains "
                                                    "only a minor share of variation, so the seasonal baseline removes some — not most — false alarms.")},
        "validation": {"period": "evaluation (second half of the timeline)", "naive": vn, "contextual": vc,
                       "false_positive_reduction": 1 - vc["false_positive_hours"] / max(vn["false_positive_hours"], 1),
                       "naive_alarms_explained_by_seasonality": int(explained.sum()),
                       "ground_truth_note": "Proxy: an alarm hour with no BGL alert record is counted as a false positive."},
        "parameters": dict(P),
        "parameter_selection": {"rule": "max precision vs alert-hours on the discovery period, subject to recall >= 50% of naive recall",
                                "naive_recall_discovery": float(naive_rec), "grid": grid, "selected": best},
    }
    df = pd.DataFrame({"hour": hours, "total": h.total.values, "alerts": alerts, "nonalert_err": h.nonalert_err.values,
                       "y": y, "seasonal": seasonal, "level": level, "expected": expected, "hod": hod, "weekend": wkend,
                       **{k: det[k] for k in ("naive_z", "naive", "residual_z", "candidate", "confirmed", "contextual", "cusum", "change_point", "ewma_z")}})
    # Examples on the evaluation period
    e = df[ev]
    a_cand = e[e.naive & ~e.contextual & (e.alerts == 0) & (e.seasonal > 0)]
    b_cand = e[e.contextual & (e.alerts > 0)]
    report["examples"] = {
        "A": int(a_cand.sort_values("naive_z", ascending=False).hour.iloc[0]) if len(a_cand) else None,
        "B": int(b_cand.sort_values("residual_z", ascending=False).hour.iloc[0]) if len(b_cand) else None,
    }
    df.to_parquet(PROCESSED_DIR / "uc5_hourly.parquet", index=False)
    with open(REPORT_DIR / "uc5.json", "w") as f:
        json.dump(report, f, indent=1)
    _load.cache_clear()
    return report


@lru_cache(maxsize=1)
def _load():
    rep = json.load(open(REPORT_DIR / "uc5.json"))
    P.update(rep["parameters"])
    return pd.read_parquet(PROCESSED_DIR / "uc5_hourly.parquet"), rep


def _rows(d: pd.DataFrame) -> list[dict]:
    out = []
    for r in d.itertuples():
        out.append({"t": iso(r.hour * H_US), "hour": int(r.hour), "total": int(r.total), "alerts": int(r.alerts),
                    "observed_log": round(r.y, 3), "expected_log": round(r.expected, 3),
                    "observed": int(r.total), "expected": round(float(np.expm1(r.expected)), 1),
                    "seasonal": round(r.seasonal, 3), "naive_z": round(r.naive_z, 2), "residual_z": round(r.residual_z, 2),
                    "naive_alarm": bool(r.naive), "contextual_alarm": bool(r.contextual), "change_point": bool(r.change_point),
                    "local_hour": int(r.hod), "weekend": bool(r.weekend)})
    return out


def analyze(store, example: str | None = None, center_hour: int | None = None, days: int = 3) -> dict:
    df, rep = _load()
    if example:
        center_hour = rep["examples"].get(example)
        if center_hour is None:
            raise ValueError(f"No real example {example} found in the evaluation period")
    if center_hour is None:
        raise ValueError("Provide example=A|B or center_hour")
    lo, hi = center_hour - days * 24, center_hour + days * 24
    d = df[(df.hour >= lo) & (df.hour <= hi)]
    c = df[df.hour == center_hour].iloc[0]
    verdict = verdict_for(c)
    ev = store.evidence(int(center_hour * H_US), int((center_hour + 1) * H_US), limit=60)
    ev = sorted(ev, key=lambda r: (not r["is_alert"], r["level"] == "INFO"))[:25]
    tmpl = store.query(f"""select template_id, count(*) n from read_parquet('{store.records_path}')
                           where ts_us >= ? and ts_us < ? group by 1 order by 2 desc limit 6""",
                       [int(center_hour * H_US), int((center_hour + 1) * H_US)])
    templates = [dict(store.tpl(int(r.template_id)), hour_count=int(r.n)) for r in tmpl.itertuples()]
    return {"data_origin": "REAL", "use_case": 5, "example": example, "focus": {"t": iso(center_hour * H_US), **_rows(df[df.hour == center_hour])[0]},
            "series": _rows(d), "verdict": verdict, "evidence": ev, "templates_in_focus_hour": templates,
            "validation": rep["validation"], "seasonality_evidence": rep["seasonality_evidence"],
            "parameters": rep["parameters"], "recommendation": _rec(verdict)}


def verdict_for(c) -> dict:
    exp = float(np.expm1(c.expected))
    if c.contextual:
        label, why = "GENUINE ANOMALY", (f"{int(c.total):,} events vs a seasonal expectation of {exp:,.0f} for this hour of day "
                                         f"(residual z = {c.residual_z:.1f}). The deviation is not explained by the daily cycle and it "
                                         f"{'persisted' if c.confirmed else 'was extreme'}, so the contextual detector raises a warning.")
    elif c.naive:
        label, why = "EXPECTED / NORMAL FLUCTUATION", (f"A naive detector fires (z = {c.naive_z:.1f} vs the last 24 h), but this hour "
                                                       f"normally runs {'above' if c.seasonal > 0 else 'below'} the daily average and the residual "
                                                       f"after removing the seasonal pattern is only z = {c.residual_z:.1f}. Suppressed — no critical incident.")
    else:
        label, why = "NORMAL", f"Within the seasonal envelope (residual z = {c.residual_z:.1f})."
    conf = ("Moderate: the seasonal pattern in BGL is weak (strength < 0.3), so the expectation band is wide."
            if label != "NORMAL" else "High: no detector fired.")
    return {"label": label, "explanation": why, "alerts_in_hour": int(c.alerts), "uncertainty": conf}


def _rec(v) -> dict:
    if v["label"] == "GENUINE ANOMALY":
        return {"priority": "P1", "action": "Open an anomaly warning; inspect the templates and alert records in the focus hour.",
                "reason": "Deviation beyond the seasonal expectation that persisted (hysteresis kept the alarm on)."}
    if v["label"].startswith("EXPECTED"):
        return {"priority": "P3", "action": "No incident. Keep the seasonal suppression; review only if the residual rises above 3.5 for 2 h.",
                "reason": "The spike matches the recurring time-of-day pattern."}
    return {"priority": "P3", "action": "No action.", "reason": "Normal behaviour."}


# ----------------------------------------------------------------- SYNTHETIC
def synthetic(seed: int = 7, days: int = 21, period_hours: int = 24, spike_hour: int = 2, spike_amplitude: float = 1.6,
              noise: float = 0.25, anomaly_day: int = 16, anomaly_hour: int = 14, anomaly_amplitude: float = 2.0,
              anomaly_duration: int = 3) -> dict:
    """SYNTHETIC periodic-burst scenario (e.g. a scheduled nightly job). NOT BGL data."""
    rng = np.random.default_rng(seed)
    n = days * 24
    t = np.arange(n)
    base = 5.0 + 0.4 * np.sin(2 * np.pi * (t % 24 - 9) / 24)
    periodic = np.where((t % period_hours) == spike_hour, spike_amplitude, 0.0)
    y = base + periodic + rng.normal(0, noise, n)
    s0 = anomaly_day * 24 + anomaly_hour
    truth = np.zeros(n, bool)
    if 0 <= s0 < n:
        y[s0: s0 + anomaly_duration] += anomaly_amplitude
        truth[s0: s0 + anomaly_duration] = True
    hod = t % 24
    train = t < 7 * 24
    stl = STL(y[train], period=period_hours, robust=True).fit()
    prof = pd.Series(stl.seasonal).groupby(hod[train] % period_hours).median()
    seasonal = prof.reindex(hod % period_hours).values
    level = pd.Series(y - seasonal).shift(1).rolling(24 * 3, min_periods=12).median().bfill().values
    det = detect(y, level + seasonal, hod)
    ev = ~train
    rows = [{"t": f"day {i // 24 + 1} {i % 24:02d}:00", "i": int(i), "observed": round(float(np.expm1(y[i])), 1),
             "expected": round(float(np.expm1(level[i] + seasonal[i])), 1), "naive_z": round(float(det["naive_z"][i]), 2),
             "residual_z": round(float(det["residual_z"][i]), 2), "naive_alarm": bool(det["naive"][i]),
             "contextual_alarm": bool(det["contextual"][i]), "periodic_spike": bool(periodic[i] > 0),
             "injected_anomaly": bool(truth[i])} for i in range(n)]
    def score(a):
        a = a & ev
        return {"alarm_hours": int(a.sum()), "false_positive_hours": int((a & ~truth).sum()),
                "detected_anomaly": bool((a & truth).any()), "periodic_spikes_alarmed": int((a & (periodic > 0)).sum())}
    return {"data_origin": "SYNTHETIC", "label": "SYNTHETIC PERIODIC SCENARIO — NOT OBSERVED IN BGL DATA",
            "parameters": dict(seed=seed, days=days, period_hours=period_hours, spike_hour=spike_hour, spike_amplitude=spike_amplitude,
                               noise=noise, anomaly_day=anomaly_day, anomaly_hour=anomaly_hour, anomaly_amplitude=anomaly_amplitude,
                               anomaly_duration=anomaly_duration),
            "training_days": 7, "series": rows, "naive": score(det["naive"]), "contextual": score(det["contextual"])}
