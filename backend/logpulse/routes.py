"""Part 15–20: end-to-end + differentiator endpoints, the Part 18 required REST surface, database endpoints and the
security / reliability layer (size limits, safe uploads, audit log, error logging, security headers, SPA path safety).

Every list endpoint returns the same envelope: {items, total, page, page_size, pages} with page ≥ 1 and 1 ≤ page_size ≤ 500.
Every request body is a Pydantic model with bounded fields; invalid input → 422 (FastAPI) or 400 with a message.
"""
from __future__ import annotations

import base64
import hmac
import json
import logging
import os
import re
import threading
import time
import traceback
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from typing import Any, Literal

from fastapi import APIRouter, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import and_, func, select

from . import advanced as AD
from . import db as DB
from .config import DATA_DIR, MODEL_DIR, PROCESSED_DIR, REPORT_DIR
from .store import STORE, iso

router = APIRouter()
MIN_US = 60_000_000
MAX_JSON_BODY = int(os.environ.get("LOGPULSE_MAX_JSON_BYTES", 1 << 20))            # 1 MiB for JSON bodies
MAX_BGL_UPLOAD = int(os.environ.get("LOGPULSE_MAX_UPLOAD_MB", 2048)) * 2 ** 20      # BGL.log is ~709 MiB
UPLOAD_PATHS = ("/api/dataset/upload", "/api/custom/analyze")
LOG_DIR = DATA_DIR / "logs"

