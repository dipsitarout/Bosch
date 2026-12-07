"""PART 5 — Risk intelligence: a transparent, calibrated operational-risk score on the 5-minute grid.

WHAT "RISK" MEANS HERE
  Operational risk at time t = calibrated probability that MAJOR-INCIDENT alert activity (an incident spanning ≥ 8
  midplanes or ≥ 1000 alert records, see analytics) is present in the next 60 minutes (t, t + 60 min].
  This is deliberately different from the Part 4 "alert probability" (any single alert record): risk weighs impact.

FACTORS (all measured from data ≤ t; anything learned from labels uses the FIT period only)
  see FACTORS below — nine measurable quantities requested by the specification.

WEIGHTS — NOT HAND-PICKED
  Standardised factors → logistic regression fitted on the FIT period (first 40 % of the timeline, purged so no
  target window crosses into validation). The learned coefficients are the weights; they are shown in the UI.

CALIBRATION
  The logistic output is calibrated with isotonic regression on the VALIDATION period (40–50 %).

BANDS (on the calibrated probability, so each band has a measurable meaning)
  CRITICAL  p ≥ 0.50   major activity is more likely than not within 60 min
  HIGH      p ≥ 0.25   at least 1 in 4
  MEDIUM    p ≥ 2 × base rate (base rate measured on the fit period)
  LOW       otherwise
  Band frequencies and observed outcome rates are reported on the TEST period (50–100 %), never used above.

KEPT SEPARATE (displayed side by side, never merged)
  anomaly score (anomaly engine) · predicted alert probability (predictive engine) · model confidence ·
  prediction uncertainty · operational risk score (this module).
"""
from __future__ import annotations

import json
import math
from functools import lru_cache

import duckdb
import joblib
import numpy as np
import pandas as pd
import scipy.sparse as sp
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score

from ..analytics.windows import COMPONENTS
from ..config import MODEL_DIR, PROCESSED_DIR, REPORT_DIR
from ..store import iso
from . import ENGINE_VERSION
from . import anomaly as A
from . import features as F
from . import predict as P

BU = 5 * 60_000_000
H = 12                       # 60 min
TOP_T = 100                  # templates kept individually for sequence-change; rest pooled as "other"

FACTORS = [
    ("anomaly_score", "Current anomaly score", "Isolation Forest score of the current 5-min bucket (19 count features), model fitted on the fit period", "score"),
    ("alert_rate", "Alert rate", "log(1 + alert records in the last 15 min)", "log records"),
    ("alert_acceleration", "Alert acceleration", "alert rate (last 15 min) minus alert rate (the 15 min before), in log units", "Δ log records"),
    ("alert_persistence", "Alert persistence", "share of the last twelve 5-min buckets (1 h) that contain ≥ 1 alert record", "share"),
    ("novel_events", "Novel event frequency", "log(1 + templates seen for the first time ever in the last 6 h)", "log templates"),
    ("sequence_change", "Event sequence change", "Jensen–Shannon divergence between the template mix of the last hour and of the 24 h before it (0 = same mix, 1 = disjoint)", "JSD (0–1)"),
    ("historical_association", "Historical alert association", "record-weighted mean, over the last hour, of each template's alert ratio measured on the fit period", "ratio"),
    ("predicted_probability", "Predicted alert probability", "Part 4 predictive engine, 60-min model output before calibration (model fitted on the fit period)", "probability"),
    ("component_abnormality", "Component-level abnormal activity", "log(1 + max over components of the robust z of that component's record count vs its trailing 24 h)", "log z"),
]
FACTOR_KEYS = [f[0] for f in FACTORS]
BANDS = ["LOW", "MEDIUM", "HIGH", "CRITICAL"]


# ------------------------------------------------------------------------------------------- helpers
def _template_matrix(store, t0: int, n: int):
    con = duckdb.connect()
    try:
        q = con.execute(f"select (ts_us - {t0}) // {BU} b, template_id t, count(*) c from read_parquet('{store.records_path}') "
                        f"where ts_us is not null group by b, t").fetchdf()
    finally:
        con.close()
    nt = int(store.templates.template_id.max()) + 1
    q = q[q.b < n]
    return sp.csr_matrix((q.c.astype("float32"), (q.b, q.t)), shape=(n, nt))


