"""Part 10 — AI Incident Advisor.

Pipeline per question:
  1. entity extraction (incident, event IDs, midplanes, categories, horizon) + intent routing to one of the 14 supported questions;
  2. grounded computation: each intent handler calls the real engines (RCA, anomaly, predict, risk, recommend, UC5 seasonal
     profile, reports) for the focus incident and builds a deterministic, template-based answer;
  3. every factual statement carries citations (record line numbers, event / anomaly / prediction / recommendation /
     correlation IDs) and the original log lines are attached for expansion;
  4. questions that match no intent go to retrieval (FAISS over knowledge documents, with filters); if nothing relevant is
     found the advisor says the information is unavailable;
  5. optional LLM enhancement (Gemini; only if `google-genai` and GEMINI_API_KEY are present): the LLM may only rephrase the
     deterministic answer; every number in its text must appear in the grounded facts or the rephrasing is rejected.

The advisor never invents log records, categories, probabilities, confidence, model performance, causes, dependencies,
recommendations or historical outcomes: if a value is not produced by an engine, the answer says it is not available.
"""
from __future__ import annotations

import json
import re
import threading
import uuid
from datetime import datetime, timezone
from functools import lru_cache

import numpy as np

from ..agent import knowledge as KB
from ..config import DATA_DIR, REPORT_DIR
from ..engine import HORIZONS
from ..store import STORE, iso
from . import retrieval as RET

MIN_US = 60_000_000
SESS_DIR = DATA_DIR / "advisor" / "sessions"
_SESS: dict[str, dict] = {}
_LOCK = threading.Lock()

SUGGESTED = [
    "What is happening in the system?",
    "Which alert category is increasing?",
    "Which node is showing abnormal behaviour?",
    "Why was this classified as anomalous?",
    "What is the predicted future alert probability?",
    "What evidence supports this prediction?",
    "Which event appeared first?",
    "What is the most likely root cause hypothesis?",
    "What should the engineer investigate first?",
    "What is the difference between the current anomaly and a normal recurring pattern?",
    "How reliable is the prediction?",
    "What happens if the abnormal trend continues?",
    "Which recommendations have the highest priority?",
    "Show the original logs behind this finding.",
]

# (intent, patterns, weight) — scored by number of matching patterns; ties broken by list order (more specific first)
INTENTS = [
    ("show_logs", [r"\bshow\b.*\blogs?\b", r"original log", r"raw (log|line|record)", r"log (lines|records)", r"records behind", r"\bshow\b.*\brecords?\b"]),
    ("vs_normal", [r"recurring", r"periodic", r"seasonal", r"normal (recurring )?pattern", r"difference between", r"\bnormal\b.*\bpattern"]),
    ("prediction_evidence", [r"evidence.*(predict|probab|forecast)", r"(predict|probab|forecast).*evidence", r"support.*predict", r"why.*predict", r"based on what"]),
    ("reliability", [r"reliab", r"accura", r"\btrust", r"calibrat", r"\bskill", r"how good", r"confiden"]),
    ("trend_continue", [r"continue", r"if .*trend", r"what happens", r"escalat", r"keeps? (going|rising|increasing)", r"get worse"]),
    ("why_anomalous", [r"why.*anomal", r"classified", r"why.*(flag|detect)", r"what made .*anomal", r"anomal.*why"]),
    ("top_recs", [r"recommend", r"highest priority", r"\bpriorit", r"\bactions?\b"]),
    ("investigate_first", [r"investigate", r"look at first", r"start with", r"what should", r"next step"]),
    ("root_cause", [r"root cause", r"\bcause", r"hypothes", r"why did .* (fail|happen)"]),
    ("first_event", [r"\bfirst\b", r"earliest", r"started with", r"began"]),
    ("category_increasing", [r"categor", r"which alert type", r"alert types?"]),
    ("node", [r"\bnodes?\b", r"midplane", r"\brack\b", r"hardware location", r"which (machine|host)"]),
    ("probability", [r"probab", r"likel", r"chance", r"\bpredict", r"forecast"]),
    ("happening", [r"happening", r"going on", r"status", r"overview", r"summar", r"what is wrong"]),
]


