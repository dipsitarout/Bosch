"""Part 11/12 dashboard backend: every figure must come from the real BGL data / reports."""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BUILT = (ROOT / "data" / "models" / "predict_engine.joblib").exists() and (ROOT / "data" / "reports" / "risk.json").exists()


@pytest.fixture(scope="module")
def S():
    if not BUILT:
        pytest.skip("engine not built")
    from logpulse.store import STORE
    STORE.load()
    return STORE


def test_overview_kpis_match_manifest_and_incidents(S):
    from logpulse import dashboard as D
    o = D.overview(S)
    k, c = o["kpis"], S.manifest["counts"]
    assert k["total_logs"] == c["lines"] == 4_747_963
    assert k["alert_records"] == c["alert_records"] and k["normal_records"] == c["normal_records"]
    assert k["incidents"] == len(S.incidents) and k["major_incidents"] == int(S.incidents.major.sum())
    assert sum(x["records"] for x in o["categories"]) == c["alert_records"]
    assert sum(r["alerts"] for r in o["series"]) == c["alert_records"]
    assert {a["kind"] for a in o["activity"]} == {"anomaly", "prediction", "pattern", "rca", "recommendation"}


def test_log_search_filters_are_applied(S):
    from logpulse import dashboard as D
    r = D.logs_search(S, {"categories": ["KERNMNTF"], "q": "lustre"}, 1, 20)
    assert r["total"] > 0 and all(x["alert_category"] == "KERNMNTF" and "lustre" in x["raw"].lower() for x in r["rows"])
    r2 = D.logs_search(S, {"event_id": "E1"}, 2, 10)
    assert len(r2["rows"]) == 10 and all(x["event_id"] == "E1" for x in r2["rows"])
    with pytest.raises(ValueError):
        D._where({"event_id": "foo"})


def test_record_inspection_reconstructs_message_from_template(S):
    from logpulse import dashboard as D
    rows = D.logs_search(S, {"alerts_only": True}, 1, 1)["rows"]
    r = D.record(S, rows[0]["line_no"])
    assert r["record"]["line_no"] == rows[0]["line_no"] and r["template"] and r["event_id"]
    assert r["parsed"]["message"] and all(p["value"] in r["parsed"]["message"] for p in r["parameters"])


def test_prediction_series_reports_observed_outcomes_and_period(S):
    from logpulse import dashboard as D
    e = int(S.summary["t_end_us"])
    s = D.predict_series(60, e - 2 * 86_400_000_000, e)
    assert s["points"] and all(0 <= p["p"] <= 1 and p["period"] == "test" for p in s["points"])
    with pytest.raises(ValueError):
        D.predict_series(60, 0, e)


def test_evaluation_contains_real_metrics_for_every_horizon(S):
    import json
    from logpulse import dashboard as D
    ev = D.evaluation(S)
    pe = json.loads((ROOT / "data" / "reports" / "predict_engine.json").read_text(encoding="utf-8"))
    assert [p["horizon_min"] for p in ev["prediction"]] == sorted(int(h) for h in pe["horizons"])
    assert ev["risk"]["test"] is not None


def test_settings_declare_bgl_as_the_only_dataset(S):
    from logpulse import dashboard as D
    st = D.settings(S)
    assert st["benchmark_source"]["only_dataset"] is True and st["benchmark_source"]["sha256"] == S.manifest["sha256"]
    assert "Not affiliated" in st["disclaimer"]
