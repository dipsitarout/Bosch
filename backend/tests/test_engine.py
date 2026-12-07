"""Tests for the Part 4 core engine: Drain3 wrapper, causality (no look-ahead) of features, target construction,
split purging, anomaly records and prediction output. Data-dependent tests skip if the engine is not built."""
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from logpulse.engine import anomaly as A
from logpulse.engine import features as F
from logpulse.engine import predict as P
from logpulse.templates.drain3_miner import Drain3Miner

ROOT = Path(__file__).resolve().parents[2]
BUILT = (ROOT / "data" / "processed" / "features_5m.parquet").exists() and (ROOT / "data" / "models" / "predict_engine.joblib").exists()
needs_data = pytest.mark.skipif(not BUILT, reason="core engine not built")


# ---------------------------------------------------------------- Drain3 wrapper
def test_drain3_ids_are_deterministic_and_cached():
    msgs = ["Kill job <NUM> timed out", "cache parity error corrected", "Kill job <NUM> timed out", "iar <HEX> dear <HEX>"]
    a, b = Drain3Miner(4, 0.5, 100), Drain3Miner(4, 0.5, 100)
    ia, ib = [a.add(m) for m in msgs], [b.add(m) for m in msgs]
    assert ia == ib == [0, 1, 0, 2]
    assert [c.template for c in a.clusters] == ["Kill job <NUM> timed out", "cache parity error corrected", "iar <HEX> dear <HEX>"]
    assert a.parameters()["engine"] == "Drain3"


def test_drain3_generalises_variable_tokens():
    m = Drain3Miner(4, 0.5, 100)
    c1 = m.add("ciod: Error loading <PATH> permission denied")
    c2 = m.add("ciod: Error loading <PATH> access denied")          # same token count (Drain groups by length)
    assert c1 == c2
    assert "<*>" in m.clusters[c1].template


# ---------------------------------------------------------------- causality helpers
def test_robust_baseline_excludes_current_bucket_and_future():
    rng = np.random.default_rng(0)
    x = pd.Series(rng.poisson(3, 500).astype(float))
    med, scale, z = F._robust(x, 48)
    i = 300
    assert med.iloc[i] == pytest.approx(np.median(x.iloc[i - 48:i]))        # previous 48, not including i
    x2 = x.copy()
    x2.iloc[i:] = 10_000                                                      # change present + future
    med2, _, _ = F._robust(x2, 48)
    assert med2.iloc[i] == med.iloc[i]                                        # baseline at i unaffected


def test_trail_and_forward_sums():
    x = np.array([1, 0, 2, 3, 0, 5], float)
    assert P._trail(x, 2).tolist() == [1, 1, 2, 5, 3, 5]
    f = P._forward(x, 2)                       # sum of x[i+1 .. i+2]
    assert f[:4].tolist() == [2, 5, 3, 5] and np.isnan(f[4:]).all()


@needs_data
def test_prediction_features_are_causal():
    df = F.load(5).iloc[30000:31000].reset_index(drop=True)
    X_full, L_full = P.design(df)
    for i in (400, 650, 999):
        X_cut, L_cut = P.design(df.iloc[: i + 1].reset_index(drop=True))
        pd.testing.assert_series_equal(X_full.iloc[i], X_cut.iloc[-1], check_names=False)
        pd.testing.assert_series_equal(L_full.iloc[i], L_cut.iloc[-1], check_names=False)


@needs_data
def test_feature_files_are_consistent():
    import json
    man = json.loads((ROOT / "data" / "processed" / "manifest.json").read_text(encoding="utf-8"))
    tpl = pd.read_parquet(ROOT / "data" / "processed" / "templates.parquet")
    for res in (1, 5, 60):
        df = F.load(res)
        assert int(df.events.sum()) == man["counts"]["lines"]
        assert int(df.alerts.sum()) == man["counts"]["alert_records"]
        assert int(df.new_templates.sum()) == len(tpl)                       # each template is new exactly once
        assert (np.diff(df.start_us) == res * 60_000_000).all()               # dense grid
    a1, a60 = F.load(1), F.load(60)
    assert int(a1.events.iloc[:60].sum()) == int(a60.events.iloc[0])         # resolutions nest