# ------------------------------------------------------------------ helpers
def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _c(kind, id_, label=None, line_no=None):
    d = {"kind": kind, "id": id_, "label": label or str(id_)}
    if line_no is not None:
        d["line_no"] = int(line_no)
    return d


def _pct(p):
    return "unavailable" if p is None else f"{p:.1%}"


@lru_cache(maxsize=64)
def _window(incident_id: str):
    inc = STORE.incidents.loc[incident_id]
    onset, end = int(inc.start_us), int(inc.end_us)
    return onset, end, onset - 60 * MIN_US, min(end, onset + 120 * MIN_US)


@lru_cache(maxsize=32)
def _rca(incident_id):
    from ..engine import rca
    return rca.cached(incident_id, 60)


@lru_cache(maxsize=32)
def _anoms(incident_id):
    from ..engine import anomaly as A
    _, _, s0, s1 = _window(incident_id)
    out = []
    for det, metric in (("robust_z", "severe"), ("ewma", "severe"), ("cusum", "severe"), ("isolation_forest", "severe"), ("pca_spe", "severe")):
        r = A.run(STORE, 5, det, metric, None, s0, s1)
        out += r["anomalies"]
    return sorted(out, key=lambda a: a["start_us"])


@lru_cache(maxsize=32)
def _preds(incident_id):
    from ..engine import predict as P
    onset = _window(incident_id)[0]
    return {h: P.predict(STORE, onset, h) for h in HORIZONS}


@lru_cache(maxsize=32)
def _risk(incident_id):
    from ..engine import risk as R
    return R.explain(STORE, _window(incident_id)[0])


def _recs(incident_id):
    from ..engine import recommend as REC
    return REC.generate(STORE, incident_id)


def _records(lines: list[int], limit: int = 20) -> list[dict]:
    lines = sorted({int(x) for x in lines if x is not None})[:limit]
    if not lines:
        return []
    return STORE.records(f"line_no in ({','.join(map(str, lines))})", [], limit, "ts_us, line_no")


def _report(name):
    p = REPORT_DIR / f"{name}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _entities(q: str) -> dict:
    cats = sorted(KB.CATEGORIES, key=len, reverse=True)
    up = q.upper()
    return {"incident": (re.findall(r"INC-\d{4}", up) or [None])[0], "events": sorted(set(re.findall(r"\bE\d{1,3}\b", up))),
            "midplanes": sorted(set(re.findall(r"\bR\d{2}-M\d\b", up))), "categories": [c for c in cats if re.search(rf"\b{c}\b", up)],
            "horizon": next((int(m) for m in re.findall(r"(\d+)\s*(?:min|minute)", q.lower()) if int(m) in HORIZONS), None)}


def route(q: str) -> tuple[str | None, dict]:
    ql = q.lower()
    scores = []
    for i, (name, pats) in enumerate(INTENTS):
        s = sum(bool(re.search(p, ql)) for p in pats)
        if s:
            scores.append((s, -i, name))
    best = max(scores)[2] if scores else None
    return best, {name: sum(bool(re.search(p, ql)) for p in pats) for name, pats in INTENTS if any(re.search(p, ql) for p in pats)}