def _jsd(Pm: np.ndarray, Qm: np.ndarray) -> np.ndarray:
    ps, qs = Pm.sum(1, keepdims=True), Qm.sum(1, keepdims=True)
    ok = (ps[:, 0] > 0) & (qs[:, 0] > 0)
    p = np.divide(Pm, ps, out=np.zeros_like(Pm), where=ps > 0)
    q = np.divide(Qm, qs, out=np.zeros_like(Qm), where=qs > 0)
    m = 0.5 * (p + q)
    with np.errstate(divide="ignore", invalid="ignore"):
        kl = lambda a, b: np.where(a > 0, a * np.log2(np.where(b > 0, a / b, 1)), 0).sum(1)
        j = 0.5 * kl(p, m) + 0.5 * kl(q, m)
    return np.where(ok, np.clip(j, 0, 1), 0.0)


def _major_activity(store, t0: int, n: int) -> np.ndarray:
    act = np.zeros(n, bool)
    inc = store.incidents[store.incidents.major]
    for s, e in zip(inc.start_us, inc.end_us):
        a, b = max(0, int((s - t0) // BU)), min(n - 1, int((e - t0) // BU))
        act[a: b + 1] = True
    return act


def band_of(p: float, base: float) -> str:
    return "CRITICAL" if p >= 0.5 else "HIGH" if p >= 0.25 else "MEDIUM" if p >= 2 * base else "LOW"


# ------------------------------------------------------------------------------------------- build
def factors(store, df: pd.DataFrame, fit_end: int) -> tuple[pd.DataFrame, dict]:
    n, t0 = len(df), int(df.start_us.iat[0])
    a = df.alerts.to_numpy("float64")
    aux: dict = {}
    # 1 anomaly score — own IF fitted on fit period only
    ifd = A.IsolationForestDetector().fit(df.iloc[:fit_end])
    an = ifd.score(df).score
    aux["if_threshold"] = ifd.thr_
    # 2–4 alert dynamics
    r15 = np.log1p(P._trail(a, 3))
    prev15 = np.concatenate([np.zeros(3), r15[:-3]])
    pers = P._trail((a > 0).astype(float), 12) / 12
    # 5 novelty
    nov = np.log1p(P._trail(df.new_templates.to_numpy("float64"), 72))
    # 6–7 template mix
    T = _template_matrix(store, t0, n)
    fit_counts = np.asarray(T[:fit_end].sum(0)).ravel()
    top = np.argsort(-fit_counts)[:TOP_T]
    rest = np.setdiff1d(np.arange(T.shape[1]), top)
    Tr = np.column_stack([T[:, top].toarray(), np.asarray(T[:, rest].sum(1)).ravel()]).astype("float64")
    cs = np.vstack([np.zeros((1, Tr.shape[1])), np.cumsum(Tr, 0)])
    i = np.arange(n)
    last = cs[i + 1] - cs[np.maximum(0, i + 1 - 12)]
    before = cs[np.maximum(0, i + 1 - 12)] - cs[np.maximum(0, i + 1 - 12 - 288)]
    seq = _jsd(last, before)
    # alert ratio per template on FIT period only
    con = duckdb.connect()
    try:
        r = con.execute(f"select template_id t, avg(is_alert::int) r from read_parquet('{store.records_path}') "
                        f"where ts_us < ? group by t", [t0 + fit_end * BU]).fetchdf()
    finally:
        con.close()
    ratio = np.zeros(T.shape[1])
    ratio[r.t.to_numpy()] = r.r.to_numpy()
    wsum = T @ ratio
    tot = np.asarray(T.sum(1)).ravel()
    w1h, n1h = P._trail(wsum, 12), P._trail(tot, 12)
    hist = np.divide(w1h, n1h, out=np.zeros(n), where=n1h > 0)
    # 8 predicted probability — predictive engine 60-min model (fit-period model, raw output)
    B = P.load()
    hb = B["horizons"][60]
    m = hb["models"][hb["selected"]]["model"]
    X, L = P.design(df)
    ew = pd.Series(a).ewm(alpha=0.3, adjust=False).mean().to_numpy()
    praw = m.p_raw(m.mu(X, L, ew))
    pcal = hb["models"][hb["selected"]]["cal"].predict(praw)
    # 9 component abnormality
    zs = []
    for c in COMPONENTS:
        col = df[f"comp_{c.lower()}"].astype("float64")
        _, _, z = F._robust(col, 288)
        zs.append(np.nan_to_num(z.to_numpy(), nan=0.0, posinf=0.0))
    Z = np.column_stack(zs)
    comp_max = np.log1p(np.clip(Z.max(1), 0, None))
    comp_arg = np.array(COMPONENTS)[Z.argmax(1)]
    Fm = pd.DataFrame({"anomaly_score": an, "alert_rate": r15, "alert_acceleration": r15 - prev15, "alert_persistence": pers,
                       "novel_events": nov, "sequence_change": seq, "historical_association": hist,
                       "predicted_probability": praw, "component_abnormality": comp_max})
    aux.update({"pred_calibrated": pcal, "top_component": comp_arg, "anomaly_display": an})
    return Fm, aux


def build(store) -> dict:
    df = F.load(5).reset_index(drop=True)
    n, t0 = len(df), int(df.start_us.iat[0])
    fit_end, val_end = int(P.FIT_END * n), int(P.VAL_END * n)
    Fm, aux = factors(store, df, fit_end)
    act = _major_activity(store, t0, n).astype(float)
    y = P._forward(act, H)
    y = np.where(np.isnan(y), np.nan, (y > 0).astype(float))
    idx = np.arange(n)
    ok = ~np.isnan(y)
    tr, va, te = ok & (idx + H < fit_end), ok & (idx >= fit_end) & (idx + H < val_end), ok & (idx >= val_end)
    mu, sd = Fm[tr].mean(), Fm[tr].std().replace(0, 1)
    Z = ((Fm - mu) / sd).to_numpy()
    lr = LogisticRegression(C=1.0, max_iter=5000).fit(Z[tr], y[tr])
    logit = lr.decision_function(Z)
    raw = 1 / (1 + np.exp(-logit))
    cal = IsotonicRegression(out_of_bounds="clip", y_min=0, y_max=1).fit(raw[va], y[va])
    p = cal.predict(raw)
    base = float(y[tr].mean())
    bands = np.array([band_of(v, base) for v in p])
    yt, pt = y[te], p[te]
    band_eval = []
    for b in BANDS:
        mk = bands[te] == b
        band_eval.append({"band": b, "share_of_time": round(float(mk.mean()), 4), "buckets": int(mk.sum()),
                          "observed_major_activity_rate": None if not mk.any() else round(float(yt[mk].mean()), 4)})
    test = {"base_rate": round(float(yt.mean()), 4), "pr_auc": round(float(average_precision_score(yt, pt)), 4),
            "roc_auc": round(float(roc_auc_score(yt, pt)), 4), "brier": round(float(brier_score_loss(yt, pt)), 4),
            "brier_skill_score": round(1 - brier_score_loss(yt, pt) / (yt.mean() * (1 - yt.mean())), 4)}
    # factor-alone ranking power on test (is each factor informative by itself?)
    single = {k: round(float(roc_auc_score(yt, Fm[k].to_numpy()[te])), 3) for k in FACTOR_KEYS}
    # lead before major incidents in the test period: first ≥HIGH bucket in the 6 h before start, if not already active
    lead = []
    inc = store.incidents[(store.incidents.major) & (store.incidents.start_us >= t0 + val_end * BU)]
    for r_ in inc.itertuples():
        s = int((r_.start_us - t0) // BU)
        w0 = max(0, s - 72)
        if act[w0:s].any():
            lead.append({"incident": r_.id, "status": "major activity already ongoing in the 6 h before"})
            continue
        hi = np.flatnonzero(np.isin(bands[w0:s], ["HIGH", "CRITICAL"]))
        b_at = bands[s] if s < n else None
        lead.append({"incident": r_.id, "status": "warned" if len(hi) else "no HIGH/CRITICAL before start",
                     "lead_min": int((s - (w0 + hi[0])) * 5) if len(hi) else None, "band_at_start": b_at})
    warned = [l for l in lead if l["status"] == "warned"]
    fresh = [l for l in lead if l["status"] != "major activity already ongoing in the 6 h before"]
    out = pd.DataFrame({"start_us": df.start_us, **{k: Fm[k].astype("float32") for k in FACTOR_KEYS},
                        "logit": logit.astype("float32"), "risk": p.astype("float32"), "band": bands,
                        "pred_calibrated": aux["pred_calibrated"].astype("float32"), "top_component": aux["top_component"],
                        "alerts": df.alerts, "events": df.events, "major_activity": act.astype("int8")})
    out.to_parquet(PROCESSED_DIR / "risk_5m.parquet", index=False)
    joblib.dump({"lr": lr, "cal": cal, "mu": mu.to_numpy(), "sd": sd.to_numpy(), "base": base, "fit_end": fit_end,
                 "val_end": val_end, "t0": t0, "if_threshold": aux["if_threshold"]}, MODEL_DIR / "risk.joblib")
    rep = {
        "engine_version": ENGINE_VERSION, "methodology": __doc__.strip(),
        "factors": [{"key": k, "label": l, "definition": d, "unit": u, "weight": round(float(w), 4),
                     "fit_mean": round(float(mu[k]), 4), "fit_std": round(float(sd[k]), 4), "test_auc_alone": single[k]}
                    for (k, l, d, u), w in zip(FACTORS, lr.coef_[0])],
        "intercept": round(float(lr.intercept_[0]), 4),
        "base_rate_fit": round(base, 4), "medium_threshold": round(2 * base, 4),
        "rows": {"fit": int(tr.sum()), "validation": int(va.sum()), "test": int(te.sum())},
        "test": test, "bands_on_test": band_eval,
        "major_incident_lead": {"test_major_incidents": len(lead), "not_already_active": len(fresh), "warned_before_start": len(warned),
                                "median_lead_min": None if not warned else float(np.median([w["lead_min"] for w in warned])),
                                "detail": lead},
        "dataset_sha256": store.manifest["sha256"], "data_origin": "REAL",
    }
    json.dump(rep, open(REPORT_DIR / "risk.json", "w", encoding="utf-8"), indent=1)
    load.cache_clear()
    return rep


# ------------------------------------------------------------------------------------------- serve
@lru_cache(maxsize=1)
def load():
    return pd.read_parquet(PROCESSED_DIR / "risk_5m.parquet"), joblib.load(MODEL_DIR / "risk.joblib")


def report() -> dict:
    return json.load(open(REPORT_DIR / "risk.json", encoding="utf-8"))


def timeline(start_us: int, end_us: int, max_points: int = 2000) -> dict:
    R, _ = load()
    d = R[(R.start_us >= start_us) & (R.start_us < end_us)]
    step = max(1, int(np.ceil(len(d) / max_points)))
    if step > 1:
        g = np.arange(len(d)) // step
        rank = {b: i for i, b in enumerate(BANDS)}
        d = d.assign(_r=d.band.map(rank)).groupby(g).agg(start_us=("start_us", "first"), risk=("risk", "max"), _r=("_r", "max"),
                                                         alerts=("alerts", "sum"), pred_calibrated=("pred_calibrated", "max"),
                                                         anomaly_score=("anomaly_score", "max"), major_activity=("major_activity", "max"))
        d["band"] = d._r.map(dict(enumerate(BANDS)))
    pts = [{"t": iso(r.start_us), "t_us": int(r.start_us), "risk": round(float(r.risk), 4), "band": r.band, "alerts": int(r.alerts),
            "pred": round(float(r.pred_calibrated), 4), "anomaly": round(float(r.anomaly_score), 4), "major": int(r.major_activity)}
           for r in d.itertuples()]
    trans = []
    full = R[(R.start_us >= start_us) & (R.start_us < end_us)]
    prev = None
    for r in full.itertuples():
        if prev is not None and r.band != prev:
            trans.append({"t": iso(r.start_us + BU), "from": prev, "to": r.band, "risk": round(float(r.risk), 4)})
        prev = r.band
    return {"points": pts, "display_step": step, "transitions": trans[-200:], "data_origin": "REAL"}


def _contrib(row, M) -> list[dict]:
    z = (row[FACTOR_KEYS].to_numpy("float64") - M["mu"]) / M["sd"]
    c = M["lr"].coef_[0] * z
    return [{"key": k, "label": l, "unit": u, "value": round(float(v), 4), "z": round(float(zz), 2), "weight": round(float(w), 4),
             "contribution": round(float(cc), 4)} for (k, l, _, u), v, zz, w, cc in
            zip(FACTORS, row[FACTOR_KEYS].to_numpy("float64"), z, M["lr"].coef_[0], c)]


def explain(store, t_us: int) -> dict:
    R, M = load()
    i = int((t_us - M["t0"]) // BU) - 1
    if i < 288 or i >= len(R):
        return {"status": "unavailable", "reason": "time outside the data or less than 24 h of history"}
    row = R.iloc[i]
    cur = _contrib(row, M)
    ref = {}
    for lbl, j in (("5 min earlier", i - 1), ("1 h earlier", i - 12)):
        prev = _contrib(R.iloc[j], M)
        deltas = sorted(({"key": a["key"], "label": a["label"], "delta_contribution": round(a["contribution"] - b["contribution"], 4),
                          "value_then": b["value"], "value_now": a["value"]} for a, b in zip(cur, prev)),
                        key=lambda x: -abs(x["delta_contribution"]))
        pr = R.iloc[j]
        top = [d for d in deltas[:3] if abs(d["delta_contribution"]) >= 0.05]
        if pr.band == row.band:
            why = f"Band unchanged ({row.band}) since {lbl}; risk {pr.risk:.1%} → {row.risk:.1%}."
        else:
            why = f"Band changed {pr.band} → {row.band} since {lbl} (risk {pr.risk:.1%} → {row.risk:.1%})."
        if top:
            why += " Largest drivers of the change: " + "; ".join(
                f"{d['label']} {'↑' if d['delta_contribution'] > 0 else '↓'} ({d['delta_contribution']:+.2f} log-odds)" for d in top) + "."
        ref[lbl] = {"band_then": pr.band, "risk_then": round(float(pr.risk), 4), "deltas": deltas, "why": why}
    base = M["base"]
    end_us = M["t0"] + (i + 1) * BU
    pred = P.predict(store, end_us, 60)
    an_thr = float(M["if_threshold"])
    return {
        "status": "available", "t": iso(end_us), "bucket": iso(int(row.start_us)),
        "operational_risk": {"score_0_100": round(float(row.risk) * 100, 1), "probability": round(float(row.risk), 4), "band": row.band,
                             "definition": "calibrated P(major-incident alert activity within the next 60 min)",
                             "band_rule": f"CRITICAL ≥ 50 % · HIGH ≥ 25 % · MEDIUM ≥ {2 * base:.1%} (2 × fit base rate) · LOW otherwise"},
        "anomaly_score": {"score": round(float(row.anomaly_score), 4), "threshold": round(an_thr, 4), "flagged": bool(row.anomaly_score > an_thr),
                          "definition": "Isolation Forest score of the current bucket (higher = more unusual); not a probability"},
        "predicted_alert_probability": {"probability": pred.get("probability"), "horizon_min": 60,
                                        "definition": "Part 4 predictive engine: calibrated P(≥1 alert record in the next 60 min)", "status": pred["status"]},
        "model_confidence": {"level": pred.get("confidence"), "basis": pred.get("confidence_basis"), "skill": pred.get("skill")},
        "prediction_uncertainty": pred.get("uncertainty_interval"),
        "contributions": sorted(cur, key=lambda x: -abs(x["contribution"])),
        "intercept": round(float(M["lr"].intercept_[0]), 4), "logit": round(float(row.logit), 4),
        "top_component": row.top_component,
        "change": ref,
        "observed": {"alerts_this_bucket": int(row.alerts), "major_activity_now": bool(row.major_activity),
                     "major_activity_next_60min": bool(R.major_activity.iloc[i + 1: i + 13].any()) if i + 13 <= len(R) else None,
                     "note": "hindsight — for validation only"},
        "period": "fit (in-sample)" if i < M["fit_end"] else "validation (calibration)" if i < M["val_end"] else "test (out-of-sample)",
        "data_origin": "REAL",
    }