# ------------------------------------------------------------------------------------------------ error logging
LOG_DIR.mkdir(parents=True, exist_ok=True)
ERRLOG = logging.getLogger("logpulse.api")
if not ERRLOG.handlers:
    h = RotatingFileHandler(LOG_DIR / "api_errors.log", maxBytes=5 << 20, backupCount=3, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    ERRLOG.addHandler(h)
    ERRLOG.setLevel(logging.INFO)


def _password_ok(header: str | None) -> bool:
    """HTTP Basic auth check against LOGPULSE_PASSWORD (any user name). Constant-time comparison."""
    pw = os.environ.get("LOGPULSE_PASSWORD", "")
    if not header or not header.lower().startswith("basic "):
        return False
    try:
        _, _, given = base64.b64decode(header[6:].strip(), validate=True).decode("utf-8").partition(":")
    except (ValueError, UnicodeDecodeError):
        return False
    return hmac.compare_digest(given.encode(), pw.encode())


def install(app):
    """Attach middleware + handlers. Must be called before the SPA catch-all route is registered."""

    @app.middleware("http")
    async def guard(request: Request, call_next):
        t0 = time.perf_counter()
        path = request.url.path
        # Optional site password (deployments): set LOGPULSE_PASSWORD. The health check stays open for the platform's probe.
        if os.environ.get("LOGPULSE_PASSWORD") and path != "/api/health" and not _password_ok(request.headers.get("authorization")):
            return Response("Password required", status_code=401, headers={"WWW-Authenticate": 'Basic realm="LOGPULSE", charset="UTF-8"'})
        cl = request.headers.get("content-length")
        if request.method in ("POST", "PUT", "PATCH") and cl and cl.isdigit():
            limit = MAX_BGL_UPLOAD if path == "/api/dataset/upload" else AD.CUSTOM_MAX_BYTES + 65536 if path == "/api/custom/analyze" else MAX_JSON_BODY
            if int(cl) > limit:
                return JSONResponse({"detail": f"request body too large ({int(cl):,} bytes > {limit:,})"}, status_code=413)
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        if not path.startswith(("/api/", "/docs", "/redoc", "/openapi.json")):
            resp.headers.setdefault("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                                                               "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'")
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and path.startswith("/api/"):
            threading.Thread(target=DB.audit, kwargs=dict(action=_action(path), method=request.method, path=path, status_code=resp.status_code,
                                                          client=request.client.host if request.client else None,
                                                          detail={"ms": round((time.perf_counter() - t0) * 1000)}), daemon=True).start()
        return resp

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        eid = f"ERR-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S%f')}"
        ERRLOG.error("%s %s %s\n%s", eid, request.method, request.url.path, "".join(traceback.format_exception(exc)))
        return JSONResponse({"detail": "internal error — details were written to the server error log", "error_id": eid}, status_code=500)


def _action(path: str) -> str:
    p = [x for x in path.split("/") if x][1:4]
    return ".".join(re.sub(r"[^a-z0-9_-]", "", x.lower())[:20] for x in p if not re.match(r"^(REC|INC|WF|SCN|PRED|ANM)-", x, re.I)) or "api"


# ------------------------------------------------------------------------------------------------ helpers
def _need():
    if not STORE.loaded:
        raise HTTPException(409, "Analytics not ready — process BGL.log on the Dataset Setup page first")


def _inc(iid: str):
    _need()
    if iid not in STORE.incidents.index:
        raise HTTPException(404, f"unknown incident {iid}")


def _to_us(t: str) -> int:
    try:
        d = datetime.fromisoformat(t.replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return int(d.timestamp() * 1_000_000)
    except ValueError as e:
        raise HTTPException(400, f"invalid ISO time {t!r}: {e}")


def _page(items: list, total: int, page: int, size: int) -> dict:
    return {"items": items, "total": int(total), "page": page, "page_size": size, "pages": (int(total) + size - 1) // size}


PageQ = Query(1, ge=1, le=1_000_000)
SizeQ = Query(50, ge=1, le=500)


def _row(o) -> dict:
    d = {c.name: getattr(o, c.name) for c in o.__table__.columns}
    for k, v in list(d.items()):
        if k.endswith("_us") and isinstance(v, int) and v > 10 ** 14:
            d[k.replace("_us", "")] = iso(v)
        if isinstance(v, datetime):
            d[k] = v.isoformat()
    return d


_JOBS: dict[str, dict] = {}


def _job(key: str, fn, *a):
    j = _JOBS.get(key)
    if j and j["status"] == "running":
        return j
    st = _JOBS[key] = {"key": key, "status": "running", "progress": 0.0, "message": "starting", "started_at": time.time()}

    def work():
        try:
            st["result_ref"] = fn(*a, st)
            st.update(status="completed", progress=1.0, message="done")
        except Exception as e:  # noqa: BLE001
            ERRLOG.error("job %s failed\n%s", key, traceback.format_exc())
            st.update(status="failed", message=f"{type(e).__name__}: {e}")
        st["seconds"] = round(time.time() - st["started_at"], 1)
    threading.Thread(target=work, daemon=True).start()
    return st


# ================================================================================================ Part 15 end-to-end
E2E_DIR = REPORT_DIR / "e2e"
DEMO_DEFAULT = "INC-0485"


@router.get("/api/demo/incidents")
def demo_incidents():
    """Major incidents in the held-out evaluation (test) period — what the end-to-end demo is run on."""
    _need()
    import joblib
    t0 = t1 = None
    if AD.SHAP_PATH.exists():
        S = joblib.load(AD.SHAP_PATH)
        t0, t1 = int(S["t_issue"][0]), int(S["t_issue"][-1])
    inc = STORE.incidents
    m = inc[inc.major & ((inc.start_us > t0) if t0 else True) & ((inc.start_us < t1) if t1 else True)]
    return {"default": DEMO_DEFAULT if DEMO_DEFAULT in m.index else (m.index[0] if len(m) else None), "test_period": [iso(t0), iso(t1)] if t0 else None,
            "incidents": [{"id": r.id, "onset": iso(int(r.start_us)), "category": r.category, "alert_records": int(r.n_records), "midplanes": int(r.n_midplanes),
                           "cached": (E2E_DIR / f"{r.id}.json").exists()} for r in m.sort_values("start_us").itertuples()]}


class E2EReq(BaseModel):
    incident_id: str = Field(pattern=r"^INC-\d{4}$")
    use_llm: bool = False


def _run_e2e(iid, use_llm, st):
    st["message"] = "running pipeline stages"
    r = AD.e2e(STORE, iid, use_llm)
    E2E_DIR.mkdir(parents=True, exist_ok=True)
    (E2E_DIR / f"{iid}.json").write_text(json.dumps(r, default=str), encoding="utf-8")
    try:
        DB.save_rca(iid, __import__("logpulse.engine.rca", fromlist=["cached"]).cached(iid, 60))
        DB.save_scenario("E2E", "REAL", {"incident_id": iid}, {"stages": [{"id": s["id"], "ms": s["ms"], "summary": s["summary"]} for s in r["stages"]]}, r["total_ms"])
    except Exception:  # noqa: BLE001
        ERRLOG.warning("e2e persistence failed for %s\n%s", iid, traceback.format_exc())
    return iid


@router.post("/api/e2e/run")
def e2e_run(body: E2EReq):
    _inc(body.incident_id)
    return _job(f"e2e:{body.incident_id}", _run_e2e, body.incident_id, body.use_llm)


@router.get("/api/e2e/job")
def e2e_job(incident_id: str):
    return _JOBS.get(f"e2e:{incident_id}", {"status": "idle"})


@router.get("/api/e2e")
def e2e_get(incident_id: str):
    _inc(incident_id)
    p = E2E_DIR / f"{incident_id}.json"
    if not p.exists():
        return {"available": False, "job": _JOBS.get(f"e2e:{incident_id}", {"status": "idle"})}
    return {"available": True, "report": json.loads(p.read_text(encoding="utf-8"))}


@router.get("/api/e2e/report.md")
def e2e_md(incident_id: str):
    _inc(incident_id)
    p = E2E_DIR / f"{incident_id}.json"
    if not p.exists():
        raise HTTPException(404, "run the end-to-end analysis first")
    from . import narrative as NAR
    md = NAR.with_summary(json.loads(p.read_text(encoding="utf-8"))["report_markdown"], NAR.cached("report", incident_id))
    return PlainTextResponse(md, media_type="text/markdown",
                             headers={"Content-Disposition": f"attachment; filename=logpulse_{incident_id}_report.md"})


# ================================================================================================ LLM narratives (on request)
@router.get("/api/llm/status")
def llm_status():
    from .advisor import llm as LLM
    return LLM.available()


@router.get("/api/llm/rca/{incident_id}")
def llm_rca_get(incident_id: str):
    _inc(incident_id)
    from . import narrative as NAR
    return {"cached": NAR.cached("rca", incident_id)}


@router.post("/api/llm/rca/{incident_id}")
def llm_rca_run(incident_id: str):
    _need(); _inc(incident_id)
    from . import narrative as NAR
    r = NAR.explain_rca(STORE, incident_id)
    DB.audit("llm_rca", "POST", f"/api/llm/rca/{incident_id}", detail={"accepted": r.get("accepted"), "reason": r.get("reason"), "model": r.get("model")})
    return {"cached": r}


@router.get("/api/llm/report/{incident_id}")
def llm_report_get(incident_id: str):
    _inc(incident_id)
    from . import narrative as NAR
    return {"cached": NAR.cached("report", incident_id)}


@router.post("/api/llm/report/{incident_id}")
def llm_report_run(incident_id: str):
    _inc(incident_id)
    p = E2E_DIR / f"{incident_id}.json"
    if not p.exists():
        raise HTTPException(409, "run the end-to-end analysis first")
    from . import narrative as NAR
    r = NAR.executive_summary(incident_id, json.loads(p.read_text(encoding="utf-8")))
    DB.audit("llm_report", "POST", f"/api/llm/report/{incident_id}", detail={"accepted": r.get("accepted"), "reason": r.get("reason"), "model": r.get("model")})
    return {"cached": r}


# ================================================================================================ Part 16 differentiators
@router.get("/api/drilldown")
def drilldown(t: str, horizon: int = Query(15, ge=5, le=60)):
    if horizon not in (5, 15, 30, 60):
        raise HTTPException(400, "horizon must be 5, 15, 30 or 60")
    _need()
    return AD.drilldown(STORE, _to_us(t), horizon)


@router.get("/api/similarity")
def similarity(incident_id: str, k: int = Query(10, ge=1, le=50), earlier_only: bool = True):
    _inc(incident_id)
    return AD.similarity(STORE, incident_id, k, earlier_only)


class ReplayReq(BaseModel):
    pre_min: int = Field(60, ge=15, le=240)
    post_min: int = Field(60, ge=15, le=240)
    run_agents: bool = True


def _run_replay(iid, pre, post, agents, st):
    st["message"] = "computing frames" + (" and running the agent workflow" if agents else "")
    AD.replay(STORE, iid, pre, post, agents)
    return iid


@router.post("/api/replay/{incident_id}")
def replay_run(incident_id: str, body: ReplayReq):
    _inc(incident_id)
    return _job(f"replay:{incident_id}:{body.pre_min}:{body.post_min}:{body.run_agents}", _run_replay, incident_id, body.pre_min, body.post_min, body.run_agents)


@router.get("/api/replay/{incident_id}")
def replay_get(incident_id: str, pre_min: int = Query(60, ge=15, le=240), post_min: int = Query(60, ge=15, le=240), run_agents: bool = True):
    _inc(incident_id)
    p = AD.REPLAY_DIR / f"{incident_id}_{pre_min}_{post_min}{'' if run_agents else '_noagents'}.json"
    if not p.exists():
        return {"available": False, "job": _JOBS.get(f"replay:{incident_id}:{pre_min}:{post_min}:{run_agents}", {"status": "idle"})}
    return {"available": True, "replay": json.loads(p.read_text(encoding="utf-8"))}


class WhatIfReq(BaseModel):
    time: str
    horizon: Literal[5, 15, 30, 60] = 15
    alert_multiplier: float = Field(1.0, ge=0.0, le=20.0)
    acceleration: float = Field(0.0, ge=-50.0, le=200.0, description="extra alerts per 5-min bucket, growing linearly over the last hour")
    burst: int = Field(0, ge=0, le=5000, description="extra alerts in the final 5-min bucket")
    resource_growth: float | None = Field(None, ge=0.0, le=5.0)
    latency_growth: float | None = Field(None, ge=0.0, le=20.0)


@router.post("/api/whatif")
def whatif(body: WhatIfReq):
    _need()
    t = time.perf_counter()
    try:
        r = AD.whatif(STORE, _to_us(body.time), body.horizon, body.alert_multiplier, body.acceleration, body.burst, body.resource_growth, body.latency_growth)
    except ValueError as e:
        raise HTTPException(400, str(e))
    r["scenario_run_id"] = DB.save_scenario("WHATIF", r["data_origin"], body.model_dump(), {"baseline": r["baseline"], "simulated": r["simulated"], "change": r["change"]},
                                            round((time.perf_counter() - t) * 1000))
    return r


@router.post("/api/custom/analyze")
async def custom_analyze(file: UploadFile = File(...)):
    """CUSTOM INPUT stress test. Size-limited, text-only, parsed as data; never touches the BGL benchmark."""
    name = os.path.basename(file.filename or "upload.log")
    if not re.search(r"\.(log|txt|out|csv)$", name, re.I):
        raise HTTPException(400, "accepted extensions: .log .txt .out .csv")
    buf, n = bytearray(), 0
    while chunk := await file.read(1 << 20):
        n += len(chunk)
        if n > AD.CUSTOM_MAX_BYTES:
            raise HTTPException(413, f"file exceeds the {AD.CUSTOM_MAX_BYTES // 2 ** 20} MiB custom-input limit")
        buf += chunk
    t = time.perf_counter()
    try:
        r = AD.custom_analyze(bytes(buf), name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    DB.save_scenario("CUSTOM", "CUSTOM INPUT", {"file": r["file"]["name"], "bytes": r["file"]["bytes"], "sha256": r["file"]["sha256"]},
                     {"format": r["format"]["detected"], "templates": r["templates"], "anomalies": len(r["anomalies"])}, round((time.perf_counter() - t) * 1000))
    return r


@router.get("/api/fatigue")
def fatigue():
    _need()
    return AD.fatigue(STORE)


@router.get("/api/shap")
def shap(t: str | None = None, row: int | None = Query(None, ge=0)):
    _need()
    return AD.shap_explain(_to_us(t) if t else None, row)


# ================================================================================================ Part 18 required routes
# ---- dataset
@router.get("/api/dataset/statistics")
def dataset_statistics():
    _need()
    m = STORE.manifest
    ps = json.loads((PROCESSED_DIR / "parser_stats.json").read_text(encoding="utf-8")) if (PROCESSED_DIR / "parser_stats.json").exists() else {}
    lv = STORE.query(f"select level, count(*) n from read_parquet('{STORE.records_path}') group by 1 order by 2 desc")
    comp = STORE.query(f"select component, count(*) n from read_parquet('{STORE.records_path}') group by 1 order by 2 desc")
    return {"data_origin": "REAL", "dataset": "BGL (BlueGene/L, Loghub)", "sha256": m["sha256"], "counts": m["counts"],
            "time_range": {"first": m["first_timestamp"]["utc"], "last": m["last_timestamp"]["utc"]},
            "alert_categories": m["alert_category_distribution"], "levels": dict(zip(lv.level.fillna("NULL"), lv.n.astype(int))),
            "components": dict(zip(comp.component.fillna("NULL"), comp.n.astype(int))), "templates": int(len(STORE.templates)),
            "midplanes": ps.get("n_midplanes"), "parse_status": ps.get("status_counts"), "incidents": int(len(STORE.incidents)),
            "major_incidents": int(STORE.incidents.major.sum())}


# ---- logs
def _log_filters(q, levels, categories, node, component, event_id, start, end, alerts_only, parse_status):
    return {"q": q, "levels": levels.split(",") if levels else None, "categories": categories.split(",") if categories else None,
            "node": node, "component": component, "event_id": event_id, "start_us": _to_us(start) if start else None,
            "end_us": _to_us(end) if end else None, "alerts_only": alerts_only, "parse_status": parse_status}


def _logs(q, levels, categories, node, component, event_id, start, end, alerts_only, parse_status, page, page_size, order):
    _need()
    from . import dashboard as DASH
    if q is not None and len(q) > 200:
        raise HTTPException(400, "q longer than 200 characters")
    try:
        r = DASH.logs_search(STORE, _log_filters(q, levels, categories, node, component, event_id, start, end, alerts_only, parse_status), page, page_size, order)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {**_page(r["rows"], r["total"], page, page_size), "filters": r.get("filters"), "data_origin": "REAL"}


@router.get("/api/logs")
def logs(level: str | None = Query(None, alias="levels"), category: str | None = Query(None, alias="categories"), node: str | None = None,
         component: str | None = None, event_id: str | None = Query(None, pattern=r"^E\d{1,4}$"), start: str | None = None, end: str | None = None,
         alerts_only: bool = False, parse_status: str | None = None, page: int = PageQ, page_size: int = SizeQ, order: Literal["asc", "desc"] = "asc"):
    return _logs(None, level, category, node, component, event_id, start, end, alerts_only, parse_status, page, page_size, order)


@router.get("/api/logs/search")
def logs_search(q: str = Query(..., min_length=1, max_length=200), level: str | None = Query(None, alias="levels"),
                category: str | None = Query(None, alias="categories"), node: str | None = None, start: str | None = None, end: str | None = None,
                alerts_only: bool = False, page: int = PageQ, page_size: int = SizeQ, order: Literal["asc", "desc"] = "asc"):
    return _logs(q, level, category, node, None, None, start, end, alerts_only, None, page, page_size, order)


@router.get("/api/logs/{line_no}")
def log_record(line_no: int):
    _need()
    from . import dashboard as DASH
    try:
        return DASH.record(STORE, line_no)
    except KeyError:
        raise HTTPException(404, f"no record at line {line_no}")


# ---- events
@router.get("/api/events")
def events(page: int = PageQ, page_size: int = SizeQ, category: str | None = None, sort: Literal["count", "alert_ratio", "event_id", "first_seen"] = "count"):
    _need()
    T = STORE.templates.reset_index(drop=True)
    if category:
        T = T[T.top_category == category]
    key = {"count": ("count", False), "alert_ratio": ("alert_ratio", False), "event_id": ("template_id", True), "first_seen": ("first_seen_us", True)}[sort]
    T = T.sort_values(key[0], ascending=key[1])
    sl = T.iloc[(page - 1) * page_size: page * page_size]
    items = [{"event_id": r.event_id, "template": r.template, "count": int(r["count"]), "alert_count": int(r.alert_count), "alert_ratio": float(r.alert_ratio),
              "top_category": r.top_category, "first_seen": iso(int(r.first_seen_us)), "first_line": int(r.first_line), "last_seen": iso(int(r.last_seen_us))}
             for _, r in sl.iterrows()]
    return _page(items, len(T), page, page_size)


@router.get("/api/events/templates")
def event_templates(page: int = PageQ, page_size: int = SizeQ, q: str | None = Query(None, max_length=200)):
    _need()
    T = STORE.templates.reset_index(drop=True).sort_values("template_id")
    if q:
        T = T[T.template.str.contains(q, case=False, regex=False)]
    sl = T.iloc[(page - 1) * page_size: page * page_size]
    return _page([{"event_id": r.event_id, "template": r.template, "drain3_cluster_id": int(r.drain3_cluster_id), "distinct_messages": int(r.drain3_distinct_messages),
                   "count": int(r["count"])} for _, r in sl.iterrows()], len(T), page, page_size) | {"engine": "Drain3 (depth 4, similarity 0.5) after masking"}


@router.get("/api/events/statistics")
def event_statistics(event_id: str | None = Query(None, pattern=r"^E\d{1,4}$"), page: int = PageQ, page_size: int = SizeQ):
    _need()
    with DB.session() as s:
        q = select(DB.EventStatistic)
        cq = select(func.count()).select_from(DB.EventStatistic)
        if event_id:
            q, cq = q.where(DB.EventStatistic.event_id == event_id), cq.where(DB.EventStatistic.event_id == event_id)
        total = s.execute(cq).scalar_one()
        rows = s.execute(q.order_by(DB.EventStatistic.day, DB.EventStatistic.event_id).offset((page - 1) * page_size).limit(page_size)).scalars().all()
        items = [_row(r) for r in rows]
    from . import dashboard as DASH
    e = DASH.events_intel(STORE)
    return {**_page(items, total, page, page_size), "summary": {"frequent": e["frequent"][:10], "rare": e["rare"][:10], "new": e["new"][:10],
                                                                "transitions": e["transitions"][:10], "definitions": e["definitions"]},
            "source": "event_statistics table (per event per UTC day), filled by POST /api/db/sync"}


# ---- anomalies
@router.get("/api/anomalies")
def anomalies(algorithm: str | None = None, severity: str | None = None, start: str | None = None, end: str | None = None, page: int = PageQ, page_size: int = SizeQ):
    with DB.session() as s:
        cond = []
        if algorithm: cond.append(DB.AnomalyResult.algorithm == algorithm)
        if severity: cond.append(DB.AnomalyResult.severity == severity.upper())
        if start: cond.append(DB.AnomalyResult.end_us >= _to_us(start))
        if end: cond.append(DB.AnomalyResult.start_us < _to_us(end))
        w = and_(*cond) if cond else True
        total = s.execute(select(func.count()).select_from(DB.AnomalyResult).where(w)).scalar_one()
        rows = s.execute(select(DB.AnomalyResult).where(w).order_by(DB.AnomalyResult.start_us.desc()).offset((page - 1) * page_size).limit(page_size)).scalars().all()
        return {**_page([_row(r) for r in rows], total, page, page_size), "data_origin": "REAL"}


@router.get("/api/anomalies/{anomaly_id}")
def anomaly(anomaly_id: str):
    with DB.session() as s:
        r = s.execute(select(DB.AnomalyResult).where(DB.AnomalyResult.anomaly_id == anomaly_id)).scalar_one_or_none()
        if not r:
            raise HTTPException(404, f"unknown anomaly {anomaly_id}")
        out = _row(r)
    _need()
    from .engine import anomaly as A
    try:
        out["detail"] = A.detail(STORE, anomaly_id, out["resolution_min"], out["algorithm"], out["metric"])
    except Exception as e:  # noqa: BLE001
        out["detail"] = {"unavailable": f"{type(e).__name__}: {e}"}
    out["records"] = STORE.records("ts_us >= ? and ts_us < ? and is_alert", [out["start_us"], out["end_us"]], 20, "ts_us, line_no")
    return out


class AnomalyRunReq(BaseModel):
    detector: Literal["robust_z", "ewma", "cusum", "isolation_forest", "pca_spe"] = "ewma"
    metric: str | None = Field("severe", max_length=40)
    resolution: Literal[1, 5, 15, 30, 60] = 5
    start: str | None = None
    end: str | None = None


@router.post("/api/anomalies/run")
def anomalies_run(body: AnomalyRunReq):
    _need()
    from .engine import anomaly as A
    try:
        kw = {"start_us": _to_us(body.start) if body.start else None, "end_us": _to_us(body.end) if body.end else None}
        r = A.run(STORE, body.resolution, body.detector, body.metric, **kw) if body.metric else A.run(STORE, body.resolution, body.detector, **kw)
    except (ValueError, KeyError) as e:
        raise HTTPException(400, str(e))
    DB.save_anomalies(r["anomalies"], body.detector, body.metric, body.resolution)
    return {**{k: v for k, v in r.items() if k != "series"}, "persisted": len(r["anomalies"])}


# ---- predictions
class PredictReq(BaseModel):
    time: str
    horizon: Literal[5, 15, 30, 60] = 15


@router.post("/api/predictions/run")
def predictions_run(body: PredictReq):
    _need()
    from .engine import predict as P
    try:
        p = P.predict(STORE, _to_us(body.time), body.horizon)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if p.get("status") == "available":
        p["prediction_id"] = f"{p['prediction_id']}-api"
        DB.save_prediction(p, "api")
    return p


@router.get("/api/predictions")
def predictions(horizon: int | None = Query(None, ge=5, le=60), start: str | None = None, end: str | None = None, min_probability: float = Query(0.0, ge=0, le=1),
                source: Literal["batch", "api"] | None = None, page: int = PageQ, page_size: int = SizeQ):
    with DB.session() as s:
        c = [DB.PredictionResult.probability >= min_probability] if min_probability else []
        if horizon: c.append(DB.PredictionResult.horizon_min == horizon)
        if source: c.append(DB.PredictionResult.source == source)
        if start: c.append(DB.PredictionResult.issued_us >= _to_us(start))
        if end: c.append(DB.PredictionResult.issued_us < _to_us(end))
        w = and_(*c) if c else True
        total = s.execute(select(func.count()).select_from(DB.PredictionResult).where(w)).scalar_one()
        rows = s.execute(select(DB.PredictionResult).where(w).order_by(DB.PredictionResult.issued_us.desc()).offset((page - 1) * page_size).limit(page_size)).scalars().all()
        return {**_page([_row(r) for r in rows], total, page, page_size),
                "note": "batch rows = the Part 4 engine scored on every 5-min bucket; 'observed' = alert records actually seen in the horizon"}


@router.get("/api/predictions/{prediction_id}")
def prediction(prediction_id: str):
    with DB.session() as s:
        r = s.execute(select(DB.PredictionResult).where(DB.PredictionResult.prediction_id == prediction_id)).scalar_one_or_none()
        if not r:
            raise HTTPException(404, f"unknown prediction {prediction_id}")
        return _row(r)


# ---- incidents
@router.get("/api/incidents")
def incidents(major: bool | None = None, category: str | None = None, period: Literal["discovery", "evaluation"] | None = None,
              page: int = PageQ, page_size: int = SizeQ):
    _need()
    disc = int(STORE.summary["discovery_end_us"])
    I = STORE.incidents.sort_values("start_us")
    if major is not None: I = I[I.major == major]
    if category: I = I[I.category == category]
    if period: I = I[(I.start_us < disc) if period == "discovery" else (I.start_us >= disc)]
    sl = I.iloc[(page - 1) * page_size: page * page_size]
    return {**_page([_inc_row(r, disc) for r in sl.itertuples()], len(I), page, page_size),
            "definition": "alert episode — BGL alert records grouped by time; BGL records alerts, not outages"}


def _inc_row(r, disc):
    return {"id": r.id, "onset": iso(int(r.start_us)), "end": iso(int(r.end_us)), "category": r.category, "major": bool(r.major),
            "alert_records": int(r.n_records), "midplanes": int(r.n_midplanes), "period": "discovery" if r.start_us < disc else "evaluation",
            "categories": json.loads(r.categories) if isinstance(r.categories, str) else dict(r.categories)}


@router.get("/api/incidents/{incident_id}")
def incident(incident_id: str):
    _inc(incident_id)
    r = STORE.incidents.loc[incident_id]
    out = _inc_row(r, int(STORE.summary["discovery_end_us"]))
    out["first_records"] = STORE.records("ts_us >= ? and is_alert", [int(r.start_us)], 10, "ts_us, line_no")
    return out


@router.get("/api/incidents/{incident_id}/timeline")
def incident_timeline(incident_id: str, pre_min: int = Query(60, ge=0, le=720), post_min: int = Query(60, ge=0, le=720)):
    _inc(incident_id)
    from .engine import rca
    r = STORE.incidents.loc[incident_id]
    s0, s1 = int(r.start_us) - pre_min * MIN_US, max(int(r.end_us), int(r.start_us) + post_min * MIN_US)
    q = STORE.query(f"""select (ts_us // {MIN_US}) * {MIN_US} m, count(*) n, sum(is_alert::int) a from read_parquet('{STORE.records_path}')
                        where ts_us >= ? and ts_us < ? group by 1 order by 1""", [s0, s1])
    R = rca.cached(incident_id, 60)
    return {"incident": incident_id, "onset": iso(int(r.start_us)), "per_minute": [{"t": iso(int(x.m)), "records": int(x.n), "alerts": int(x.a)} for x in q.itertuples()],
            "abnormal_event_sequence": R["sequence"], "earliest_abnormal_event": R["earliest_abnormal_event"], "data_origin": "REAL"}


@router.get("/api/incidents/{incident_id}/root-causes")
def incident_root_causes(incident_id: str):
    _inc(incident_id)
    from .engine import rca
    R = rca.cached(incident_id, 60)
    try:
        DB.save_rca(incident_id, R)
    except Exception:  # noqa: BLE001
        ERRLOG.warning("save_rca failed\n%s", traceback.format_exc())
    return {"incident": incident_id, "label": R.get("label"), "hypotheses": R["hypotheses"], "uncertainty": R.get("uncertainty"), "methodology": R.get("methodology")}


@router.get("/api/incidents/{incident_id}/evidence")
def incident_evidence(incident_id: str, page: int = PageQ, page_size: int = SizeQ):
    _inc(incident_id)
    incident_root_causes(incident_id)
    with DB.session() as s:
        w = DB.EvidenceRecord.incident_id == incident_id
        total = s.execute(select(func.count()).select_from(DB.EvidenceRecord).where(w)).scalar_one()
        rows = s.execute(select(DB.EvidenceRecord).where(w).order_by(DB.EvidenceRecord.subject_id, DB.EvidenceRecord.role, DB.EvidenceRecord.line_no)
                         .offset((page - 1) * page_size).limit(page_size)).scalars().all()
        return {**_page([_row(r) for r in rows], total, page, page_size), "note": "every row is an original BGL line (line_no) cited by a hypothesis"}


# ---- recommendations
@router.get("/api/recommendations")
def recommendations(incident_id: str | None = None, status: str | None = None, page: int = PageQ, page_size: int = SizeQ):
    from .engine import recommend as REC
    L = REC.listing(incident_id, status)
    R = L["recommendations"]
    return {**_page(R[(page - 1) * page_size: page * page_size], len(R), page, page_size), "counts": L["counts"],
            "policy": "every action requires human approval; execution is SIMULATED — no real infrastructure operation is performed"}


class Decision(BaseModel):
    actor: str = Field("operator", min_length=1, max_length=80, pattern=r"^[\w .@-]+$")
    note: str = Field("", max_length=1000)
    simulate_failure: bool = False


def _transition(rec_id: str, to: str, body: Decision):
    from .engine import recommend as REC
    try:
        r = REC.transition(rec_id, to, body.actor, body.note, body.simulate_failure)
    except KeyError:
        raise HTTPException(404, f"unknown recommendation {rec_id}")
    except ValueError as e:
        raise HTTPException(409, str(e))
    try:
        DB.sync_recommendations()
    except Exception:  # noqa: BLE001
        ERRLOG.warning("recommendation sync failed\n%s", traceback.format_exc())
    DB.audit(f"recommendation.{to.lower()}", actor=body.actor, detail={"rec_id": rec_id, "note": body.note[:200]})
    return r


@router.post("/api/recommendations/{rec_id}/approve")
def rec_approve(rec_id: str, body: Decision):
    return _transition(rec_id, "Approved", body)


@router.post("/api/recommendations/{rec_id}/reject")
def rec_reject(rec_id: str, body: Decision):
    return _transition(rec_id, "Rejected", body)


@router.post("/api/recommendations/{rec_id}/simulate")
def rec_simulate(rec_id: str, body: Decision):
    """Simulated execution — only allowed after approval. Nothing is executed on any system."""
    return _transition(rec_id, "Executed", body)


# ---- agents
@router.get("/api/agents")
def agents():
    from .agents import supervisor as SUP
    return SUP.graph_description()


@router.get("/api/agents/history")
def agents_history(incident_id: str | None = None, page: int = PageQ, page_size: int = SizeQ):
    from .agents import supervisor as SUP
    runs = [r for r in SUP.list_runs() if not incident_id or r["incident_id"] == incident_id]
    return _page(runs[(page - 1) * page_size: page * page_size], len(runs), page, page_size)


@router.get("/api/agents/stream")
def agents_stream(workflow_id: str = Query(..., pattern=r"^WF-[\w-]+$"), after: int = Query(0, ge=0)):
    from .agents import supervisor as SUP
    try:
        SUP.trace(workflow_id)
    except KeyError:
        raise HTTPException(404, f"unknown workflow {workflow_id}")
    return StreamingResponse(SUP.stream(workflow_id, after), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---- advisor
class ChatReq(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    session_id: str | None = Field(None, max_length=80)
    incident_id: str | None = Field(None, pattern=r"^INC-\d{4}$")
    use_llm: bool = True

    @field_validator("message")
    @classmethod
    def _strip(cls, v):
        v = "".join(ch for ch in v if ch.isprintable() or ch in "\n\t").strip()
        if not v:
            raise ValueError("empty message")
        return v


@router.post("/api/advisor/chat")
def advisor_chat(body: ChatReq):
    _need()
    if body.incident_id:
        _inc(body.incident_id)
    from .advisor import engine as ADV
    try:
        return ADV.answer(body.message, body.session_id, body.incident_id, body.use_llm)
    except KeyError as e:
        raise HTTPException(404, f"unknown {e}")


# ---- evaluation
@router.get("/api/evaluation")
def evaluation():
    from . import evaluation as EVAL
    r = EVAL.load()
    if r is None:
        return {"available": False}
    return {"available": True, "version": r.get("version"), "generated_at": r.get("generated_at"), "protocol": r["protocol"],
            "classification": {k: v for k, v in r["classification"].items() if k not in ("curves", "calibration_curve")},
            "early_warning": {k: v for k, v in r["early_warning"].items() if k not in ("episodes",)}, "count_forecast": r.get("count_forecast"),
            "operational": EVAL.load_ops()}


@router.get("/api/early-warning/study")
def early_warning_study():
    from . import early_warning_study as EWS
    r = EWS.load()
    return {"available": r is not None, **(r or {})}


@router.post("/api/early-warning/study/run")
def early_warning_study_run():
    _need()
    from . import early_warning_study as EWS
    return _job("early_warning_study", lambda st: EWS.run(STORE) and None)


@router.get("/api/early-warning/study/job")
def early_warning_study_job():
    return _JOBS.get("early_warning_study", {"status": "idle"})


@router.get("/api/early-warning/watchlist")
def early_warning_watchlist(k: int = Query(10, ge=1, le=50), days: int = Query(30, ge=1, le=120)):
    _need()
    from . import project_status as PS
    return PS.watchlist(STORE, None, k, days)


@router.get("/api/project-status")
def project_status():
    from . import project_status as PS
    return PS.status()


@router.get("/api/evaluation/models")
def evaluation_models():
    with DB.session() as s:
        ev = [_row(r) for r in s.execute(select(DB.ModelEvaluation).order_by(DB.ModelEvaluation.model, DB.ModelEvaluation.split)).scalars()]
        reg = [_row(r) for r in s.execute(select(DB.ModelRegistry).order_by(DB.ModelRegistry.name)).scalars()]
    for e in ev:
        e.pop("metrics", None)
    return {"evaluations": ev, "registry": reg}


@router.post("/api/evaluation/run")
def evaluation_run():
    _need()
    from . import evaluation as EVAL

    def go(st):
        EVAL.run(STORE, lambda f, m: st.update(progress=f, message=m))
        DB.register_models(STORE); DB.sync_evaluation()
    return _job("evaluation", lambda st: go(st))


@router.get("/api/evaluation/job")
def evaluation_job():
    return _JOBS.get("evaluation", {"status": "idle"})


# ---- scenarios
SCENARIOS = {
    "UC1": {"title": "Increasing errors before failure", "data_origin": "REAL (BGL)", "params": {"incident_id": "INC-xxxx"}},
    "UC2": {"title": "CPU and memory rising before degradation", "data_origin": "SYNTHETIC", "params": {"seed": 42, "growth_rate": 0.08}},
    "UC3": {"title": "Multiple service errors from one underlying issue", "data_origin": "REAL (BGL)", "params": {"incident_id": "INC-xxxx"}},
    "UC4": {"title": "Response-time spike before outage", "data_origin": "SYNTHETIC", "params": {"seed": 11, "growth_pct_per_min": 1.5}},
    "UC5": {"title": "Normal periodic spikes vs genuine anomalies", "data_origin": "REAL (BGL)", "params": {"example": "A|B"}},
    "E2E": {"title": "End-to-end incident intelligence chain", "data_origin": "REAL (BGL)", "params": {"incident_id": "INC-xxxx"}},
    "REPLAY": {"title": "Deterministic incident replay", "data_origin": "REAL (BGL)", "params": {"incident_id": "INC-xxxx"}},
    "WHATIF": {"title": "What-if risk simulation", "data_origin": "SIMULATED", "params": {"time": "ISO", "alert_multiplier": 2}},
    "SIMILAR": {"title": "Historical incident similarity", "data_origin": "REAL (BGL)", "params": {"incident_id": "INC-xxxx"}},
    "FATIGUE": {"title": "Alert-fatigue reduction", "data_origin": "REAL (BGL)", "params": {}},
}


@router.get("/api/scenarios")
def scenarios():
    with DB.session() as s:
        cnt = dict(s.execute(select(DB.ScenarioRun.scenario_id, func.count()).group_by(DB.ScenarioRun.scenario_id)).all())
    return {"items": [{"id": k, **v, "runs": cnt.get(k, 0)} for k, v in SCENARIOS.items()], "total": len(SCENARIOS)}


class ScenarioReq(BaseModel):
    params: dict[str, Any] = Field(default_factory=dict)


def _num(p, k, d, lo, hi, cast=float):
    v = p.get(k, d)
    try:
        v = cast(v)
    except (TypeError, ValueError):
        raise HTTPException(400, f"{k} must be a number")
    if not lo <= v <= hi:
        raise HTTPException(400, f"{k} must be in [{lo}, {hi}]")
    return v


@router.post("/api/scenarios/{scenario_id}/run")
def scenario_run(scenario_id: str, body: ScenarioReq):
    if scenario_id not in SCENARIOS:
        raise HTTPException(404, f"unknown scenario {scenario_id}")
    _need()
    p = body.params
    if len(json.dumps(p, default=str)) > 4000:
        raise HTTPException(400, "params too large")
    iid = p.get("incident_id") or DEMO_DEFAULT
    t = time.perf_counter()
    if scenario_id in ("UC1", "UC3", "E2E", "REPLAY", "SIMILAR"):
        if not isinstance(iid, str) or not re.match(r"^INC-\d{4}$", iid):
            raise HTTPException(400, "incident_id must look like INC-0000")
        _inc(iid)
    try:
        res, summ = _dispatch(scenario_id, p, iid)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if res is None:
        return summ
    ms = round((time.perf_counter() - t) * 1000)
    rid = DB.save_scenario(scenario_id, SCENARIOS[scenario_id]["data_origin"], p, json.loads(json.dumps(summ, default=str)), ms)
    return {"run_id": rid, "scenario_id": scenario_id, "duration_ms": ms, "summary": summ, "result": res}


def _dispatch(scenario_id, p, iid):
    from .usecases import simulators as SIM, uc1, uc3, uc5
    if scenario_id == "UC1":
        r = STORE.incidents.loc[iid]
        res = uc1.analyze(STORE, int(r.start_us) - 180 * MIN_US, int(r.start_us) + 30 * MIN_US)
        summ = {k: res.get(k) for k in ("verdict", "earliest_warning", "lead_time_min", "data_origin") if k in res}
    elif scenario_id == "UC2":
        res = SIM.simulate_resources(seed=int(_num(p, "seed", 42, 0, 10 ** 6, int)), growth_rate=_num(p, "growth_rate", 0.08, 0, 5))
        summ = {"events": res["events"], "data_origin": "SYNTHETIC"}
    elif scenario_id == "UC3":
        res = uc3.analyze(STORE, iid)
        summ = {"top_hypothesis": (res.get("hypotheses") or [{}])[0].get("hypothesis"), "data_origin": "REAL"}
    elif scenario_id == "UC4":
        res = SIM.simulate_latency(seed=int(_num(p, "seed", 11, 0, 10 ** 6, int)), growth_pct_per_min=_num(p, "growth_pct_per_min", 1.5, 0, 20))
        summ = {"events": res.get("events"), "data_origin": "SYNTHETIC"}
    elif scenario_id == "UC5":
        ex = p.get("example", "A")
        if ex not in ("A", "B"):
            raise HTTPException(400, "example must be 'A' or 'B'")
        res = uc5.analyze(STORE, ex)
        summ = {"example": ex, "verdict": res.get("verdict"), "data_origin": "REAL"}
    elif scenario_id == "E2E":
        return None, {"job": e2e_run(E2EReq(incident_id=iid, use_llm=bool(p.get("use_llm", False)))), "results": f"/api/e2e?incident_id={iid}"}
    elif scenario_id == "REPLAY":
        return None, {"job": replay_run(iid, ReplayReq()), "results": f"/api/replay/{iid}"}
    elif scenario_id == "WHATIF":
        return None, whatif(WhatIfReq(time=str(p.get("time") or iso(int(STORE.incidents.loc[DEMO_DEFAULT].start_us) - 15 * MIN_US)),
                                alert_multiplier=_num(p, "alert_multiplier", 2, 0, 20), acceleration=_num(p, "acceleration", 0, -50, 200),
                                burst=int(_num(p, "burst", 0, 0, 5000, int))))
    elif scenario_id == "SIMILAR":
        res = AD.similarity(STORE, iid)
        summ = {"top": res["similar"][:3], "data_origin": "REAL"}
    else:
        res = AD.fatigue(STORE)
        summ = {"verdict": res["verdict"], "data_origin": "REAL"}
    return res, summ


@router.get("/api/scenarios/{scenario_id}/results")
def scenario_results(scenario_id: str, page: int = PageQ, page_size: int = SizeQ):
    if scenario_id not in SCENARIOS and scenario_id != "CUSTOM":
        raise HTTPException(404, f"unknown scenario {scenario_id}")
    with DB.session() as s:
        w = DB.ScenarioRun.scenario_id == scenario_id
        total = s.execute(select(func.count()).select_from(DB.ScenarioRun).where(w)).scalar_one()
        rows = s.execute(select(DB.ScenarioRun).where(w).order_by(DB.ScenarioRun.created_at.desc()).offset((page - 1) * page_size).limit(page_size)).scalars().all()
        return _page([_row(r) for r in rows], total, page, page_size)


# ---- system & database
@router.get("/api/system/status")
def system_status():
    import platform
    import psutil
    from .advisor import llm as LLM
    pr = psutil.Process()
    du = psutil.disk_usage(str(DATA_DIR))
    return {"ok": True, "time": datetime.now(timezone.utc).isoformat(timespec="seconds"), "store_loaded": STORE.loaded, "store_error": STORE.error,
            "dataset_sha256": STORE.manifest["sha256"] if STORE.loaded else None, "database": DB.status(), "llm": LLM.available(),
            "models": [{"artefact": f.name, "size_bytes": f.stat().st_size, "modified": datetime.fromtimestamp(f.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")}
                       for f in sorted(MODEL_DIR.glob("*.joblib"))],
            "jobs": {k: {x: v.get(x) for x in ("status", "progress", "message", "seconds")} for k, v in _JOBS.items()},
            "process": {"rss_mib": round(pr.memory_info().rss / 2 ** 20), "threads": pr.num_threads(), "python": platform.python_version()},
            "disk": {"data_dir_free_gib": round(du.free / 2 ** 30, 1)},
            "limits": {"bgl_upload_bytes": MAX_BGL_UPLOAD, "custom_upload_bytes": AD.CUSTOM_MAX_BYTES, "json_body_bytes": MAX_JSON_BODY}}


@router.get("/api/db/status")
def db_status():
    return DB.status()


@router.post("/api/db/sync")
def db_sync():
    _need()
    return _job("db_sync", lambda st: DB.sync(STORE, lambda f, m: st.update(progress=f, message=m)) and None)


@router.get("/api/db/job")
def db_job():
    return _JOBS.get("db_sync", {"status": "idle"})


@router.get("/api/audit")
def audit_log(page: int = PageQ, page_size: int = SizeQ):
    with DB.session() as s:
        total = s.execute(select(func.count()).select_from(DB.AuditLog)).scalar_one()
        rows = s.execute(select(DB.AuditLog).order_by(DB.AuditLog.id.desc()).offset((page - 1) * page_size).limit(page_size)).scalars().all()
        return _page([_row(r) for r in rows], total, page, page_size)


def startup_recovery():
    """Background-task recovery: jobs that were running when the server stopped are marked interrupted."""
    try:
        with DB.session() as s:
            for j in s.execute(select(DB.IngestionJob).where(DB.IngestionJob.status == "running")).scalars():
                j.status, j.error = "interrupted", "server restarted while the job was running; start it again (ingestion restarts from the raw file)"
    except Exception:  # noqa: BLE001
        ERRLOG.warning("startup recovery failed\n%s", traceback.format_exc())