# ------------------------------------------------------------------ intent handlers: each returns (text, facts, citations, record_lines, related_events)
def h_happening(iid, e):
    inc = STORE.incidents.loc[iid]
    onset, end, s0, s1 = _window(iid)
    r = _rca(iid)
    an = _anoms(iid)
    rk = _risk(iid)
    cats = json.loads(inc.categories) if isinstance(inc.categories, str) else dict(inc.categories)
    top = sorted(cats.items(), key=lambda x: -x[1])[:3]
    band = rk.get("operational_risk", {}).get("band") if rk.get("status") != "unavailable" else None
    h = next((x for x in r["hypotheses"] if x.get("ranking_score") is not None), r["hypotheses"][0] if r["hypotheses"] else None)
    txt = (f"{iid} is a {'MAJOR' if inc.major else 'minor'} alert incident that started at {iso(onset)} and lasted {round((end - onset) / MIN_US, 1)} min: "
           f"{int(inc.n_records):,} alert records on {int(inc.n_midplanes)} midplanes, mainly " + ", ".join(f"{k} ({v:,})" for k, v in top) + ". "
           f"In the analysis window the anomaly engine raised {len(an)} anomalies"
           + (f" and the operational risk band at onset was {band}" if band else "") + ". "
           + (f"The leading root-cause HYPOTHESIS is {h['id']}: {h['hypothesis']} (unverified)." if h else "No root-cause hypothesis is available."))
    cit = [_c("incident", iid)] + [_c("anomaly", a["anomaly_id"]) for a in an[:4]]
    lines = [x["line_no"] for x in (h or {}).get("supporting_records", [])[:3]]
    if r["earliest_abnormal_event"]:
        lines.append(r["earliest_abnormal_event"]["first_line"])
    return txt, {"n_records": int(inc.n_records), "n_midplanes": int(inc.n_midplanes), "anomalies": len(an), "risk_band": band}, cit, lines, \
        [r["earliest_abnormal_event"]["event_id"]] if r["earliest_abnormal_event"] else []


def h_category(iid, e):
    onset, end, s0, s1 = _window(iid)
    d = STORE.query(f"""select alert_category c, sum((ts_us >= ?)::int) w, sum((ts_us < ?)::int) b, min(case when ts_us >= ? then line_no end) l
                        from read_parquet('{STORE.records_path}') where is_alert and ts_us >= ? and ts_us <= ? group by c""",
                    [s0, s0, s0, s0 - 1440 * MIN_US, s1])
    win_h, base_h = (s1 - s0) / 3.6e9, 24.0
    d["rate_w"], d["rate_b"] = d.w / win_h, d.b / base_h
    d = d[d.w > 0].sort_values("w", ascending=False)
    if d.empty:
        return "No alert records occur in the analysis window, so no alert category is increasing.", {}, [_c("incident", iid)], [], []
    rows = []
    for r in d.head(5).itertuples():
        ratio = None if r.rate_b == 0 else r.rate_w / r.rate_b
        rows.append(f"{r.c}: {int(r.w):,} alerts in the window ({r.rate_w:.1f}/h) vs {r.rate_b:.2f}/h in the previous 24 h"
                    + (f" ({ratio:.0f}×)" if ratio else " (none in the previous 24 h)"))
    top = d.iloc[0]
    k = KB.lookup(top.c)
    txt = (f"The alert category with the largest increase is {top.c} ({k['title']}, {k['subsystem']}). " + "; ".join(rows) +
           ". Window = 60 min before onset to at most 120 min after.")
    return txt, {r.c: int(r.w) for r in d.head(5).itertuples()}, [_c("category", c) for c in d.c.head(5)], [int(x) for x in d.l.head(5)], []


def h_node(iid, e):
    onset, end, s0, s1 = _window(iid)
    d = STORE.query(f"""select midplane m, sum((ts_us >= ?)::int) w, sum((ts_us < ?)::int) b, min(case when ts_us >= ? then line_no end) l,
                               count(distinct case when ts_us >= ? then node end) nodes, max(case when ts_us >= ? then alert_category end) cat
                        from read_parquet('{STORE.records_path}') where is_alert and midplane is not null and ts_us >= ? and ts_us <= ? group by m""",
                    [s0, s0, s0, s0, s0, s0 - 1440 * MIN_US, s1])
    d = d[d.w > 0].sort_values(["w", "m"], ascending=[False, True])
    if e["midplanes"]:
        d = d[d.m.isin(e["midplanes"])] if d.m.isin(e["midplanes"]).any() else d
    if d.empty:
        return "No alert records with a hardware location occur in the analysis window.", {}, [_c("incident", iid)], [], []
    rows = [f"{r.m}: {int(r.w):,} alert records from {int(r.nodes)} node(s), e.g. {r.cat}; {int(r.b)} alerts on it in the previous 24 h" for r in d.head(5).itertuples()]
    txt = (f"{len(d)} midplanes produced alert records in the window. Most abnormal by alert count: " + "; ".join(rows) +
           ". 'Abnormal' here means alert records in the window compared with the same midplane in the previous 24 h; BGL has no health metrics per node.")
    return txt, {r.m: int(r.w) for r in d.head(5).itertuples()}, [_c("midplane", m) for m in d.m.head(5)], [int(x) for x in d.l.head(5)], []


