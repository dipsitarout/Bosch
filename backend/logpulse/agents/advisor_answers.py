"""Deterministic, evidence-grounded answers for the Advisor agent (Part 9). No LLM.

Each answer is built only from the validated outputs in the shared incident state and cites its evidence
(record line numbers, event IDs, anomaly / prediction / recommendation IDs). If the needed agent output is missing,
the answer says so instead of guessing. Free-text questions are routed by keywords; unmatched questions are refused.
"""
from __future__ import annotations

STANDARD_QUESTIONS = [
    "What is happening in the system?",
    "Which alert category is increasing?",
    "Which node is showing abnormal behaviour?",
    "Which event appeared first?",
    "What is the most likely root cause hypothesis?",
    "What is the predicted future alert probability and how reliable is it?",
    "What should the engineer investigate first?",
]

UNAVAILABLE = "Not available: the {agent} output is missing (agent failed or skipped), so this cannot be answered from evidence."


def _ans(q, text, evidence, sources):
    return {"question": q, "answer": text, "evidence": evidence, "source_agents": sources, "grounded": True, "llm_used": False}


def answer(q: str, s: dict, incident_id: str, own: dict | None = None) -> dict:
    L, A, R, P = (s.get(k) for k in ("log_intelligence", "anomaly_detection", "correlation_rca", "predictive_failure"))
    ql = q.lower()
    if "happening" in ql:
        if not (L and A):
            return _ans(q, UNAVAILABLE.format(agent="log intelligence / anomaly"), [], [])
        cats = L["statistics"]["by_alert_category"]
        top = [k for k in cats if k != "normal"][:3]
        return _ans(q, f"{incident_id}: {L['fields']['alerts']:,} alert records ({', '.join(top) or 'none'}) on {L['fields']['midplanes']} midplanes in the window; "
                       f"{len(A['detections'])} anomalies and {len(A['bursts'])} alert bursts were detected.",
                    [{"type": "anomaly", "id": d["anomaly_id"]} for d in A["detections"][:5]], ["log_intelligence", "anomaly_detection"])
    if "category" in ql:
        if not R:
            return _ans(q, UNAVAILABLE.format(agent="correlation/RCA"), [], [])
        f = R["evidence"]["alert_frequency"]
        cats = (L or {}).get("statistics", {}).get("by_alert_category", {})
        top = next((k for k in cats if k != "normal"), None)
        ch = f.get("change_first10_vs_baseline")
        return _ans(q, f"{top or 'No category'} has the most alert records in the window ({cats.get(top, 0):,}). Alert rate: {f['baseline_per_min_24h']}/min in the "
                       f"previous 24 h → {f['first_10min_per_min']}/min in the first 10 min" + (f" ({ch}×)." if ch is not None else " (no alerts in the baseline)."),
                    [{"type": "category", "id": top}], ["log_intelligence", "correlation_rca"])
    if "node" in ql:
        if not L:
            return _ans(q, UNAVAILABLE.format(agent="log intelligence"), [], [])
        mp = L["statistics"]["top_alert_midplanes"]
        top = list(mp)[:3]
        return _ans(q, f"Most ALERT records in the window come from midplanes {', '.join(f'{m} ({mp[m]:,})' for m in top)}"
                       f" (of {L['fields']['midplanes']} midplanes with any record)." if top else "No alert records with a hardware location in the window.",
                    [{"type": "midplane", "id": m} for m in top], ["log_intelligence"])
    if "investigate" in ql or "recommend" in ql or "priority" in ql or "should" in ql:
        recs = (own or {}).get("recommendations")
        if recs:
            r = recs[0]
            return _ans(q, f"[{r['priority']}] {r['action']} — {r['reason']} (requires approval: {r['required_approval']}).",
                        [{"type": "recommendation", "id": r["rec_id"]}], ["advisor"])
        if R and R["ranked_hypotheses"]:
            h = R["ranked_hypotheses"][0]
            return _ans(q, f"Start with the top hypothesis {h['id']}: {h['recommended_investigation']}", [{"type": "hypothesis", "id": h["id"]}], ["correlation_rca"])
        return _ans(q, UNAVAILABLE.format(agent="correlation/RCA"), [], [])
    if "first" in ql:
        if not R:
            return _ans(q, UNAVAILABLE.format(agent="correlation/RCA"), [], [])
        e = R["evidence"]["earliest_abnormal_event"]
        if not e:
            return _ans(q, "No template passed the abnormality test in the window, so no earliest abnormal event can be named.", [], ["correlation_rca"])
        return _ans(q, f"{e['event_id']} '{e['template']}' at {e['first']} ({e['min_from_onset']} min from onset, {e['relation_to_onset']}), "
                       f"{e['records_in_window']} records vs {e['expected_from_24h']} expected.",
                    [{"type": "record", "line_no": e["first_line"]}, {"type": "event", "id": e["event_id"]}], ["correlation_rca"])
    if "root cause" in ql or "hypothes" in ql:
        if not R or not R["ranked_hypotheses"]:
            return _ans(q, UNAVAILABLE.format(agent="correlation/RCA"), [], [])
        h = R["ranked_hypotheses"][0]
        recs = R["evidence"]["records_by_hypothesis"].get(h["id"], {})
        return _ans(q, f"HYPOTHESIS {h['id']} (not a proven cause): {h['hypothesis']}. Ranking score {h['ranking_score']}, confidence {h['confidence']}. {h['uncertainty']}",
                    [{"type": "record", "line_no": r["line_no"]} for r in recs.get("supporting", [])[:5]], ["correlation_rca"])
    if "probab" in ql or "predict" in ql or "reliab" in ql:
        if not P:
            return _ans(q, UNAVAILABLE.format(agent="predictive"), [], [])
        f60 = next((f for f in P["forecasts"] if f["horizon_min"] == 60), None)
        if not f60 or f60.get("probability") is None:
            return _ans(q, "Prediction unavailable at this time (insufficient history or a logging gap).", [], ["predictive_failure"])
        sk = P["explanation"]["60m"]["skill"]
        sk = sk.get("statement", sk) if isinstance(sk, dict) else sk
        return _ans(q, f"P(≥1 alert in the next 60 min) = {f60['probability']:.1%} at {P['issue_time']} (base rate {f60.get('base_rate')}). Confidence {f60['confidence']}. "
                       f"Reliability: {sk}",
                    [{"type": "prediction", "id": f60["prediction_id"]}], ["predictive_failure"])
    return {"question": q, "answer": "I can only answer questions covered by the agent outputs (what is happening, alert category, abnormal node, first event, "
                                     "root cause hypothesis, prediction and reliability, what to investigate first). The full natural-language advisor is Part 10.",
            "evidence": [], "source_agents": [], "grounded": False, "llm_used": False}
