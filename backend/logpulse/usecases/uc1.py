"""USE CASE 1 — Increasing errors before failure (REAL BGL data).

Input      : a time range (or a BGL incident), a resolution and detector parameters.
Baseline   : trailing window (default 24 h) of the same series: rolling mean/std and
             median/MAD; plus the discovery-period distribution as historical reference.
Detectors  : robust z-score (MAD)          -> sudden increase
             EWMA + control limit           -> sustained increase (persistence k)
             upper CUSUM on robust z        -> change point (Page 1954)
             EWMA first/second difference   -> rate of change / acceleration
             robust z of non-alert errors   -> precursor error activity
             (Isolation Forest/PCA window anomaly score from the DETECT stage is shown alongside)
Prediction : calibrated Gradient Boosting P(alert activity within 60 min), see precompute.py
Wording    : BGL labels alert records; it does not record outages, so nothing here claims one.
"""
from __future__ import annotations

import json
from functools import lru_cache

import numpy as np
import pandas as pd

from ..agent.knowledge import lookup
from ..analytics.windows import W_US
from ..config import CONFIG, PROCESSED_DIR, REPORT_DIR
from ..store import iso
from . import detectors as D

MIN_US = 60_000_000
RESOLUTIONS = [1, 5, 15, 30, 60]


@lru_cache(maxsize=1)
def _minute():
    m = pd.read_parquet(PROCESSED_DIR / "minute_counts.parquet")
    c = pd.read_parquet(PROCESSED_DIR / "minute_cats.parquet")
    f = pd.read_parquet(PROCESSED_DIR / "uc1_forecast.parquet")
    rep = json.load(open(REPORT_DIR / "uc1_forecast.json"))
    return m, c, f, rep


def clear_cache():
    _minute.cache_clear()


def _bucketize(start_us: int, end_us: int, res: int, pad_buckets: int):
    m, c, _, _ = _minute()
    r_us = res * MIN_US
    b0 = start_us // r_us - pad_buckets
    b1 = end_us // r_us
    idx = np.arange(b0, b1 + 1)
    mm = m[(m.minute >= b0 * res) & (m.minute < (b1 + 1) * res)].copy()
    mm["b"] = mm.minute // res
    agg = mm.groupby("b")[["total", "alerts", "nonalert_err"]].sum().reindex(idx, fill_value=0)
    cc = c[(c.minute >= b0 * res) & (c.minute < (b1 + 1) * res)].copy()
    cc["b"] = cc.minute // res
    return idx, agg, cc, r_us


def _window_value(store, col_series: np.ndarray, end_us: np.ndarray) -> np.ndarray:
    """Value of the last 5-min window fully completed at each bucket end (no look-ahead)."""
    w = (end_us - store.wd.t0_us) // W_US - 1
    ok = (w >= 0) & (w < len(col_series))
    out = np.full(len(end_us), np.nan)
    out[ok] = col_series[w[ok]]
    return out


