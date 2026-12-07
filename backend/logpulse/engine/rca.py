"""PART 7 — Evidence-driven root cause analysis (REAL BGL data).

For an incident (alert episode from analytics) the engine:
  1 finds the EARLIEST RELEVANT ABNORMAL EVENT — the earliest template whose count in the analysis window is
    abnormal against the same template's rate in the 24 h before the window (Poisson test p < 0.001, ≥ 3 records,
    ≥ 5× expected or unseen in those 24 h); also reports the earliest anomaly-engine anomaly in the lookback;
  2 lists the SEQUENCE of subsequent abnormal events (time order, Δt from the earliest event and from onset);
  3 measures CHANGES IN ALERT FREQUENCY (24 h baseline, lookback, first 10 min, peak);
  4 identifies RECURRING TEMPLATES — abnormal templates also present in EARLIER incidents (never later ones);
  5 examines RELATED NODES AND COMPONENTS — affected midplanes/components and Part 6 node correlations among them;
  6 finds POTENTIALLY SHARED PATTERNS — Part 6 repeated patterns and replicated correlations present in the window;
  7 RANKS HYPOTHESES — candidates from the use-case-3 analysis (mean of five equal-weight evidence components:
    earliness, coverage, downstream, historical association, specificity), enriched with Part 6 and recurrence evidence;
  8/9 attaches SUPPORTING and CONTRADICTING RECORDS (original BGL lines with line numbers);
  10 EXPLAINS UNCERTAINTY per hypothesis and overall.

Every inferred root cause is a HYPOTHESIS. BGL contains no ground-truth root cause, so none is ever presented as a
proven technical cause.
"""
from __future__ import annotations

import json
from functools import lru_cache

import networkx as nx
import numpy as np
import pandas as pd
from scipy.stats import poisson

from ..store import iso
from ..usecases import uc3
from . import ENGINE_VERSION
from . import correlation as K

MIN_US = 60_000_000
DAY_US = 1440 * MIN_US
HYP_LABEL = "HYPOTHESIS — inferred from statistical evidence; not a proven technical cause"


@lru_cache(maxsize=1)
def _incident_templates(records_path: str, n_inc: int):
    import duckdb
    from ..store import STORE
    inc = STORE.incidents[["id", "start_us", "end_us", "major"]]
    con = duckdb.connect()
    try:
        con.register("inc", inc)
        d = con.execute(f"select i.id, r.template_id t from inc i join read_parquet('{records_path}') r "
                        f"on r.ts_us between i.start_us and i.end_us group by 1, 2").fetchdf()
    finally:
        con.close()
    return d.groupby("id").t.apply(set).to_dict()


def _abnormal_templates(store, s0, s1, onset):
    win = (s1 - s0) / DAY_US
    q = store.query(f"""select template_id t, sum((ts_us >= ?)::int) n_win, sum((ts_us < ?)::int) n_base,
                               min(case when ts_us >= ? then ts_us end) first_us, min(case when ts_us >= ? then line_no end) first_line,
                               count(distinct case when ts_us >= ? then midplane end) midplanes,
                               max(case when ts_us >= ? then component end) component, bool_or(is_alert and ts_us >= ?) alert
                        from read_parquet('{store.records_path}') where ts_us >= ? and ts_us <= ? group by t""",
                    [s0, s0, s0, s0, s0, s0, s0, s0 - DAY_US, s1])
    q = q[q.n_win > 0].copy()
    q["expected"] = q.n_base * win
    q["ratio"] = np.where(q.expected > 0, q.n_win / q.expected.clip(lower=1e-9), np.inf)
    q["p"] = poisson.sf(q.n_win - 1, q.expected.clip(lower=0.5))
    ab = q[(q.n_win >= 3) & ((q.n_base == 0) | (q.ratio >= 5)) & (q.p < 1e-3)].sort_values("first_us")
    return ab, q