def h_why_anomalous(iid, e):
    an = _anoms(iid)
    if not an:
        return ("None of the 5 anomaly detectors flagged the analysis window, so it was not classified as anomalous by the anomaly engine.",
                {"anomalies": 0}, [_c("incident", iid)], [], [])
    parts, cit, lines = [], [], []
    for a in sorted(an, key=lambda a: -a["score"])[:4]:
        parts.append(f"{a['algorithm']} ({a['anomaly_id']}): {a['explanation']}")
        cit.append(_c("anomaly", a["anomaly_id"], f"{a['algorithm']} {a['severity']}"))
    pk = sorted(an, key=lambda a: -a["score"])[0]
    lines = [r["line_no"] for r in STORE.records("ts_us >= ? and ts_us < ? and is_alert", [pk["start_us"], pk["end_us"]], 5, "ts_us, line_no")]
    txt = (f"{len(an)} anomalies from {len({a['algorithm'] for a in an})} detectors overlap the window. " + " ".join(parts) +
           " Detectors use only log-derived features (alert labels are used for evaluation only). Note: all alert-labelled records have a severe level, "
           "so detectors on the 'severe' metric overlap incidents partly by construction.")
    return txt, {"anomalies": len(an)}, cit, lines, []


def h_probability(iid, e):
    P = _preds(iid)
    hs = [e["horizon"]] if e["horizon"] else HORIZONS
    rows, cit = [], []
    for h in hs:
        p = P[h]
        if p.get("status") == "unavailable":
            rows.append(f"{h} min: unavailable ({p.get('reason', 'insufficient history')})")
            continue
        rows.append(f"{h} min: P(≥1 alert) = {_pct(p['probability'])} (base rate {_pct(p.get('base_rate'))}), expected {p['expected_count']} alert records "
                    f"(80% interval {p['count_interval_80']}, 95% {p['count_interval_95']}), confidence {p['confidence']}")
        cit.append(_c("prediction", p["prediction_id"], f"{h}-min prediction"))
    txt = f"Predictions issued at the incident onset {iso(_window(iid)[0])}, using only data up to that moment: " + "; ".join(rows) + "."
    return txt, {f"p_{h}": P[h].get("probability") for h in hs}, cit, [], []


def h_prediction_evidence(iid, e):
    h = e["horizon"] or 60
    p = _preds(iid)[h]
    if p.get("status") == "unavailable":
        return f"The {h}-min prediction is unavailable at this time, so there is no evidence to show.", {}, [], [], []
    ev = p.get("evidence") or {}
    lh = ev.get("last_hour", {})
    feats = [f for f in (p.get("contributing_features") or []) if f.get("log_rate_contribution")][:5]
    ftxt = "; ".join(f"{f['feature']} = {f['value']} ({f['effect']}, ×{f['multiplier']})" for f in feats) or "no feature moved the prediction away from its baseline"
    txt = (f"The {h}-min prediction ({p['prediction_id']}, P = {_pct(p['probability'])}) rests on: last-hour inputs — {lh.get('events', 0)} events, "
           f"{lh.get('severe', 0)} severe, {lh.get('alerts', 0)} alerts, {lh.get('new_templates', 0)} new templates; contributing features — {ftxt}. "
           f"Model: {p['model_version']}. Calibration: {p['calibration']['method']}; in the test bin {p['calibration']['test_bin']['bin']} the model predicted "
           f"{_pct(p['calibration']['test_bin']['predicted'])} and {_pct(p['calibration']['test_bin']['observed'])} occurred (n = {p['calibration']['test_bin']['n']:,}).")
    lines = [r["line_no"] for r in ev.get("records", [])[:10]]
    return txt, {"probability": p["probability"], "test_bin": p["calibration"]["test_bin"]}, [_c("prediction", p["prediction_id"])], lines, []


