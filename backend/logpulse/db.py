"""Part 19 — relational store (SQLAlchemy 2.0).

SQLite by default (``data/logpulse.db``); set ``LOGPULSE_DB_URL`` to a PostgreSQL URL
(``postgresql+psycopg://user:pass@host/db``) to migrate — every column type used here (Integer, BigInteger, Float,
String, Text, Boolean, DateTime, JSON) has a native PostgreSQL mapping and no SQLite-only SQL is issued.

Raw data policy: the original BGL.log is kept unchanged in data/raw and its parsed form ONCE in
data/processed/records.parquet (columnar, queried with DuckDB). The ``log_records`` table is defined for
completeness and can be filled in chunks (``load_log_records``) when a deployment needs the records in the RDBMS,
but it is NOT filled by default so the 4.7 M-record dataset is not duplicated unnecessarily.
Every other table holds derived results (templates, features, anomalies, predictions, incidents, hypotheses,
evidence, recommendations, approvals, agent runs, models, evaluations, scenario runs, audit log).
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import (JSON, BigInteger, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, create_engine, delete, event,
                        func, select)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from .config import DATA_DIR, MODEL_DIR, REPORT_DIR

DB_URL = os.environ.get("LOGPULSE_DB_URL", f"sqlite:///{(DATA_DIR / 'logpulse.db').as_posix()}")
SCHEMA_VERSION = "1.0.0"


def _now():
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    type_annotation_map = {dict: JSON, list: JSON}


# ------------------------------------------------------------------------------------------------ dataset & ingestion
class DatasetManifest(Base):
    __tablename__ = "dataset_manifest"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    filename: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64), unique=True)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    lines: Mapped[int] = mapped_column(BigInteger)
    valid_records: Mapped[int] = mapped_column(BigInteger)
    alert_records: Mapped[int] = mapped_column(BigInteger)
    first_ts: Mapped[str | None] = mapped_column(String(40))
    last_ts: Mapped[str | None] = mapped_column(String(40))
    parser_version: Mapped[str | None] = mapped_column(String(20))
    source: Mapped[str] = mapped_column(String(255), default="Loghub BGL (BlueGene/L, LLNL)")
    data_origin: Mapped[str] = mapped_column(String(20), default="REAL")
    manifest: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class IngestionJob(Base):
    __tablename__ = "ingestion_jobs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_key: Mapped[str] = mapped_column(String(80), unique=True)
    dataset_sha256: Mapped[str | None] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(20), index=True)
    stage: Mapped[str | None] = mapped_column(String(80))
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    records_processed: Mapped[int] = mapped_column(BigInteger, default=0)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)
    detail: Mapped[dict | None] = mapped_column(JSON)


class LogRecord(Base):
    __tablename__ = "log_records"
    line_no: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    ts_us: Mapped[int | None] = mapped_column(BigInteger)
    alert_category: Mapped[str | None] = mapped_column(String(20))
    is_alert: Mapped[bool] = mapped_column(Boolean, default=False)
    node: Mapped[str | None] = mapped_column(String(80))
    midplane: Mapped[str | None] = mapped_column(String(20))
    component: Mapped[str | None] = mapped_column(String(20))
    level: Mapped[str | None] = mapped_column(String(20))
    template_id: Mapped[int | None] = mapped_column(Integer)
    message: Mapped[str | None] = mapped_column(Text)
    parse_status: Mapped[str | None] = mapped_column(String(20))
    __table_args__ = (Index("ix_log_ts", "ts_us"), Index("ix_log_category", "alert_category"), Index("ix_log_node", "node"),
                      Index("ix_log_event", "template_id"), Index("ix_log_level", "level"))


# ------------------------------------------------------------------------------------------------ events & features
class EventTemplate(Base):
    __tablename__ = "event_templates"
    template_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[str] = mapped_column(String(12), unique=True, index=True)
    template: Mapped[str] = mapped_column(Text)
    count: Mapped[int] = mapped_column(BigInteger)
    alert_count: Mapped[int] = mapped_column(BigInteger)
    alert_ratio: Mapped[float] = mapped_column(Float)
    top_category: Mapped[str | None] = mapped_column(String(20), index=True)
    first_seen_us: Mapped[int | None] = mapped_column(BigInteger)
    first_line: Mapped[int | None] = mapped_column(BigInteger)
    last_seen_us: Mapped[int | None] = mapped_column(BigInteger)


class EventStatistic(Base):
    __tablename__ = "event_statistics"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[str] = mapped_column(String(12), index=True)
    day: Mapped[str] = mapped_column(String(10), index=True)
    records: Mapped[int] = mapped_column(BigInteger)
    alerts: Mapped[int] = mapped_column(BigInteger)
    nodes: Mapped[int] = mapped_column(Integer)


class FeatureWindow(Base):
    __tablename__ = "feature_windows"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    resolution_min: Mapped[int] = mapped_column(Integer)
    start_us: Mapped[int] = mapped_column(BigInteger, index=True)
    events: Mapped[float] = mapped_column(Float)
    alerts: Mapped[float] = mapped_column(Float)
    severe: Mapped[float] = mapped_column(Float)
    nodes: Mapped[float] = mapped_column(Float)
    templates: Mapped[float] = mapped_column(Float)
    new_templates: Mapped[float] = mapped_column(Float)
    template_entropy: Mapped[float] = mapped_column(Float)
    alerts_z: Mapped[float | None] = mapped_column(Float)
    events_z: Mapped[float | None] = mapped_column(Float)


# ------------------------------------------------------------------------------------------------ detection & prediction
class AnomalyResult(Base):
    __tablename__ = "anomaly_results"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    anomaly_id: Mapped[str] = mapped_column(String(80), unique=True)
    algorithm: Mapped[str] = mapped_column(String(40), index=True)
    metric: Mapped[str | None] = mapped_column(String(40))
    resolution_min: Mapped[int] = mapped_column(Integer)
    start_us: Mapped[int] = mapped_column(BigInteger, index=True)
    end_us: Mapped[int] = mapped_column(BigInteger)
    severity: Mapped[str] = mapped_column(String(12), index=True)
    score: Mapped[float | None] = mapped_column(Float)
    threshold: Mapped[float | None] = mapped_column(Float)
    observed: Mapped[float | None] = mapped_column(Float)
    baseline: Mapped[float | None] = mapped_column(Float)
    explanation: Mapped[str | None] = mapped_column(Text)
    model_version: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class PredictionResult(Base):
    __tablename__ = "prediction_results"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    prediction_id: Mapped[str] = mapped_column(String(60), unique=True)
    issued_us: Mapped[int] = mapped_column(BigInteger, index=True)
    horizon_min: Mapped[int] = mapped_column(Integer, index=True)
    probability: Mapped[float | None] = mapped_column(Float)
    expected_count: Mapped[float | None] = mapped_column(Float)
    interval_low: Mapped[float | None] = mapped_column(Float)
    interval_high: Mapped[float | None] = mapped_column(Float)
    risk_category: Mapped[str | None] = mapped_column(String(12))
    observed: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(20), default="available")
    model_version: Mapped[str | None] = mapped_column(String(80))
    source: Mapped[str] = mapped_column(String(20), default="batch")     # batch | api
    detail: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    __table_args__ = (Index("ix_pred_h_t", "horizon_min", "issued_us"),)


# ------------------------------------------------------------------------------------------------ incidents, RCA, evidence
class IncidentRecord(Base):
    __tablename__ = "incident_records"
    incident_id: Mapped[str] = mapped_column(String(20), primary_key=True)
    category: Mapped[str] = mapped_column(String(20), index=True)
    start_us: Mapped[int] = mapped_column(BigInteger, index=True)
    end_us: Mapped[int] = mapped_column(BigInteger)
    major: Mapped[bool] = mapped_column(Boolean, index=True)
    n_records: Mapped[int] = mapped_column(Integer)
    n_midplanes: Mapped[int] = mapped_column(Integer)
    categories: Mapped[dict | None] = mapped_column(JSON)
    period: Mapped[str] = mapped_column(String(12))
    definition: Mapped[str] = mapped_column(Text, default="alert episode: alert records grouped until 60 min pass without alerts; BGL records alerts, not outages")


class CorrelatedEvent(Base):
    __tablename__ = "correlated_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    correlation_id: Mapped[str] = mapped_column(String(40), index=True)
    incident_id: Mapped[str | None] = mapped_column(ForeignKey("incident_records.incident_id"), index=True)
    method: Mapped[str] = mapped_column(String(20), index=True)
    source_event: Mapped[str] = mapped_column(String(80), index=True)
    related_event: Mapped[str] = mapped_column(String(80), index=True)
    delta_t_s: Mapped[float | None] = mapped_column(Float)
    score: Mapped[float | None] = mapped_column(Float)
    score_name: Mapped[str | None] = mapped_column(String(40))
    relationship_type: Mapped[str | None] = mapped_column(String(40))
    instances: Mapped[int | None] = mapped_column(Integer)
    evidence: Mapped[dict | list | None] = mapped_column(JSON)


class RootCauseHypothesis(Base):
    __tablename__ = "root_cause_hypotheses"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[str] = mapped_column(ForeignKey("incident_records.incident_id"), index=True)
    hypothesis_id: Mapped[str] = mapped_column(String(10))
    rank: Mapped[int] = mapped_column(Integer)
    hypothesis: Mapped[str] = mapped_column(Text)
    score: Mapped[float | None] = mapped_column(Float)
    confidence: Mapped[str | None] = mapped_column(String(20))
    label: Mapped[str] = mapped_column(Text)
    detail: Mapped[dict] = mapped_column(JSON)
    engine_version: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class EvidenceRecord(Base):
    __tablename__ = "evidence_records"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[str | None] = mapped_column(String(20), index=True)
    subject_type: Mapped[str] = mapped_column(String(20))          # hypothesis | prediction | anomaly | recommendation
    subject_id: Mapped[str] = mapped_column(String(80), index=True)
    role: Mapped[str] = mapped_column(String(20))                  # supporting | contradicting | context
    line_no: Mapped[int] = mapped_column(BigInteger, index=True)
    ts_us: Mapped[int | None] = mapped_column(BigInteger)
    event_id: Mapped[str | None] = mapped_column(String(12))
    node: Mapped[str | None] = mapped_column(String(80))
    note: Mapped[str | None] = mapped_column(Text)


# ------------------------------------------------------------------------------------------------ recommendations & agents
class RecommendationRow(Base):
    __tablename__ = "recommendations"
    rec_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    incident_id: Mapped[str | None] = mapped_column(String(20), index=True)
    priority: Mapped[str | None] = mapped_column(String(4), index=True)
    title: Mapped[str] = mapped_column(Text)
    action: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), index=True)
    confidence: Mapped[str | None] = mapped_column(String(20))
    detail: Mapped[dict] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class RecommendationApproval(Base):
    __tablename__ = "recommendation_approvals"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    rec_id: Mapped[str] = mapped_column(String(40), index=True)
    from_status: Mapped[str | None] = mapped_column(String(20))
    to_status: Mapped[str] = mapped_column(String(20))
    actor: Mapped[str] = mapped_column(String(80))
    note: Mapped[str | None] = mapped_column(Text)
    at: Mapped[str] = mapped_column(String(40))
    simulated: Mapped[bool] = mapped_column(Boolean, default=True)


class AgentExecution(Base):
    __tablename__ = "agent_executions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    workflow_id: Mapped[str] = mapped_column(String(60), index=True)
    incident_id: Mapped[str | None] = mapped_column(String(20), index=True)
    agent: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(20))
    started_at: Mapped[str | None] = mapped_column(String(40))
    completed_at: Mapped[str | None] = mapped_column(String(40))
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    summary: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)


# ------------------------------------------------------------------------------------------------ models, evaluation, scenarios, audit
class ModelRegistry(Base):
    __tablename__ = "model_registry"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), index=True)
    version: Mapped[str] = mapped_column(String(80))
    artefact: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    trained_on: Mapped[str | None] = mapped_column(String(64))
    purpose: Mapped[str | None] = mapped_column(Text)
    registered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ModelEvaluation(Base):
    __tablename__ = "model_evaluations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    evaluation_version: Mapped[str] = mapped_column(String(40))
    model: Mapped[str] = mapped_column(String(40), index=True)
    horizon_min: Mapped[int] = mapped_column(Integer)
    split: Mapped[str] = mapped_column(String(12))
    selected: Mapped[bool] = mapped_column(Boolean, default=False)
    pr_auc: Mapped[float | None] = mapped_column(Float)
    roc_auc: Mapped[float | None] = mapped_column(Float)
    brier: Mapped[float | None] = mapped_column(Float)
    f1: Mapped[float | None] = mapped_column(Float)
    precision: Mapped[float | None] = mapped_column(Float)
    recall: Mapped[float | None] = mapped_column(Float)
    metrics: Mapped[dict] = mapped_column(JSON)
    generated_at: Mapped[str | None] = mapped_column(String(40))


class ScenarioRun(Base):
    __tablename__ = "scenario_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(60), unique=True)
    scenario_id: Mapped[str] = mapped_column(String(20), index=True)
    data_origin: Mapped[str] = mapped_column(String(60))
    parameters: Mapped[dict] = mapped_column(JSON)
    summary: Mapped[dict] = mapped_column(JSON)
    duration_ms: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)
    actor: Mapped[str] = mapped_column(String(80), default="anonymous")
    action: Mapped[str] = mapped_column(String(80), index=True)
    method: Mapped[str | None] = mapped_column(String(8))
    path: Mapped[str | None] = mapped_column(String(255))
    status_code: Mapped[int | None] = mapped_column(Integer)
    client: Mapped[str | None] = mapped_column(String(64))
    detail: Mapped[dict | None] = mapped_column(JSON)


TABLES = [t.name for t in Base.metadata.sorted_tables]

# ------------------------------------------------------------------------------------------------ engine & session
_ENGINE = None
_SESSION = None
_LOCK = threading.Lock()


def engine():
    global _ENGINE, _SESSION
    with _LOCK:
        if _ENGINE is None:
            if DB_URL.startswith("sqlite"):
                DATA_DIR.mkdir(parents=True, exist_ok=True)
            _ENGINE = create_engine(DB_URL, future=True, pool_pre_ping=True,
                                    connect_args={"check_same_thread": False, "timeout": 30} if DB_URL.startswith("sqlite") else {})
            if DB_URL.startswith("sqlite"):
                @event.listens_for(_ENGINE, "connect")
                def _pragmas(dbapi_con, _):
                    c = dbapi_con.cursor()
                    c.execute("PRAGMA journal_mode=WAL"); c.execute("PRAGMA foreign_keys=ON"); c.execute("PRAGMA synchronous=NORMAL")
                    c.close()
            Base.metadata.create_all(_ENGINE)
            _SESSION = sessionmaker(_ENGINE, expire_on_commit=False, future=True)
    return _ENGINE


@contextmanager
def session():
    """Transactional scope: commit on success, roll back on any exception."""
    engine()
    s = _SESSION()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def counts() -> dict:
    with session() as s:
        return {t.name: s.execute(select(func.count()).select_from(t)).scalar_one() for t in Base.metadata.sorted_tables}


def status() -> dict:
    try:
        c = counts()
        return {"ok": True, "url": DB_URL.split("@")[-1] if "@" in DB_URL else DB_URL, "dialect": engine().dialect.name, "schema_version": SCHEMA_VERSION,
                "tables": c, "log_records_policy": "not duplicated by default — records live once in data/processed/records.parquet; "
                                                  "load_log_records() fills this table in chunks when required"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


# ------------------------------------------------------------------------------------------------ writers used by the API
def audit(action: str, method: str | None = None, path: str | None = None, status_code: int | None = None, client: str | None = None,
          actor: str = "anonymous", detail: dict | None = None):
    try:
        with session() as s:
            s.add(AuditLog(action=action, method=method, path=(path or "")[:255], status_code=status_code, client=client, actor=actor[:80], detail=detail))
    except Exception:  # noqa: BLE001  — auditing must never break a request
        pass


def save_prediction(p: dict, source: str = "api"):
    if not p.get("prediction_id"):
        return
    with session() as s:
        ex = s.execute(select(PredictionResult).where(PredictionResult.prediction_id == p["prediction_id"])).scalar_one_or_none()
        if ex:
            return
        iv = p.get("count_interval_95") or [None, None]
        s.add(PredictionResult(prediction_id=p["prediction_id"], issued_us=_iso_us(p.get("issued_at")), horizon_min=int(p.get("horizon_min") or 0),
                               probability=p.get("probability"), expected_count=p.get("expected_count"), interval_low=iv[0], interval_high=iv[1],
                               risk_category=p.get("risk_category"), status=p.get("status", "available"), model_version=p.get("model_version"),
                               observed=(p.get("observed_outcome") or {}).get("alert_records") if isinstance(p.get("observed_outcome"), dict) else None,
                               source=source, detail={k: p.get(k) for k in ("confidence", "uncertainty_interval", "contributing_features", "target_definition")}))


def save_anomalies(rows: list[dict], algorithm: str, metric: str | None, res: int):
    with session() as s:
        have = set(s.execute(select(AnomalyResult.anomaly_id).where(AnomalyResult.algorithm == algorithm)).scalars())
        for a in rows:
            if a["anomaly_id"] in have:
                continue
            s.add(AnomalyResult(anomaly_id=a["anomaly_id"], algorithm=algorithm, metric=metric, resolution_min=res, start_us=int(a["start_us"]), end_us=int(a["end_us"]),
                                severity=a.get("severity") or "LOW", score=_f(a.get("score")), threshold=_f(a.get("threshold")), observed=_f(a.get("observed")),
                                baseline=_f(a.get("baseline")), explanation=a.get("explanation"), model_version=a.get("model_version")))


def save_rca(incident_id: str, R: dict):
    with session() as s:
        s.execute(delete(RootCauseHypothesis).where(RootCauseHypothesis.incident_id == incident_id))
        s.execute(delete(EvidenceRecord).where(EvidenceRecord.incident_id == incident_id, EvidenceRecord.subject_type == "hypothesis"))
        for k, h in enumerate(R.get("hypotheses", []), 1):
            sc = h.get("ranking_score") if h.get("ranking_score") is not None else h.get("score")
            s.add(RootCauseHypothesis(incident_id=incident_id, hypothesis_id=h["id"], rank=k, hypothesis=h["hypothesis"], score=_f(sc),
                                      confidence=str(h.get("confidence")), label=h.get("label") or R.get("label", ""), engine_version=R.get("engine_version"),
                                      detail={x: h.get(x) for x in ("supporting_evidence", "contradicting_evidence", "affected_nodes", "affected_components",
                                                                    "recommended_investigation", "uncertainty", "explanation")}))
            for role, key in (("supporting", "supporting_records"), ("contradicting", "contradicting_records")):
                for r in (h.get(key) or [])[:20]:
                    if r.get("line_no") is None:
                        continue
                    s.add(EvidenceRecord(incident_id=incident_id, subject_type="hypothesis", subject_id=f"{incident_id}:{h['id']}", role=role,
                                         line_no=int(r["line_no"]), ts_us=r.get("ts_us"), event_id=r.get("event_id"), node=r.get("node"),
                                         note=(r.get("message") or "")[:300]))


def save_scenario(scenario_id: str, origin: str, params: dict, summary: dict, ms: int) -> str:
    rid = f"SCN-{scenario_id}-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S%f')}"
    with session() as s:
        s.add(ScenarioRun(run_id=rid, scenario_id=scenario_id, data_origin=origin, parameters=params, summary=summary, duration_ms=ms))
    return rid


def sync_recommendations():
    from .engine import recommend as REC
    st = REC._load()
    with session() as s:
        s.execute(delete(RecommendationApproval))
        for r in st["recs"].values():
            row = RecommendationRow(rec_id=r["rec_id"], incident_id=r.get("incident_id"), priority=r.get("priority"), title=r.get("title") or "", action=r.get("action"),
                                    status=r.get("execution_status") or "Suggested", confidence=str(r.get("confidence")),
                                    detail=json.loads(json.dumps(r, default=str)), updated_at=_now())
            s.merge(row)
        for a in st.get("audit", []):
            s.add(RecommendationApproval(rec_id=a["rec_id"], from_status=a.get("from"), to_status=a["to"], actor=a.get("actor") or "operator",
                                         note=a.get("note"), at=a.get("at") or "", simulated=bool(a.get("simulated", a["to"] in ("Executed", "Failed")))))


def sync_agents():
    from .agents import supervisor as SUP
    with session() as s:
        s.execute(delete(AgentExecution))
        for run in SUP.list_runs():
            try:
                w = SUP.get(run["workflow_id"])
            except Exception:  # noqa: BLE001
                continue
            for k, a in (w.get("agents") or {}).items():
                dur = None
                try:
                    dur = int((datetime.fromisoformat(a["completed_at"]) - datetime.fromisoformat(a["started_at"])).total_seconds() * 1000)
                except (KeyError, TypeError, ValueError):
                    pass
                s.add(AgentExecution(workflow_id=w["workflow_id"], incident_id=w.get("incident_id"), agent=k, status=a.get("status") or "?",
                                     started_at=a.get("started_at"), completed_at=a.get("completed_at"), duration_ms=dur,
                                     summary=a.get("output_summary"), error="; ".join(map(str, a.get("errors") or [])) or None))


# ------------------------------------------------------------------------------------------------ full sync from artefacts
def sync(store, progress=None, rca_major: bool = True) -> dict:
    """Populate the derived tables from the processed artefacts (idempotent; each table in its own transaction)."""
    import numpy as np
    import pandas as pd
    pr = progress or (lambda f, m: None)
    t0 = time.time()
    out = {}
    m = store.manifest
    with session() as s:
        s.execute(delete(DatasetManifest))
        c = m["counts"]
        s.add(DatasetManifest(filename=m.get("original_filename", "BGL.log"), sha256=m["sha256"], size_bytes=int(m.get("file_size_bytes", 0)), lines=int(c["lines"]),
                              valid_records=int(c.get("valid_records", 0)), alert_records=int(c.get("alert_records", 0)),
                              first_ts=(m.get("first_timestamp") or {}).get("utc"), last_ts=(m.get("last_timestamp") or {}).get("utc"),
                              parser_version=m.get("parser_version"), manifest=json.loads(json.dumps(m, default=str))))
        ij = s.execute(select(IngestionJob).where(IngestionJob.job_key == f"ingest-{m['sha256'][:12]}")).scalar_one_or_none()
        if not ij:
            s.add(IngestionJob(job_key=f"ingest-{m['sha256'][:12]}", dataset_sha256=m["sha256"], status="completed", stage="analytics", progress=1.0,
                               records_processed=int(c["lines"]), detail={"ingest_seconds": m.get("ingest_seconds"), "analytics_seconds": m.get("analytics_seconds")}))
    pr(0.05, "manifest")
    T = store.templates
    with session() as s:
        s.execute(delete(EventTemplate))
        s.add_all([EventTemplate(template_id=int(r.template_id), event_id=r.event_id, template=r.template, count=int(r.count), alert_count=int(r.alert_count),
                                 alert_ratio=float(r.alert_ratio), top_category=r.top_category, first_seen_us=_i(r.first_seen_us), first_line=_i(r.first_line),
                                 last_seen_us=_i(r.last_seen_us)) for r in T.itertuples()])
    out["event_templates"] = len(T)
    st = store.query(f"""select template_id t, strftime(make_timestamp(ts_us), '%Y-%m-%d') d, count(*) n, sum(is_alert::int) a, count(distinct node) nodes
                         from read_parquet('{store.records_path}') where ts_us is not null and template_id is not null group by 1, 2""")
    with session() as s:
        s.execute(delete(EventStatistic))
        s.execute(EventStatistic.__table__.insert(), [{"event_id": f"E{int(r.t) + 1}", "day": r.d, "records": int(r.n), "alerts": int(r.a), "nodes": int(r.nodes)}
                                                      for r in st.itertuples()])
    out["event_statistics"] = len(st)
    pr(0.2, "templates & statistics")
    from .engine import features as F
    df = F.load(5)
    cols = ["events", "alerts", "severe", "nodes", "templates", "new_templates", "template_entropy", "alerts_z", "events_z"]
    with session() as s:
        s.execute(delete(FeatureWindow))
        recs = df[["start_us", *cols]].replace([np.inf, -np.inf], np.nan)
        rows = [{"resolution_min": 5, "start_us": int(r[0]), **{c: (None if pd.isna(v) else float(v)) for c, v in zip(cols, r[1:])}} for r in recs.itertuples(index=False)]
        for i in range(0, len(rows), 20000):
            s.execute(FeatureWindow.__table__.insert(), rows[i:i + 20000])
    out["feature_windows"] = len(df)
    pr(0.35, "feature windows")
    from .engine import rca
    disc = int(store.summary["discovery_end_us"])
    inc = store.incidents
    with session() as s:
        s.execute(delete(CorrelatedEvent)); s.execute(delete(RootCauseHypothesis)); s.execute(delete(EvidenceRecord)); s.execute(delete(IncidentRecord))
        s.add_all([IncidentRecord(incident_id=r.id, category=r.category, start_us=int(r.start_us), end_us=int(r.end_us), major=bool(r.major),
                                  n_records=int(r.n_records), n_midplanes=int(r.n_midplanes),
                                  categories=json.loads(r.categories) if isinstance(r.categories, str) else dict(r.categories),
                                  period="discovery" if r.start_us < disc else "evaluation") for r in inc.itertuples()])
    out["incident_records"] = len(inc)
    from .engine import correlation as C
    cdf, _, _ = C.load()
    with session() as s:
        rows = [{"correlation_id": r.correlation_id, "incident_id": None, "method": r.method, "source_event": str(r.source)[:80], "related_event": str(r.related)[:80],
                 "delta_t_s": _f(r.delta_t_s), "score": _f(r.score), "score_name": r.score_name, "relationship_type": r.relationship_type,
                 "instances": _i(r.instances), "evidence": json.loads(json.dumps(r.evidence, default=str)) if r.evidence is not None else None} for r in cdf.itertuples()]
        for i in range(0, len(rows), 5000):
            s.execute(CorrelatedEvent.__table__.insert(), rows[i:i + 5000])
    out["correlated_events"] = len(cdf)
    pr(0.45, "incidents & correlations")
    # RCA is persisted for every MAJOR incident in the evaluation period (the demo / test set); other incidents are
    # persisted the first time they are analysed through the API.
    n_rca = 0
    for iid, r in inc[(inc.major) & (inc.start_us >= disc)].iterrows():
        if rca_major:
            save_rca(iid, rca.cached(iid, 60)); n_rca += 1
    out["incidents_with_persisted_rca"] = n_rca
    from .engine import anomaly as A
    n_an = 0
    for det, metric in (("ewma", "severe"), ("robust_z", "severe"), ("isolation_forest", None)):
        r = A.run(store, 5, det, metric) if metric else A.run(store, 5, det)
        save_anomalies(r["anomalies"], det, metric, 5); n_an += len(r["anomalies"])
    out["anomaly_results"] = n_an
    pr(0.6, "anomalies")
    from .dashboard import _pred_arrays
    for h in (15, 60):
        t, p, mu, lo, hi, y, B = _pred_arrays(h)
        ver = f"predict-engine {B.get('version')}"
        band = np.select([p < 0.2, p < 0.5, p < 0.8], ["LOW", "MEDIUM", "HIGH"], "CRITICAL")
        with session() as s:
            s.execute(delete(PredictionResult).where(PredictionResult.horizon_min == h, PredictionResult.source == "batch"))
            rows = [{"prediction_id": f"PRED-{h}m-{i}", "issued_us": int(t[i]) + 5 * 60_000_000, "horizon_min": h, "probability": float(p[i]), "expected_count": float(mu[i]),
                     "interval_low": float(max(0, lo[i])), "interval_high": float(hi[i]), "risk_category": str(band[i]), "observed": None if np.isnan(y[i]) else float(y[i]),
                     "status": "available", "model_version": str(ver), "source": "batch", "detail": None, "created_at": _now()} for i in range(len(t))]
            for i in range(0, len(rows), 20000):
                s.execute(PredictionResult.__table__.insert(), rows[i:i + 20000])
        out[f"prediction_results_{h}m"] = len(t)
    pr(0.8, "predictions")
    sync_recommendations(); sync_agents()
    register_models(store)
    sync_evaluation()
    pr(0.95, "models & evaluation")
    out["seconds"] = round(time.time() - t0, 1)
    out["tables"] = counts()
    return out


def register_models(store):
    purpose = {"predict_engine.joblib": "Part 4 alert-count / probability engine (15 & 60 min)", "risk.joblib": "Part 6 operational-risk logistic model",
               "eval_selected.joblib": "Part 13 selected classifier (15 min) — used for SHAP"}
    with session() as s:
        s.execute(delete(ModelRegistry))
        for f in sorted(MODEL_DIR.glob("*.joblib")):
            h = hashlib.sha256(f.read_bytes()).hexdigest()
            s.add(ModelRegistry(name=f.stem, version=f"{f.stem}@{h[:12]}", artefact=f.name, sha256=h, size_bytes=f.stat().st_size,
                                trained_on=store.manifest["sha256"], purpose=purpose.get(f.name, "model artefact")))


def sync_evaluation():
    p = REPORT_DIR / "evaluation.json"
    if not p.exists():
        return
    r = json.loads(p.read_text(encoding="utf-8"))
    c = r["classification"]
    with session() as s:
        s.execute(delete(ModelEvaluation))
        for k, m in c["models"].items():
            for split in ("validation", "test"):
                x = m[split]
                s.add(ModelEvaluation(evaluation_version=str(r.get("version")), model=k, horizon_min=c["horizon_min"], split=split, selected=k == c["selected"],
                                      pr_auc=_f(x.get("pr_auc")), roc_auc=_f(x.get("roc_auc")), brier=_f(x.get("brier")), f1=_f(x.get("f1")),
                                      precision=_f(x.get("precision")), recall=_f(x.get("recall")), metrics=json.loads(json.dumps(x, default=str)),
                                      generated_at=r.get("generated_at")))


def load_log_records(store, limit: int | None = None, chunk: int = 100_000, progress=None) -> int:
    """Optional: copy parsed records into log_records in chunks (resumable: continues after the highest line_no present)."""
    with session() as s:
        start = s.execute(select(func.max(LogRecord.line_no))).scalar() or 0
    n = 0
    while True:
        if limit is not None and n >= limit:
            break
        k = chunk if limit is None else min(chunk, limit - n)
        df = store.query(f"""select line_no, ts_us, alert_category, is_alert, node, midplane, component, level, template_id, message, parse_status
                             from read_parquet('{store.records_path}') where line_no > ? order by line_no limit ?""", [start, k])
        if df.empty:
            break
        df = df.astype(object).where(df.notna(), None)
        with session() as s:
            s.execute(LogRecord.__table__.insert(), df.to_dict("records"))
        start = int(df.line_no.iat[-1]); n += len(df)
        if progress:
            progress(n, start)
    return n


def _f(v):
    try:
        v = float(v)
        return None if v != v or v in (float("inf"), float("-inf")) else v
    except (TypeError, ValueError):
        return None


def _i(v):
    try:
        return None if v is None or v != v else int(v)
    except (TypeError, ValueError):
        return None


def _iso_us(t) -> int:
    if t is None:
        return 0
    return int(datetime.fromisoformat(str(t).replace("Z", "+00:00")).timestamp() * 1_000_000)
