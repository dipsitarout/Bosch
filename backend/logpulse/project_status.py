"""Project status: assembles RECORDED results only (test runs, evaluation, early-warning study) plus a live Docker probe.

Nothing here is hard-coded as passed: every gate status is derived from the recorded test results file written by
`tests/record_results.py`. If a source was never recorded, its status is "not recorded".
"""
from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path

from .config import REPORT_DIR

RESULTS = REPORT_DIR / "test_results.json"

# Gate -> evidence sources (pytest files and/or recorded checks). Status = every source recorded and passing.
GATES = [
    ("G1", "Inspection & foundations", "Repository, BGL format, architecture, database, API, frontend shell, Docker deployment",
     ["pytest:test_dashboard.py", "pytest:test_part15_21.py", "check:docker"]),
    ("G2", "Real data engine", "Streaming ingestion, parsing, Drain3 templates, causal features, anomaly detection",
     ["pytest:test_parser.py", "pytest:test_engine.py"]),
    ("G3", "Predictive intelligence", "Chronological split with embargo, baselines, calibrated models, early-warning analysis",
     ["pytest:test_evaluation.py", "pytest:test_early_warning.py"]),
    ("G4", "Correlation & RCA", "Temporal / sequence / spatial correlation, evidence graph, ranked hypotheses, recommendations",
     ["pytest:test_engine.py"]),
    ("G5", "Multi-agent system", "Supervisor + five agents, retries, grounded advisor without an LLM",
     ["pytest:test_agents.py", "pytest:test_advisor.py"]),
    ("G6", "Frontend", "14 pages driven in headless Chrome: renders, tabs and interactions",
     ["check:ui"]),
    ("G7", "Advanced features", "Five use cases, replay, what-if, similarity, fatigue, SHAP, reports",
     ["pytest:test_part15_21.py"]),
    ("G8", "Final validation", "Whole suite, complete BGL.log end-to-end, offline mode",
     ["pytest:*", "check:e2e_full", "check:offline"]),
]

CAPABILITIES = [
    ("Ingest BGL.log", "/settings"), ("Parse every line", "/logs"), ("Mine event templates", "/events"),
    ("Engineer causal features", "/events"), ("Detect anomalies", "/anomaly"), ("Predict future alerts", "/predict"),
    ("Chronological evaluation", "/evaluation"), ("Correlate events", "/correlation"), ("RCA hypotheses", "/rca"),
    ("Recommendations with approval", "/recommendations"), ("AI advisor (grounded)", "/advisor"), ("Five use cases", "/scenarios"),
    ("Enterprise dashboard", "/"), ("No external LLM required", "/advisor"), ("Reliable end-to-end demo", "/?tab=e2e"),
]


def _load(p):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _source_ok(src: str, rec: dict | None):
    if not rec:
        return None
    kind, name = src.split(":", 1)
    if kind == "pytest":
        py = rec.get("pytest")
        if not py:
            return None
        if name == "*":
            return py["failed"] == 0 and py["errors"] == 0 and py["passed"] > 0
        f = next((x for x in py["files"] if x["file"] == name), None)
        return None if f is None else (f["failed"] == 0 and f["errors"] == 0 and f["passed"] > 0)
    c = (rec.get("checks") or {}).get(name)
    return None if c is None else bool(c.get("ok"))


def docker_probe() -> dict:
    """Live, fixed command (never derived from log text). Reports whether Docker is installed and the engine reachable."""
    if Path("/.dockerenv").exists():
        return {"installed": True, "engine_running": True, "server_version": "container",
                "in_container": True, "detail": "this API is running inside a Docker container"}
    exe = shutil.which("docker")
    if not exe:
        return {"installed": False, "engine_running": False, "detail": "docker CLI not found on PATH"}
    try:
        r = subprocess.run([exe, "version", "--format", "{{.Server.Version}}"], capture_output=True, text=True, timeout=8)
        ok = r.returncode == 0 and r.stdout.strip() != ""
        return {"installed": True, "engine_running": ok, "server_version": r.stdout.strip() or None,
                "detail": "engine reachable" if ok else (r.stderr.strip().splitlines() or ["engine not reachable"])[-1][:200]}
    except Exception as e:  # timeout etc.
        return {"installed": True, "engine_running": False, "detail": f"{type(e).__name__}"}


def status() -> dict:
    from . import early_warning_study as EWS
    from . import evaluation as EVAL
    rec = _load(RESULTS)
    gates = []
    for gid, name, what, srcs in GATES:
        st = [_source_ok(s, rec) for s in srcs]
        gates.append({"id": gid, "name": name, "what": what, "sources": srcs,
                      "status": "pass" if all(x is True for x in st) else ("fail" if any(x is False for x in st) else "not recorded")})
    ev = EVAL.load()
    head = None
    if ev:
        c = ev["classification"]; m = c["models"][c["selected"]]; ew = ev["early_warning"]
        head = {"selected": m["label"], "horizon_min": c["horizon_min"], "test_pr_auc": m["test"]["pr_auc"],
                "test_prevalence": c["prevalence"]["test"], "test_roc_auc": m["test"]["roc_auc"], "brier_skill": m["test"]["brier_skill"],
                "precision": m["test"]["precision"], "recall": m["test"]["recall"],
                "fresh_episodes": ew["fresh_episodes"], "fresh_warned": ew["fresh_warned"], "false_warnings_per_day": ew["false_warnings_per_day"],
                "lead_min_median": ew["lead_min"]["median"], "test_days": ew["test_days"], "periods": c["periods"],
                "models": [{"key": k, "label": v["label"], "test_pr_auc": v["test"]["pr_auc"], "test_roc_auc": v["test"]["roc_auc"]}
                           for k, v in c["models"].items()]}
    return {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "recorded": rec, "gates": gates, "evaluation": head,
            "early_warning_study": EWS.load(), "docker": docker_probe(),
            "capabilities": [{"name": n, "page": p} for n, p in CAPABILITIES]}


def watchlist(store, t_us: int | None = None, k: int = 10, days: int = 30) -> dict:
    """Midplanes ranked by alert records in the `days` before t (causal). A prioritisation aid, not a prediction of failure."""
    from . import early_warning_study as EWS
    from .store import iso
    end = int(t_us if t_us is not None else store.summary["t_end_us"])
    df = store.query(f"select midplane, count(*) n, max(ts_us) last_us from read_parquet('{store.records_path}') "
                     "where is_alert and midplane is not null and ts_us < ? and ts_us >= ? group by 1 order by n desc, midplane limit ?",
                     [end, end - days * 86_400_000_000, int(k)])
    study = EWS.load()
    wl = (study or {}).get("watch_list", {})
    return {"as_of": iso(end), "window_days": days, "data_origin": "REAL",
            "midplanes": [{"rank": i + 1, "midplane": r.midplane, "alert_records": int(r.n), "last_alert": iso(int(r.last_us))}
                          for i, r in enumerate(df.itertuples())],
            "measured_hit_rate": wl.get("test"), "midplanes_total": wl.get("midplanes"),
            "note": "Ranks WHERE alert activity has concentrated recently. On held-out test data the top-10 contained the next fresh "
                    "episode's midplane at the measured rate shown — about twice chance, but most episodes still start elsewhere."}