def h_first_event(iid, e):
    r = _rca(iid)
    x = r["earliest_abnormal_event"]
    if not x:
        return "No event template passed the abnormality test in the window, so no earliest abnormal event can be named.", {}, [_c("incident", iid)], [], []
    nxt = "; ".join(f"{s['event_id']} at {s['min_from_onset']} min" for s in r["sequence"][1:5])
    txt = (f"The earliest abnormal event is {x['event_id']} '{x['template']}' ({x['component']}), first at {x['first']} — {x['min_from_onset']} min from onset "
           f"({x['relation_to_onset']}). It appeared {x['records_in_window']} times in the window vs {x['expected_from_24h']} expected from its own 24 h rate "
           f"(Poisson p = {x['poisson_p']:.2g}). " + (f"Then: {nxt}." if nxt else ""))
    return txt, {"event": x["event_id"], "min_from_onset": x["min_from_onset"]}, [_c("event", x["event_id"]), _c("record", x["first_line"], line_no=x["first_line"])], \
        [x["first_line"]], [s["event_id"] for s in r["sequence"][:5]]


def h_root_cause(iid, e):
    r = _rca(iid)
    if not r["hypotheses"]:
        return "No root-cause hypothesis could be formed for this incident.", {}, [_c("incident", iid)], [], []
    h = r["hypotheses"][0]
    alts = "; ".join(f"{x['id']} {x['hypothesis'][:80]} (score {x['ranking_score']})" for x in r["hypotheses"][1:3])
    txt = (f"Most likely HYPOTHESIS (not a proven cause): {h['id']} — {h['hypothesis']}. Confidence {h['confidence']}, ranking score {h['ranking_score']}. "
           f"Supporting: {' '.join(h['supporting_evidence'][:2])} Contradicting: {' '.join(h['contradicting_evidence'][:2]) or 'none found'}. "
           f"Uncertainty: {h['uncertainty']} " + (f"Alternatives: {alts}." if alts else ""))
    lines = [x["line_no"] for x in h["supporting_records"][:5]] + [x["line_no"] for x in h["contradicting_records"][:3]]
    return txt, {"hypothesis": h["id"], "score": h["ranking_score"]}, [_c("hypothesis", h["id"], h["hypothesis"][:60])] + \
        [_c("record", l, line_no=l) for l in lines[:5]], lines, list(h.get("related_event_ids") or [])[:6]


def h_investigate(iid, e):
    g = _recs(iid)
    r = _rca(iid)
    recs = g["recommendations"]
    h = next((x for x in r["hypotheses"] if x.get("ranking_score") is not None), None)
    if not recs and not h:
        return "No recommendation or hypothesis is available for this incident.", {}, [], [], []
    txt = ""
    cit = []
    if recs:
        t = recs[0]
        txt += f"First: [{t['priority']}] {t['action']} Reason: {t['reason']} Requires approval: {t['required_approval']}. "
        cit.append(_c("recommendation", t["rec_id"], t["title"]))
    if h:
        txt += f"Then test the top hypothesis {h['id']}: {h['recommended_investigation']}"
        cit.append(_c("hypothesis", h["id"]))
    lines = [x["line_no"] for x in (h or {}).get("supporting_records", [])[:3]]
    return txt, {"top_priority": recs[0]["priority"] if recs else None}, cit, lines, []


