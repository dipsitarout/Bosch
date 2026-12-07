"""Part 15 (end-to-end brain + advisor) and Part 16 (advanced differentiators).

  e2e(store, incident)         Real BGL data -> event analysis -> anomaly detection -> correlation -> prediction -> RCA ->
                               recommendations -> advisor -> incident report, with timings and evidence at every stage.
  drilldown(store, t, h)       16.1 prediction -> contributing features -> anomalies -> event templates -> original records.
  similarity(store, incident)  16.2 historical incident similarity (sequence, template overlap, temporal profile, categories).
  replay(store, incident)      16.3 deterministic replay of a historical window in true timestamp order.
  whatif(store, ...)           16.4 what-if on real features (alert frequency / acceleration / bursts) + SYNTHETIC resource/latency.
  custom_analyze(bytes, name)  16.5 custom-log stress test — CUSTOM INPUT, never mixed with the BGL benchmark.
  fatigue(store)               16.6 alert-fatigue reduction, measured against a defined naive baseline.
  shap_explain(...)            16.7 SHAP values of the actual Part 13 random-forest model.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections import Counter
from datetime import datetime, timezone
from functools import lru_cache

import numpy as np
import pandas as pd

from .config import DATA_DIR, MODEL_DIR, REPORT_DIR
from .store import iso

MIN_US = 60_000_000
BU = 5 * MIN_US
REPLAY_DIR = DATA_DIR / "replay"
CUSTOM_DIR = DATA_DIR / "custom"
CUSTOM_MAX_BYTES = 20 * 2 ** 20
CUSTOM_MAX_LINES = 200_000
SIM_DISCLAIMER = "Similarity of patterns is not evidence of a shared root cause. Use similar incidents as investigation leads only."


def _inc(store, incident_id: str):
    if incident_id not in store.incidents.index:
        raise KeyError(incident_id)
    return store.incidents.loc[incident_id]


def _wh(w):
    if w.get("lead_min") is None:
        return "No warning horizon (risk was not HIGH right before onset)."
    if w.get("independent"):
        return f"Independent warning horizon: {w['lead_min']} min."
    return f"Risk was HIGH {w['lead_min']} min before onset, but only as carry-over from earlier alerts — not an independent warning."


def _hs(h):
    v = h.get("ranking_score")
    return v if v is not None else h.get("score")


def _dur(a):
    try:
        return round((datetime.fromisoformat(a["completed_at"]) - datetime.fromisoformat(a["started_at"])).total_seconds() * 1000)
    except (KeyError, TypeError, ValueError):
        return None


def _t(fn):
    t = time.perf_counter(); out = fn(); return out, round((time.perf_counter() - t) * 1000)


# ============================================================================================ 15 end-to-end
def e2e(store, incident_id: str, use_llm: bool = False) -> dict:
    from .advisor import engine as ADV
    from .engine import anomaly as A
    from .engine import predict as P
    from .engine import rca
    from .engine import recommend as REC
    from .engine import risk as RISK
    inc = _inc(store, incident_id)
    s, e = int(inc.start_us), int(inc.end_us)
    w0, w1 = s - 60 * MIN_US, min(e, s + 120 * MIN_US)
    stages = []

    def ev_analysis():
        q = store.query(f"""select template_id t, count(*) n, sum(is_alert::int) a, min(ts_us) first, min(line_no) line,
                                   count(distinct midplane) mps, any_value(component) comp
                            from read_parquet('{store.records_path}') where ts_us >= ? and ts_us < ? group by t""", [w0, w1])
        base = store.query(f"""select template_id t, count(*) n from read_parquet('{store.records_path}')
                               where ts_us >= ? and ts_us < ? group by t""", [w0 - 1440 * MIN_US, w0]).set_index("t").n
        span = (w1 - w0) / (1440 * MIN_US)
        q["expected"] = q.t.map(base).fillna(0) * span
        q["lift"] = (q.n + 1) / (q.expected + 1)
        q = q.sort_values("lift", ascending=False)
        by = store.query(f"""select coalesce(midplane, 'NULL') mp, component, count(*) n, sum(is_alert::int) a from read_parquet('{store.records_path}')
                             where ts_us >= ? and ts_us < ? group by 1, 2 order by a desc, n desc limit 12""", [w0, w1])
        from .agent import knowledge as KB
        cats = json.loads(inc.categories) if isinstance(inc.categories, str) else dict(inc.categories)
        return {"window": [iso(w0), iso(w1)], "records": int(q.n.sum()), "alert_records": int(q.a.sum()), "templates": int(len(q)),
                "top_events": [{"event_id": f"E{int(r.t) + 1}", "template": store.tpl(int(r.t))["template"], "records": int(r.n), "alerts": int(r.a),
                                "expected_from_24h": round(float(r.expected), 2), "lift": round(float(r.lift), 1), "component": r.comp,
                                "midplanes": int(r.mps), "first": iso(int(r.first)), "evidence_line": int(r.line)} for r in q.head(10).itertuples()],
                "by_node_component": [{"midplane": r.mp, "component": r.component, "records": int(r.n), "alerts": int(r.a)} for r in by.itertuples()],
                "enrichment": [{"category": c, "records": v, **{k: KB.lookup(c).get(k) for k in ("title", "subsystem", "urgency")}}
                               for c, v in sorted(cats.items(), key=lambda x: -x[1])[:5]]}
    out, ms = _t(ev_analysis)
    stages.append({"id": "events", "title": "Event analysis & enrichment", "ms": ms, "result": out,
                   "summary": f"{out['records']:,} records ({out['alert_records']:,} alerts) and {out['templates']} event types in the window; "
                              f"most unusual: {out['top_events'][0]['event_id']} ({out['top_events'][0]['lift']}× its 24 h rate)."})

    def anomalies():
        rows = []
        for d, m in (("robust_z", "severe"), ("ewma", "severe"), ("isolation_forest", None)):
            r = A.run(store, 5, d, m, start_us=w0 - 6 * 60 * MIN_US, end_us=w1) if m else A.run(store, 5, d, start_us=w0 - 6 * 60 * MIN_US, end_us=w1)
            for a in r["anomalies"]:
                if int(a["end_us"]) >= w0:
                    rows.append({k: a[k] for k in ("anomaly_id", "start", "severity", "score", "severity_ratio", "algorithm", "observed", "baseline", "threshold", "explanation")}
                                | {"min_from_onset": round((int(a["start_us"]) - s) / MIN_US, 1)})
        rank = {"CRITICAL": 3, "HIGH": 2, "MEDIUM": 1, "LOW": 0}
        rows.sort(key=lambda a: (-rank.get(a["severity"], 0), -float(a["severity_ratio"] or 0)))
        return {"anomalies": rows, "ranking": "severity band, then score ÷ threshold"}
    out, ms = _t(anomalies)
    first = min(out["anomalies"], key=lambda a: a["min_from_onset"]) if out["anomalies"] else None
    stages.append({"id": "anomaly", "title": "Anomaly detection (baseline, statistical, ML) — ranked", "ms": ms, "result": out,
                   "summary": f"{len(out['anomalies'])} anomalies overlap the window" + (f"; earliest at {first['min_from_onset']} min from onset ({first['algorithm']})." if first else ".")})

    R, ms_r = _t(lambda: rca.analyze(store, incident_id, 60))
    stages.append({"id": "correlation", "title": "Correlation, timeline & evidence graph", "ms": ms_r,
                   "result": {"timeline": R["sequence"][:15], "related": R["related"], "shared": R["shared"], "graph": R["graph"],
                              "earliest_abnormal_event": R["earliest_abnormal_event"]},
                   "summary": (f"Earliest abnormal event {R['earliest_abnormal_event']['event_id']}; {len(R['sequence'])} abnormal events in sequence"
                               if R.get('earliest_abnormal_event') else "No event type was significantly above its 24 h baseline before onset (none detected)")
                              + f"; evidence graph with {len(R['graph']['nodes'])} nodes."})

    def predict():
        out = {"predictions": [], "risk": None}
        for lead in (60, 30, 15):
            for h in (15, 60):
                p = P.predict(store, s - lead * MIN_US, h)
                out["predictions"].append({"issued_min_before_onset": lead, "horizon_min": h, **{k: p.get(k) for k in (
                    "prediction_id", "status", "reason", "issued_at", "probability", "expected_count", "count_interval_95", "uncertainty_interval", "risk_category", "confidence",
                    "period", "observed_outcome", "skill")}})
        r = RISK.explain(store, s)
        out["risk"] = {k: r.get(k) for k in ("operational_risk", "predicted_alert_probability", "model_confidence", "prediction_uncertainty", "contributions", "top_component")}
        Rk, _ = RISK.load()
        i = int((s - int(Rk.start_us.iat[0])) // BU)
        pre = Rk.iloc[max(0, i - 72):i]
        high = pre.band.isin(["HIGH", "CRITICAL"]).to_numpy()
        if len(high) and high[-1]:
            k = len(high) - 1                                   # the continuous HIGH/CRITICAL run that reaches the onset
            while k > 0 and high[k - 1]:
                k -= 1
            r0 = int(pre.start_us.iat[k])
            prior = int(store.query(f"select count(*) n from read_parquet('{store.records_path}') where is_alert and ts_us >= ? and ts_us < ?",
                                    [r0 - 60 * MIN_US, s]).n.iat[0])
            out["warning_horizon"] = {"first_high_risk": iso(r0 + BU), "lead_min": int((s - r0 - BU) / MIN_US), "alert_records_during_run": prior,
                                      "independent": prior == 0,
                                      "note": ("continuous HIGH/CRITICAL risk up to onset with no alert records in or just before it — an independent early warning"
                                               if prior == 0 else
                                               f"risk was already HIGH because of {prior:,} alert records from earlier activity — a carry-over (nowcast), "
                                               "not an independent early warning of this episode")}
        else:
            out["warning_horizon"] = {"first_high_risk": None, "lead_min": None, "independent": False,
                                      "note": "risk was not HIGH/CRITICAL immediately before onset — no warning horizon supported"}
        return out
    out, ms = _t(predict)
    p15 = next(x for x in out["predictions"] if x["issued_min_before_onset"] == 15 and x["horizon_min"] == 15)
    stages.append({"id": "prediction", "title": "Prediction, risk & warning horizon", "ms": ms, "result": out,
                   "summary": (f"15 min before onset: P(≥1 alert in 15 min) = {p15['probability']:.1%} ({p15['confidence']} confidence). "
                               if p15["probability"] is not None else f"15 min before onset: no prediction ({p15.get('status')}: {p15.get('reason', 'see details')}). ")
                              + _wh(out["warning_horizon"])})

    stages.append({"id": "rca", "title": "Root-cause hypotheses (ranked)", "ms": 0,
                   "result": {"hypotheses": [{**{k: h.get(k) for k in ("id", "hypothesis", "label", "confidence", "supporting_evidence", "contradicting_evidence",
                                                                     "affected_nodes", "affected_components", "uncertainty")}, "supporting_records": (h.get("supporting_records") or [])[:5], "ranking_score": _hs(h)} for h in R["hypotheses"][:5]]},
                   "summary": f"Top HYPOTHESIS: {R['hypotheses'][0]['hypothesis']} (score {_hs(R['hypotheses'][0])}) — not a proven cause." if R["hypotheses"] else "No hypotheses."})

    recs, ms = _t(lambda: REC.generate(store, incident_id))
    rl = recs.get("recommendations", recs) if isinstance(recs, dict) else recs
    stages.append({"id": "recommendations", "title": "Actionable recommendations", "ms": ms,
                   "result": {"recommendations": [{k: r.get(k) for k in ("rec_id", "priority", "title", "action", "reason", "expected_impact", "confidence", "supporting_evidence", "execution_status", "risk_of_action", "required_approval")} for r in rl]},
                   "summary": f"{len(rl)} recommendations; top: [{rl[0]['priority']}] {rl[0]['title']}." if rl else "No recommendations."})

    def advise():
        qs = ["What is happening in the system?", "What is the most likely root cause hypothesis?", "What should the engineer investigate first?", "What evidence supports this prediction?"]
        sid, out = None, []
        for q in qs:
            a = ADV.answer(q, sid, incident_id, use_llm)
            sid = a["session_id"]
            out.append({"question": q, "answer": a["text"], "mode": a["mode"], "citations": a["citations"][:8]})
        return {"session_id": sid, "qa": out}
    out, ms = _t(advise)
    stages.append({"id": "advisor", "title": "Advisor agent", "ms": ms, "result": out, "summary": f"{len(out['qa'])} questions answered with citations ({out['qa'][0]['mode']})."})
    rep = {"incident": incident_id, "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "data_origin": "REAL",
           "chain": "Real BGL data → Event analysis → Anomaly detection → Correlation → Prediction → RCA → Recommendations → Advisor",
           "stages": stages, "total_ms": sum(x["ms"] for x in stages)}
    rep["report_markdown"] = incident_report(store, rep)
    return rep


def incident_report(store, rep: dict) -> str:
    inc = _inc(store, rep["incident"])
    st = {x["id"]: x for x in rep["stages"]}
    L = [f"# Incident report — {rep['incident']}", "", f"Generated {rep['generated_at']} · data origin REAL (BGL) · {rep['chain']}", "",
         f"**Alert episode:** {inc.category}, {iso(int(inc.start_us))} → {iso(int(inc.end_us))}, {int(inc.n_records):,} alert records on {int(inc.n_midplanes)} midplanes "
         f"({'major' if inc.major else 'minor'}). BGL records alerts, not outages.", ""]
    for x in rep["stages"]:
        L += [f"## {x['title']}", "", x["summary"], ""]
    L += ["### Top events in the window", "", "| Event | Records | Lift vs 24 h | First line |", "|---|---:|---:|---:|"]
    L += [f"| {t['event_id']} | {t['records']:,} | {t['lift']}× | {t['evidence_line']} |" for t in st["events"]["result"]["top_events"][:8]]
    L += ["", "### Hypotheses (not proven causes)", ""]
    for h in st["rca"]["result"]["hypotheses"][:3]:
        L.append(f"- **{h['id']}** {h['hypothesis']} — score {h['ranking_score']}, confidence {h['confidence']}; first evidence line {(h.get('supporting_records') or [{}])[0].get('line_no', '—')}")
    L += ["", "### Recommendations (require human approval; execution is simulated)", ""]
    for r in st["recommendations"]["result"]["recommendations"][:5]:
        L.append(f"- [{r['priority']}] {r['title']}: {r['action']}")
    L += ["", "### Advisor", ""]
    for q in st["advisor"]["result"]["qa"]:
        L += [f"**Q: {q['question']}**", "", q["answer"], ""]
    return "\n".join(L)


# ============================================================================================ 16.1 drill-down
def drilldown(store, t_us: int, horizon: int = 15) -> dict:
    from .engine import anomaly as A
    from .engine import predict as P
    p = P.predict(store, t_us, horizon)
    if p.get("status") != "available":
        return {"prediction": p, "status": "unavailable"}
    w0 = t_us - 60 * MIN_US
    an = []
    for d, m in (("ewma", "severe"), ("robust_z", "severe"), ("isolation_forest", None)):
        r = A.run(store, 5, d, m, start_us=w0 - 360 * MIN_US, end_us=t_us) if m else A.run(store, 5, d, start_us=w0 - 360 * MIN_US, end_us=t_us)
        an += [{k: a[k] for k in ("anomaly_id", "start", "end", "severity", "algorithm", "observed", "baseline", "threshold", "explanation")}
               for a in r["anomalies"] if int(a["end_us"]) >= w0 and int(a["start_us"]) < t_us]
    q = store.query(f"""select template_id t, count(*) n, sum(is_alert::int) a, min(line_no) line from read_parquet('{store.records_path}')
                        where ts_us >= ? and ts_us < ? group by t""", [w0, t_us])
    base = store.query(f"""select template_id t, count(*) n from read_parquet('{store.records_path}') where ts_us >= ? and ts_us < ? group by t""",
                       [w0 - 1440 * MIN_US, w0]).set_index("t").n
    q["expected"] = q.t.map(base).fillna(0) / 24
    q["lift"] = (q.n + 1) / (q.expected + 1)
    q = q.sort_values(["lift", "n"], ascending=False).head(8)
    tpls = []
    for r in q.itertuples():
        recs = store.records("template_id = ? and ts_us >= ? and ts_us < ?", [int(r.t), w0, t_us], 3, "ts_us desc, line_no desc")
        tpls.append({"event_id": f"E{int(r.t) + 1}", "template": store.tpl(int(r.t))["template"], "records_last_hour": int(r.n), "alerts": int(r.a),
                     "expected_from_24h": round(float(r.expected), 2), "lift": round(float(r.lift), 1), "records": recs})
    feats = p.get("contributing_features") or []
    TEMPLATE_FEATS = {"templates_5m", "new_templates_1h", "template_entropy"}
    for f in feats:
        f["links_to"] = ("event templates" if f["feature"] in TEMPLATE_FEATS else "alert records" if f["feature"].startswith(("alerts", "lag", "sum")) or "alert" in f["feature"]
                         else "severe records" if f["feature"].startswith("severe") else "all records")
    return {"status": "available", "path": "Prediction → Contributing features → Anomalies → Event templates → Original BGL records",
            "prediction": {k: p.get(k) for k in ("prediction_id", "issued_at", "horizon_min", "probability", "expected_count", "uncertainty_interval", "confidence",
                                                 "confidence_basis", "calibration", "risk_category", "model_version", "skill", "observed_outcome", "target_definition")},
            "features": feats, "anomalies": an, "templates": tpls, "window": [iso(w0), iso(t_us)], "data_origin": "REAL"}


# ============================================================================================ 16.2 similarity
SIM_WEIGHTS = {"sequence": 0.3, "templates": 0.3, "temporal": 0.2, "categories": 0.2}


@lru_cache(maxsize=1)
def _signatures(records_path: str) -> dict:
    from .store import STORE
    inc = STORE.incidents.reset_index().rename(columns={"index": "id"}) if "id" not in STORE.incidents.columns else STORE.incidents.reset_index(drop=True)
    w = pd.DataFrame({"id": inc["id"], "w0": inc.start_us.astype("int64") - 30 * MIN_US, "s": inc.start_us.astype("int64"),
                      "w1": np.minimum(inc.end_us.astype("int64"), inc.start_us.astype("int64") + 60 * MIN_US)})
    con = STORE._con() if hasattr(STORE, "_con") else None
    import duckdb
    c = duckdb.connect()
    try:
        c.register("w", w)
        tq = c.execute(f"""select w.id, r.template_id t, count(*) n, min(r.ts_us) first from read_parquet('{records_path}') r
                           join w on r.ts_us >= w.w0 and r.ts_us < w.w1 group by 1, 2""").fetchdf()
        pq = c.execute(f"""select w.id, cast((r.ts_us - w.s) // {MIN_US} as int) m, count(*) n from read_parquet('{records_path}') r
                           join w on r.ts_us >= w.s and r.ts_us < w.s + {60 * MIN_US} where r.is_alert group by 1, 2""").fetchdf()
    finally:
        c.close()
    sig = {}
    for iid, g in tq.groupby("id"):
        g = g.sort_values("first")
        sig[iid] = {"templates": dict(zip(g.t.astype(int), g.n.astype(int))), "sequence": g.t.astype(int).tolist()[:20]}
    for iid, g in pq.groupby("id"):
        prof = np.zeros(60); prof[g.m.clip(0, 59).to_numpy()] = g.n.to_numpy()
        sig.setdefault(iid, {"templates": {}, "sequence": []})["profile"] = np.log1p(prof)
    for r in inc.itertuples():
        cats = json.loads(r.categories) if isinstance(r.categories, str) else dict(r.categories)
        sig.setdefault(r.id, {"templates": {}, "sequence": []})["categories"] = cats
        sig[r.id].setdefault("profile", np.zeros(60))
    return sig


def _lcs(a, b):
    if not a or not b:
        return 0
    dp = [0] * (len(b) + 1)
    for x in a:
        prev = 0
        for j, y in enumerate(b, 1):
            cur = dp[j]
            dp[j] = prev + 1 if x == y else max(dp[j], dp[j - 1])
            prev = cur
    return dp[-1]


def _cos(a: dict | np.ndarray, b: dict | np.ndarray) -> float:
    if isinstance(a, dict):
        keys = set(a) | set(b)
        a = np.array([a.get(k, 0) for k in keys], float); b = np.array([b.get(k, 0) for k in keys], float)
    na, nb = np.linalg.norm(a), np.linalg.norm(b)
    return float(a @ b / (na * nb)) if na and nb else 0.0


def similarity(store, incident_id: str, k: int = 10, earlier_only: bool = True) -> dict:
    cur = _inc(store, incident_id)
    S = _signatures(store.records_path)
    me = S[incident_id]
    rows = []
    for oid, o in S.items():
        if oid == incident_id:
            continue
        other = store.incidents.loc[oid]
        if earlier_only and int(other.start_us) >= int(cur.start_us):
            continue
        ta, tb = set(me["templates"]), set(o["templates"])
        comp = {"sequence": _lcs(me["sequence"], o["sequence"]) / max(1, min(len(me["sequence"]), len(o["sequence"]))) if me["sequence"] and o["sequence"] else 0.0,
                "templates": len(ta & tb) / len(ta | tb) if ta | tb else 0.0,
                "temporal": max(0.0, _cos(me["profile"], o["profile"])),
                "categories": _cos(me["categories"], o["categories"])}
        score = sum(SIM_WEIGHTS[c] * v for c, v in comp.items())
        rows.append({"incident": oid, "score": round(score, 3), "components": {c: round(v, 3) for c, v in comp.items()}, "start": iso(int(other.start_us)),
                     "category": other.category, "major": bool(other.major), "alert_records": int(other.n_records), "midplanes": int(other.n_midplanes),
                     "duration_min": round((int(other.end_us) - int(other.start_us)) / MIN_US, 1),
                     "shared_templates": [f"E{t + 1}" for t in sorted(ta & tb, key=lambda t: -(me["templates"][t]))[:8]]})
    rows.sort(key=lambda r: -r["score"])
    return {"incident": incident_id, "candidates": len(rows), "similar": rows[:k],
            "methodology": {"window": "30 min before onset to min(end, onset + 60 min)",
                            "sequence": "longest common subsequence of the first 20 event types in order of first appearance ÷ shorter length",
                            "templates": "Jaccard overlap of the sets of event types in the window",
                            "temporal": "cosine similarity of the per-minute log(1+alert count) profile over the first 60 min after onset",
                            "categories": "cosine similarity of the alert-category distributions",
                            "weights": SIM_WEIGHTS, "scope": "earlier incidents only (what an engineer would have known at the time)" if earlier_only else "all incidents"},
            "disclaimer": SIM_DISCLAIMER, "data_origin": "REAL"}


# ============================================================================================ 16.3 replay
def replay(store, incident_id: str, pre_min: int = 60, post_min: int = 60, run_agents: bool = True) -> dict:
    REPLAY_DIR.mkdir(parents=True, exist_ok=True)
    path = REPLAY_DIR / f"{incident_id}_{pre_min}_{post_min}{'' if run_agents else '_noagents'}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    from .dashboard import _pred_arrays
    from .engine import features as F
    from .engine import risk as RISK
    inc = _inc(store, incident_id)
    s = int(inc.start_us)
    w0, w1 = (s - pre_min * MIN_US) // BU * BU, (s + post_min * MIN_US) // BU * BU
    df = F.load(5).reset_index(drop=True)
    Rk, _ = RISK.load()
    t15, p15 = _pred_arrays(15)[:2]
    pidx = {int(t): i for i, t in enumerate(t15)}
    recs = store.query(f"""select line_no, ts_us, template_id, is_alert, alert_category, node, level, message from read_parquet('{store.records_path}')
                           where ts_us >= ? and ts_us < ? order by ts_us, line_no""", [w0, w1])
    seen, frames, trigger = set(), [], None
    t0 = int(df.start_us.iat[0])
    for b in range(w0, w1, BU):
        i = int((b - t0) // BU)
        g = recs[(recs.ts_us >= b) & (recs.ts_us < b + BU)]
        new = [int(t) for t in g.template_id.dropna().unique() if int(t) not in seen]
        seen.update(new)
        rk = Rk.iloc[i]
        pi = pidx.get(b)
        fr = {"t": iso(b + BU), "min_from_onset": round((b + BU - s) / MIN_US, 1), "records": int(len(g)), "alerts": int(g.is_alert.sum()),
              "new_event_types": [f"E{t + 1}" for t in new][:10],
              "arrivals": [{"line_no": int(r.line_no), "t": iso(int(r.ts_us)), "event_id": f"E{int(r.template_id) + 1}" if pd.notna(r.template_id) else None,
                            "alert": r.alert_category, "node": r.node, "level": r.level, "message": (r.message or "")[:140]} for r in g.head(12).itertuples()],
              "anomaly_score": round(float(rk.anomaly_score), 4), "alerts_z": round(float(np.nan_to_num(df.alerts_z.iat[i])), 2),
              "risk": round(float(rk.risk), 4), "band": rk.band, "p60": round(float(rk.pred_calibrated), 4),
              "p15": round(float(p15[pi]), 4) if pi is not None else None}
        if trigger is None and (rk.band in ("HIGH", "CRITICAL") or b + BU > s):
            trigger = len(frames)
            fr["agent_trigger"] = "risk reached HIGH" if rk.band in ("HIGH", "CRITICAL") else "first alert of the episode"
        frames.append(fr)
    agents = None
    if run_agents and trigger is not None:
        from .agents import supervisor as SUP
        at = s if frames[trigger].get("agent_trigger") == "first alert of the episode" else int(pd.Timestamp(frames[trigger]["t"]).value // 1000)
        wf = SUP.start(incident_id, at)
        for _ in range(240):
            w = SUP.get(wf)
            if w.get("status") in ("completed", "failed", "partial"):
                break
            time.sleep(0.5)
        w = SUP.get(wf)
        agents = {"workflow_id": wf, "status": w.get("status"), "analysis_time": iso(at),
                  "agents": [{"agent": k, "status": v.get("status"), "duration_ms": _dur(v), "summary": v.get("output_summary")}
                             for k, v in (w.get("agents") or {}).items()],
                  "recommendations": [{k: r.get(k) for k in ("rec_id", "priority", "title", "action")} for r in (w.get("final", {}) or {}).get("recommendations", [])[:5]]
                  if isinstance(w.get("final"), dict) else []}
        if not agents["recommendations"]:
            from .engine import recommend as REC
            agents["recommendations"] = [{k: r.get(k) for k in ("rec_id", "priority", "title", "action")}
                                         for r in REC.listing()["recommendations"] if r["incident_id"] == incident_id][:5]
    out = {"incident": incident_id, "window": [iso(w0), iso(w1)], "onset": iso(s), "step_min": 5, "frames": frames, "agent_trigger_frame": trigger,
           "agents": agents, "deterministic": "frames are computed from the stored records, features, risk and prediction series in timestamp order; "
                                               "replaying the same incident always yields the same frames (agent wall-clock timings excepted)",
           "data_origin": "REAL"}
    path.write_text(json.dumps(out, default=str), encoding="utf-8")
    return out


# ============================================================================================ 16.4 what-if
def whatif(store, t_us: int, horizon: int = 15, alert_mult: float = 1.0, accel_per_bucket: float = 0.0, burst: int = 0,
           resource_growth: float | None = None, latency_growth: float | None = None) -> dict:
    from .engine import features as F
    from .engine import predict as P
    from .engine import risk as RISK
    B = P.load()
    if horizon not in B["horizons"]:
        raise ValueError(f"horizon must be one of {list(B['horizons'])}")
    df = F.load(5).reset_index(drop=True)
    t0 = int(df.start_us.iat[0])
    i = int((t_us - t0) // BU) - 1
    if i < 300 or i >= len(df):
        raise ValueError("time must be inside the data with at least 25 h of history")
    sl = df.iloc[i - 299:i + 1].reset_index(drop=True).copy()

    def score(d):
        X, L = P.design(d)
        a = d.alerts.to_numpy("float64")
        ew = pd.Series(a).ewm(alpha=0.3, adjust=False).mean().to_numpy()
        M = B["horizons"][horizon]["models"][B["horizons"][horizon]["selected"]]
        mu = M["model"].mu(X, L, ew)[-1:]
        praw = M["model"].p_raw(mu)
        p = float(M["cal"].predict(praw)[0])
        q = M["q"]
        # risk: recompute the alert-driven factors, hold the others at their observed values
        Rk, RM = RISK.load()
        row = Rk.iloc[i].copy()
        r15 = np.log1p(P._trail(a, 3)); row["alert_rate"] = r15[-1]; row["alert_acceleration"] = r15[-1] - r15[-4]
        row["alert_persistence"] = P._trail((a > 0).astype(float), 12)[-1] / 12
        h60 = B["horizons"][60]["models"][B["horizons"][60]["selected"]]["model"]
        X6, L6 = X, L
        row["predicted_probability"] = float(h60.p_raw(h60.mu(X6, L6, ew)[-1:])[0])
        z = (row[RISK.FACTOR_KEYS].to_numpy("float64") - RM["mu"]) / RM["sd"]
        risk = float(RM["cal"].predict(1 / (1 + np.exp(-(RM["lr"].decision_function(z[None, :])))))[0])
        return {"probability": p, "expected_count": float(mu[0]), "count_interval_95": [max(0.0, float(np.expm1(np.log1p(mu[0]) + q[0.025]))), float(np.expm1(np.log1p(mu[0]) + q[0.975]))],
                "risk": risk, "risk_band": RISK.band_of(risk, RM["base"]), "alerts_last_hour": int(a[-12:].sum())}
    base = score(sl)
    mod = sl.copy()
    k = np.arange(1, 13)
    extra = (sl.alerts.iloc[-12:].to_numpy() * (alert_mult - 1)) + accel_per_bucket * k
    extra[-1] += burst
    extra = np.maximum(extra, -sl.alerts.iloc[-12:].to_numpy())
    for col in ("alerts", "severe", "events"):
        mod.loc[mod.index[-12:], col] = sl[col].iloc[-12:].to_numpy() + extra
    if burst or alert_mult > 1 or accel_per_bucket:
        mod.loc[mod.index[-12:], "minutes_since_alert"] = np.where(mod.alerts.iloc[-12:] > 0, 0, mod.minutes_since_alert.iloc[-12:])
    sim = score(mod)
    # calibration-based uncertainty for the simulated probability (test reliability of the selected model)
    rel = B["horizons"][horizon].get("test_reliability") or []
    b = next((r for r in rel if float(r["bin"].split("–")[0]) <= sim["probability"] < float(r["bin"].split("–")[1])), None)
    unc = {"probability_bin": b and b["bin"], "observed_rate_in_bin_on_test": b and b["observed"], "n_in_bin": b and b["n"],
           "count_interval_95": sim["count_interval_95"],
           "note": "the model was never trained on these modified inputs; values outside the observed feature range are extrapolations"}
    out = {"data_origin": "SIMULATED (real BGL features, modified)", "label": "WHAT-IF SIMULATION — modified copy of real BGL features; not observed",
           "time": iso(t_us), "horizon_min": horizon, "parameters": {"alert_multiplier": alert_mult, "acceleration_alerts_per_5min": accel_per_bucket, "burst_alerts": burst},
           "baseline": base, "simulated": sim, "change": {"probability": sim["probability"] - base["probability"], "risk": sim["risk"] - base["risk"],
                                                          "expected_count": sim["expected_count"] - base["expected_count"]},
           "uncertainty": unc, "held_constant": "template mix, novelty, sequence change, historical association, component abnormality and the anomaly score keep their observed values"}
    if resource_growth is not None:
        from .usecases import simulators as SIM
        r0, r1 = SIM.simulate_resources(growth_rate=0.0), SIM.simulate_resources(growth_rate=float(resource_growth))
        out["resource"] = {"label": "SYNTHETIC RESOURCE SCENARIO — NOT OBSERVED IN BGL DATA", "baseline": r0["events"] | {"risk": r0["at_detection"] and r0["at_detection"].get("risk")},
                           "simulated": r1["events"] | {"risk": r1["at_detection"] and r1["at_detection"].get("risk")}, "uncertainty": r1["uncertainty"], "growth_rate": resource_growth}
    if latency_growth is not None:
        from .usecases import simulators as SIM
        l0, l1 = SIM.simulate_latency(growth_pct_per_min=0.0), SIM.simulate_latency(growth_pct_per_min=float(latency_growth))
        out["latency"] = {"label": "SYNTHETIC LATENCY SCENARIO — NOT OBSERVED IN BGL DATA", "baseline": l0.get("events"), "simulated": l1.get("events"),
                          "uncertainty": l1.get("uncertainty"), "growth_pct_per_min": latency_growth}
    return out


# ============================================================================================ 16.5 custom logs
_TS = [(re.compile(r"\b(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})(?:[.,](\d+))?"), "iso"),
       (re.compile(r"\b(\d{4}-\d{2}-\d{2})-(\d{2})\.(\d{2})\.(\d{2})\.(\d+)"), "bgl"),
       (re.compile(r"\b([A-Z][a-z]{2})\s+(\d{1,2}) (\d{2}:\d{2}:\d{2})\b"), "syslog"),
       (re.compile(r"\b(1\d{9})\b"), "epoch")]
_LEVEL_NORM = {"WARN": "WARNING", "ERR": "ERROR"}
_LEVEL = re.compile(r"\b(FATAL|FAILURE|SEVERE|CRITICAL|ERROR|ERR|WARN(?:ING)?|INFO|DEBUG|TRACE)\b", re.I)


def _safe_ts(line: str):
    for rx, kind in _TS:
        m = rx.search(line)
        if not m:
            continue
        try:
            if kind == "iso":
                return datetime.fromisoformat(f"{m.group(1)}T{m.group(2)}").replace(tzinfo=timezone.utc), kind
            if kind == "bgl":
                return datetime.strptime(f"{m.group(1)} {m.group(2)}:{m.group(3)}:{m.group(4)}", "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc), kind
            if kind == "syslog":
                return datetime.strptime(f"2000 {m.group(1)} {m.group(2)} {m.group(3)}", "%Y %b %d %H:%M:%S").replace(tzinfo=timezone.utc), kind
            v = int(m.group(1))
            if 946684800 <= v <= 4102444800:
                return datetime.fromtimestamp(v, tz=timezone.utc), kind
        except ValueError:
            continue
    return None, None


def custom_analyze(data: bytes, filename: str) -> dict:
    from .ingest.parser import mask_message, parse_line
    from .templates.drain3_miner import Drain3Miner
    if len(data) > CUSTOM_MAX_BYTES:
        raise ValueError(f"file too large: {len(data):,} bytes > {CUSTOM_MAX_BYTES:,} limit")
    if b"\x00" in data[:65536]:
        raise ValueError("binary file rejected (NUL bytes found) — upload a text log")
    name = re.sub(r"[^A-Za-z0-9._-]", "_", filename or "upload.log")[:80]
    text = data.decode("utf-8", errors="replace")
    lines = [l for l in text.splitlines() if l.strip()][:CUSTOM_MAX_LINES]
    if not lines:
        raise ValueError("no non-empty lines")
    bgl_ok, rows = 0, []
    dm = Drain3Miner(depth=4, sim_th=0.4, max_children=100)
    for n, l in enumerate(lines, 1):
        r = parse_line(l, n)
        if r.get("parse_status") == "standard" and r.get("ts_us"):
            bgl_ok += 1
            ts, lvl, msg, kind = datetime.fromtimestamp(r["ts_us"] / 1e6, tz=timezone.utc), r.get("level"), r.get("message") or "", "bgl"
        else:
            ts, kind = _safe_ts(l)
            m = _LEVEL.search(l)
            lvl = _LEVEL_NORM.get(m.group(1).upper(), m.group(1).upper()) if m else "UNKNOWN"
            msg = l[m.end():].strip() if m else l
        tid = dm.add(mask_message(msg)[:2000])
        rows.append({"line": n, "ts": ts, "ts_kind": kind, "level": lvl, "tid": tid})
    df = pd.DataFrame(rows)
    fmt_name = "BGL" if bgl_ok / len(lines) > 0.8 else "generic (fallback parser)"
    tpl = {c.cid: c.template for c in dm.clusters}
    cnt = Counter(df.tid)
    sev = df.level.isin(["FATAL", "FAILURE", "SEVERE", "CRITICAL", "ERROR"])
    tl, anomalies = [], []
    if df.ts.notna().sum() >= 10:
        d = df.dropna(subset=["ts"]).assign(m=lambda x: pd.to_datetime(x.ts).dt.floor("min"))
        g = d.groupby("m").agg(n=("line", "size"), err=("level", lambda s: int(s.isin(["FATAL", "FAILURE", "SEVERE", "CRITICAL", "ERROR"]).sum())))
        g = g.reindex(pd.date_range(g.index.min(), g.index.max(), freq="min"), fill_value=0) if len(g) < 100_000 else g
        med = g.n.median(); mad = (g.n - med).abs().median()
        z = (g.n - med) / max(1.4826 * mad, np.sqrt(max(med, 1)))
        tl = [{"t": t.isoformat(), "records": int(r.n), "errors": int(r.err)} for t, r in g.iloc[:: max(1, len(g) // 600)].iterrows()]
        anomalies = [{"t": t.isoformat(), "records": int(g.n[t]), "robust_z": round(float(z[t]), 1)} for t in z[z >= 4].sort_values(ascending=False).index[:20]]
    rid = hashlib.sha256(data).hexdigest()[:12]
    out = {"analysis_id": f"CUSTOM-{rid}", "data_origin": "CUSTOM INPUT", "label": "CUSTOM-INPUT ANALYSIS — not part of the BGL benchmark; never mixed into evaluation",
           "file": {"name": name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "lines_analysed": len(lines),
                    "truncated": len(text.splitlines()) > CUSTOM_MAX_LINES},
           "format": {"detected": fmt_name, "bgl_lines": bgl_ok, "timestamped_lines": int(df.ts.notna().sum()),
                      "timestamp_kinds": dict(Counter(k for k in df.ts_kind if k)), "unparsed_timestamp_lines": int(df.ts.isna().sum())},
           "levels": dict(Counter(df.level)), "error_like_lines": int(sev.sum()), "templates": len(tpl),
           "top_templates": [{"template_id": f"C{t + 1}", "template": tpl.get(t, "")[:200], "records": c} for t, c in cnt.most_common(15)],
           "rare_templates": [{"template_id": f"C{t + 1}", "template": tpl.get(t, "")[:200], "records": c} for t, c in cnt.items() if c == 1][:15],
           "timeline": tl, "anomalies": anomalies, "anomaly_rule": "per-minute record count robust z ≥ 4 (median/MAD of this file only)",
           "safety": "text was parsed as data only; nothing from the file is executed; stored under data/custom, separate from the benchmark"}
    CUSTOM_DIR.mkdir(parents=True, exist_ok=True)
    (CUSTOM_DIR / f"{out['analysis_id']}.json").write_text(json.dumps(out, default=str), encoding="utf-8")
    return out


# ============================================================================================ 16.6 alert fatigue
def fatigue(store) -> dict:
    u5 = json.loads((REPORT_DIR / "uc5.json").read_text(encoding="utf-8"))
    v = u5["validation"]
    de = int(store.summary["discovery_end_us"])
    raw = store.query(f"""select count(*) n, count(distinct ts_us // 3600000000) h from read_parquet('{store.records_path}') where is_alert and ts_us >= ?""", [de]).iloc[0]
    hours = store.query(f"select count(distinct ts_us // 3600000000) h from read_parquet('{store.records_path}') where ts_us >= ?", [de]).h.iat[0]
    nv, cx = v["naive"], v["contextual"]
    return {"period": v["period"], "baseline": "naive detector: hourly record count > its trailing robust threshold, no seasonal context",
            "method": "contextual detector: the same signal compared with the expected value for that hour of the week (STL seasonal profile fitted on the discovery half)",
            "raw_alert_records": int(raw.n), "hours_with_alert_records": int(raw.h), "hours_in_period": int(hours),
            "naive": {"alarm_hours": nv["alarm_hours"], "false_positive_hours": nv["false_positive_hours"], "false_positive_rate": nv["false_positive_hours"] / max(1, int(hours) - int(raw.h)),
                      "recall": nv["recall_of_alert_hours"], "precision": nv["precision_vs_alert_hours"], "per_day": nv["alarms_per_day"]},
            "contextual": {"alarm_hours": cx["alarm_hours"], "false_positive_hours": cx["false_positive_hours"], "false_positive_rate": cx["false_positive_hours"] / max(1, int(hours) - int(raw.h)),
                           "recall": cx["recall_of_alert_hours"], "precision": cx["precision_vs_alert_hours"], "per_day": cx["alarms_per_day"]},
            "suppressed_expected_pattern": v["naive_alarms_explained_by_seasonality"], "false_positive_reduction": v["false_positive_reduction"],
            "verdict": (f"Against the naive baseline, false-positive alarm hours fall by {v['false_positive_reduction']:.0%} "
                        f"({nv['false_positive_hours']} → {cx['false_positive_hours']}), but recall of alert hours also falls "
                        f"({nv['recall_of_alert_hours']:.0%} → {cx['recall_of_alert_hours']:.0%}). This is a trade-off, not a free improvement."),
            "ground_truth_note": v["ground_truth_note"], "data_origin": "REAL"}


# ============================================================================================ 16.7 SHAP
SHAP_PATH = MODEL_DIR / "eval_selected.joblib"


def shap_explain(t_us: int | None = None, row: int | None = None) -> dict:
    import joblib
    import shap
    if not SHAP_PATH.exists():
        return {"status": "not evaluated", "reason": "run the Part 13 evaluation first (it saves the selected model)"}
    S = joblib.load(SHAP_PATH)
    est, med, X, times = S.get("est"), S.get("med"), S["X_test"], np.asarray(S["t_issue"])
    if est is None or not hasattr(est, "estimators_") and not hasattr(est, "_predictors"):
        return {"status": "unsupported", "reason": f"SHAP TreeExplainer needs a tree model; selected = {S['label']}"}
    if row is None:
        row = int(np.argmin(np.abs(times - t_us))) if t_us is not None else int(np.argmax(S["p_test"]))
        if t_us is not None and abs(int(times[row]) - t_us) > BU:
            return {"status": "outside test period", "test_period": [iso(int(times[0])), iso(int(times[-1]))],
                    "reason": "SHAP is shown only for held-out test rows of the Part 13 model, so the explanation describes predictions the model made on unseen data"}
    Z = X.fillna(med)
    key = SHAP_PATH.stat().st_mtime_ns
    ex = _explainer(key, est)
    sv = ex.shap_values(Z.iloc[[row]].to_numpy(), check_additivity=False)
    v = np.asarray(sv[1] if isinstance(sv, list) else (sv[..., 1] if np.ndim(sv) == 3 else sv))[0]
    base = ex.expected_value
    base = float(base[1] if np.ndim(base) else base)
    raw = float(est.predict_proba(Z.iloc[[row]].to_numpy())[0, 1])
    order = np.argsort(-np.abs(v))
    contrib = [{"feature": X.columns[j], "value": float(Z.iat[row, j]), "shap": float(v[j])} for j in order[:12]]
    g = _global(key, est, Z)
    return {"status": "available", "model": S["label"], "row": row, "issued_at": iso(int(times[row])), "horizon_min": S["horizon"],
            "base_value": base, "raw_probability": raw, "sum_check": base + float(v.sum()),
            "calibrated_probability": float(S["p_test"][row]), "observed": int(S["y_test"][row]),
            "positive": [c for c in contrib if c["shap"] > 0][:6], "negative": [c for c in contrib if c["shap"] < 0][:6], "global": g,
            "calibration": S["calibration"], "threshold": S["threshold"],
            "limitations": ["SHAP explains the random forest's raw probability; the displayed probability is that value after "
                            f"{S['calibration']} calibration fitted on validation, which is monotone but not additive.",
                            "Contributions are associations learned from BGL history, not causes.",
                            "Correlated features (alert counts over overlapping windows) share credit arbitrarily between them.",
                            f"Test PR-AUC of this model is {S['test_pr_auc']:.3f} at a base rate of {S['prevalence']:.3f}: most individual predictions are weak."],
            "confidence": "see the calibration curve on Model Evaluation; the probability bin's observed test frequency is the best guide",
            "data_origin": "REAL"}


_SHAP_CACHE: dict = {}


def _explainer(_k, est):
    import shap
    if ("ex", _k) not in _SHAP_CACHE:
        _SHAP_CACHE.clear()
        _SHAP_CACHE[("ex", _k)] = shap.TreeExplainer(est)
    return _SHAP_CACHE[("ex", _k)]


def _global(_k, est, Z):
    if ("g", _k) in _SHAP_CACHE:
        return _SHAP_CACHE[("g", _k)]
    ex = _explainer(_k, est)
    idx = np.linspace(0, len(Z) - 1, min(400, len(Z))).astype(int)
    sv = ex.shap_values(Z.iloc[idx].to_numpy(), check_additivity=False)
    v = np.asarray(sv[1] if isinstance(sv, list) else (sv[..., 1] if np.ndim(sv) == 3 else sv))
    imp = np.abs(v).mean(0)
    o = np.argsort(-imp)[:12]
    _SHAP_CACHE[("g", _k)] = [{"feature": Z.columns[j], "mean_abs_shap": float(imp[j]), "mean_shap": float(v[:, j].mean())} for j in o]
    return _SHAP_CACHE[("g", _k)]
