"""LogPulse HTTP API (FastAPI). Serves the built frontend from /."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .config import (CONFIG, EXPECTED_FILENAME, FRONTEND_DIST, MODEL_DIR, PARSER_VERSION, PIPELINE_VERSION,
                     PROCESSED_DIR, RAW_DIR, REPORT_DIR, ensure_dirs)
from .pipeline import JOBS
from .store import STORE

PRODUCT = {
    "name": "LOGPULSE",
    "tagline": "Understand the Logs. Predict the Failure. Prevent the Incident.",
    "description": [
        "LogPulse is an AI-powered predictive incident intelligence platform designed to transform "
        "large-scale system logs into early-warning intelligence.",
        "It analyses system behaviour, identifies abnormal patterns, discovers event relationships, predicts "
        "future alert activity, explains probable causes and recommends appropriate preventive actions.",
    ],
    "pipeline": ["INGEST", "PARSE", "UNDERSTAND", "DETECT", "CORRELATE", "PREDICT", "EXPLAIN", "RECOMMEND"],
    "use_cases": [
        {"id": 1, "title": "Increasing errors before failure", "data": "REAL (BGL)"},
        {"id": 2, "title": "CPU and memory consumption rising before degradation", "data": "SYNTHETIC simulator (not in BGL)"},
        {"id": 3, "title": "Multiple service errors caused by one underlying issue", "data": "REAL (BGL)"},
        {"id": 4, "title": "Response-time spike before outage", "data": "SYNTHETIC simulator (not in BGL)"},
        {"id": 5, "title": "Normal periodic spikes versus genuine anomalies", "data": "REAL (BGL), synthetic only where labelled"},
    ],
    "versions": {"parser": PARSER_VERSION, "pipeline": PIPELINE_VERSION},
}

app = FastAPI(title="LogPulse API", version=PIPELINE_VERSION)
_CORS = [o.strip() for o in os.environ.get("LOGPULSE_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173,http://localhost:8000,http://127.0.0.1:8000").split(",") if o.strip()]
app.add_middleware(CORSMiddleware, allow_origins=_CORS, allow_methods=["GET", "POST"], allow_headers=["Content-Type", "Last-Event-ID"])
ensure_dirs()
JOBS.on_finish(STORE.load)


@app.on_event("startup")
def _startup():
    STORE.load()


def _read(p: Path):
    return json.load(open(p)) if p.exists() else None


# ----------------------------------------------------------------- identity
@app.get("/api/product")
def product():
    return PRODUCT


@app.get("/api/pipeline")
def pipeline_status():
    """Status of each pipeline stage, computed only from artefacts that actually exist."""
    m = _read(PROCESSED_DIR / "manifest.json")
    ps = _read(PROCESSED_DIR / "parser_stats.json")
    summ = _read(REPORT_DIR / "summary.json")
    pred = _read(REPORT_DIR / "prediction.json")
    anom = _read(REPORT_DIR / "anomaly.json")
    raw = [f for f in RAW_DIR.glob("*") if f.is_file()]

    def st(done, metrics, detail):
        return {"status": "complete" if done else "not_run", "metrics": metrics if done else [], "detail": detail}

    stages = {
        "INGEST": st(bool(m), [
            ("File", m["original_filename"]), ("Size", f"{m['file_size_bytes'] / 2**20:,.1f} MiB"),
            ("SHA-256", m["sha256"][:16] + "…"), ("Lines", f"{m['counts']['lines']:,}")] if m else [],
            "Original file stored unchanged; checksum and manifest recorded."),
        "PARSE": st(bool(ps and m), [
            ("Valid records", f"{m['counts']['valid_records']:,}"), ("Malformed", f"{m['counts']['malformed_records']:,}"),
            ("Recovered", f"{ps['status_counts'].get('recovered', 0):,}"),
            ("Alert records", f"{m['counts']['alert_records']:,}")] if ps and m else [],
            "Dedicated BGL parser; every record keeps line number, raw text and parse confidence."),
        "UNDERSTAND": st(bool(ps), [
            ("Event templates", f"{ps['n_templates']:,}"), ("Alert categories", len(m["alert_category_distribution"])),
            ("Midplanes", ps["n_midplanes"])] if ps and m else [],
            "Template mining assigns an event ID to every record."),
        "DETECT": st(bool(anom and summ), [
            ("Anomaly episodes", f"{sum(summ['anomaly_episodes'].values()):,}"),
            ("Best ROC-AUC (eval)", f"{max(v['pca_spe']['roc_auc'] for v in anom['views'].values()):.3f}")] if anom and summ else [],
            "Behavioural anomaly detection over time windows."),
        "CORRELATE": st(bool(summ), [
            ("Significant precursors", summ["relations"]["significant_precursors"]),
            ("Cascade rules", summ["relations"]["significant_cascades"])] if summ else [],
            "Statistically tested relationships between events."),
        "PREDICT": st(bool(pred), [
            ("Target", "major-incident onset, 60 min"),
            ("ROC-AUC (eval)", f"{pred['systems']['LogPulse GBM (primary)']['roc_auc']:.3f}")] if pred else [],
            "Chronological, leakage-free evaluation."),
        "EXPLAIN": st(STORE.loaded, [("Explanations", "available")] if STORE.loaded else [],
                      "Every score traceable to contributing events and original log lines."),
        "RECOMMEND": st(STORE.loaded, [("Knowledge base", "available")] if STORE.loaded else [],
                        "Preventive actions tied to detected patterns."),
    }
    return {"stages": [{"name": k, **v} for k, v in stages.items()],
            "dataset_present": any(f.name == EXPECTED_FILENAME for f in raw),
            "data_origin": "REAL" if m else None}


# ----------------------------------------------------------------- dataset (Part 1.3)
@app.get("/api/dataset/status")
def dataset_status():
    files = [{"name": f.name, "size_bytes": f.stat().st_size, "path": str(f)}
             for f in sorted(RAW_DIR.glob("*")) if f.is_file() and not f.name.endswith(".part")]
    return {
        "data_dir": str(RAW_DIR), "expected_filename": EXPECTED_FILENAME, "files": files,
        "ingested": STORE.ingested(), "analytics_ready": STORE.analytics_ready(), "loaded": STORE.loaded,
        "store_error": STORE.error, "job": JOBS.snapshot(),
        "manifest": _read(PROCESSED_DIR / "manifest.json"),
    }


@app.get("/api/dataset/manifest")
def manifest():
    m = _read(PROCESSED_DIR / "manifest.json")
    if not m:
        raise HTTPException(404, "Dataset not ingested yet")
    return m


@app.get("/api/dataset/parser-stats")
def parser_stats():
    s = _read(PROCESSED_DIR / "parser_stats.json")
    if not s:
        raise HTTPException(404, "Dataset not ingested yet")
    return s


class IngestRequest(BaseModel):
    filename: str = EXPECTED_FILENAME
    analytics: bool = True


@app.post("/api/dataset/ingest")
def ingest_local(req: IngestRequest):
    """Option B: ingest a file the user placed in the configured data directory."""
    path = (RAW_DIR / req.filename).resolve()
    if path.parent != RAW_DIR.resolve() or not path.is_file():
        raise HTTPException(404, f"{req.filename} not found in {RAW_DIR}")
    if not JOBS.start(path, analytics=req.analytics):
        raise HTTPException(409, "A processing job is already running")
    return JOBS.snapshot()


@app.post("/api/dataset/upload")
async def upload(file: UploadFile = File(...), start: bool = True):
    """Option A: upload BGL.log. Streamed to disk unchanged, checksum computed while writing."""
    if JOBS.snapshot()["status"] == "running":
        raise HTTPException(409, "A processing job is already running")
    import re as _re
    from .routes import MAX_BGL_UPLOAD
    name = os.path.basename((file.filename or EXPECTED_FILENAME).replace("\\", "/"))
    if not _re.fullmatch(r"[A-Za-z0-9._-]{1,100}\.log", name):
        raise HTTPException(400, "Expected a .log file (BGL.log); file names may contain only letters, digits, '.', '_' and '-'")
    tmp = RAW_DIR / (name + ".part")
    h = hashlib.sha256()
    size = 0
    first = True
    try:
        with open(tmp, "wb") as f:
            while chunk := await file.read(8 << 20):
                if first:
                    first = False
                    if bytes([0]) in chunk[:65536]:
                        raise HTTPException(400, "binary content rejected — BGL.log is a text file")
                size += len(chunk)
                if size > MAX_BGL_UPLOAD:
                    raise HTTPException(413, f"upload exceeds the {MAX_BGL_UPLOAD // 2**20} MiB limit (LOGPULSE_MAX_UPLOAD_MB)")
                f.write(chunk)
                h.update(chunk)
    except HTTPException:
        tmp.unlink(missing_ok=True)
        raise
    if size == 0:
        tmp.unlink(missing_ok=True)
        raise HTTPException(400, "empty file")
    final = RAW_DIR / name
    os.replace(tmp, final)
    if start:
        JOBS.start(final)
    return {"stored_as": str(final), "size_bytes": size, "sha256": h.hexdigest(), "job": JOBS.snapshot()}


@app.post("/api/analytics/run")
def analytics_run():
    if not STORE.ingested():
        raise HTTPException(400, "Ingest the dataset first")
    if not JOBS.start(None, analytics=True):
        raise HTTPException(409, "A processing job is already running")
    return JOBS.snapshot()


@app.get("/api/job")
def job():
    return JOBS.snapshot()


@app.get("/api/health")
def health():
    return {"ok": True, "loaded": STORE.loaded, "config": CONFIG.to_dict()}


# ----------------------------------------------------------------- use cases (Part 3)
from .usecases import simulators as SIM, uc1, uc3, uc5  # noqa: E402


def _need_store():
    if not STORE.loaded:
        raise HTTPException(409, "Analytics not ready — process BGL.log on the Dataset Setup page first")
    if not (PROCESSED_DIR / "uc1_forecast.parquet").exists():
        raise HTTPException(409, "Use-case artefacts missing — run the processing job again")


def _bad(e: Exception):
    raise HTTPException(400, str(e))


@app.get("/api/uc1/presets")
def uc1_presets():
    _need_store()
    return {"presets": uc1.presets(), "resolutions": uc1.RESOLUTIONS,
            "timeline": {"start": STORE.summary["t0_us"], "end": STORE.summary["t_end_us"]}}


@app.get("/api/uc1/analyze")
def uc1_analyze(start_us: int | None = None, end_us: int | None = None, incident_id: str | None = None,
                resolution: int = 5, baseline_hours: float = 24, z_threshold: float = 3.5, ewma_alpha: float = 0.3,
                persistence_k: int = 3, cusum_k: float = 0.5, cusum_h: float = 5.0):
    _need_store()
    if incident_id and (start_us is None or end_us is None):
        inc = STORE.incidents.loc[incident_id]
        start_us, end_us = int(inc.start_us - 3 * 3600e6), int(inc.end_us + 1800e6)
    if start_us is None or end_us is None:
        raise HTTPException(400, "Provide start_us/end_us or incident_id")
    try:
        return uc1.analyze(STORE, int(start_us), int(end_us), resolution, baseline_hours, z_threshold, ewma_alpha,
                           persistence_k, cusum_k, cusum_h, incident_id)
    except (ValueError, KeyError) as e:
        _bad(e)


@app.get("/api/uc2/inspection")
def uc2_inspection():
    _need_store()
    return SIM.inspection(STORE)["resource"]


@app.get("/api/uc2/simulate")
def uc2_simulate(seed: int = 42, duration_min: int = 480, initial_cpu: float = 35, initial_mem: float = 45,
                 growth_rate: float = 15, growth_start_min: int = 120, spike_intensity: float = 15,
                 noise: float = 2, degradation_threshold: float = 90):
    if not (60 <= duration_min <= 1440 and 0 <= initial_cpu <= 100 and 0 <= initial_mem <= 100 and noise >= 0):
        raise HTTPException(400, "Parameter out of range")
    return SIM.simulate_resources(seed=seed, duration_min=duration_min, initial_cpu=initial_cpu, initial_mem=initial_mem,
                                  growth_rate=growth_rate, growth_start_min=growth_start_min, spike_intensity=spike_intensity,
                                  noise=noise, degradation_threshold=degradation_threshold)


@app.get("/api/uc3/presets")
def uc3_presets():
    _need_store()
    return {"presets": uc3.presets(STORE)}


@app.get("/api/uc3/analyze")
def uc3_analyze(incident_id: str, lookback_min: int = 60, max_focus_min: int = 120, delta_min: int = 5):
    _need_store()
    try:
        return uc3.analyze(STORE, incident_id, lookback_min, max_focus_min, delta_min)
    except (ValueError, KeyError) as e:
        _bad(e)


@app.get("/api/uc3/evidence")
def uc3_evidence(incident_id: str, node_id: str, lookback_min: int = 60, max_focus_min: int = 120):
    _need_store()
    try:
        return uc3.evidence(STORE, incident_id, node_id, lookback_min, max_focus_min)
    except (ValueError, KeyError, StopIteration) as e:
        _bad(e)


@app.get("/api/uc4/inspection")
def uc4_inspection():
    _need_store()
    return SIM.inspection(STORE)["latency"]


@app.get("/api/uc4/simulate")
def uc4_simulate(seed: int = 11, duration_min: int = 240, base_p50_ms: float = 120, requests_per_min: int = 400,
                 degradation_start_min: int = 120, growth_pct_per_min: float = 1.5, noise: float = 0.05,
                 outage_p99_ms: float = 1500):
    if not (60 <= duration_min <= 1440 and 50 <= requests_per_min <= 5000):
        raise HTTPException(400, "Parameter out of range")
    return SIM.simulate_latency(seed=seed, duration_min=duration_min, base_p50_ms=base_p50_ms, requests_per_min=requests_per_min,
                                degradation_start_min=degradation_start_min, growth_pct_per_min=growth_pct_per_min,
                                noise=noise, outage_p99_ms=outage_p99_ms)


@app.get("/api/uc5/analyze")
def uc5_analyze(example: str | None = None, center_hour: int | None = None, days: int = 3):
    _need_store()
    try:
        return uc5.analyze(STORE, example, center_hour, days)
    except (ValueError, KeyError, IndexError) as e:
        _bad(e)


@app.get("/api/uc5/synthetic")
def uc5_synthetic(seed: int = 7, spike_hour: int = 2, spike_amplitude: float = 1.6, noise: float = 0.25,
                  anomaly_day: int = 16, anomaly_hour: int = 14, anomaly_amplitude: float = 2.0):
    return uc5.synthetic(seed=seed, spike_hour=spike_hour, spike_amplitude=spike_amplitude, noise=noise,
                         anomaly_day=anomaly_day, anomaly_hour=anomaly_hour, anomaly_amplitude=anomaly_amplitude)


@app.get("/api/evidence/line/{line_no}")
def evidence_line(line_no: int, context: int = 5):
    _need_store()
    return {"records": STORE.records("line_no between ? and ?", [line_no - context, line_no + context], 2 * context + 1)}


# ----------------------------------------------------------------- PART 4: core engine
from .engine import templates as ENG_T, features as ENG_F, anomaly as ENG_A, predict as ENG_P, RESOLUTIONS, HORIZONS


def _engine_ready(path: Path):
    if not path.exists():
        raise HTTPException(409, "Core engine artefacts not built yet. Run analytics (or POST /api/engine/build).")


@app.get("/api/engine/status")
def engine_status():
    files = {"features": [str(ENG_F.path(r).name) for r in RESOLUTIONS if ENG_F.path(r).exists()],
             "anomaly_report": (REPORT_DIR / "anomaly_engine.json").exists(),
             "predict_model": (MODEL_DIR / "predict_engine.joblib").exists()}
    return {"resolutions": RESOLUTIONS, "horizons": HORIZONS, "artefacts": files,
            "detectors": [c().info() for c in ENG_A.DETECTORS.values()], "metrics": ENG_A.UNIVARIATE_METRICS}


@app.get("/api/engine/templates")
def engine_templates():
    _need_store()
    return {"summary": ENG_T.summary(STORE), "templates": ENG_T.table(STORE)}


@app.get("/api/engine/templates/{event_id}")
def engine_template(event_id: str):
    _need_store()
    try:
        return ENG_T.detail(STORE, event_id)
    except (KeyError, ValueError) as e:
        _bad(e)


@app.get("/api/engine/features")
def engine_features(resolution: int = 5):
    _engine_ready(ENG_F.path(resolution))
    rep = ENG_F.report()
    return {"report": {k: v for k, v in rep.items() if k != "catalog"}, "stats": ENG_F.stats(resolution),
            "preview": ENG_F.preview(resolution, int(STORE.summary["discovery_end_us"]) if STORE.loaded else None)}


@app.get("/api/engine/features/series")
def engine_feature_series(resolution: int = 5, cols: str = "events,severe", start_us: int | None = None,
                          end_us: int | None = None, max_points: int = 1500):
    _engine_ready(ENG_F.path(resolution))
    return ENG_F.series(resolution, cols.split(","), start_us, end_us, min(max_points, 5000))


@app.get("/api/engine/anomaly/benchmark")
def engine_anomaly_benchmark():
    _engine_ready(REPORT_DIR / "anomaly_engine.json")
    return json.load(open(REPORT_DIR / "anomaly_engine.json", encoding="utf-8"))


@app.get("/api/engine/anomaly/run")
def engine_anomaly_run(resolution: int = 5, detector: str = "robust_z", metric: str = "severe", params: str = "{}",
                       start_us: int | None = None, end_us: int | None = None, limit: int = 300):
    _need_store()
    _engine_ready(ENG_F.path(resolution))
    try:
        r = ENG_A.run(STORE, resolution, detector, metric, json.loads(params), start_us, end_us)
    except (ValueError, KeyError, json.JSONDecodeError) as e:
        _bad(e)
    r["anomalies_total_shown"] = len(r["anomalies"])
    r["anomalies"] = sorted(r["anomalies"], key=lambda a: -a["severity_ratio"])[:limit]
    return r


@app.get("/api/engine/anomaly/detail")
def engine_anomaly_detail(anomaly_id: str, resolution: int, detector: str, metric: str = "severe", params: str = "{}"):
    _need_store()
    try:
        return ENG_A.detail(STORE, anomaly_id, resolution, detector, metric, json.loads(params))
    except (ValueError, KeyError, json.JSONDecodeError) as e:
        _bad(e)


@app.get("/api/engine/predict/report")
def engine_predict_report():
    _engine_ready(REPORT_DIR / "predict_engine.json")
    return ENG_P.report()


@app.get("/api/engine/predict")
def engine_predict(t: str | None = None, t_us: int | None = None, horizon: int = 30):
    _need_store()
    _engine_ready(MODEL_DIR / "predict_engine.joblib")
    if t_us is None:
        if not t:
            raise HTTPException(400, "Provide t (ISO time, UTC) or t_us")
        from datetime import datetime
        try:
            t_us = int(datetime.fromisoformat(t.replace("Z", "+00:00")).timestamp() * 1_000_000)
        except ValueError as e:
            _bad(e)
    return ENG_P.predict(STORE, int(t_us), horizon)


@app.post("/api/engine/build")
def engine_build():
    _need_store()
    from .engine import build
    return build.run(STORE)


# ----------------------------------------------------------------- PART 5: risk intelligence
from .engine import risk as ENG_R


def _to_us(t: str) -> int:
    from datetime import datetime
    try:
        return int(datetime.fromisoformat(t.replace("Z", "+00:00")).timestamp() * 1_000_000)
    except ValueError as e:
        _bad(e)


@app.get("/api/risk/report")
def risk_report():
    _engine_ready(REPORT_DIR / "risk.json")
    rep = ENG_R.report()
    det = rep["major_incident_lead"]["detail"]
    inc = STORE.incidents if STORE.loaded else None
    examples = []
    if inc is not None:
        def ex(status, k):
            for d in det:
                if d["status"] == status and len([e for e in examples if e["kind"] == status]) < k:
                    r = inc.loc[d["incident"]]
                    examples.append({"kind": status, "label": f"{d['incident']} — {status}", "incident": d["incident"],
                                     "start": int(r.start_us - 6 * 3600e6), "end": int(r.end_us + 2 * 3600e6), "focus": int(r.start_us)})
        ex("warned", 2)
        ex("no HIGH/CRITICAL before start", 2)
    rep["examples"] = examples
    return rep


@app.get("/api/risk/timeline")
def risk_timeline(start_us: int, end_us: int, max_points: int = 2000):
    _engine_ready(REPORT_DIR / "risk.json")
    return ENG_R.timeline(start_us, end_us, min(max_points, 5000))


@app.get("/api/risk/explain")
def risk_explain(t: str | None = None, t_us: int | None = None):
    _need_store()
    _engine_ready(REPORT_DIR / "risk.json")
    return ENG_R.explain(STORE, t_us if t_us is not None else _to_us(t or ""))


# ----------------------------------------------------------------- PART 6: correlation engine
from .engine import correlation as ENG_C


@app.get("/api/corr/summary")
def corr_summary():
    _engine_ready(REPORT_DIR / "correlation.json")
    return ENG_C.summary()


@app.get("/api/corr/list")
def corr_list(method: str | None = None, q: str | None = None, replicated: bool | None = None,
              hide_same_report: bool = True, limit: int = 200):
    _engine_ready(REPORT_DIR / "correlation.json")
    return ENG_C.table(method, q, replicated, min(limit, 2000), None, hide_same_report)


@app.get("/api/corr/graph")
def corr_graph(methods: str = "", max_edges: int = 220, replicated_only: bool = False, hide_same_report: bool = True):
    _engine_ready(REPORT_DIR / "correlation.json")
    return ENG_C.overview([m for m in methods.split(",") if m] or None, min(max_edges, 800), replicated_only, hide_same_report)


@app.get("/api/corr/node")
def corr_node(id: str, hide_same_report: bool = False):
    _need_store()
    try:
        return ENG_C.ego(STORE, id, hide_same_report)
    except (KeyError, ValueError) as e:
        _bad(e)


@app.get("/api/corr/evidence")
def corr_evidence(id: str):
    _need_store()
    try:
        return ENG_C.evidence(STORE, id)
    except (KeyError, ValueError) as e:
        _bad(e)


@app.get("/api/corr/extras")
def corr_extras():
    _engine_ready(REPORT_DIR / "correlation.json")
    _, ex, _ = ENG_C.load()
    w = ex["windows"]
    return {"patterns": ex["patterns"], "windows": sorted(w, key=lambda x: -x["max_simultaneous"])[:200], "windows_total": len(w)}


# ----------------------------------------------------------------- RCA engine (Part 7)
from .engine import rca as ENG_RCA, recommend as ENG_REC  # noqa: E402


def _inc(incident_id: str):
    _need_store()
    _engine_ready(REPORT_DIR / "correlation.json")
    if incident_id not in STORE.incidents.index:
        raise HTTPException(404, f"unknown incident {incident_id}")


@app.get("/api/rca/incidents")
def rca_incidents(major_only: bool = False):
    _need_store()
    rows = ENG_RCA.index(STORE)
    return {"incidents": [r for r in rows if r["major"] or not major_only], "data_origin": "REAL"}


@app.get("/api/rca/analyze")
def rca_analyze(id: str, lookback_min: int = 60):
    _inc(id)
    if not 10 <= lookback_min <= 240:
        _bad(ValueError("lookback_min must be 10–240"))
    return ENG_RCA.cached(id, lookback_min)


@app.get("/api/rca/records")
def rca_records(id: str, node: str, lookback_min: int = 60):
    _inc(id)
    try:
        return ENG_RCA.records(STORE, id, node, lookback_min)
    except (KeyError, ValueError, StopIteration) as e:
        _bad(ValueError(f"bad node {node}: {e}"))


# ----------------------------------------------------------------- Recommendation engine (Part 8)
class Transition(BaseModel):
    to: str
    actor: str = "operator"
    note: str = ""
    simulate_failure: bool = False


@app.get("/api/rec/catalogue")
def rec_catalogue():
    return ENG_REC.catalogue()


@app.post("/api/rec/generate")
def rec_generate(id: str):
    _inc(id)
    return ENG_REC.generate(STORE, id)


@app.get("/api/rec/list")
def rec_list(incident_id: str | None = None, status: str | None = None):
    return ENG_REC.listing(incident_id, status)


@app.post("/api/rec/{rec_id}/transition")
def rec_transition(rec_id: str, body: Transition):
    _need_store()
    if body.to not in ENG_REC.STATUSES:
        _bad(ValueError(f"unknown status {body.to}"))
    try:
        return ENG_REC.transition(rec_id, body.to, body.actor, body.note, body.simulate_failure)
    except KeyError:
        raise HTTPException(404, f"unknown recommendation {rec_id}")
    except ValueError as e:
        _bad(e)


# ----------------------------------------------------------------- Multi-agent system (Part 9)
from fastapi import Header  # noqa: E402
from fastapi.responses import StreamingResponse  # noqa: E402
from .agents import supervisor as AG  # noqa: E402


class AgentRunReq(BaseModel):
    incident_id: str
    analysis_time: str | None = None
    fault: dict | None = None


class AskReq(BaseModel):
    question: str


@app.get("/api/agents/graph")
def agents_graph():
    return AG.graph_description()


@app.post("/api/agents/run")
def agents_run(body: AgentRunReq):
    _inc(body.incident_id)
    t = _to_us(body.analysis_time) if body.analysis_time else None
    if body.fault and body.fault.get("kind") not in ("transient", "fatal"):
        _bad(ValueError("fault.kind must be 'transient' or 'fatal'"))
    return {"workflow_id": AG.start(body.incident_id, t, body.fault)}


@app.get("/api/agents/runs")
def agents_runs():
    return {"runs": AG.list_runs()}


@app.get("/api/agents/runs/{wf}")
def agents_get(wf: str):
    try:
        return AG.get(wf)
    except KeyError:
        raise HTTPException(404, f"unknown workflow {wf}")


@app.get("/api/agents/runs/{wf}/trace")
def agents_trace(wf: str):
    try:
        return {"workflow_id": wf, "events": AG.trace(wf)}
    except KeyError:
        raise HTTPException(404, f"unknown workflow {wf}")


@app.get("/api/agents/runs/{wf}/events")
def agents_events(wf: str, after: int = 0, last_event_id: str | None = Header(default=None)):
    try:
        AG.trace(wf)
    except KeyError:
        raise HTTPException(404, f"unknown workflow {wf}")
    start = int(last_event_id) if last_event_id and last_event_id.isdigit() else after
    return StreamingResponse(AG.stream(wf, start), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/agents/runs/{wf}/ask")
def agents_ask(wf: str, body: AskReq):
    try:
        return AG.ask(wf, body.question)
    except KeyError:
        raise HTTPException(404, f"unknown workflow {wf}")


@app.get("/api/agents/logs")
def agents_logs(workflow_id: str | None = None, limit: int = 200):
    if not AG.LOG_PATH.exists():
        return {"lines": []}
    out = []
    for l in AG.LOG_PATH.read_text(encoding="utf-8").splitlines()[-5000:]:
        try:
            d = json.loads(l)
        except ValueError:
            continue
        if not workflow_id or d.get("workflow_id") == workflow_id:
            out.append(d)
    return {"path": str(AG.LOG_PATH), "lines": out[-limit:]}


# ----------------------------------------------------------------- AI Incident Advisor (Part 10)
import threading as _th  # noqa: E402
import time as _time  # noqa: E402
from .advisor import engine as ADV, llm as ADV_LLM, retrieval as ADV_RET  # noqa: E402

_ADV_STATE = {"index": "not built"}


def _warm_advisor():
    try:
        _ADV_STATE["index"] = "building"
        ADV_RET.build(STORE)
        _ADV_STATE["index"] = "ready"
    except Exception as e:  # noqa: BLE001
        _ADV_STATE["index"] = f"failed: {type(e).__name__}: {e}"


@app.on_event("startup")
def _advisor_startup():
    if STORE.loaded:
        _th.Thread(target=_warm_advisor, daemon=True).start()


class AdvisorAsk(BaseModel):
    question: str
    session_id: str | None = None
    incident_id: str | None = None
    use_llm: bool = True


@app.get("/api/advisor/status")
def advisor_status():
    _need_store()
    st = {"llm": ADV_LLM.available(), "index": _ADV_STATE["index"], "offline_mode": not ADV_LLM.available()["available"],
          "default_incident": ADV.default_incident(), "suggested": ADV.SUGGESTED}
    if _ADV_STATE["index"] == "ready":
        st["retrieval"] = ADV_RET.status(STORE)
    return st


@app.post("/api/advisor/ask")
def advisor_ask(body: AdvisorAsk):
    _need_store()
    if body.incident_id:
        _inc(body.incident_id)
    if not body.question.strip():
        _bad(ValueError("empty question"))
    try:
        return ADV.answer(body.question, body.session_id, body.incident_id, body.use_llm)
    except KeyError as e:
        raise HTTPException(404, f"unknown {e}")


def _sse(event: str, obj) -> str:
    return f"event: {event}\ndata: {json.dumps(obj, default=str)}\n\n"


@app.get("/api/advisor/stream")
def advisor_stream(question: str, session_id: str | None = None, incident_id: str | None = None, use_llm: bool = True):
    """Server-Sent Events: 'meta' (intent, citations, records), 'token' (text chunks), 'done' (full answer)."""
    _need_store()
    if incident_id:
        _inc(incident_id)

    def gen():
        yield _sse("status", {"stage": "retrieving evidence"})
        try:
            a = ADV.answer(question, session_id, incident_id, use_llm)
        except Exception as e:  # noqa: BLE001
            yield _sse("error", {"error": f"{type(e).__name__}: {e}"})
            return
        meta = {k: a[k] for k in ("answer_id", "session_id", "incident_id", "intent", "mode", "citations", "related_events", "llm", "retrieval", "grounded")}
        yield _sse("meta", meta)
        words = a["text"].split(" ")
        for i in range(0, len(words), 3):
            yield _sse("token", {"t": " ".join(words[i:i + 3]) + " "})
            _time.sleep(0.012)
        yield _sse("done", a)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/advisor/search")
def advisor_search(q: str, types: str | None = None, k: int = 8):
    _need_store()
    return ADV_RET.search(STORE, q, k, types=types.split(",") if types else None)


@app.get("/api/advisor/session/{sid}")
def advisor_session(sid: str):
    return ADV.session_info(sid)


# ----------------------------------------------------------------- Part 11/12 dashboard
from . import dashboard as DASH  # noqa: E402


def _filters(q, levels, categories, node, component, event_id, start, end, alerts_only, parse_status):
    return {"q": q, "levels": levels.split(",") if levels else None, "categories": categories.split(",") if categories else None,
            "node": node, "component": component, "event_id": event_id, "start_us": _to_us(start) if start else None,
            "end_us": _to_us(end) if end else None, "alerts_only": alerts_only, "parse_status": parse_status}


@app.get("/api/dash/overview")
def dash_overview():
    _need_store()
    return DASH.overview(STORE)


@app.get("/api/dash/facets")
def dash_facets():
    _need_store()
    return DASH.facets(STORE)


@app.get("/api/dash/logs")
def dash_logs(q: str | None = None, levels: str | None = None, categories: str | None = None, node: str | None = None,
              component: str | None = None, event_id: str | None = None, start: str | None = None, end: str | None = None,
              alerts_only: bool = False, parse_status: str | None = None, page: int = 1, page_size: int = 50, order: str = "asc"):
    _need_store()
    try:
        return DASH.logs_search(STORE, _filters(q, levels, categories, node, component, event_id, start, end, alerts_only, parse_status), page, page_size, order)
    except ValueError as e:
        _bad(e)


@app.get("/api/dash/logs/export")
def dash_logs_export(q: str | None = None, levels: str | None = None, categories: str | None = None, node: str | None = None,
                     component: str | None = None, event_id: str | None = None, start: str | None = None, end: str | None = None,
                     alerts_only: bool = False, parse_status: str | None = None):
    _need_store()
    try:
        f = _filters(q, levels, categories, node, component, event_id, start, end, alerts_only, parse_status)
        DASH._where(f)
    except ValueError as e:
        _bad(e)
    return StreamingResponse(DASH.export_csv(STORE, f), media_type="text/csv",
                             headers={"Content-Disposition": "attachment; filename=bgl_logs_export.csv"})


@app.get("/api/dash/record/{line_no}")
def dash_record(line_no: int):
    _need_store()
    try:
        return DASH.record(STORE, line_no)
    except KeyError:
        raise HTTPException(404, f"no record at line {line_no}")


@app.get("/api/dash/events")
def dash_events():
    _need_store()
    return DASH.events_intel(STORE)


@app.get("/api/dash/predict/series")
def dash_predict_series(h: int = 60, start: str | None = None, end: str | None = None):
    _need_store()
    _engine_ready(MODEL_DIR / "predict_engine.joblib")
    e = _to_us(end) if end else int(STORE.summary["t_end_us"])
    s = _to_us(start) if start else e - 3 * 86_400_000_000
    try:
        return DASH.predict_series(h, s, e)
    except ValueError as ex:
        _bad(ex)


@app.get("/api/dash/evaluation")
def dash_evaluation():
    _need_store()
    return DASH.evaluation(STORE)


@app.get("/api/dash/settings")
def dash_settings():
    _need_store()
    return DASH.settings(STORE)


# ----------------------------------------------------------------- Part 13 evaluation + Part 14 Day 1
from . import evaluation as EVAL, day1 as DAY1  # noqa: E402
from fastapi.responses import PlainTextResponse  # noqa: E402

_JOBS2: dict = {"eval": {"status": "idle"}, "day1": {"status": "idle"}}


def _bg(kind: str, fn):
    if _JOBS2[kind].get("status") == "running":
        raise HTTPException(409, f"{kind} job already running")
    st = _JOBS2[kind] = {"status": "running", "progress": 0.0, "message": "starting", "started_at": _time.time()}

    def work():
        try:
            fn(STORE, lambda f, m: st.update(progress=f, message=m))
            st.update(status="completed", progress=1.0)
        except Exception as e:  # noqa: BLE001
            st.update(status="failed", message=f"{type(e).__name__}: {e}")
        st["seconds"] = round(_time.time() - st["started_at"], 1)
    _th.Thread(target=work, daemon=True).start()
    return st


@app.get("/api/eval/report")
def eval_report():
    r = EVAL.load()
    return {"available": r is not None, "report": r, "operational": EVAL.load_ops(), "job": _JOBS2["eval"]}


@app.post("/api/eval/run")
def eval_run():
    _need_store()
    _engine_ready(PROCESSED_DIR / "features_5m.parquet")
    return _bg("eval", EVAL.run)


@app.get("/api/eval/job")
def eval_job():
    return _JOBS2["eval"]


@app.get("/api/day1")
def day1_report():
    r = DAY1.load()
    return {"available": r is not None, "report": r, "job": _JOBS2["day1"]}


@app.post("/api/day1/run")
def day1_run():
    _need_store()
    return _bg("day1", DAY1.run)


@app.get("/api/day1/job")
def day1_job():
    return _JOBS2["day1"]


@app.get("/api/day1/report.md")
def day1_md():
    if not DAY1.DAY1_MD.exists():
        raise HTTPException(404, "Day-1 report not generated yet")
    return PlainTextResponse(DAY1.DAY1_MD.read_text(encoding="utf-8"), media_type="text/markdown",
                             headers={"Content-Disposition": "attachment; filename=logpulse_day1_report.md"})


@app.get("/api/day1/catalogue.csv")
def day1_catalogue():
    _need_store()
    return PlainTextResponse(DAY1.catalogue_csv(STORE), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=bgl_event_catalogue.csv"})


# ----------------------------------------------------------------- Part 15–20 (end-to-end, differentiators, REST surface, DB, security)
from .routes import install as _install_security, router as _ROUTER_V2, startup_recovery as _startup_recovery  # noqa: E402

_install_security(app)
app.include_router(_ROUTER_V2)


@app.on_event("startup")
def _recovery():
    _startup_recovery()


# ----------------------------------------------------------------- frontend
if FRONTEND_DIST.exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

    @app.get("/{path:path}")
    def spa(path: str):
        root = FRONTEND_DIST.resolve()
        f = (FRONTEND_DIST / path).resolve()
        if path and f.is_relative_to(root) and f.is_file():          # path-traversal safe
            return FileResponse(f)
        if path.startswith("api/"):
            raise HTTPException(404, f"no API route /{path}")
        return FileResponse(FRONTEND_DIST / "index.html")