def h_vs_normal(iid, e):
    from ..usecases import uc5
    onset = _window(iid)[0]
    df, rep = uc5._load()
    hr = onset // 3_600_000_000
    row = df[df.hour == hr]
    r = _rca(iid)
    rec = [t for t in r["recurring_templates"] if t["recurring"]]
    parts = []
    if len(row):
        c = row.iloc[0]
        v = uc5.verdict_for(c)
        parts.append(f"Seasonal check for the onset hour {iso(hr * 3_600_000_000)}: {int(c.total):,} events vs a seasonal expectation of {float(np.expm1(c.expected)):,.0f} "
                     f"(naive z = {c.naive_z:.1f}, residual z after removing the daily/weekly pattern = {c.residual_z:.1f}). Verdict: {v['label']} — {v['explanation']}")
        se = rep.get("seasonality_evidence") or {}
        if "stl_seasonal_strength" in se:
            parts.append(f"Seasonality in BGL is weak (STL seasonal strength {se['stl_seasonal_strength']:.2f} on a 0–1 scale), so the expectation band is wide.")
    else:
        parts.append("The seasonal profile does not cover this hour, so no seasonal comparison is available.")
    if rec:
        parts.append("Recurring part: " + ", ".join(f"{t['event_id']} appeared in {t['earlier_incidents']} earlier incidents" for t in rec[:3]) + ".")
    new = [s for s in r["sequence"] if s["new_in_24h"]]
    if new:
        parts.append("Not part of the recent pattern: " + ", ".join(f"{s['event_id']} (unseen in the previous 24 h)" for s in new[:3]) + ".")
    return " ".join(parts), {"hour": int(hr)}, [_c("incident", iid)] + [_c("event", t["event_id"]) for t in rec[:3]], [], [t["event_id"] for t in rec[:3]]


def h_reliability(iid, e):
    h = e["horizon"] or 60
    p = _preds(iid)[h]
    rk = _report("risk") or {}
    lead = rk.get("major_incident_lead", {})
    parts = []
    if p.get("status") != "unavailable":
        m = p["calibration"]["test_metrics"]
        sk = p.get("skill")
        sk = sk.get("statement", sk) if isinstance(sk, dict) else sk
        parts.append(f"{h}-min model on the held-out test period (second half of the data): Brier score {m['brier']}, Brier skill score {m['brier_skill_score']} "
                     f"vs always predicting the base rate {m['prevalence']}, PR lift {m['pr_lift']}×, ROC-AUC {m['roc_auc']}. {sk}")
        tb = p["calibration"]["test_bin"]
        parts.append(f"For this probability range ({tb['bin']}) the model predicted {_pct(tb['predicted'])} and {_pct(tb['observed'])} actually occurred (n = {tb['n']:,}). "
                     f"Stated confidence: {p['confidence']} — {p.get('confidence_basis', '')}")
    if lead:
        parts.append(f"Risk engine: of {lead.get('not_already_active')} test-period major incidents not already active, {lead.get('warned_before_start')} reached "
                     "HIGH/CRITICAL before they started — it works as a nowcast, not an early warning.")
    if not parts:
        return "Reliability information is unavailable for this time.", {}, [], [], []
    return " ".join(parts), {"horizon": h}, [_c("prediction", p.get("prediction_id", "-")), _c("report", "predict_engine"), _c("report", "risk")], [], []


def h_trend(iid, e):
    P = _preds(iid)
    inc = STORE.incidents.loc[iid]
    rk = _risk(iid)
    prior = STORE.incidents[(STORE.incidents.start_us < inc.start_us) & (STORE.incidents.category == inc.category)]
    parts = ["LogPulse does not forecast outages. What the models and history say:"]
    for h in HORIZONS:
        p = P[h]
        if p.get("status") != "unavailable":
            parts.append(f"next {h} min: expected {p['expected_count']} alert records (95% interval {p['count_interval_95']}), P(≥1 alert) {_pct(p['probability'])};")
    if rk.get("status") != "unavailable":
        o = rk["operational_risk"]
        parts.append(f"calibrated probability of major-incident activity in the next 60 min: {_pct(o['probability'])} (band {o['band']}).")
    if len(prior):
        dur = (prior.end_us - prior.start_us) / MIN_US
        parts.append(f"Historically, {len(prior)} earlier incidents had the same dominant category {inc.category}: {int(prior.major.sum())} ({prior.major.mean():.0%}) "
                     f"became major; median duration {dur.median():.1f} min; median {int(prior.n_records.median()):,} alert records.")
    else:
        parts.append(f"No earlier incident had the dominant category {inc.category}, so there is no historical outcome to compare.")
    return " ".join(parts), {"prior_same_category": len(prior)}, [_c("prediction", P[h]["prediction_id"]) for h in HORIZONS if P[h].get("prediction_id")] + \
        [_c("incident", i) for i in prior.id.tail(3)], [], []


