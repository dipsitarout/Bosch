"""Tests for the Part 9 multi-agent system: LangGraph structure, full run, validation, retries, error handling,
supervisor abort, persistence, SSE stream and determinism. Run against the real engine outputs; skipped if not built."""
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[2]
BUILT = (ROOT / "data" / "reports" / "correlation.json").exists() and (ROOT / "data" / "models" / "risk.joblib").exists()
pytestmark = pytest.mark.skipif(not BUILT, reason="engine not built")

INC = "INC-0304"


@pytest.fixture
def S(tmp_path, monkeypatch):
    from logpulse.store import STORE
    from logpulse.agents import supervisor as SUP
    from logpulse.engine import recommend as REC
    STORE.load()
    monkeypatch.setattr(SUP, "RUN_DIR", tmp_path / "runs")
    monkeypatch.setattr(REC, "WF_DIR", tmp_path)
    monkeypatch.setattr(REC, "WF_PATH", tmp_path / "recs.json")
    return SUP


def _run(S, **kw):
    wf = S.start(INC, **kw)
    chunks = list(S.stream(wf))
    return wf, S.get(wf), chunks


def test_graph_has_supervisor_and_five_agents_with_parallel_fanout(S):
    g = S.graph_description()
    for n in ("supervisor_plan", "supervisor_gate", "supervisor_finalize", "log_intelligence", "anomaly_detection",
              "correlation_rca", "predictive_failure", "advisor"):
        assert n in g["nodes"]
    cond = {e["target"] for e in g["edges"] if e["source"] == "supervisor_gate" and e["conditional"]}
    assert cond == {"anomaly_detection", "correlation_rca", "predictive_failure", "supervisor_finalize"}
    assert {e["source"] for e in g["edges"] if e["target"] == "advisor"} == {"anomaly_detection", "correlation_rca", "predictive_failure"}
    assert g["llm_used"] is False


def test_full_run_completes_validates_persists_and_streams(S):
    from logpulse.agents.schemas import OUTPUT_SCHEMAS
    wf, d, chunks = _run(S)
    assert d["status"] == "completed" and not d["errors"]
    for k, a in d["agents"].items():
        assert a["status"] == "completed", k
        assert all(t["status"] == "completed" for t in a["tasks"] if k != "supervisor")
    for k, schema in OUTPUT_SCHEMAS.items():
        schema.model_validate(d["outputs"][k])
    assert d["outputs"]["log_intelligence"]["dataset_valid"] and d["outputs"]["log_intelligence"]["sha256_verified"]
    ev = S.trace(wf)
    assert ev[0]["event"] == "workflow_started" and ev[-1]["event"] == "workflow_completed"
    assert [e["seq"] for e in ev] == list(range(1, len(ev) + 1))
    assert sum(e["event"] == "validation_passed" for e in ev) == 5
    assert (S.RUN_DIR / f"{wf}.json").exists() and (S.RUN_DIR / f"{wf}.events.jsonl").exists()
    assert chunks[-1].startswith("event: end") and sum(c.startswith("id:") for c in chunks) == len(ev)
    for a in d["outputs"]["advisor"]["standard_answers"]:
        assert a["grounded"] and a["llm_used"] is False
    assert any(a["evidence"] for a in d["outputs"]["advisor"]["standard_answers"])
    assert "HYPOTHESIS" in d["final"]["top_hypothesis"]["label"]


def test_transient_error_is_retried_safely(S):
    _, d, _ = _run(S, fault={"agent": "anomaly_detection", "task": "Detect abnormal behaviour", "kind": "transient", "times": 2})
    t = next(t for t in d["agents"]["anomaly_detection"]["tasks"] if t["name"] == "Detect abnormal behaviour")
    assert d["status"] == "completed" and t["attempts"] == 3 and t["status"] == "completed"


def test_persistent_transient_error_fails_after_max_attempts(S):
    _, d, _ = _run(S, fault={"agent": "predictive_failure", "task": "Forecast future alert activity", "kind": "transient", "times": 9})
    t = d["agents"]["predictive_failure"]["tasks"][0]
    assert t["attempts"] == S.MAX_ATTEMPTS and d["agents"]["predictive_failure"]["status"] == "failed"
    assert d["status"] == "completed_with_errors"


def test_fatal_error_is_not_retried_and_advisor_refuses_to_guess(S):
    wf, d, _ = _run(S, fault={"agent": "correlation_rca", "task": "Identify candidate root causes", "kind": "fatal"})
    assert d["agents"]["correlation_rca"]["tasks"][0]["attempts"] == 1
    assert d["status"] == "completed_with_errors" and d["agents"]["advisor"]["status"] == "completed"
    a = S.ask(wf, "What is the most likely root cause hypothesis?")
    assert a["answer"].startswith("Not available")


def test_supervisor_aborts_when_log_intelligence_fails(S):
    _, d, _ = _run(S, fault={"agent": "log_intelligence", "task": "Parse records", "kind": "fatal"})
    assert d["status"] == "failed"
    for k in ("anomaly_detection", "correlation_rca", "predictive_failure", "advisor"):
        assert d["agents"][k]["status"] == "skipped"


def test_schemas_reject_invalid_outputs():
    from logpulse.agents.schemas import CorrelationRcaOutput, PredictiveOutput
    with pytest.raises(ValidationError):
        CorrelationRcaOutput(correlations=[], sequence=[], graph={}, candidates=[], evidence={},
                             ranked_hypotheses=[{"id": "H1", "label": "root cause"}])
    with pytest.raises(ValidationError):
        PredictiveOutput(issue_time="x", forecasts=[], probabilities={"60m": 1.4}, expected_counts={}, risk_progression={},
                         uncertainty={}, explanation={})


def test_numbers_are_deterministic_across_runs(S):
    _, a, _ = _run(S)
    _, b, _ = _run(S)
    for k in ("log_intelligence", "anomaly_detection", "correlation_rca", "predictive_failure"):
        x, y = dict(a["outputs"][k]), dict(b["outputs"][k])
        if k == "log_intelligence":
            for o in (x, y):
                o["validation"] = {kk: v for kk, v in o["validation"].items() if kk != "sha256_method"}
        assert json.dumps(x, sort_keys=True, default=str) == json.dumps(y, sort_keys=True, default=str), k