# ---------------------------------------------------------------- splits
@needs_data
def test_splits_are_chronological_and_purged():
    rep = P.report()
    n = len(F.load(5))
    fit_end = int(P.FIT_END * n)
    for h, v in rep["horizons"].items():
        H = int(h) // P.BUCKET_MIN
        assert v["rows"]["fit"] <= fit_end - H                               # last H fit rows purged
    s = rep["splits"]
    assert s["fit"][1] == s["validation"][0] and s["validation"][1] == s["test"][0]


# ---------------------------------------------------------------- anomaly engine
def test_segments_bridge_single_gaps():
    flag = np.array([0, 1, 1, 0, 1, 0, 0, 1, 0], bool)
    assert A._segments(flag) == [(1, 4), (7, 7)]


def test_severity_bands():
    bands = A._severity_bands(list(range(1, 101)))
    assert A._sev_from_bands(10, bands) == "LOW" and A._sev_from_bands(70, bands) == "MEDIUM"
    assert A._sev_from_bands(90, bands) == "HIGH" and A._sev_from_bands(99, bands) == "CRITICAL"
    assert A._severity_bands([1, 2, 3]) is None


@needs_data
@pytest.mark.parametrize("det", list(A.DETECTORS))
def test_anomaly_records_have_required_fields(det):
    from logpulse.store import STORE
    STORE.load()
    r = A.run(STORE, 60, det, "severe")
    req = {"anomaly_id", "start", "end", "severity", "score", "algorithm", "baseline", "observed", "threshold",
           "records", "explanation", "model_version"}
    assert r["anomalies"], "detector produced no anomalies"
    for a in r["anomalies"][:20]:
        assert req <= set(a)
        assert a["severity"] in ("LOW", "MEDIUM", "HIGH", "CRITICAL")
        assert a["start_us"] < a["end_us"]


