"""Early-warning study, midplane watch list and project-status endpoint."""
import json
import os
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
PROC = ROOT / "data" / "processed" / "records.parquet"
STUDY = ROOT / "data" / "reports" / "early_warning_study.json"
need_data = pytest.mark.skipif(not PROC.exists(), reason="BGL not processed")
need_study = pytest.mark.skipif(not STUDY.exists(), reason="early-warning study not run")


@pytest.fixture(scope="module")
def client():
    os.environ.setdefault("LOGPULSE_LLM", "off")
    from fastapi.testclient import TestClient
    from logpulse.api import app
    with TestClient(app) as c:
        yield c


def test_fresh_onset_definition_is_causal_and_exact():
    from logpulse.early_warning_study import Q, _fresh
    a = np.zeros(60)
    a[[20, 25, 45]] = 1           # 20: fresh (quiet before); 25: not fresh (alert 5 buckets earlier); 45: fresh (20 quiet buckets)
    f = _fresh(a)
    assert list(np.where(f)[0]) == [20, 45]
    a2 = np.zeros(60); a2[Q - 1] = 1  # not enough history to know it is fresh
    assert not _fresh(a2).any()


@need_study
def test_study_protocol_and_honest_conclusion():
    r = json.loads(STUDY.read_text(encoding="utf-8"))
    assert r["data_origin"] == "REAL"
    for o in r["onset"]:
        assert set(o["rows"]) == {"train", "validation", "test"}
        for k, m in o["models"].items():
            if k.startswith("onset"):
                # the warning threshold is fixed on validation under a false-warning budget, then applied to test once
                assert m["validation_false_per_day"] <= 1.0 + 1e-9
                assert 0 <= m["test_detected"] <= m["test_episodes"]
                assert 0.0 <= m["test_pr_auc"] <= 1.0
    w = r["watch_list"]
    for split in ("validation", "test"):
        s = w[split]
        assert s["top10_chance"] == pytest.approx(10 / w["midplanes"])
        assert s["top10_hit_rate"] == pytest.approx(s["top10_hits"] / s["fresh_onsets"])
        assert s["top5_hits"] <= s["top10_hits"]
    # the onset model must not be described as an improvement unless it actually is one
    assert any("NOT promoted" in c for c in r["conclusion"])


@need_data
def test_watchlist_uses_only_past_alerts(client):
    from logpulse.project_status import watchlist
    from logpulse.store import STORE
    STORE.load()
    t = int(STORE.summary["t_end_us"]) - 40 * 86_400_000_000
    w = watchlist(STORE, t, 10, 30)
    assert w["midplanes"], "expected alert activity in the 30 days before t"
    counts = [m["alert_records"] for m in w["midplanes"]]
    assert counts == sorted(counts, reverse=True)
    from logpulse.store import iso
    assert all(m["last_alert"] < iso(t) for m in w["midplanes"])
    r = client.get("/api/early-warning/watchlist?k=5")
    assert r.status_code == 200 and len(r.json()["midplanes"]) <= 5 and r.json()["data_origin"] == "REAL"
    assert client.get("/api/early-warning/watchlist?k=0").status_code == 422


def test_project_status_derives_gates_from_recorded_results(client, tmp_path, monkeypatch):
    from logpulse import project_status as PS
    monkeypatch.setattr(PS, "RESULTS", tmp_path / "missing.json")
    j = client.get("/api/project-status").json()
    assert {g["status"] for g in j["gates"]} == {"not recorded"}          # nothing recorded -> nothing claimed
    assert isinstance(j["docker"]["installed"], bool)
    files = [{"file": f, "passed": 3, "failed": 0, "errors": 0, "skipped": 0} for f in
             ("test_dashboard.py", "test_part15_21.py", "test_parser.py", "test_engine.py", "test_evaluation.py",
              "test_early_warning.py", "test_agents.py", "test_advisor.py")]
    files[3]["failed"] = 1                                                 # test_engine.py has a failure
    rec = {"pytest": {"passed": 23, "failed": 1, "errors": 0, "skipped": 0, "files": files},
           "checks": {"ui": {"ok": True}, "offline": {"ok": True}}}
    p = tmp_path / "rec.json"; p.write_text(json.dumps(rec), encoding="utf-8")
    monkeypatch.setattr(PS, "RESULTS", p)
    g = {x["id"]: x["status"] for x in client.get("/api/project-status").json()["gates"]}
    assert g["G2"] == "fail" and g["G4"] == "fail"                        # gates backed by test_engine.py
    assert g["G5"] == "pass" and g["G6"] == "pass"
    assert g["G8"] == "fail"                                               # whole suite has a failure; e2e_full not recorded