def h_top_recs(iid, e):
    g = _recs(iid)
    recs = g["recommendations"]
    if not recs:
        return "No recommendation was produced: no catalogue trigger was met by the detected evidence.", {}, [], [], []
    rows = [f"[{r['priority']}] {r['action'][:160]} (confidence {r['confidence']}, status {r['execution_status']}, approval: {r['required_approval']})" for r in recs[:5]]
    txt = f"{len(recs)} recommendations; highest priority first: " + " | ".join(rows) + f". {len(g['suppressed'])} catalogue entries were suppressed (trigger not met)."
    return txt, {"n": len(recs)}, [_c("recommendation", r["rec_id"], r["title"]) for r in recs[:5]], [], []


def h_show_logs(iid, e, session):
    last = session.get("last_finding")
    if last and last.get("lines"):
        return (f"Original BGL records behind the previous finding ('{last['intent']}'): {len(last['lines'])} lines, listed below with line numbers in BGL.log.",
                {}, [_c("record", l, line_no=l) for l in last["lines"][:10]], last["lines"], [])
    r = _rca(iid)
    lines = []
    if r["earliest_abnormal_event"]:
        lines.append(r["earliest_abnormal_event"]["first_line"])
    if r["hypotheses"]:
        lines += [x["line_no"] for x in r["hypotheses"][0]["supporting_records"][:6]]
    return ("No earlier finding in this conversation, so here are the records behind the incident's earliest abnormal event and the top hypothesis.",
            {}, [_c("record", l, line_no=l) for l in lines], lines, [])


HANDLERS = {"happening": h_happening, "category_increasing": h_category, "node": h_node, "why_anomalous": h_why_anomalous, "probability": h_probability,
            "prediction_evidence": h_prediction_evidence, "first_event": h_first_event, "root_cause": h_root_cause, "investigate_first": h_investigate,
            "vs_normal": h_vs_normal, "reliability": h_reliability, "trend_continue": h_trend, "top_recs": h_top_recs}


def _retrieval_answer(q, iid, e):
    types = None
    if e["categories"]:
        types = ["category", "template"]
    elif e["events"]:
        types = ["template", "correlation"]
    res = RET.search(STORE, q, 5, types=types, event_ids=e["events"] or None, categories=e["categories"] or None)
    exact = []
    ecit = []
    for cat in e["categories"]:
        k = KB.lookup(cat)
        exact.append(f"{cat}: {k['title']} ({k['subsystem']}, urgency {k['urgency']}; curated knowledge base).")
        ecit.append(_c("category", cat))
    from ..engine import templates as ENG_T
    tbl = {t["event_id"]: t for t in ENG_T.table(STORE)}
    for ev in e["events"]:
        t = tbl.get(ev)
        if t:
            exact.append(f"{ev}: '{t['template']}' — {t['count']:,} records, {t['alert_count']:,} alerts, top category {t['top_category'] or 'none'}, "
                         f"first seen {t['first_seen']}, last seen {t['last_seen']}.")
            ecit.append(_c("event", ev))
        else:
            exact.append(f"{ev}: no such event template exists in BGL (there are {len(tbl)} templates, E1–E{len(tbl)}).")
    lines = []
    if e["events"] or e["midplanes"]:
        _, _, s0, s1 = _window(iid)
        cond, par = [], []
        if e["events"]:
            cond.append(f"template_id in ({','.join(str(int(x[1:]) - 1) for x in e['events'])})")
        if e["midplanes"]:
            cond.append(f"midplane in ({','.join('?' for _ in e['midplanes'])})")
            par += e["midplanes"]
        lines = [r["line_no"] for r in STORE.records(" and ".join(cond) + " and ts_us between ? and ?", par + [s0, s1], 10, "ts_us, line_no")]
    if not res["results"] and not exact:
        return ("I could not map this question to a LogPulse analysis and found no relevant indexed knowledge, so I cannot answer it from evidence. "
                "Try one of the suggested questions."), {}, [], [], [], res
    txt = ("I could not map this to one of the 14 supported analyses; here is what the LogPulse knowledge index returns. " + " ".join(exact) + " " +
           " ".join(f"[{x['id']}] {x['text']}" for x in res["results"][:4]))
    if lines:
        txt += f" {len(lines)} matching records in this incident's window are attached."
    return txt, {}, ecit + [_c(x["type"], x["id"]) for x in res["results"]], lines, e["events"], res