def analyze(store, incident_id: str, lookback_min: int = 60) -> dict:
    base = uc3.analyze(store, incident_id, lookback_min)
    inc = store.incidents.loc[incident_id]
    onset, end = int(inc.start_us), int(inc.end_us)
    s0 = onset - lookback_min * MIN_US
    s1 = min(end, onset + 120 * MIN_US)
    tpl = lambda t: store.tpl(int(t))
    ev = lambda t: f"E{int(t) + 1}"

    # 1–2 earliest abnormal event + sequence
    ab, allq = _abnormal_templates(store, s0, s1, onset)
    seq = []
    t_first = int(ab.first_us.iat[0]) if len(ab) else None
    for r in ab.head(25).itertuples():
        seq.append({"event_id": ev(r.t), "template": tpl(r.t)["template"], "component": r.component, "first": iso(r.first_us),
                    "first_line": int(r.first_line), "min_from_onset": round((r.first_us - onset) / MIN_US, 2),
                    "min_from_earliest": round((r.first_us - t_first) / MIN_US, 2), "records_in_window": int(r.n_win),
                    "expected_from_24h": round(float(r.expected), 2), "ratio": None if np.isinf(r.ratio) else round(float(r.ratio), 1),
                    "new_in_24h": bool(r.n_base == 0), "poisson_p": float(r.p), "midplanes": int(r.midplanes), "alert_template": bool(r.alert)})
    earliest = None
    if seq:
        e0 = seq[0]
        earliest = {**e0, "record": store.records("line_no = ?", [e0["first_line"]], 1)[0],
                    "relation_to_onset": "before onset" if e0["min_from_onset"] < 0 else "at/after onset"}
    an = store.anomalies
    an = an[(an.end_us >= s0) & (an.start_us <= onset)]
    earliest_anom = None if an.empty else {"id": an.sort_values("start_us").id.iat[0], "start": iso(int(an.start_us.min())),
                                           "min_from_onset": round((int(an.start_us.min()) - onset) / MIN_US, 1)}

    # 3 alert frequency
    af = store.query(f"""select (ts_us - {s0}) // {MIN_US} m, count(*) n from read_parquet('{store.records_path}')
                         where is_alert and ts_us >= ? and ts_us <= ? group by m order by m""", [s0, s1])
    base24 = store.query(f"select count(*) n from read_parquet('{store.records_path}') where is_alert and ts_us >= ? and ts_us < ?",
                         [s0 - DAY_US, s0]).n.iat[0] / 1440
    n_min = int((s1 - s0) // MIN_US) + 1
    series = np.zeros(n_min)
    series[af.m.to_numpy().astype(int).clip(0, n_min - 1)] = af.n.to_numpy()
    on_i = int((onset - s0) // MIN_US)
    pre = float(series[:on_i].mean()) if on_i else 0.0
    first10 = float(series[on_i: on_i + 10].mean())
    pk = int(series.argmax())
    freq = {"baseline_per_min_24h": round(float(base24), 3), "lookback_per_min": round(pre, 3), "first_10min_per_min": round(first10, 2),
            "peak_per_min": int(series[pk]), "peak_time": iso(s0 + pk * MIN_US),
            "change_first10_vs_baseline": None if base24 == 0 else round(first10 / base24, 1),
            "change_lookback_vs_baseline": None if base24 == 0 else round(pre / base24, 2),
            "series": [{"t": iso(s0 + i * MIN_US), "alerts": int(v)} for i, v in enumerate(series)]}

    # 4 recurring templates (earlier incidents only)
    sets = _incident_templates(store.records_path, len(store.incidents))
    prior = store.incidents[store.incidents.start_us < onset]
    prior_major = prior[prior.major]
    recurring = []
    for r in ab.head(25).itertuples():
        n_prev = sum(1 for i in prior.id if r.t in sets.get(i, ()))
        n_maj = sum(1 for i in prior_major.id if r.t in sets.get(i, ()))
        recurring.append({"event_id": ev(r.t), "template": tpl(r.t)["template"], "earlier_incidents": n_prev,
                          "earlier_major_incidents": n_maj, "share_of_earlier_incidents": round(n_prev / max(1, len(prior)), 3),
                          "recurring": n_prev >= 3})
    rec_by = {x["event_id"]: x for x in recurring}

    # 5 nodes & components (+ Part 6 node correlations among affected midplanes)
    C, extras, _ = K.load()
    aff = [m["midplane"] for m in base["groups"]["midplanes"] if m["alert_rows"] > 0]
    mids = {f"M:{m}" for m in aff}
    node_links = C[(C.method == "node") & C.source.isin(mids) & C.related.isin(mids)]
    nodes = store.query(f"select count(distinct node) n from read_parquet('{store.records_path}') where is_alert and ts_us >= ? and ts_us <= ?",
                        [onset, s1]).n.iat[0]
    related = {"affected_midplanes": aff[:40], "n_affected_midplanes": len(aff), "n_alerting_nodes": int(nodes),
               "components": base["groups"]["components"], "categories": base["groups"]["categories"],
               "node_correlations_among_affected": [{"id": r.correlation_id, "a": r.source[2:], "b": r.related[2:], "phi": round(r.score, 3),
                                                     "replicated": bool(r.replicated)} for r in node_links.sort_values("score", ascending=False).head(15).itertuples()]}

    # 6 shared patterns & Part 6 links among abnormal templates
    present = {f"T:{ev(t)}" for t in allq.t}
    abn = {f"T:{ev(t)}" for t in ab.t}
    pats = [{"id": p["id"], "members": [m[2:] for m in p["members"]], "occurrences_discovery": p["occurrences_discovery"],
             "occurrences_evaluation": p["occurrences_evaluation"]} for p in extras["patterns"] if set(p["members"]) <= present]
    links = C[C.method.isin(["sequence", "temporal", "parameter"]) & ~C.likely_same_report & C.source.isin(abn) & C.related.isin(abn)]
    shared = {"patterns_present": pats[:15],
              "correlations_among_abnormal_events": [{"id": r.correlation_id, "source": r.source[2:], "related": r.related[2:], "method": r.method,
                                                      "relationship": r.relationship_type, "score": round(r.score, 3), "replicated": bool(r.replicated)}
                                                     for r in links.sort_values("score", ascending=False).head(25).itertuples()]}

    # 7–10 hypotheses with records
    w = store.query(f"""select coalesce(midplane,'NO-LOCATION') mp, template_id t, min(ts_us) first_us, min(line_no) first_line
                        from read_parquet('{store.records_path}') where ts_us >= ? and ts_us <= ? group by 1, 2""", [s0, s1])
    fa = store.query(f"""select midplane mp, min(ts_us) first_us from read_parquet('{store.records_path}')
                         where is_alert and midplane is not null and ts_us >= ? and ts_us <= ? group by 1""", [s0, s1]).set_index("mp").first_us
    hyps = []
    scored = [h for h in base["hypotheses"] if h.get("score") is not None]
    for h in base["hypotheses"]:
        h = dict(h)
        h["label"] = HYP_LABEL
        if h["id"] == "H0":
            first_alerts = store.query(f"""select line_no from (select line_no, row_number() over (partition by midplane order by ts_us, line_no) k
                                           from read_parquet('{store.records_path}') where is_alert and midplane is not null and ts_us >= ? and ts_us <= ?) where k = 1
                                           order by line_no limit 10""", [s0, s1]).line_no.tolist()
            h["supporting_records"] = store.records(f"line_no in ({','.join(map(str, first_alerts)) or '-1'})", [], 10, "ts_us, line_no")
            h["contradicting_records"] = []
            h["contradicting_records_note"] = "No record can contradict this directly: BGL holds no dependency data. The contradiction is the absence of that data."
            h["affected_components"] = [c["component"] for c in base["groups"]["components"][:3]]
            h["affected_nodes"] = h.get("affected_midplanes") or aff[:20]
            h["ranking_score"] = None
            h["uncertainty"] = ("Based on timing alone. Without dependency/topology data the shared component cannot be identified, "
                                "and a single job spanning many midplanes would produce the same pattern.")
            hyps.append(h)
            continue
        tid = int(h["event_id"][1:]) - 1
        g = w[w.t == tid].set_index("mp")
        before = [m for m in fa.index if m in g.index and g.first_us[m] <= fa[m]]
        later_or_absent = [m for m in fa.index if m not in before]
        sup_lines = [int(g.first_line[m]) for m in before[:8]] or ([int(g.first_line.min())] if len(g) else [])
        h["supporting_records"] = store.records(f"line_no in ({','.join(map(str, sup_lines)) or '-1'})", [], 10, "ts_us, line_no")
        con_mp = later_or_absent[:8]
        if con_mp:
            ph = ",".join("?" for _ in con_mp)
            con_lines = store.query(f"""select line_no from (select line_no, midplane, row_number() over (partition by midplane order by ts_us, line_no) k
                                        from read_parquet('{store.records_path}') where is_alert and midplane in ({ph}) and ts_us >= ? and ts_us <= ?) where k = 1""",
                                    con_mp + [s0, s1]).line_no.tolist()
            h["contradicting_records"] = store.records(f"line_no in ({','.join(map(str, con_lines))})", [], 10, "ts_us, line_no")
            h["contradicting_records_note"] = "First alert record on midplanes where this event did NOT occur before the alert (alert happened without it first)."
        else:
            h["contradicting_records"] = []
            h["contradicting_records_note"] = "No affected midplane alerted before this event appeared."
        r6 = links[(links.source == f"T:{h['event_id']}")]
        rep6 = r6[r6.replicated]
        if len(rep6):
            h["supporting_evidence"] = h["supporting_evidence"] + [
                f"Part 6: historically followed by / co-occurs with {', '.join(x[2:] for x in rep6.related.head(5))} (replicated in the evaluation period)."]
        elif len(r6):
            h["contradicting_evidence"] = h["contradicting_evidence"] + ["Part 6 links from this event to others in the window did not replicate in the evaluation period."]
        rc = rec_by.get(h["event_id"])
        if rc and rc["recurring"]:
            h["supporting_evidence"] = h["supporting_evidence"] + [f"Recurring: present in {rc['earlier_incidents']} earlier incidents ({rc['earlier_major_incidents']} major)."]
        if earliest and earliest["event_id"] == h["event_id"]:
            h["supporting_evidence"] = h["supporting_evidence"] + ["It is the earliest abnormal event in the analysis window."]
        h["affected_components"] = [h["component"]]
        h["affected_nodes"] = h.get("affected_midplanes", [])
        h["ranking_score"] = h["score"]
        i = scored.index(next(x for x in scored if x["id"] == h["id"]))
        gap = h["score"] - (scored[i + 1]["score"] if i + 1 < len(scored) else 0)
        h["uncertainty"] = (f"Ranking score {h['score']:.2f}; margin to the next candidate {gap:.2f}"
                            f"{' — too close to separate reliably' if gap < 0.05 else ''}. "
                            f"Preceded the first alert on {len(before)} of {len(fa)} alerting midplanes. "
                            "Scores are relative within this incident only; there is no labelled root cause to validate them.")
        hyps.append(h)

    overall = [
        "BGL has no ground-truth root causes: hypotheses are ranked by evidence, never validated against known causes.",
        f"Analysis window {lookback_min} min before onset to {round((s1 - onset) / MIN_US)} min after; events outside it are not considered.",
        "Candidates are limited to the 20 most frequent templates in the window (use-case-3 analysis).",
        "Template, node and timing associations can be coincidental, especially for bursty or very common templates.",
    ]
    if len(scored) >= 2 and scored[0]["score"] - scored[1]["score"] < 0.05:
        overall.append(f"The top two candidates ({scored[0]['event_id']}, {scored[1]['event_id']}) are within 0.05 of each other — the ranking between them is not reliable.")
    graph = _graph(hyps, seq, related, base, shared)
    return {
        "engine_version": ENGINE_VERSION, "data_origin": "REAL", "incident": base["incident"], "window": base["window"],
        "earliest_abnormal_event": earliest, "earliest_anomaly_engine_anomaly": earliest_anom,
        "abnormality_test": "Poisson test of window count vs. the template's own rate in the preceding 24 h (p < 0.001, ≥ 3 records, ≥ 5× expected or unseen)",
        "sequence": seq, "alert_frequency": freq, "recurring_templates": recurring, "related": related, "shared": shared,
        "hypotheses": hyps, "uncertainty": overall, "graph": graph, "label": HYP_LABEL,
        "methodology": __doc__.strip(),
    }


def _graph(hyps, seq, related, base, shared) -> dict:
    G = nx.DiGraph()
    seq_ids = [s["event_id"] for s in seq[:12]]
    for h in hyps:
        G.add_node(f"H:{h['id']}", layer=0, kind="hypothesis", label=h["id"], text=h["hypothesis"])
    for s in seq[:12]:
        G.add_node(f"T:{s['event_id']}", layer=1, kind="template", label=s["event_id"], text=s["template"], t=s["min_from_onset"])
    for a, b in zip(seq_ids, seq_ids[1:]):
        G.add_edge(f"T:{a}", f"T:{b}", rel="next abnormal event")
    for h in hyps:
        if h.get("event_id"):
            n = f"T:{h['event_id']}"
            if n not in G:
                G.add_node(n, layer=1, kind="template", label=h["event_id"], text=h.get("template", ""))
            G.add_edge(f"H:{h['id']}", n, rel="hypothesised trigger")
        for m in (h.get("affected_nodes") or h.get("affected_midplanes") or [])[:5]:
            G.add_node(f"M:{m}", layer=2, kind="midplane", label=m, text=m)
            G.add_edge(f"T:{h['event_id']}" if h.get("event_id") else f"H:{h['id']}", f"M:{m}", rel="observed on")
        for c in h.get("affected_components", [])[:3]:
            G.add_node(f"K:{c}", layer=2, kind="component", label=c, text=c)
            G.add_edge(f"H:{h['id']}", f"K:{c}", rel="component")
    for l in shared["correlations_among_abnormal_events"][:10]:
        a, b = f"T:{l['source']}", f"T:{l['related']}"
        if a in G and b in G:
            G.add_edge(a, b, rel=f"Part 6 {l['method']}{' (replicated)' if l['replicated'] else ''}")
    for c in related["categories"][:6]:
        G.add_node(f"C:{c['category']}", layer=3, kind="category", label=c["category"], text=c["category"])
    for m in [n for n in G if n.startswith("M:")]:
        for c in related["categories"][:6]:
            G.add_edge(m, f"C:{c['category']}", rel="alert category in incident")
    pos = nx.multipartite_layout(G, subset_key="layer", align="vertical")
    return {"nodes": [{"id": n, **{k: v for k, v in d.items() if k != "layer"}, "layer": d["layer"], "x": float(pos[n][0]), "y": float(pos[n][1])}
                      for n, d in G.nodes(data=True)],
            "edges": [{"source": a, "target": b, "rel": d["rel"]} for a, b, d in G.edges(data=True)]}


@lru_cache(maxsize=32)
def cached(incident_id: str, lookback_min: int = 60):
    from ..store import STORE
    return analyze(STORE, incident_id, lookback_min)


def records(store, incident_id: str, node: str, lookback_min: int = 60) -> dict:
    res = cached(incident_id, lookback_min)
    inc = store.incidents.loc[incident_id]
    s0 = int(inc.start_us) - lookback_min * MIN_US
    s1 = min(int(inc.end_us), int(inc.start_us) + 120 * MIN_US)
    kind, name = node.split(":", 1)
    if kind == "H":
        h = next(x for x in res["hypotheses"] if x["id"] == name)
        return {"node": node, "title": h["hypothesis"], "supporting": h["supporting_records"], "contradicting": h["contradicting_records"],
                "contradicting_note": h.get("contradicting_records_note"), "label": HYP_LABEL}
    if kind == "T":
        where = ("template_id = ?", [int(name[1:]) - 1])
    elif kind == "M":
        where = ("midplane = ?", [name])
    elif kind == "K":
        where = ("component = ? and level in ('SEVERE','ERROR','FATAL','FAILURE')", [name])
    elif kind == "C":
        where = ("alert_category = ?", [name])
    else:
        raise ValueError(f"unknown node kind {kind}")
    order = "is_alert desc, ts_us, line_no" if kind == "M" else "ts_us, line_no"
    return {"node": node, "title": name, "records": store.records(f"{where[0]} and ts_us >= ? and ts_us <= ?", where[1] + [s0, s1], 40, order),
            "note": "Alert records first, then other records on this midplane" if kind == "M" else None}


def index(store) -> list[dict]:
    inc = store.incidents.sort_values("start_us")
    disc = int(store.summary["discovery_end_us"])
    return [{"id": r.id, "onset": iso(r.start_us), "end": iso(r.end_us), "major": bool(r.major), "category": r.category,
             "n_records": int(r.n_records), "n_midplanes": int(r.n_midplanes),
             "period": "discovery" if r.start_us < disc else "evaluation"} for r in inc.itertuples()]
