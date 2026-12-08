"""Gemini LLM path: grounded `generate()`, model fallback, RCA explanation and report executive summary.

No real API call is made: a fake google-genai client returns controlled text, so acceptance and rejection are deterministic.
"""
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROC = ROOT / "data" / "processed" / "records.parquet"
need_data = pytest.mark.skipif(not PROC.exists(), reason="BGL not processed")
genai = pytest.importorskip("google.genai")
from google.genai import errors  # noqa: E402

GROUNDED = "H1: shared trigger E63 on R71-M0, ranking score 0.44, confidence low. 24 records."


def fake_client(text, finish="STOP", busy=(), seen=None):
    class _Models:
        def generate_content(self, model, contents, config):
            if seen is not None:
                seen.append({"model": model, "contents": contents, "system": config.system_instruction})
            if model in busy:
                raise errors.APIError(503, {"error": {"code": 503, "status": "UNAVAILABLE", "message": "high demand"}})
            return SimpleNamespace(text=text, model_version=f"{model}-001",
                                   candidates=[SimpleNamespace(finish_reason=SimpleNamespace(name=finish))])

    class _Client:
        def __init__(self, *a, **k):
            self.models = _Models()
    return _Client


@pytest.fixture
def llm_on(monkeypatch):
    from logpulse.advisor import llm
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.delenv("LOGPULSE_LLM", raising=False)
    monkeypatch.setenv("LOGPULSE_GEMINI_MODELS", "busy-model,good-model")
    return llm


def test_generate_accepts_grounded_text_and_rejects_new_facts(llm_on, monkeypatch):
    seen = []
    monkeypatch.setattr(genai, "Client", fake_client("The top hypothesis is E63 on R71-M0 (score 0.44, low confidence).", seen=seen))
    r = llm_on.generate("sys", "user", GROUNDED, must_contain=("hypothes",))
    assert r["accepted"] and r["provider"] == "gemini" and "E63" in r["text"]
    assert seen[0]["model"] == "busy-model" and seen[0]["system"] == "sys"
    # a new number, a new event ID and a new midplane are each rejected
    for bad in ("The top hypothesis is E63 with 97% certainty.", "The hypothesis E99 explains it.", "A hypothesis: R12-M1 failed."):
        monkeypatch.setattr(genai, "Client", fake_client(bad))
        r = llm_on.generate("sys", "user", GROUNDED, must_contain=("hypothes",))
        assert not r["accepted"] and "grounding check" in r["reason"], bad
    # required wording is enforced: an RCA explanation must call the candidates hypotheses
    monkeypatch.setattr(genai, "Client", fake_client("E63 on R71-M0 caused it."))
    r = llm_on.generate("sys", "user", GROUNDED, must_contain=("hypothes",))
    assert not r["accepted"] and "missing required wording" in r["reason"]


def test_overloaded_model_falls_through_and_bad_finishes_are_rejected(llm_on, monkeypatch):
    seen = []
    monkeypatch.setattr(genai, "Client", fake_client("H1 (E63 on R71-M0, score 0.44) is a hypothesis.", busy=("busy-model",), seen=seen))
    r = llm_on.generate("sys", "user", GROUNDED, must_contain=("hypothes",))
    assert r["accepted"] and r["model"] == "good-model-001"
    assert [s["model"] for s in seen] == ["busy-model", "good-model"]
    monkeypatch.setattr(genai, "Client", fake_client("x", busy=("busy-model", "good-model")))
    r = llm_on.generate("sys", "user", GROUNDED)
    assert not r["accepted"] and "all Gemini models unavailable" in r["reason"]
    monkeypatch.setattr(genai, "Client", fake_client("H1 is a hypothesis", finish="MAX_TOKENS"))
    assert "truncated" in llm_on.generate("sys", "user", GROUNDED)["reason"]
    monkeypatch.setattr(genai, "Client", fake_client("", finish="SAFETY"))
    assert "declined" in llm_on.generate("sys", "user", GROUNDED)["reason"]


def test_without_key_nothing_is_generated(monkeypatch):
    from logpulse.advisor import llm
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("LOGPULSE_LLM", raising=False)
    r = llm.generate("sys", "user", "facts")
    assert r["accepted"] is False and r["available"] is False and "GEMINI_API_KEY" in r["reason"]
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv("LOGPULSE_LLM", "off")
    assert llm.available()["available"] is False


def test_report_summary_is_inserted_only_when_accepted():
    from logpulse.narrative import with_summary
    md = "# Incident report — INC-0485\n\nbody"
    assert with_summary(md, None) == md
    assert with_summary(md, {"accepted": False, "reason": "x"}) == md
    out = with_summary(md, {"accepted": True, "text": "Short summary.", "model": "gemini-3.5-flash", "generated_at": "2026-12-08T00:00:00+00:00"})
    assert out.startswith("# Incident report — INC-0485\n\n## Executive summary") and "Short summary." in out and out.endswith("body")


@need_data
def test_rca_explanation_endpoint_is_grounded_cached_and_audited(llm_on, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from logpulse import narrative as NAR
    from logpulse.api import app
    from logpulse.engine import rca
    from logpulse.store import STORE
    monkeypatch.setattr(NAR, "DIR", tmp_path)
    STORE.load()
    grounded = NAR.rca_grounded_text(rca.cached("INC-0485", 60))
    assert "HYPOTHESIS" in grounded and "Contradicting:" in grounded
    first = grounded.split("\n")[3].split(":")[0]                       # e.g. "H1"
    monkeypatch.setattr(genai, "Client", fake_client(f"{first} is the leading hypothesis, but it is not proven."))
    with TestClient(app) as c:
        assert c.get("/api/llm/rca/INC-0485").json()["cached"] is None
        r = c.post("/api/llm/rca/INC-0485").json()["cached"]
        assert r["accepted"] and r["deterministic_text"] == grounded
        assert c.get("/api/llm/rca/INC-0485").json()["cached"]["text"] == r["text"]   # cached: no second call
        assert c.post("/api/llm/rca/INC-9999").status_code == 404
        assert c.post("/api/llm/report/INC-9999").status_code == 404