# ------------------------------------------------------------------ sessions & answering
def _session(sid: str | None, incident_id: str | None) -> dict:
    with _LOCK:
        if sid and sid in _SESS:
            s = _SESS[sid]
        elif sid and (SESS_DIR / f"{sid}.json").exists():
            s = json.loads((SESS_DIR / f"{sid}.json").read_text(encoding="utf-8"))
            _SESS[sid] = s
        else:
            sid = sid or f"ADV-{uuid.uuid4().hex[:10]}"
            s = {"session_id": sid, "created_at": _now(), "incident_id": None, "history": [], "last_finding": None}
            _SESS[sid] = s
        if incident_id:
            if s.get("incident_id") != incident_id:
                s["last_finding"] = None
            s["incident_id"] = incident_id
        return s


def _save(s):
    SESS_DIR.mkdir(parents=True, exist_ok=True)
    (SESS_DIR / f"{s['session_id']}.json").write_text(json.dumps(s, default=str, indent=1), encoding="utf-8")


def default_incident() -> str:
    m = STORE.incidents[STORE.incidents.major].sort_values("start_us")
    return m.id.iloc[-1]


def answer(question: str, session_id: str | None = None, incident_id: str | None = None, use_llm: bool = True) -> dict:
    e = _entities(question)
    s = _session(session_id, e["incident"] or incident_id)
    iid = s["incident_id"] or default_incident()
    s["incident_id"] = iid
    if iid not in STORE.incidents.index:
        raise KeyError(iid)
    intent, scores = route(question)
    retrieval = None
    if intent == "show_logs":
        txt, facts, cit, lines, rel = h_show_logs(iid, e, s)
    elif intent:
        txt, facts, cit, lines, rel = HANDLERS[intent](iid, e)
    else:
        txt, facts, cit, lines, rel, retrieval = _retrieval_answer(question, iid, e)
    recs = _records(lines, 20)
    out = {"answer_id": f"ANS-{uuid.uuid4().hex[:8]}", "session_id": s["session_id"], "question": question, "incident_id": iid,
           "intent": intent or "retrieval", "intent_scores": scores, "entities": e, "text": txt, "deterministic_text": txt, "facts": facts,
           "citations": cit, "records": recs, "related_events": rel, "retrieval": retrieval, "mode": "deterministic (offline)", "llm": None,
           "grounded": bool(cit or recs), "at": _now()}
    if use_llm:
        from . import llm
        enh = llm.enhance(question, out)
        out["llm"] = enh
        if enh.get("accepted"):
            out["text"], out["mode"] = enh["text"], f"LLM-enhanced ({enh['model']}), grounding check passed"
    if intent != "show_logs" and lines:
        s["last_finding"] = {"intent": intent or "retrieval", "lines": [r["line_no"] for r in recs]}
    s["history"].append({"q": question, "intent": out["intent"], "answer_id": out["answer_id"], "at": out["at"]})
    _save(s)
    return out


def session_info(sid: str) -> dict:
    s = _session(sid, None)
    return {k: s[k] for k in ("session_id", "created_at", "incident_id", "history")}
