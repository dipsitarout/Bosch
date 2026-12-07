"""Part 13 (evaluation protocol) and Part 14 (Day-1 workflow)."""
import json
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
FEAT = ROOT / "data" / "processed" / "features_5m.parquet"
EVAL = ROOT / "data" / "reports" / "evaluation.json"
DAY1 = ROOT / "data" / "reports" / "day1.json"


def test_splits_are_chronological_with_embargo():
    from logpulse.evaluation import _splits
    tr, va, te = _splits(1000, 3)
    assert tr.max() < va.min() < te.min()
    assert va.min() - tr.max() == 4 and te.min() - va.max() == 4          # 3 buckets embargoed at each boundary
    assert len(set(tr) & set(va)) == 0 and len(set(va) & set(te)) == 0
    assert abs(len(tr) / 1000 - 0.70) < 0.01 and te.max() == 999


def test_historical_rate_baseline_is_causal():
    from logpulse.evaluation import _hist_rate
    rng = np.random.default_rng(1)
    y = (rng.random(2000) < 0.1).astype(float)
    r1 = _hist_rate(y, 3)
    y2 = y.copy(); y2[1500:] = 1 - y2[1500:]                                 # change the future
    r2 = _hist_rate(y2, 3)
    assert np.allclose(np.nan_to_num(r1[:1503]), np.nan_to_num(r2[:1503]))  # rows <= 1502 only see labels of rows <= 1499


def test_classification_metrics_definitions():
    from logpulse.evaluation import _cls
    y = np.array([1, 1, 0, 0, 0, 1]); h = np.array([1, 0, 1, 0, 0, 1])
    m = _cls(y, h)
    assert m["confusion"] == {"tp": 2, "fp": 1, "tn": 2, "fn": 1}
    assert m["precision"] == 2 / 3 and m["recall"] == 2 / 3 and m["specificity"] == 2 / 3
    assert m["fpr"] == 1 / 3 and m["fnr"] == 1 / 3 and m["accuracy"] == 4 / 6


@pytest.mark.skipif(not FEAT.exists(), reason="features not built")
def test_features_do_not_use_future_data():
    from logpulse.engine import features as F
    from logpulse.engine import predict as P
    df = F.load(5).reset_index(drop=True)
    X, _ = P.design(df)
    k = 20_000
    Xk, _ = P.design(df.iloc[:k].reset_index(drop=True))
    assert np.allclose(X.iloc[:k].to_numpy(), Xk.to_numpy(), equal_nan=True)


@pytest.mark.skipif(not EVAL.exists(), reason="evaluation not run")
def test_evaluation_report_is_internally_consistent():
    r = json.loads(EVAL.read_text(encoding="utf-8"))
    c = r["classification"]
    assert set(c["models"]) == {"majority", "hist_rate", "threshold", "logreg", "rf", "gb"}
    assert c["horizon_min"] == 15 and c["periods"]["train"][1] < c["periods"]["validation"][0] < c["periods"]["test"][0]
    for k, m in c["models"].items():
        t = m["test"]; cm = t["confusion"]
        assert sum(cm.values()) == c["rows"]["test"], k
        if cm["tp"] + cm["fp"]:
            assert abs(t["precision"] - cm["tp"] / (cm["tp"] + cm["fp"])) < 1e-9
        assert 0 <= t["brier"] <= 1
    cands = {k: v for k, v in c["models"].items() if k != "majority"}
    best = max(cands, key=lambda k: (cands[k]["validation"]["pr_auc"], -cands[k]["validation"]["brier"]))
    assert c["selected"] == best                                              # chosen on validation, not test
    ew = r["early_warning"]
    assert ew["fresh_warned"] + ew["fresh_missed"] == ew["fresh_episodes"]
    assert "outage" not in json.dumps(ew["definitions"]).lower().replace("not an outage", "")


@pytest.mark.skipif(not DAY1.exists(), reason="Day-1 report not generated")
def test_day1_report_findings_carry_real_evidence():
    from logpulse.store import STORE
    STORE.load()
    r = json.loads(DAY1.read_text(encoding="utf-8"))
    s = r["steps"]
    assert set(s) == {"step1", "step2", "step3", "step4", "step5"}
    assert s["step1"]["record_counts"]["lines"] == STORE.manifest["counts"]["lines"]
    for cat, lines in s["step1"]["alert_categories"]["evidence"].items():
        recs = STORE.records(f"line_no in ({','.join(map(str, lines))})", [], 10)
        assert recs and all(x["alert_category"] == cat for x in recs)
    for b in s["step4"]["bursts"]["top"]:
        recs = STORE.records(f"line_no in ({','.join(map(str, b['evidence_lines']))})", [], 10)
        assert all(x["is_alert"] for x in recs)
    assert {d["family"] for d in s["step4"]["detectors"]} == {"baseline", "statistical", "ml"}