# ---------------------------------------------------------------- prediction output
@needs_data
def test_prediction_fields_and_unavailable():
    from logpulse.store import STORE
    STORE.load()
    rep = P.report()
    ex = {e["label"]: e["t"] for e in rep["examples"]}
    to_us = lambda s: int(pd.Timestamp(s).value // 1000)
    gap = next(v for k, v in ex.items() if "gap" in k)
    r = P.predict(STORE, to_us(gap), 30)
    assert r["status"] == "unavailable" and r["reason"]
    r = P.predict(STORE, 0, 30)
    assert r["status"] == "unavailable"
    ok = next(v for k, v in ex.items() if "Quiet" in k)
    r = P.predict(STORE, to_us(ok), 30)
    req = {"prediction_id", "issued_at", "horizon_min", "probability", "expected_count", "risk_category", "confidence",
           "calibration", "uncertainty_interval", "contributing_features", "evidence", "model_version", "dataset_checksum", "limitations"}
    assert r["status"] == "available" and req <= set(r)
    assert 0 <= r["probability"] <= 1
    lo, hi = r["uncertainty_interval"]["probability_90"]
    assert lo <= hi
    assert r["count_interval_80"][0] <= r["count_interval_80"][1] <= r["count_interval_95"][1]


# ---------------------------------------------------------------- PART 5: risk
from logpulse.engine import risk as R


def test_risk_bands():
    assert R.band_of(0.6, 0.05) == "CRITICAL" and R.band_of(0.3, 0.05) == "HIGH"
    assert R.band_of(0.11, 0.05) == "MEDIUM" and R.band_of(0.09, 0.05) == "LOW"


def test_jsd_bounds():
    P_ = np.array([[1.0, 0, 0], [1, 1, 0], [0, 0, 0]])
    Q_ = np.array([[0.0, 0, 1], [1, 1, 0], [1, 0, 0]])
    j = R._jsd(P_, Q_)
    assert j[0] == pytest.approx(1.0) and j[1] == pytest.approx(0.0) and j[2] == 0.0   # empty window -> 0


RISK_BUILT = (ROOT / "data" / "reports" / "risk.json").exists()


@pytest.mark.skipif(not (BUILT and RISK_BUILT), reason="risk model not built")
def test_risk_factors_are_causal():
    from logpulse.store import STORE
    STORE.load()
    df = F.load(5).reset_index(drop=True)
    fit_end = int(P.FIT_END * len(df))
    i = fit_end + 3000
    full, _ = R.factors(STORE, df, fit_end)
    cut, _ = R.factors(STORE, df.iloc[: i + 1].reset_index(drop=True), fit_end)
    pd.testing.assert_series_equal(full.iloc[i], cut.iloc[-1], check_names=False, rtol=1e-5)


@pytest.mark.skipif(not (BUILT and RISK_BUILT), reason="risk model not built")
def test_risk_explain_keeps_quantities_separate():
    from logpulse.store import STORE
    STORE.load()
    rep = R.report()
    assert {f["key"] for f in rep["factors"]} == set(R.FACTOR_KEYS) and len(R.FACTOR_KEYS) == 9
    inc = STORE.incidents[STORE.incidents.major].iloc[-5]
    e = R.explain(STORE, int(inc.start_us) + 300_000_000)
    for k in ("operational_risk", "anomaly_score", "predicted_alert_probability", "model_confidence", "prediction_uncertainty"):
        assert k in e
    assert e["operational_risk"]["band"] in R.BANDS
    assert len(e["contributions"]) == 9 and "why" in e["change"]["1 h earlier"]
    assert R.explain(STORE, 0)["status"] == "unavailable"


# ---------------------------------------------------------------- PART 6: correlation
from logpulse.engine import correlation as K


def test_phi_coefficient():
    assert K._phi(np.array(100.0), np.array(10.0), np.array(10.0), np.array(10.0)) == pytest.approx(1.0)
    assert abs(float(K._phi(np.array(100.0), np.array(10.0), np.array(10.0), np.array(1.0)))) < 1e-9   # independent


def test_sequence_detects_planted_order_and_not_reverse():
    rng = np.random.default_rng(1)
    a = np.sort(rng.integers(0, 10**12, 200))
    b = np.sort(a + rng.integers(1, 60_000_000, 200))            # B follows A within 1 min
    c = np.sort(rng.integers(0, 10**12, 200))                     # unrelated
    starts = {"A": a, "B": b, "C": c}
    base = {"A": 0.01, "B": 0.01, "C": 0.01}
    s = K._seq(starts, base, 0, 2 * 10**12, K.BU, 10, 5, 3.0, 0.1)
    pairs = set(zip(s.a, s.b))
    assert ("A", "B") in pairs
    assert ("A", "C") not in pairs and ("C", "B") not in pairs


CORR_BUILT = (ROOT / "data" / "reports" / "correlation.json").exists()


@pytest.mark.skipif(not CORR_BUILT, reason="correlation engine not built")
def test_every_correlation_has_required_fields():
    C, extras, G = K.load()
    req = {"correlation_id", "source", "related", "delta_t_s", "method", "score", "evidence", "relationship_type", "replicated"}
    assert req <= set(C.columns)
    assert set(C.method) == set(K.REL)                              # all 8 capabilities produced results
    assert (C.source != C.related).all() and C.correlation_id.is_unique
    assert (C.note.str.contains("not show")).all()
    assert G.number_of_edges() == len(C)


@pytest.mark.skipif(not (CORR_BUILT and BUILT), reason="correlation engine not built")
def test_correlation_evidence_drilldown():
    from logpulse.store import STORE
    STORE.load()
    C, _, _ = K.load()
    for m in ("sequence", "parameter", "node"):
        cid = C[C.method == m].correlation_id.iloc[0]
        e = K.evidence(STORE, cid)
        assert e["instances"] and any(i["records"] for i in e["instances"])
    eg = K.ego(STORE, C.source.iloc[0])
    assert eg["correlations"] and eg["related"]


# ---------------------------------------------------------------- Part 7 RCA
HYP_FIELDS = {"hypothesis", "supporting_evidence", "contradicting_evidence", "related_event_ids", "temporal_relationship",
              "affected_nodes", "affected_components", "ranking_score", "confidence", "explanation", "recommended_investigation",
              "supporting_records", "contradicting_records", "uncertainty", "label"}


@pytest.fixture(scope="module")
def rca_result():
    if not (CORR_BUILT and BUILT):
        pytest.skip("engine not built")
    from logpulse.store import STORE
    from logpulse.engine import rca
    STORE.load()
    iid = STORE.incidents[STORE.incidents.major].sort_values("start_us").id.iloc[-1]
    return STORE, rca, iid, rca.cached(iid, 60)


def test_rca_has_all_ten_steps(rca_result):
    _, _, _, r = rca_result
    for k in ("earliest_abnormal_event", "sequence", "alert_frequency", "recurring_templates", "related", "shared", "hypotheses", "uncertainty", "graph"):
        assert k in r
    seq = r["sequence"]
    assert [s["min_from_onset"] for s in seq] == sorted(s["min_from_onset"] for s in seq)
    if seq:
        assert r["earliest_abnormal_event"]["event_id"] == seq[0]["event_id"]
        assert all(s["poisson_p"] < 1e-3 and s["records_in_window"] >= 3 for s in seq)


def test_rca_hypotheses_fields_and_labels(rca_result):
    _, _, _, r = rca_result
    assert r["hypotheses"]
    for h in r["hypotheses"]:
        assert HYP_FIELDS <= set(h), HYP_FIELDS - set(h)
        assert "HYPOTHESIS" in h["label"] and "not a proven" in h["label"]
        assert all("line_no" in x and "raw" in x for x in h["supporting_records"] + h["contradicting_records"])
    scores = [h["ranking_score"] for h in r["hypotheses"] if h["ranking_score"] is not None]
    assert scores == sorted(scores, reverse=True)


def test_rca_recurrence_uses_only_earlier_incidents(rca_result):
    S, _, iid, r = rca_result
    n_prior = int((S.incidents.start_us < S.incidents.loc[iid].start_us).sum())
    assert all(t["earlier_incidents"] <= n_prior for t in r["recurring_templates"])


def test_rca_graph_nodes_drill_down_to_records(rca_result):
    S, rca, iid, r = rca_result
    ids = {n["id"] for n in r["graph"]["nodes"]}
    assert all(e["source"] in ids and e["target"] in ids for e in r["graph"]["edges"])
    for kind in ("H", "T", "M"):
        n = next((x for x in ids if x.startswith(kind + ":")), None)
        if n:
            d = rca.records(S, iid, n)
            assert d.get("records") or d.get("supporting") is not None


# ---------------------------------------------------------------- Part 8 recommendations
@pytest.fixture
def rec_engine(tmp_path, monkeypatch, rca_result):
    from logpulse.engine import recommend as R
    monkeypatch.setattr(R, "WF_DIR", tmp_path)
    monkeypatch.setattr(R, "WF_PATH", tmp_path / "wf.json")
    S, _, iid, _ = rca_result
    return R, R.generate(S, iid)


def test_recommendations_have_all_fields(rec_engine):
    R, g = rec_engine
    req = {"rec_id", "priority", "action", "reason", "supporting_evidence", "expected_impact", "confidence", "risk_of_action",
           "required_approval", "execution_status", "rollback"}
    assert g["recommendations"]
    for r in g["recommendations"]:
        assert req <= set(r) and r["execution_status"] == "Suggested" and r["priority"] in ("P1", "P2", "P3", "P4")
        assert r["catalogue_code"] in R.CAT
    assert any(s["code"] == "RESOURCE_PRESSURE" for s in g["suppressed"])        # BGL has no resource measurements
    assert not any(r["catalogue_code"] == "RESOURCE_PRESSURE" for r in g["recommendations"])


def test_workflow_transitions_and_simulated_adapter(rec_engine):
    R, g = rec_engine
    a, b = g["recommendations"][0]["rec_id"], g["recommendations"][1]["rec_id"]
    with pytest.raises(ValueError):
        R.transition(a, "Executed")                                              # must be approved first
    R.transition(a, "Approved")
    x = R.transition(a, "Executed")
    assert x["execution_status"] == "Executed" and "SIMULATED" in x["result"]["label"]
    with pytest.raises(ValueError):
        R.transition(a, "Suggested")                                             # Executed is final
    R.transition(b, "Approved")
    y = R.transition(b, "Executed", simulate_failure=True)
    assert y["execution_status"] == "Failed"
    assert R.transition(b, "Suggested")["execution_status"] == "Suggested"
    L = R.listing()
    assert [e["to"] for e in L["audit"]] == ["Approved", "Executed", "Approved", "Failed", "Suggested"]
    R.generate(*[__import__("logpulse.store", fromlist=["STORE"]).STORE, g["incident_id"]])
    assert R.listing()["recommendations"] and next(r for r in R.listing()["recommendations"] if r["rec_id"] == a)["execution_status"] == "Executed"
