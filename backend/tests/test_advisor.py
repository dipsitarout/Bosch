"""Tests for the Part 10 AI Incident Advisor: intent routing, grounding (answers match engine outputs, cite evidence,
refuse when information is unavailable), retrieval filters, offline mode and the LLM grounding check."""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BUILT = (ROOT / "data" / "reports" / "correlation.json").exists() and (ROOT / "data" / "models" / "risk.joblib").exists()
INC = "INC-0485"

EXPECTED = ["happening", "category_increasing", "node", "why_anomalous", "probability", "prediction_evidence", "first_event", "root_cause",
            "investigate_first", "vs_normal", "reliability", "trend_continue", "top_recs", "show_logs"]


def test_all_14_questions_route_to_their_intent():
    from logpulse.advisor.engine import SUGGESTED, route
    assert len(SUGGESTED) == 14
    assert [route(q)[0] for q in SUGGESTED] == EXPECTED


def test_grounding_check_rejects_new_numbers_ids_and_categories():
    from logpulse.advisor.llm import grounding_check
    g = "P = 23.6% for INC-0485; earliest event E306 on R71-M0; category KERNMNTF; 1,036 alert records."
    assert grounding_check("INC-0485 had 1036 alert records; P is 23.6%; E306 came first.", g) == []
    assert any("number" in b for b in grounding_check("P is 41% for INC-0485.", g))
    assert any("E999" in b for b in grounding_check("E999 came first.", g))
    assert any("KERNDTLB" in b for b in grounding_check("The category is KERNDTLB.", g))


@pytest.fixture(scope="module")
def adv(tmp_path_factory):
    if not BUILT:
        pytest.skip("engine not built")
    from logpulse.store import STORE
    from logpulse.advisor import engine as E
    from logpulse.engine import recommend as REC
    STORE.load()
    d = tmp_path_factory.mktemp("adv")
    E.SESS_DIR = d / "sessions"
    REC.WF_DIR, REC.WF_PATH = d, d / "recs.json"
    return E


def test_every_answer_is_grounded_with_citations_and_deterministic_offline(adv, monkeypatch):
    monkeypatch.setenv("LOGPULSE_LLM", "off")
    sid = None
    for q, intent in zip(adv.SUGGESTED, EXPECTED):
        a = adv.answer(q, sid, INC)
        sid = a["session_id"]
        assert a["intent"] == intent and a["text"]
        assert a["citations"] or a["records"], q
        assert a["mode"].startswith("deterministic") and a["llm"]["accepted"] is False
        assert all("line_no" in r and "raw" in r for r in a["records"])


def test_probability_answer_matches_the_prediction_engine(adv):
    from logpulse.engine import predict as P
    from logpulse.store import STORE
    p = P.predict(STORE, int(STORE.incidents.loc[INC].start_us), 60)
    a = adv.answer("What is the 60 min predicted probability?", None, INC, use_llm=False)
    assert f"{p['probability']:.1%}" in a["text"] and p["prediction_id"] in [c["id"] for c in a["citations"]]


def test_first_event_answer_cites_the_real_log_line(adv):
    from logpulse.engine import rca
    e = rca.cached(INC, 60)["earliest_abnormal_event"]
    a = adv.answer("Which event appeared first?", None, INC, use_llm=False)
    assert e["event_id"] in a["text"] and e["first_line"] in [r["line_no"] for r in a["records"]]


def test_root_cause_is_labelled_hypothesis(adv):
    a = adv.answer("What is the most likely root cause?", None, INC, use_llm=False)
    assert "HYPOTHESIS" in a["text"] and "not a proven cause" in a["text"]


def test_show_logs_returns_lines_of_previous_finding(adv):
    a1 = adv.answer("Which alert category is increasing?", None, INC, use_llm=False)
    a2 = adv.answer("Show the original logs behind this finding.", a1["session_id"], INC, use_llm=False)
    assert {r["line_no"] for r in a2["records"]} == {r["line_no"] for r in a1["records"]}


def test_unavailable_or_unknown_information_is_not_invented(adv):
    a = adv.answer("tell me about E999", None, INC, use_llm=False)
    assert "no such event template" in a["text"]
    b = adv.answer("what is the weather today", None, INC, use_llm=False)
    assert "cannot answer" in b["text"] and not b["citations"]


def test_retrieval_filters_and_no_raw_records_indexed(adv):
    from logpulse.advisor import retrieval as R
    from logpulse.store import STORE
    st = R.status(STORE)
    assert st["raw_records_indexed"] == 0 and st["documents_by_type"]["template"] == 403
    r = R.search(STORE, "file system mount failure", 5, types=["template"])
    assert r["results"] and all(x["type"] == "template" for x in r["results"])
    r2 = R.search(STORE, "Lustre mount failed", 5, types=["template"], categories=["KERNMNTF"])
    assert r2["results"] and all("KERNMNTF" in x["text"] for x in r2["results"])