def analyze(store, start_us: int, end_us: int, resolution: int = 5, baseline_hours: float = 24,
            z_threshold: float = 3.5, ewma_alpha: float = 0.3, persistence_k: int = 3,
            cusum_k: float = 0.5, cusum_h: float = 5.0, incident_id: str | None = None) -> dict:
    if resolution not in RESOLUTIONS:
        raise ValueError(f"resolution must be one of {RESOLUTIONS}")
    m, c, fc, frep = _minute()
    ref = None
    if incident_id:
        inc = store.incidents.loc[incident_id]
        ref = {"id": incident_id, "onset_us": int(inc.start_us), "end_us": int(inc.end_us),
               "major": bool(inc.major), "category": inc.category, "n_records": int(inc.n_records)}
    span_buckets = max(1, (end_us - start_us) // (resolution * MIN_US))
    if span_buckets > 3000:
        raise ValueError("Range too long for this resolution (max 3000 buckets); choose a coarser resolution.")
    nb = int(baseline_hours * 60 / resolution)
    idx, agg, cc, r_us = _bucketize(start_us, end_us, resolution, nb)
    total = agg.total.values.astype(float)
    alerts = agg.alerts.values.astype(float)
    nerr = agg.nonalert_err.values.astype(float)
    ratio = np.where(total > 0, alerts / np.maximum(total, 1), 0.0)
    y = np.log1p(alerts)

    # --- baseline & detectors (all trailing / causal)
    bl = D.rolling_baseline(y, nb)
    scale = D.robust_scale(bl["mad"], bl["std"], floor=0.5)      # floor: half an e-fold on log1p counts
    z = D.robust_z(y, bl["median"], scale)
    z = np.where(np.isfinite(z), z, 0.0)
    ew = D.ewma(y, ewma_alpha)
    ucl = D.ewma_limits(np.nan_to_num(bl["median"]), scale, ewma_alpha, L=3.0)
    roc = np.r_[0, np.diff(ew)]
    acc = np.r_[0, np.diff(roc)]
    cs, cflag = D.cusum(np.clip(z, -5, 10), cusum_k, cusum_h)
    blm = D.rolling_baseline(np.log1p(nerr), nb)
    zerr = D.robust_z(np.log1p(nerr), blm["median"], D.robust_scale(blm["mad"], blm["std"], 0.5))
    zerr = np.where(np.isfinite(zerr), zerr, 0.0)

    sudden = z >= z_threshold
    above = (ew > ucl) & (y > np.nan_to_num(bl["median"]))   # smoothed level AND current bucket above baseline
    sustained = D.persistence(above, persistence_k)
    accel = above & (roc > 0) & (acc > 0)
    err_up = zerr >= z_threshold
    votes = sudden.astype(int) + sustained + cflag + accel + err_up
    significant = (votes >= 2) | sustained

    end_of_bucket = (idx + 1) * r_us
    prob = _window_value(store, fc.p_alert_60m.values, end_of_bucket)
    prob_oos = _window_value(store, fc.out_of_sample.values.astype(float), end_of_bucket)
    anom = _window_value(store, store.windows.anom_full.values, end_of_bucket)

    vis = idx >= start_us // r_us          # buckets inside the requested range (rest is baseline pad)
    first_vis = int(np.argmax(vis))
    search_from = first_vis
    peak_i = _peak(alerts, first_vis)
    if ref:
        # Signals that belong to an EARLIER incident are not warnings for this one.
        prev = store.incidents[store.incidents.end_us < ref["onset_us"]]
        if len(prev):
            pe = int(prev.end_us.max())
            ref["previous_incident_end"] = iso(pe)
            search_from = max(first_vis, int(pe // r_us - idx[0]) + 1)
    ew_i = D.first_true(significant, search_from, peak_i + 1 if ref else None)
    ew_i_any = ew_i

    series = []
    for i in range(first_vis, len(idx)):
        series.append({
            "t": iso(idx[i] * r_us), "t_us": int(idx[i] * r_us), "total": int(total[i]), "alerts": int(alerts[i]),
            "nonalert_errors": int(nerr[i]), "alert_ratio": round(float(ratio[i]), 5),
            "baseline_mean": _f(np.expm1(bl["mean"][i])), "baseline_std_log": _f(bl["std"][i]),
            "baseline_median": _f(np.expm1(bl["median"][i])), "mad_log": _f(bl["mad"][i]),
            "robust_z": round(float(z[i]), 3), "ewma": _f(np.expm1(ew[i])), "ewma_ucl": _f(np.expm1(ucl[i])),
            "rate_of_change": round(float(roc[i]), 4), "acceleration": round(float(acc[i]), 4),
            "cusum": round(float(cs[i]), 3), "nonalert_error_z": round(float(zerr[i]), 3),
            "flags": {"sudden": bool(sudden[i]), "sustained": bool(sustained[i]), "change_point": bool(cflag[i]),
                      "acceleration": bool(accel[i]), "error_precursor": bool(err_up[i])},
            "votes": int(votes[i]), "significant": bool(significant[i]),
            "anomaly_score": _f(anom[i]), "p_alert_60m": _f(prob[i]), "p_out_of_sample": bool(prob_oos[i] == 1),
        })

    # --- categories in range
    ccv = cc[cc.b >= idx[first_vis]]
    cat_tot = ccv.groupby("category").n.sum().sort_values(ascending=False)
    cat_buckets = ccv.groupby("category").b.nunique()
    categories = [{"category": k, "records": int(v), "buckets": int(cat_buckets[k]), **_kb(k)} for k, v in cat_tot.items()]
    repeated = [x for x in categories if x["buckets"] >= 3]

    # --- historical reference (discovery period) at this resolution
    disc_end_min = store.summary["discovery_end_us"] // MIN_US
    dm = m[m.minute < disc_end_min]
    hist = dm.groupby(dm.minute // resolution).alerts.sum()
    n_disc_buckets = int(disc_end_min // resolution - m.minute.min() // resolution + 1)
    hist_full = np.r_[hist.values, np.zeros(max(0, n_disc_buckets - len(hist)))]
    historical = {"buckets": n_disc_buckets, "share_with_alerts": float((hist_full > 0).mean()),
                  "p50": float(np.percentile(hist_full, 50)), "p95": float(np.percentile(hist_full, 95)),
                  "p99": float(np.percentile(hist_full, 99)),
                  "mean_alert_ratio": float(dm.alerts.sum() / max(dm.total.sum(), 1))}

    # --- detections list
    detections = []
    for i in range(first_vis, len(idx)):
        if significant[i]:
            kinds = [k for k, f in (("sudden increase", sudden[i]), ("sustained increase", sustained[i]),
                                    ("change point", cflag[i]), ("acceleration", accel[i]),
                                    ("non-alert error rise", err_up[i])) if f]
            detections.append({"t": iso(idx[i] * r_us), "t_us": int(idx[i] * r_us), "kinds": kinds,
                               "observed_alerts": int(alerts[i]), "expected_alerts": _f(np.expm1(bl["median"][i])),
                               "robust_z": round(float(z[i]), 2), "votes": int(votes[i])})

    # --- earliest warning, contributing patterns, evidence
    earliest = None
    patterns, evidence = [], []
    if ew_i_any is not None:
        t_w = int(idx[ew_i_any] * r_us)
        earliest = {"t": iso(t_w), "t_us": t_w, "bucket_index": ew_i_any - first_vis,
                    "detectors": [k for k, f in series[ew_i_any - first_vis]["flags"].items() if f],
                    "observed_alerts": int(alerts[ew_i_any]), "expected_alerts": _f(np.expm1(bl["median"][ew_i_any])),
                    "robust_z": round(float(z[ew_i_any]), 2), "before_reference": ew_i is not None and ref is not None}
        if ref:
            earliest["lead_minutes_to_onset"] = round((ref["onset_us"] - t_w) / 60e6, 1)
            earliest["lead_minutes_to_peak"] = round((int(idx[peak_i] * r_us) - t_w) / 60e6, 1)
            earliest["before_reference"] = t_w < ref["onset_us"]
        f_end = min(int(end_us), t_w + max(r_us, 6 * r_us))
        patterns = contributing_patterns(store, t_w, f_end, int(baseline_hours * 3600e6))
        evidence = store.evidence(t_w, t_w + r_us, alerts_only=False, limit=40)
        evidence = sorted(evidence, key=lambda r: (not r["is_alert"], r["level"] == "INFO"))[:25]

    # --- forecast & confidence
    last = series[-1] if series else {}
    cur_p = last.get("p_alert_60m")
    calib = frep["calibration"]
    band = next((b for b in calib if cur_p is not None and b["lo"] <= cur_p <= b["hi"] + 1e-9), None)
    sel = frep["systems"][frep["selected_model"]]
    per = frep["systems"]["Persistence (alert in last 60 min)"]
    confidence = {
        "forecast": {"current_probability": cur_p, "calibration_band": band,
                     "statement": (f"In the evaluation period, windows given {band['lo']:.0%}–{band['hi']:.0%} had alert activity "
                                   f"in the next 60 min {band['observed_rate']:.0%} of the time (n={band['n']:,})." if band else
                                   "No forecast available for this time."),
                     "selected_model": frep["selected_model"], "model_pr_auc": sel["pr_auc"], "model_roc_auc": sel["roc_auc"],
                     "persistence_pr_auc": per["pr_auc"], "prevalence": sel["prevalence"],
                     "out_of_sample": bool(last.get("p_out_of_sample"))},
        "detection": {"baseline_buckets": nb, "detectors_agreeing_at_earliest_warning": int(votes[ew_i_any]) if ew_i_any is not None else 0,
                      "statement": _det_conf(votes, ew_i_any, nb, bl, first_vis)},
        "limitations": [
            "BGL marks alert records; it does not record whether an outage occurred.",
            "BGL is sparse (≈77% of 5-min windows have no records); a zero-count baseline makes any burst look extreme, so z is computed on log-counts with a scale floor.",
            "Robust z and CUSUM assume the trailing baseline is representative; after a long quiet period the baseline is near zero.",
        ],
    }
    recs = recommendations(categories, repeated, earliest, sustained[first_vis:].any(), err_up[first_vis:].any(), patterns)

    explanation = _explain(earliest, categories, repeated, patterns, ref, historical, resolution)
    vis_total, vis_alerts = int(total[first_vis:].sum()), int(alerts[first_vis:].sum())
    return {
        "data_origin": "REAL", "use_case": 1, "resolution_minutes": resolution,
        "range": {"start": iso(start_us), "end": iso(end_us)}, "reference_incident": ref and {**ref, "onset": iso(ref["onset_us"]), "end": iso(ref["end_us"])},
        "parameters": {"baseline_hours": baseline_hours, "z_threshold": z_threshold, "ewma_alpha": ewma_alpha,
                       "persistence_k": persistence_k, "cusum_k": cusum_k, "cusum_h": cusum_h},
        "kpis": {"total_records": vis_total, "alert_records": vis_alerts, "non_alert_records": vis_total - vis_alerts,
                 "alert_rate": vis_alerts / vis_total if vis_total else None,
                 "historical_alert_rate": historical["mean_alert_ratio"],
                 "baseline_alerts_per_bucket": _f(np.expm1(bl["median"][len(idx) - 1])),
                 "current_alerts_per_bucket": int(alerts[-1]), "peak_alerts_per_bucket": int(alerts[peak_i]),
                 "peak_t": iso(idx[peak_i] * r_us), "current_anomaly_score": last.get("anomaly_score"),
                 "current_p_alert_60m": cur_p},
        "historical_baseline": historical,
        "series": series, "detections": detections, "earliest_warning": earliest,
        "categories": categories, "repeated_categories": repeated,
        "contributing_patterns": patterns, "evidence": evidence,
        "forecast_model": {"target": frep["target"], "protocol": frep["protocol"], "systems": frep["systems"], "selected_model": frep["selected_model"],
                           "calibration": calib, "model_version": frep["model_version"]},
        "confidence": confidence, "recommendations": recs, "explanation": explanation,
    }


def contributing_patterns(store, f0: int, f1: int, base_len: int, k: int = 10) -> list[dict]:
    q = f"""select template_id, sum(case when ts_us >= ? then 1 else 0 end) focus,
                   sum(case when ts_us < ? then 1 else 0 end) base,
                   sum(case when ts_us >= ? and is_alert then 1 else 0 end) focus_alerts
            from read_parquet('{store.records_path}') where ts_us >= ? and ts_us < ? group by 1"""
    df = store.query(q, [f0, f0, f0, f0 - base_len, f1])
    fd, bd = max(f1 - f0, 1) / 3600e6, base_len / 3600e6
    df["focus_rate_h"] = df.focus / fd
    df["base_rate_h"] = df.base / bd
    df["excess"] = df.focus - df.base_rate_h * fd
    df["lift"] = (df.focus_rate_h + 0.5) / (df.base_rate_h + 0.5)
    df = df[df.focus > 0].sort_values("excess", ascending=False).head(k)
    out = []
    for _, r in df.iterrows():
        t = store.tpl(int(r.template_id))
        out.append({"event_id": t["event_id"], "template": t["template"], "focus_count": int(r.focus),
                    "baseline_rate_per_h": round(float(r.base_rate_h), 2), "focus_rate_per_h": round(float(r.focus_rate_h), 2),
                    "lift": round(float(r.lift), 1), "alert_template": t["alert_ratio"] > 0.5, "category": t["top_category"]})
    return out


def recommendations(categories, repeated, earliest, sustained_any, err_any, patterns) -> list[dict]:
    recs = []
    n = 1
    if earliest:
        recs.append({"id": f"UC1-R{n}", "priority": "P1",
                     "action": f"Review records from {earliest['t'][:16].replace('T', ' ')} onward — the earliest significant warning ({', '.join(earliest['detectors'])}).",
                     "reason": "Multiple independent detectors agreed that alert activity departed from its trailing baseline.",
                     "evidence": f"observed {earliest['observed_alerts']} alerts vs expected {earliest['expected_alerts']} per bucket (robust z {earliest['robust_z']})"})
        n += 1
    for cat in repeated[:3]:
        kb = cat
        recs.append({"id": f"UC1-R{n}", "priority": "P1" if kb["urgency"] in ("critical", "high") else "P2",
                     "action": f"Investigate repeatedly appearing category {cat['category']} ({kb['title']}): {kb['actions'][0]}",
                     "reason": f"{cat['category']} recurs in {cat['buckets']} separate buckets ({cat['records']:,} records) — a repeated, not one-off, signal.",
                     "evidence": f"subsystem: {kb['subsystem']}"})
        n += 1
    if err_any:
        recs.append({"id": f"UC1-R{n}", "priority": "P2", "action": "Inspect the non-alert WARNING/ERROR records that rose ahead of the alerts; they are candidate precursors.",
                     "reason": "Non-alert error volume exceeded its robust baseline.", "evidence": "see non-alert error z-score in the timeline"})
        n += 1
    top_new = [p for p in patterns if not p["alert_template"]][:1]
    if top_new:
        p = top_new[0]
        recs.append({"id": f"UC1-R{n}", "priority": "P2", "action": f"Examine recurring template {p['event_id']} ('{p['template'][:70]}').",
                     "reason": f"Its rate rose {p['lift']}× above baseline at the warning point.", "evidence": f"{p['focus_count']} occurrences in focus window"})
        n += 1
    if not recs:
        recs.append({"id": "UC1-R1", "priority": "P3", "action": "No action: alert activity stays within its historical baseline for this range.",
                     "reason": "No detector produced a significant signal.", "evidence": "—"})
    return recs


def build_presets(store) -> list[dict]:
    """Pick real demo cases: major evaluation-period incidents where an early warning precedes the peak."""
    inc = store.incidents
    cand = inc[(inc.major) & (inc.start_us >= store.summary["discovery_end_us"])]
    out = []
    for iid, r in cand.iterrows():
        s, e = int(r.start_us - 3 * 3600e6), int(r.end_us + 1800e6)
        try:
            a = analyze(store, s, e, 5, incident_id=iid)
        except Exception:
            continue
        ew = a["earliest_warning"]
        if ew and ew.get("lead_minutes_to_peak", 0) >= 10:
            out.append({"incident_id": iid, "start_us": s, "end_us": e, "category": r.category,
                        "onset": iso(r.start_us), "lead_minutes_to_peak": ew["lead_minutes_to_peak"],
                        "lead_minutes_to_onset": ew.get("lead_minutes_to_onset"), "n_records": int(r.n_records),
                        "detectors": ew["detectors"]})
    out = sorted(out, key=lambda d: -d["lead_minutes_to_peak"])[:8]
    with open(PROCESSED_DIR / "uc1_presets.json", "w") as f:
        json.dump(out, f, indent=1)
    return out


def presets() -> list[dict]:
    p = PROCESSED_DIR / "uc1_presets.json"
    return json.load(open(p)) if p.exists() else []


# ----------------------------------------------------------------- helpers
def _f(v):
    return None if v is None or not np.isfinite(v) else round(float(v), 4)


def _kb(cat):
    k = lookup(cat)
    return {"title": k["title"], "subsystem": k["subsystem"], "urgency": k["urgency"], "actions": k["actions"]}


def _peak(alerts, first_vis):
    return first_vis + int(np.argmax(alerts[first_vis:]))


def _det_conf(votes, i, nb, bl, first_vis):
    if i is None:
        return "No significant signal; nothing to be confident about."
    v = int(votes[i])
    nonempty = int(np.isfinite(bl["median"][first_vis:]).sum())
    return (f"{v} of 5 detectors fired at the earliest warning. The baseline uses the previous {nb} buckets. "
            f"{'Agreement of several detectors makes a random fluctuation unlikely.' if v >= 3 else 'Only a minimal agreement — treat as an early, low-certainty signal.'}")


def _explain(earliest, categories, repeated, patterns, ref, hist, res):
    if not earliest:
        return ("Alert activity in this range stays within its trailing baseline: no sudden, sustained or accelerating "
                "increase was detected, so the system does not consider it abnormal.")
    parts = [f"From {earliest['t'][:16].replace('T', ' ')} UTC alert activity departed from its normal level: "
             f"{earliest['observed_alerts']} alert records in one {res}-min bucket against an expected "
             f"{earliest['expected_alerts']} (robust z = {earliest['robust_z']}), confirmed by: {', '.join(earliest['detectors'])}."]
    parts.append(f"Historically (discovery period) only {hist['share_with_alerts']:.1%} of {res}-min buckets contain any alert; "
                 f"the 99th percentile is {hist['p99']:.0f} alerts per bucket.")
    if repeated:
        parts.append("Repeated categories: " + ", ".join(f"{c['category']} ({c['buckets']} buckets)" for c in repeated[:4]) + ".")
    if patterns:
        p = patterns[0]
        parts.append(f"The strongest contributing pattern is {p['event_id']} '{p['template'][:80]}' at {p['lift']}× its baseline rate.")
    if ref:
        lo = earliest.get("lead_minutes_to_onset")
        lp = earliest.get("lead_minutes_to_peak")
        if lo is not None and lo >= res:
            parts.append(f"The first warning came {lo:.0f} min before the labelled incident onset and {lp:.0f} min before peak alert activity.")
        elif lp is not None:
            parts.append(f"The first warning coincides with the incident onset; it preceded peak alert activity by {lp:.0f} min (escalation warning, not pre-onset).")
    return " ".join(parts)
