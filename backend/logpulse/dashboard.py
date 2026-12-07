"""Backend for the Part 11/12 enterprise dashboard pages. Every figure is computed from the real BGL data or read from
the generated evaluation reports — nothing is hard-coded.

"Now" in this application = the last timestamp in BGL.log (the dataset is historical; there is no live feed).
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
from datetime import datetime, timezone
from functools import lru_cache

import numpy as np
import pandas as pd

from .config import CONFIG, DATA_DIR, MODEL_DIR, PROCESSED_DIR, REPORT_DIR
from .store import iso

MIN_US = 60_000_000
DAY_US = 1440 * MIN_US
MAX_EXPORT = 100_000
REF_DETECTOR = ("ewma", "severe", 5)        # reference detector used for "anomaly status" and trend charts


def _rep(name):
    p = REPORT_DIR / f"{name}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _mtime(p):
    return datetime.fromtimestamp(os.path.getmtime(p), tz=timezone.utc).isoformat(timespec="seconds") if os.path.exists(p) else None


@lru_cache(maxsize=1)
def _risk():
    return pd.read_parquet(PROCESSED_DIR / "risk_5m.parquet")


@lru_cache(maxsize=1)
def _ref_anomalies():
    from .store import STORE
    from .engine import anomaly as A
    det, metric, res = REF_DETECTOR
    r = A.run(STORE, res, det, metric)
    an = sorted(r["anomalies"], key=lambda a: a["start_us"])
    return an, np.array([a["start_us"] for a in an], dtype="int64"), np.array([a["end_us"] for a in an], dtype="int64")


def anomaly_status(ts_us: np.ndarray) -> list:
    an, s, e = _ref_anomalies()
    i = np.searchsorted(s, ts_us, side="right") - 1
    out = []
    for k, t in zip(i, ts_us):
        out.append(an[k]["anomaly_id"] if k >= 0 and t < e[k] else None)
    return out


# ------------------------------------------------------------------ 12.1 Overview
@lru_cache(maxsize=1)
def _daily(records_path: str):
    from .store import STORE
    d = STORE.query(f"""select (ts_us // {DAY_US}) d, count(*) events, sum(is_alert::int) alerts, count(distinct template_id) templates
                        from read_parquet('{records_path}') where ts_us is not null group by d order by d""")
    return d


def overview(store) -> dict:
    m = store.manifest
    c = m["counts"]
    t_end = int(store.summary["t_end_us"])
    R = _risk()
    an, s, e = _ref_anomalies()
    active = [a for a in an if a["end_us"] >= t_end - DAY_US]
    last24 = R[R.start_us >= t_end - DAY_US]
    test = R.iloc[int(0.5 * len(R)):]
    inc = store.incidents
    nodes = int(store.query(f"select count(distinct node) n from read_parquet('{store.records_path}') where is_alert").n.iat[0])
    nodes_all = int(store.query(f"select count(distinct node) n from read_parquet('{store.records_path}')").n.iat[0])
    d = _daily(store.records_path).copy()
    d["day"] = (d.d * DAY_US).map(lambda x: iso(int(x))[:10])
    an_day = pd.Series([iso(a["start_us"])[:10] for a in an]).value_counts()
    R2 = R.assign(day=(R.start_us // DAY_US * DAY_US).map(lambda x: iso(int(x))[:10]))
    rday = R2.groupby("day").agg(risk_mean=("risk", "mean"), risk_max=("risk", "max"), pred_mean=("pred_calibrated", "mean"),
                                 high=("band", lambda b: int(b.isin(["HIGH", "CRITICAL"]).sum()))).reset_index()
    series = d[["day", "events", "alerts", "templates"]].merge(rday, on="day", how="left")
    series["anomalies"] = series.day.map(an_day).fillna(0).astype(int)
    cats = sorted(m["alert_category_distribution"].items(), key=lambda x: -x[1])
    comp = store.query(f"""select component k, count(*) n, sum(is_alert::int) a from read_parquet('{store.records_path}') group by k order by n desc""")
    mp = store.query(f"""select midplane k, sum(is_alert::int) a, count(distinct case when is_alert then node end) nodes
                         from read_parquet('{store.records_path}') where midplane is not null group by k order by a desc limit 15""")
    tmpl = store.templates.sort_values("first_seen_us")
    novel = tmpl.iloc[-1]
    from .engine import predict as P
    pred = P.predict(store, t_end, 60)
    activity = [
        {"kind": "anomaly", "title": "Newly detected anomaly", "at": an[-1]["start"] if an else None,
         "text": an[-1]["explanation"][:180] if an else "none", "ref": an[-1]["anomaly_id"] if an else None},
        {"kind": "prediction", "title": "Prediction generated", "at": pred.get("issued_at"),
         "text": (f"P(≥1 alert in 60 min) = {pred['probability']:.1%}, confidence {pred['confidence']}" if pred.get("probability") is not None
                  else f"unavailable: {pred.get('reason')}"), "ref": pred.get("prediction_id")},
        {"kind": "pattern", "title": "New event pattern", "at": iso(int(novel.first_seen_us)),
         "text": f"{novel.event_id} first seen: '{novel.template[:120]}'", "ref": novel.event_id},
    ]
    runs = sorted((DATA_DIR / "workflow" / "runs").glob("WF-*.json"), reverse=True) if (DATA_DIR / "workflow" / "runs").exists() else []
    rca_run = None
    for p in runs:
        w = json.loads(p.read_text(encoding="utf-8"))
        if w.get("agents", {}).get("correlation_rca", {}).get("status") == "completed":
            rca_run = w
            break
    activity.append({"kind": "rca", "title": "RCA completed", "at": rca_run and rca_run["agents"]["correlation_rca"]["completed_at"],
                     "text": (rca_run["agents"]["correlation_rca"]["output_summary"] + f" ({rca_run['incident_id']})") if rca_run else "no RCA workflow run yet",
                     "ref": rca_run and rca_run["workflow_id"], "clock": "wall"})
    wf = DATA_DIR / "workflow" / "recommendations.json"
    recs = list(json.loads(wf.read_text(encoding="utf-8"))["recs"].values()) if wf.exists() else []
    recs.sort(key=lambda r: r.get("generated_at") or "", reverse=True)
    activity.append({"kind": "recommendation", "title": "Recommendation generated", "at": recs[0].get("generated_at") if recs else None,
                     "text": f"[{recs[0]['priority']}] {recs[0]['title']} ({recs[0]['incident_id']})" if recs else "no recommendations generated yet",
                     "ref": recs[0]["rec_id"] if recs else None, "clock": "wall"})
    return {
        "data_origin": "REAL", "benchmark": "BGL (BlueGene/L, LLNL) via Loghub — the only dataset", "now": iso(t_end),
        "now_note": "The dataset is historical; 'now' = the last record in BGL.log",
        "kpis": {"dataset_status": "VERIFIED" if m.get("sha256") else "UNKNOWN", "sha256": m["sha256"], "total_logs": c["lines"], "normal_records": c["normal_records"],
                 "alert_records": c["alert_records"], "alert_rate": round(c["alert_records"] / c["lines"], 4),
                 "active_anomalies": len(active), "anomalies_evaluation_period": sum(1 for a in an if a["start_us"] >= int(store.summary["discovery_end_us"])),
                 "high_risk_windows_last_24h": int(last24.band.isin(["HIGH", "CRITICAL"]).sum()),
                 "high_risk_windows_test_period": int(test.band.isin(["HIGH", "CRITICAL"]).sum()),
                 "incidents": int(len(inc)), "major_incidents": int(inc.major.sum()), "nodes_affected": nodes, "nodes_total": nodes_all,
                 "model_status": _model_status(), "last_analysis": _mtime(REPORT_DIR / "risk.json"), "ingested_at": m.get("ingested_at"),
                 "reference_detector": f"{REF_DETECTOR[0]} on '{REF_DETECTOR[1]}' at {REF_DETECTOR[2]} min"},
        "series": json.loads(series.to_json(orient="records")),
        "categories": [{"category": k, "records": v} for k, v in cats],
        "components": [{"component": r.k, "records": int(r.n), "alerts": int(r.a)} for r in comp.itertuples()],
        "midplanes": [{"midplane": r.k, "alerts": int(r.a), "alerting_nodes": int(r.nodes)} for r in mp.itertuples()],
        "activity": activity,
        "test_start": iso(int(test.start_us.iloc[0])),
        "test_note": "prediction / risk values before test_start are in-sample (fit + validation periods)",
    }


def _model_status() -> dict:
    files = {"features": PROCESSED_DIR / "features_5m.parquet", "anomaly_benchmark": REPORT_DIR / "anomaly_engine.json",
             "prediction_models": MODEL_DIR / "predict_engine.joblib", "risk_model": MODEL_DIR / "risk.joblib",
             "correlations": PROCESSED_DIR / "correlations.parquet", "drain3_state": MODEL_DIR / "drain3_state.json"}
    st = {k: {"present": p.exists(), "updated": _mtime(p)} for k, p in files.items()}
    st["status"] = "READY" if all(v["present"] for v in st.values() if isinstance(v, dict)) else "INCOMPLETE"
    return st


# ------------------------------------------------------------------ 12.2 / 12.3 log search, inspection, export
LEVELS = ["FATAL", "FAILURE", "SEVERE", "ERROR", "WARNING", "INFO"]


def _where(f: dict) -> tuple[str, list]:
    w, p = ["1=1"], []
    if f.get("q"):
        w.append("raw ilike ?")
        p.append(f"%{f['q']}%")
    if f.get("levels"):
        w.append(f"level in ({','.join('?' for _ in f['levels'])})")
        p += f["levels"]
    if f.get("categories"):
        cats = [c for c in f["categories"] if c != "normal"]
        parts = []
        if cats:
            parts.append(f"alert_category in ({','.join('?' for _ in cats)})")
            p += cats
        if "normal" in f["categories"]:
            parts.append("alert_category is null")
        w.append("(" + " or ".join(parts) + ")")
    if f.get("alerts_only"):
        w.append("is_alert")
    if f.get("node"):
        w.append("(node ilike ? or midplane ilike ?)")
        p += [f"{f['node']}%", f"{f['node']}%"]
    if f.get("component"):
        w.append("component = ?")
        p.append(f["component"])
    if f.get("event_id"):
        m = re.fullmatch(r"E(\d+)", f["event_id"].strip().upper())
        if not m:
            raise ValueError("event_id must look like E123")
        w.append("template_id = ?")
        p.append(int(m.group(1)) - 1)
    if f.get("start_us") is not None:
        w.append("ts_us >= ?")
        p.append(int(f["start_us"]))
    if f.get("end_us") is not None:
        w.append("ts_us < ?")
        p.append(int(f["end_us"]))
    if f.get("parse_status"):
        w.append("parse_status = ?")
        p.append(f["parse_status"])
    return " and ".join(w), p


def logs_search(store, f: dict, page: int = 1, page_size: int = 50, order: str = "asc") -> dict:
    page_size = max(1, min(200, int(page_size)))
    page = max(1, int(page))
    where, par = _where(f)
    unfiltered = where == "1=1"
    total = store.manifest["counts"]["lines"] if unfiltered else int(store.query(f"select count(*) n from read_parquet('{store.records_path}') where {where}", par).n.iat[0])
    od = "desc" if order == "desc" else "asc"
    rows = store.records(where, par, page_size, f"ts_us {od} nulls last, line_no {od}", (page - 1) * page_size)
    if rows:
        st = anomaly_status(np.array([r["ts_us"] or 0 for r in rows], dtype="int64"))
        for r, a in zip(rows, st):
            r["anomaly"] = a
            r["event_id"] = f"E{int(r['template_id']) + 1}" if r.get("template_id") is not None else None
    return {"total": total, "page": page, "page_size": page_size, "pages": int(np.ceil(total / page_size)) if total else 0, "rows": rows,
            "anomaly_status_basis": f"record time inside an anomaly of the reference detector ({REF_DETECTOR[0]}, '{REF_DETECTOR[1]}', {REF_DETECTOR[2]} min)",
            "filters": {k: v for k, v in f.items() if v not in (None, "", [], False)}}


def record(store, line_no: int) -> dict:
    from .engine.templates import _template_regex
    r = store.records("line_no = ?", [int(line_no)], 1)
    if not r:
        raise KeyError(line_no)
    r = r[0]
    tid = r.get("template_id")
    tpl = store.tpl(int(tid)) if tid is not None else None
    params = []
    if tpl:
        rx, names = _template_regex(tpl["template"])
        mm = rx.match(store.query(f"select message from read_parquet('{store.records_path}') where line_no = ?", [int(line_no)]).message.iat[0] or "")
        if mm:
            params = [{"position": i, "type": n, "value": v} for i, (n, v) in enumerate(zip(names, mm.groups()))]
    msg = store.query(f"select message, location_kind from read_parquet('{store.records_path}') where line_no = ?", [int(line_no)]).iloc[0]
    inc = store.incidents[(store.incidents.start_us <= (r["ts_us"] or 0)) & (store.incidents.end_us >= (r["ts_us"] or 0))]
    neigh = store.records("line_no between ? and ?", [int(line_no) - 3, int(line_no) + 3], 7)
    return {"record": r, "parsed": {"label": r["label"], "alert_category": r["alert_category"], "timestamp_utc": r["utc"], "local_time": r["event_time"],
                                    "node": r["node"], "midplane": r["midplane"], "location_kind": msg.location_kind, "event_type": r["event_type"],
                                    "component": r["component"], "level": r["level"], "message": msg.message, "parse_status": r["parse_status"],
                                    "parse_confidence": r["parse_confidence"], "corrupt_prefix": r["corrupt_prefix"]},
            "event_id": f"E{int(tid) + 1}" if tid is not None else None, "template": tpl and tpl["template"], "parameters": params,
            "anomaly": anomaly_status(np.array([r["ts_us"] or 0], dtype="int64"))[0], "incident": inc.id.iloc[0] if len(inc) else None,
            "neighbours": neigh}


def export_csv(store, f: dict):
    where, par = _where(f)
    df = store.query(f"""select line_no, utc_ts, label, alert_category, node, midplane, component, level, template_id, parse_status, parse_confidence, raw
                         from (select *, ts_us as utc_ts from read_parquet('{store.records_path}')) where {where} order by ts_us, line_no limit {MAX_EXPORT}""", par)
    df["utc_ts"] = df.utc_ts.map(lambda x: iso(int(x)) if pd.notna(x) else None)
    df.insert(9, "event_id", df.template_id.map(lambda t: f"E{int(t) + 1}" if pd.notna(t) else None))
    df = df.drop(columns=["template_id"])
    buf = io.StringIO()
    df.to_csv(buf, index=False, quoting=csv.QUOTE_MINIMAL)
    yield buf.getvalue()


def facets(store) -> dict:
    cats = sorted(store.manifest["alert_category_distribution"])
    comps = store.query(f"select distinct component c from read_parquet('{store.records_path}') where component is not null order by c").c.tolist()
    return {"levels": LEVELS, "categories": ["normal"] + cats, "components": comps, "parse_status": ["standard", "missing_node", "recovered", "malformed"],
            "time_range": [iso(int(store.summary["t0_us"])), iso(int(store.summary["t_end_us"]))], "max_export_rows": MAX_EXPORT}


# ------------------------------------------------------------------ 12.4 Event intelligence
@lru_cache(maxsize=1)
def _temporal(records_path: str):
    from .store import STORE
    return STORE.query(f"""select dayofweek(to_timestamp(ts_us / 1e6)) dow, hour(to_timestamp(ts_us / 1e6)) h, count(*) events, sum(is_alert::int) alerts
                           from read_parquet('{records_path}') where ts_us is not null group by 1, 2 order by 1, 2""")


def events_intel(store) -> dict:
    from .engine import correlation as K
    from .engine import templates as T
    tbl = T.table(store)
    C, _, _ = K.load()
    seq = C[(C.method == "sequence") & ~C.likely_same_report].sort_values(["replicated", "score"], ascending=[False, False]).head(40)
    tp = _temporal(store.records_path)
    return {
        "catalogue": tbl,
        "frequent": sorted(tbl, key=lambda t: -t["count"])[:20],
        "rare": sorted([t for t in tbl if t["count"] <= 5], key=lambda t: t["count"]),
        "new": sorted([t for t in tbl if t["novelty"].startswith("NOVEL")], key=lambda t: t["first_seen"], reverse=True),
        "transitions": [{"id": r.correlation_id, "from": r.source[2:], "to": r.related[2:], "lift": round(float(r.score), 2), "delta_t_s": r.delta_t_s,
                         "replicated": bool(r.replicated), "relationship": r.relationship_type,
                         "from_template": store.tpl(int(r.source[3:]) - 1)["template"] if r.source.startswith("T:E") else r.source,
                         "to_template": store.tpl(int(r.related[3:]) - 1)["template"] if r.related.startswith("T:E") else r.related} for r in seq.itertuples()],
        "categories": [{"category": k, "records": v} for k, v in sorted(store.manifest["alert_category_distribution"].items(), key=lambda x: -x[1])],
        "temporal": json.loads(tp.to_json(orient="records")),
        "discovery": T.summary(store),
        "definitions": {"rare": "≤ 5 records in the whole dataset", "new": "NOVEL = first seen in the evaluation half of the timeline",
                        "transitions": "Part 6 sequence correlations (A tends to be followed by B within 5 min; lift over base rate; replicated = re-confirmed in the evaluation half)",
                        "temporal": "UTC hour of day × day of week (0 = Sunday)"},
    }


# ------------------------------------------------------------------ 12.6 Historical vs predicted
@lru_cache(maxsize=4)
def _pred_arrays(h: int):
    from .engine import features as F
    from .engine import predict as P
    B = P.load()
    df = F.load(P.BUCKET_MIN).reset_index(drop=True)
    X, L = P.design(df)
    a = df.alerts.to_numpy("float64")
    ew = pd.Series(a).ewm(alpha=0.3, adjust=False).mean().to_numpy()
    M = B["horizons"][h]["models"][B["horizons"][h]["selected"]]
    mu = M["model"].mu(X, L, ew)
    p = M["cal"].predict(M["model"].p_raw(mu))
    q = M["q"]
    H = h // P.BUCKET_MIN
    y = P._forward(a, H)
    return df.start_us.to_numpy("int64"), p, mu, np.expm1(np.log1p(mu) + q[0.025]), np.expm1(np.log1p(mu) + q[0.975]), y, B


def predict_series(h: int, start_us: int, end_us: int) -> dict:
    from .engine import predict as P
    if h not in P.load()["horizons"]:
        raise ValueError(f"horizon must be one of {list(P.load()['horizons'])}")
    if end_us - start_us > 14 * DAY_US:
        raise ValueError("range is limited to 14 days")
    t, p, mu, lo, hi, y, B = _pred_arrays(h)
    bu = P.BUCKET_MIN * MIN_US
    k = (t + bu >= start_us) & (t + bu <= end_us)
    idx = np.where(k)[0]
    pts = [{"t": iso(int(t[i] + bu)), "p": round(float(p[i]), 4), "expected": round(float(mu[i]), 3), "lo95": max(0.0, round(float(lo[i]), 2)),
            "hi95": round(float(hi[i]), 2), "observed": None if np.isnan(y[i]) else int(y[i]), "observed_any": None if np.isnan(y[i]) else int(y[i] > 0)}
           for i in idx]
    fe, ve = B["fit_end"], B["val_end"]
    period = ["fit" if i < fe else "validation" if i < ve else "test" for i in idx]
    for pt, pr in zip(pts, period):
        pt["period"] = pr
    obs = [pt for pt in pts if pt["observed_any"] is not None]
    yy = np.array([pt["observed_any"] for pt in obs])
    pp = np.array([pt["p"] for pt in obs])
    summ = None
    if len(obs):
        summ = {"buckets": len(obs), "mean_predicted": round(float(pp.mean()), 4), "observed_rate": round(float(yy.mean()), 4),
                "brier": round(float(np.mean((pp - yy) ** 2)), 4), "brier_base_rate": round(float(np.mean((yy.mean() - yy) ** 2)), 4)}
    M = B["horizons"][h]
    rel = M.get("test_reliability")
    model = {"version": B["version"], "selected": M["selected"], "horizons": sorted(B["horizons"]), "test_reliability": rel,
             "interval": "95 % interval of the expected count from empirical validation residual quantiles (log1p scale)"}
    return {"horizon_min": h, "points": pts, "summary": summ, "model": model, "issue_rule": "each point = prediction issued at time t from data up to t, for (t, t+h]",
            "observed_note": "observed = alert records that actually occurred in (t, t+h] — hindsight, never used by the model", "data_origin": "REAL"}


# ------------------------------------------------------------------ 12.12 Model evaluation
def evaluation(store) -> dict:
    pe, rk, ae, co, u1, u5, an = (_rep(n) for n in ("predict_engine", "risk", "anomaly_engine", "correlation", "uc1_forecast", "uc5", "anomaly"))
    ps = json.loads((PROCESSED_DIR / "parser_stats.json").read_text(encoding="utf-8"))
    pred = []
    for h, d in (pe or {}).get("horizons", {}).items():
        sel = d["models"][d["selected_key"]]
        pred.append({"horizon_min": int(h), "selected_model": d["selected_model"], **sel["test"], **{f"count_{k}": v for k, v in sel["test_count"].items()},
                     "rows_test": d["rows"]["test"], "skill": d["skill"],
                     "all_models": {v["model"]: v["test"] for v in d["models"].values()},
                     "reference": d["reference"], "reliability": d["test_reliability_selected"]})
    return {
        "protocol": {"split": "fit 0–40 % · validation 40–50 % · test 50–100 % of the timeline (prediction/risk); discovery / evaluation halves (anomaly, correlation, use cases)",
                     "labels": "BGL alert labels are used only to evaluate, never as model input"},
        "parser": {"status_counts": ps["status_counts"], "parse_confidence_levels": ps["parse_confidence_levels"], "templates": ps["n_templates"],
                   "timestamp_inconsistent": ps.get("timestamp_inconsistent"), "decode_errors": ps.get("decode_errors")},
        "anomaly_engine": {"rows": (ae or {}).get("rows", []), "label_overlap": (ae or {}).get("label_overlap")},
        "window_anomaly_models": (an or {}).get("views"),
        "prediction": sorted(pred, key=lambda x: x["horizon_min"]),
        "risk": {"test": (rk or {}).get("test"), "bands_on_test": (rk or {}).get("bands_on_test"), "major_incident_lead": {k: v for k, v in ((rk or {}).get("major_incident_lead") or {}).items() if k != "detail"},
                 "factors": (rk or {}).get("factors")},
        "correlation": {"replication_rate": (co or {}).get("replication_rate"), "counts": (co or {}).get("counts"), "likely_same_report": (co or {}).get("likely_same_report")},
        "use_cases": {"uc1_forecaster": (u1 or {}).get("systems"), "uc1_selected": (u1 or {}).get("selected_model"), "uc5_validation": (u5 or {}).get("validation")},
        "rca": "BGL has no ground-truth root causes, so RCA hypotheses cannot be scored for accuracy; they are reported with supporting and contradicting evidence instead.",
        "generated": {n: _mtime(REPORT_DIR / f"{n}.json") for n in ("predict_engine", "risk", "anomaly_engine", "correlation", "uc1_forecast", "uc5")},
        "data_origin": "REAL",
    }


# ------------------------------------------------------------------ 12.14 System settings
def settings(store) -> dict:
    from .advisor import llm
    from .engine import ENGINE_VERSION
    m = store.manifest
    return {"benchmark_source": {"dataset": "BGL — BlueGene/L supercomputer logs (Lawrence Livermore National Laboratory), distributed by Loghub",
                                 "only_dataset": True, "file": m.get("original_filename"), "size_bytes": m.get("file_size_bytes"), "sha256": m["sha256"],
                                 "first_timestamp": m.get("first_timestamp"), "last_timestamp": m.get("last_timestamp"), "ingested_at": m.get("ingested_at")},
            "versions": {"parser": m.get("parser_version"), "pipeline": m.get("pipeline_version"), "engine": ENGINE_VERSION, "template_engine": m.get("template_engine")},
            "processing_config": m.get("processing_config") or CONFIG, "model_status": _model_status(),
            "advisor": {"llm": llm.available(), "offline_mode": not llm.available()["available"],
                        "how_to_enable": "pip install anthropic and set ANTHROPIC_API_KEY (or run `ant auth login`); optional — the advisor is complete without it"},
            "safety": {"remediation": "SIMULATED adapter only — no real infrastructure operations", "approval_required": True},
            "storage": {"data_dir": str(DATA_DIR), "processed": str(PROCESSED_DIR), "models": str(MODEL_DIR), "reports": str(REPORT_DIR)},
            "disclaimer": "Independent hackathon prototype. Not affiliated with or endorsed by Bosch."}
