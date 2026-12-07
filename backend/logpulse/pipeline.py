"""End-to-end analytics pipeline and background job manager."""
from __future__ import annotations

import json
import threading
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

import joblib
import numpy as np
import pandas as pd
import scipy.sparse as sp

from .analytics.relations import cascade_edges, precursor_edges, validate_cascades
from .analytics.windows import (FeatureBuilder, W_US, build_incidents, build_windows, future_label, load_events,
                                onset_vector)
from .config import CONFIG, MODEL_DIR, PROCESSED_DIR, REPORT_DIR, ensure_dirs
from .ingest.ingest import ingest
from .ingest.parser import LEVELS
from .models import predictor as P
from .models.anomaly import WindowAnomalyDetector, evaluate_detector

Progress = Callable[[float, str], None]


def _json(obj, path: Path):
    def conv(o):
        if isinstance(o, (np.integer,)):
            return int(o)
        if isinstance(o, (np.floating,)):
            return None if np.isnan(o) else float(o)
        if isinstance(o, np.ndarray):
            return o.tolist()
        raise TypeError(type(o))
    with open(path, "w") as f:
        json.dump(obj, f, indent=1, default=conv)


def run_analytics(progress: Optional[Progress] = None) -> dict:
    ensure_dirs()
    pr = progress or (lambda p, m: None)
    t_start = time.time()
    H = CONFIG.horizon_minutes // CONFIG.window_minutes
    L = CONFIG.lookback_windows

    pr(0.02, "Loading parsed events")
    ev = load_events()
    templates = pd.read_parquet(PROCESSED_DIR / "templates.parquet")
    manifest = json.load(open(PROCESSED_DIR / "manifest.json"))
    categories = list(manifest["alert_category_distribution"].keys())
    nT = int(templates.template_id.max()) + 1

    pr(0.10, "Aggregating 5-minute windows")
    wd = build_windows(ev, nT, categories)

    pr(0.18, "Constructing incidents and per-category episodes")
    incidents = build_incidents(ev, CONFIG.episode_gap_minutes)
    episodes = build_incidents(ev, CONFIG.episode_gap_minutes, by_category=True)
    incidents["major"] = (incidents.n_midplanes >= CONFIG.major_min_midplanes) | (incidents.n_records >= CONFIG.major_min_records)
    onset = onset_vector(incidents, wd.t0_us, wd.n)
    onset_major = onset_vector(incidents[incidents.major], wd.t0_us, wd.n)
    y = future_label(onset_major, H)

    pr(0.25, "Building features")
    train_end = int(wd.n * CONFIG.discovery_fraction)   # discovery period end (window index)
    split_us = wd.t0_us + train_end * W_US
    freq_train = wd.T[:train_end].sum(0)
    order = np.argsort(-freq_train)
    tpl_cols = sorted(order[: CONFIG.top_templates].tolist())
    share = freq_train / max(freq_train.sum(), 1)
    rare = np.where((share > 0) & (share < 1e-5))[0].tolist()
    names_map = dict(zip(templates.template_id, templates.template))
    fb = FeatureBuilder(tpl_cols, rare, names_map, categories, L)
    X = fb.transform(wd, onset)
    names = fb.names()
    alert_eids = set(templates.loc[templates.alert_ratio > 0.5, "event_id"])
    alert_feat_idx = [i for i, nm in enumerate(names)
                      if nm.startswith("alerts_1h:") or nm in ("since_last_alert", "alerts_24h", "since_last_incident", "incidents_24h")
                      or (nm.startswith("tpl_") and nm.split(":", 1)[1] in alert_eids)
                      or nm in ("level_now:FATAL", "level_1h:FATAL", "level_now:FAILURE", "level_1h:FAILURE")]
    nonint_idx = [names.index(f"level_1h:{l}") for l in LEVELS if l != "INFO"]

    pr(0.30, "Fitting behavioural anomaly detectors (discovery-period normal windows)")
    has_alert = wd.alerts > 0
    normal_train = np.where((~has_alert[:train_end]) & (wd.volume[:train_end] > 0))[0]
    all_cols = list(range(nT))
    pre_cols = templates.loc[templates.alert_count == 0, "template_id"].astype(int).tolist()
    det_full = WindowAnomalyDetector(all_cols).fit(wd.T, normal_train)
    det_pre = WindowAnomalyDetector(pre_cols).fit(wd.T, normal_train)
    s_full = det_full.score(wd.T)
    s_pre = det_pre.score(wd.T)
    test_idx = np.arange(train_end, wd.n)
    test_idx = test_idx[wd.volume[test_idx] > 0]
    yw = has_alert.astype(int)
    anomaly_report = {
        "label": "window contains >=1 alert record (used for evaluation only)",
        "protocol": "fit on discovery-period windows without alerts; evaluated on non-empty evaluation-period windows",
        "fit_windows": int(len(normal_train)), "eval_windows": int(len(test_idx)),
        "eval_positive_windows": int(yw[test_idx].sum()),
        "views": {},
    }
    for view, det, s in (("full", det_full, s_full), ("precursor", det_pre, s_pre)):
        anomaly_report["views"][view] = {
            "n_templates": len(det.cols), "pca_components": det.n_components,
            "pca_spe": evaluate_detector(yw[test_idx], s["spe"][test_idx], det.spe_thr),
            "isolation_forest": evaluate_detector(yw[test_idx], s["iforest"][test_idx], det.if_thr),
            "combined": evaluate_detector(yw[test_idx], s["combined"][test_idx], 1.0),
        }

    pr(0.40, "Training major-incident forecaster (walk-forward, monthly folds)")
    recency = -X[:, names.index("since_last_alert")]
    rule = X[:, nonint_idx].sum(1)
    rnd = np.random.default_rng(CONFIG.random_seed).random(wd.n)
    extra = {
        "Unsupervised precursor-anomaly score": s_pre["combined"],
        "Baseline: recency of last alert": recency,
        "Baseline: non-INFO volume rule": rule,
        "Baseline: random": rnd,
    }
    model, risk, oos, alarm, pred_report = P.walk_forward(
        X, y, onset_major, names, H, CONFIG.window_minutes, extra, alert_feat_idx)
    pred_report["task"] = (f"Predict onset of a MAJOR incident (>= {CONFIG.major_min_midplanes} midplanes or "
                           f">= {CONFIG.major_min_records} alert records) within the next {CONFIG.horizon_minutes} minutes")
    pred_report["major_incidents"] = int(incidents.major.sum())
    pred_report["incidents"] = int(len(incidents))
    thr = model.deployed_threshold

    pr(0.65, "Mining precursor and cascade relationships")
    disc_eps = episodes[episodes.start_us < split_us]
    prec = precursor_edges(wd.T[:train_end], disc_eps, wd.t0_us, W_US, H, templates)
    H_us = CONFIG.horizon_minutes * 60 * 1_000_000
    casc = cascade_edges(disc_eps, H_us, train_end * W_US)
    casc_full = cascade_edges(episodes, H_us, wd.n * W_US)
    casc_val = validate_cascades(casc, episodes, split_us, wd.t0_us + wd.n * W_US, H_us)

    pr(0.75, "Enriching incidents (risk trajectory, precursors, similarity)")
    split_of = np.full(wd.n, "discovery", dtype=object)
    split_of[train_end:] = "evaluation"
    sig = prec[(prec.q_value < 0.01) & (~prec.self_signal)] if len(prec) else prec
    inc_rows = []
    vecs = []
    for _, r in incidents.iterrows():
        o = int((r.start_us - wd.t0_us) // W_US)
        lo = max(0, o - H)
        seg = risk[lo:o]
        hit = np.where(alarm[lo:o])[0]
        lead = (o - (lo + hit[0])) * CONFIG.window_minutes if len(hit) else None
        before = wd.T[lo:o].sum(0)
        cats = list(r.categories.keys())
        pc = []
        if len(sig):
            cand = sig[sig.target.isin(cats)]
            for _, e in cand.iterrows():
                c = before[e.source_template_id]
                if c > 0:
                    pc.append({"event_id": e.source, "template_id": int(e.source_template_id), "target": e.target,
                               "count_before": float(c), "lift": float(e.lift), "q_value": float(e.q_value)})
            pc = sorted(pc, key=lambda d: -d["lift"])[:10]
        hi_w = int(min(wd.n - 1, (r.end_us - wd.t0_us) // W_US))
        v_t = wd.T[o: hi_w + 1].sum(0)
        v_c = np.zeros(len(categories))
        for k, v in r.categories.items():
            v_c[categories.index(k)] = v
        vec = np.r_[np.log1p(v_c) * 2.0, np.log1p(v_t)]
        vecs.append(vec / (np.linalg.norm(vec) or 1))
        inc_rows.append({
            "onset_window": o, "split": split_of[o], "risk_out_of_sample": bool(oos[max(o - 1, 0)]),
            "risk_before_max": float(seg.max()) if len(seg) else None,
            "risk_at_onset": float(risk[o - 1]) if o > 0 else None,
            "warned": lead is not None, "lead_minutes": lead,
            "anomaly_before_max": float(s_pre["combined"][lo:o + 1].max()),
            "precursors": json.dumps(pc),
        })
    inc = pd.concat([incidents, pd.DataFrame(inc_rows)], axis=1)
    V = np.vstack(vecs)
    S = V @ V.T
    np.fill_diagonal(S, -1)
    sims = []
    for i in range(len(inc)):
        j = np.argsort(-S[i])[:6]
        sims.append(json.dumps([{"id": inc.id.iloc[k], "similarity": float(S[i, k])} for k in j]))
    inc["similar"] = sims
    for col in ("categories", "midplanes", "top_templates"):
        inc[col] = inc[col].map(json.dumps)
    episodes_out = episodes.copy()
    for col in ("categories", "midplanes", "top_templates"):
        episodes_out[col] = episodes_out[col].map(json.dumps)

    pr(0.85, "Computing anomaly episodes and spatial aggregates")
    win = pd.DataFrame({
        "w": np.arange(wd.n), "start_us": wd.start_us(np.arange(wd.n)), "volume": wd.volume,
        "alerts": wd.alerts, "nodes": wd.nodes, "midplanes": wd.mps,
        "warn": wd.LV[:, LEVELS.index("WARNING")] + wd.LV[:, LEVELS.index("SEVERE")] + wd.LV[:, LEVELS.index("ERROR")],
        "fatal": wd.LV[:, LEVELS.index("FATAL")] + wd.LV[:, LEVELS.index("FAILURE")],
        "onset": onset, "onset_major": onset_major, "y": y, "risk": risk.astype(np.float32), "risk_oos": oos,
        "anom_full": s_full["combined"].astype(np.float32), "anom_pre": s_pre["combined"].astype(np.float32),
        "spe_full": s_full["spe"].astype(np.float32), "spe_pre": s_pre["spe"].astype(np.float32),
        "split": split_of,
    })
    win["alarm"] = alarm
    anoms = []
    for view, col in (("full", "anom_full"), ("precursor", "anom_pre")):
        flag = (win[col].values >= 1.0) & (win.volume.values > 0)
        edges = np.diff(np.r_[0, flag.astype(int), 0])
        starts, ends = np.where(edges == 1)[0], np.where(edges == -1)[0] - 1
        for a, b in zip(starts, ends):
            seg = win[col].values[a:b + 1]
            pk = a + int(np.argmax(seg))
            det = det_full if view == "full" else det_pre
            anoms.append({"view": view, "start_w": int(a), "end_w": int(b), "peak_w": int(pk),
                          "start_us": int(win.start_us[a]), "end_us": int(win.start_us[b] + W_US),
                          "peak_score": float(seg.max()), "windows": int(b - a + 1),
                          "has_alerts": bool(win.alerts.values[a:b + 1].sum() > 0),
                          "split": split_of[pk],
                          "contributions": json.dumps(det.contributions(wd.T[pk]))})
    anoms = pd.DataFrame(anoms).sort_values("start_us").reset_index(drop=True)
    anoms.insert(0, "id", [f"ANM-{i + 1:05d}" for i in range(len(anoms))])

    a = ev[ev.is_alert == True]  # noqa: E712
    day = (a.ts_us // (86400 * 1_000_000)).astype(np.int64)
    mp_day = a.assign(day=day).groupby(["midplane", "day"]).size().rename("alerts").reset_index()
    mp_tot = ev.groupby("midplane").agg(records=("line_no", "size"), alerts=("is_alert", "sum"),
                                        nodes=("node", "nunique")).reset_index()
    errs = ev[ev.level.isin(["WARNING", "SEVERE", "ERROR"]) & (ev.is_alert == False)].groupby("midplane").size()  # noqa: E712
    mp_tot["nonalert_errors"] = mp_tot.midplane.map(errs).fillna(0).astype(int)
    mp_inc = {}
    for _, r in incidents.iterrows():
        for m in r.midplanes:
            mp_inc[m] = mp_inc.get(m, 0) + 1
    mp_tot["incidents"] = mp_tot.midplane.map(mp_inc).fillna(0).astype(int)

    pr(0.92, "Persisting artefacts")
    win.to_parquet(PROCESSED_DIR / "windows.parquet", index=False)
    inc.to_parquet(PROCESSED_DIR / "incidents.parquet", index=False)
    episodes_out.to_parquet(PROCESSED_DIR / "episodes.parquet", index=False)
    anoms.to_parquet(PROCESSED_DIR / "anomalies.parquet", index=False)
    prec.to_parquet(PROCESSED_DIR / "precursors.parquet", index=False)
    casc.to_parquet(PROCESSED_DIR / "cascades.parquet", index=False)
    casc_full.to_parquet(PROCESSED_DIR / "cascades_full.parquet", index=False)
    mp_day.to_parquet(PROCESSED_DIR / "midplane_daily.parquet", index=False)
    mp_tot.to_parquet(PROCESSED_DIR / "midplanes.parquet", index=False)
    sp.save_npz(PROCESSED_DIR / "window_templates.npz", sp.csr_matrix(wd.T))
    np.savez_compressed(PROCESSED_DIR / "window_aux.npz", LV=wd.LV, CP=wd.CP, CT=wd.CT, nodes=wd.nodes,
                        mps=wd.mps, t0_us=wd.t0_us, onset=onset)
    joblib.dump({"model": model, "features": fb, "names": names, "threshold": thr,
                 "horizon_windows": H, "categories": categories, "n_templates": nT},
                MODEL_DIR / "forecaster.joblib")
    joblib.dump({"full": det_full, "precursor": det_pre}, MODEL_DIR / "anomaly.joblib")

    rel_report = {
        "precursor_edges": int(len(prec)),
        "significant_precursors": int(((prec.q_value < 0.01) & ~prec.self_signal).sum()) if len(prec) else 0,
        "cascade_edges": int(len(casc)),
        "significant_cascades": int((casc.q_value < 0.05).sum()) if len(casc) else 0,
        "note": "Precursor and cascade rules are mined on the DISCOVERY period only and validated on the evaluation period.",
        "cascade_validation": casc_val,
    }
    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "data_origin": "REAL",
        "dataset_sha256": manifest["sha256"],
        "windows": int(wd.n), "window_minutes": CONFIG.window_minutes,
        "t0_us": int(wd.t0_us), "t_end_us": int(wd.t0_us + wd.n * W_US),
        "incidents": int(len(incidents)), "episodes": int(len(episodes)),
        "anomaly_episodes": {v: int((anoms.view == v).sum()) for v in ("full", "precursor")},
        "templates": int(nT), "categories": len(categories),
        "discovery_end_us": int(split_us), "major_incidents": int(incidents.major.sum()),
        "threshold": thr, "analytics_seconds": round(time.time() - t_start, 1),
        "relations": rel_report,
    }
    _json(pred_report, REPORT_DIR / "prediction.json")
    _json(anomaly_report, REPORT_DIR / "anomaly.json")
    _json(summary, REPORT_DIR / "summary.json")
    pr(1.0, f"Analytics complete in {summary['analytics_seconds']}s")
    return summary


# ---------------------------------------------------------------------------
# Background job manager (single active job)
# ---------------------------------------------------------------------------
class JobManager:
    def __init__(self):
        self.lock = threading.Lock()
        self.state = {"status": "idle", "stage": None, "progress": 0.0, "message": "", "log": [],
                      "started_at": None, "finished_at": None, "error": None}
        self._listeners: list[Callable[[], None]] = []

    def on_finish(self, fn):
        self._listeners.append(fn)

    def snapshot(self) -> dict:
        with self.lock:
            return dict(self.state, log=list(self.state["log"][-60:]))

    def _set(self, **kw):
        with self.lock:
            self.state.update(kw)

    def _log(self, stage, p, msg):
        with self.lock:
            self.state["stage"], self.state["progress"], self.state["message"] = stage, p, msg
            ts = datetime.now().strftime("%H:%M:%S")
            if not self.state["log"] or self.state["log"][-1]["message"] != msg:
                self.state["log"].append({"t": ts, "stage": stage, "message": msg})

    def start(self, source: Optional[Path], analytics: bool = True) -> bool:
        with self.lock:
            if self.state["status"] == "running":
                return False
            self.state.update(status="running", progress=0.0, log=[], error=None,
                              started_at=datetime.now(timezone.utc).isoformat(), finished_at=None)
        threading.Thread(target=self._run, args=(source, analytics), daemon=True).start()
        return True

    def _run(self, source, analytics):
        try:
            if source is not None:
                ingest(source, lambda p, m: self._log("ingest", 0.5 * p, m))
            if analytics:
                base = 0.5 if source is not None else 0.0
                run_analytics(lambda p, m: self._log("analytics", base + (1 - base) * 0.9 * p, m))
                from .store import STORE
                from .usecases import precompute, uc1
                self._log("use-cases", 0.95, "Building use-case artefacts (minute series, UC1 forecaster, UC5 seasonal profile)")
                STORE.load()
                precompute.run(STORE)
                uc1.clear_cache()
                from .engine import build as engine_build
                engine_build.run(STORE, lambda p, m: self._log("core-engine", 0.96 + 0.04 * p, m))
            # Reload consumers (the store) BEFORE reporting "done": a client that sees "done" must be able to query
            # the new data immediately. (Previously "done" came first and requests raced the reload → 409.)
            self._log("finalise", 0.99, "Loading the new artefacts into the query store")
            self._notify()
            self._set(status="done", progress=1.0, finished_at=datetime.now(timezone.utc).isoformat())
        except Exception as e:  # surfaced to the UI
            self._notify()  # restore a consistent store from whatever artefacts exist
            self._set(status="error", error=f"{type(e).__name__}: {e}", finished_at=datetime.now(timezone.utc).isoformat())
            self._log("error", self.state["progress"], traceback.format_exc().splitlines()[-1])

    def _notify(self):
        for fn in self._listeners:
            try:
                fn()
            except Exception:  # a failing listener must not hide the job result, but it must be visible
                self._log("finalise", self.state["progress"], f"listener {getattr(fn, '__name__', fn)} failed: "
                          + traceback.format_exc().splitlines()[-1])


JOBS = JobManager()
