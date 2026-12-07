"""USE CASE 3 — Multiple errors caused by one underlying issue (REAL BGL data).

BGL is a supercomputer RAS log, not a microservice trace: the entities used here are
exactly those present in the log format — event templates, hardware locations
(midplane / node), components and alert categories. No service dependency is invented;
any shared-cause statement is a HYPOTHESIS backed by statistical association, never a
proven causal link.

Analysis window: [onset − lookback, min(end, onset + max_focus)], 1-minute buckets.
  * grouping by midplane / component / category
  * timestamp proximity: first occurrence of each template per midplane
  * repeated sequences: template bigrams of first-occurrence order, counted across midplanes
  * sequence similarity between midplanes (Jaccard of ordered bigram sets)
  * conditional probability P(B within Δ | A) and lift over the window base rate
  * graph (NetworkX): components, templates, midplanes, categories, anomalies, hypotheses
  * candidate root-cause ranking with supporting AND contradicting evidence
"""
from __future__ import annotations

import json
from collections import Counter

import networkx as nx
import numpy as np
import pandas as pd

from ..store import iso

MIN_US = 60_000_000


def _load(store, s0: int, s1: int) -> pd.DataFrame:
    """Aggregate records in the window to (minute, template, midplane, component, category)."""
    q = f"""select ts_us // {MIN_US} as minute, template_id, coalesce(midplane, 'NO-LOCATION') as midplane,
                   component, alert_category, bool_or(is_alert) as is_alert, count(*) as n,
                   min(ts_us) as first_us, min(line_no) as first_line, count(distinct node) as nodes
            from read_parquet('{store.records_path}')
            where ts_us >= ? and ts_us <= ? and (is_alert or level <> 'INFO' or template_id in (
                  select template_id from read_parquet('{store.records_path}') where ts_us >= ? and ts_us <= ?
                  group by 1 having count(*) < 5000))
            group by 1,2,3,4,5"""
    return store.query(q, [s0, s1, s0, s1])


def analyze(store, incident_id: str, lookback_min: int = 60, max_focus_min: int = 120, delta_min: int = 5,
            top_templates: int = 20) -> dict:
    inc = store.incidents.loc[incident_id]
    onset, end = int(inc.start_us), int(inc.end_us)
    s0 = onset - lookback_min * MIN_US
    s1 = min(end, onset + max_focus_min * MIN_US)
    df = _load(store, s0, s1)
    if df.empty:
        raise ValueError("No records in the analysis window")
    df["tpl"] = df.template_id.map(lambda t: f"E{int(t) + 1}")

    # ---------------------------------------------------------- grouping
    tpl_tot = df.groupby("tpl").agg(n=("n", "sum"), first_us=("first_us", "min"), first_line=("first_line", "min"),
                                    midplanes=("midplane", "nunique"), alert=("is_alert", "max"),
                                    component=("component", lambda s: s.value_counts().index[0]))
    tpl_tot = tpl_tot.sort_values("n", ascending=False)
    top = tpl_tot.head(top_templates).index.tolist()
    alerts = df[df.is_alert]
    affected = alerts.midplane.value_counts()
    first_alert_mp = alerts.groupby("midplane").first_us.min()
    by_mp = df.groupby("midplane").agg(n=("n", "sum"), alerts=("is_alert", "sum"), first_us=("first_us", "min"),
                                       components=("component", lambda s: sorted(set(s))),
                                       categories=("alert_category", lambda s: sorted(set(x for x in s if x))))
    by_comp = df.groupby("component").agg(n=("n", "sum"), templates=("tpl", "nunique"), midplanes=("midplane", "nunique"))
    by_cat = alerts.groupby("alert_category").agg(n=("n", "sum"), midplanes=("midplane", "nunique"), first_us=("first_us", "min"))

    # ---------------------------------------------------------- co-occurrence & conditional probability
    minutes = np.arange(s0 // MIN_US, s1 // MIN_US + 1)
    pres = {t: np.isin(minutes, df.loc[df.tpl == t, "minute"].unique()) for t in top}
    nM = len(minutes)
    def within(x):   # B occurs in [t, t+Δ]
        c = np.r_[0, np.cumsum(x)]
        i = np.arange(nM)
        return (c[np.minimum(i + delta_min, nM - 1) + 1] - c[i]) > 0
    fut = {t: within(pres[t]) for t in top}
    first = tpl_tot.first_us.to_dict()
    pairs = []
    for a in top:
        na = pres[a].sum()
        if na == 0:
            continue
        for b in top:
            if a == b:
                continue
            p_ba = (pres[a] & fut[b]).sum() / na
            p_b = fut[b].mean()
            lift = p_ba / p_b if p_b > 0 else 0
            lag = (first[b] - first[a]) / 60e6
            if p_ba >= 0.5 and lift >= 1.5 and lag >= 0:
                pairs.append({"source": a, "target": b, "p_target_given_source": round(float(p_ba), 3),
                              "p_target": round(float(p_b), 3), "lift": round(float(lift), 2), "first_lag_min": round(lag, 2),
                              "method": f"time-window co-occurrence (Δ={delta_min} min)", "support_minutes": int(na)})
    pairs = sorted(pairs, key=lambda p: (-p["lift"], p["first_lag_min"]))[:60]

    # ---------------------------------------------------------- sequences per midplane
    seqs = {}
    for mp, g in df[df.tpl.isin(top)].groupby("midplane"):
        order = g.groupby("tpl").first_us.min().sort_values()
        seqs[mp] = order.index.tolist()
    bigrams = Counter()
    for s in seqs.values():
        bigrams.update(set(zip(s, s[1:])))
    repeated = [{"sequence": [a, b], "midplanes": c} for (a, b), c in bigrams.most_common(12) if c >= 2]
    mps = [m for m in seqs if m in affected.index][:40]
    sim = []
    bg = {m: set(zip(seqs[m], seqs[m][1:])) for m in mps}
    for i, a in enumerate(mps):
        for b in mps[i + 1:]:
            u = bg[a] | bg[b]
            if u:
                sim.append((len(bg[a] & bg[b]) / len(u), a, b))
    sim_mean = float(np.mean([s for s, _, _ in sim])) if sim else None
    sim_top = [{"a": a, "b": b, "jaccard": round(s, 3)} for s, a, b in sorted(sim, reverse=True)[:10]]

    # ---------------------------------------------------------- temporal spread
    spread_s = float((first_alert_mp.max() - first_alert_mp.min()) / 1e6) if len(first_alert_mp) else 0.0
    simultaneous = len(first_alert_mp) >= 4 and spread_s <= 120

    # ---------------------------------------------------------- anomalies overlapping
    an = store.anomalies
    an = an[(an.end_us >= s0) & (an.start_us <= s1)]
    anomalies = []
    for _, r in an.iterrows():
        cs = json.loads(r.contributions)[:4]
        anomalies.append({"id": r.id, "view": r.view, "start": iso(r.start_us), "peak_score": round(float(r.peak_score), 2),
                          "drivers": [f"E{c['template_id'] + 1}" for c in cs]})

    # ---------------------------------------------------------- root-cause candidates
    cats = list(json.loads(inc.categories).keys())
    prec = store.precursors
    prec = prec[(prec.q_value < 0.01) & prec.target.isin(cats)]
    disc_n = int(store.summary["discovery_end_us"] - store.summary["t0_us"]) // (5 * MIN_US)
    present_disc = (store.wd.T[:disc_n] > 0).mean(0)
    cand = []
    n_aff = len(first_alert_mp)
    order_rank = {t: i for i, t in enumerate(tpl_tot.sort_values("first_us").index)}
    for t in top:
        row = tpl_tot.loc[t]
        tid = int(t[1:]) - 1
        g = df[df.tpl == t]
        fmp = g.groupby("midplane").first_us.min()
        before = [m for m in first_alert_mp.index if m in fmp.index and fmp[m] <= first_alert_mp[m]]
        after = [m for m in first_alert_mp.index if m in fmp.index and fmp[m] > first_alert_mp[m]]
        absent = [m for m in first_alert_mp.index if m not in fmp.index]
        global_only = set(fmp.index) == {"NO-LOCATION"}
        earliness = 1 - order_rank[t] / max(len(order_rank) - 1, 1)
        coverage = 1.0 if global_only and row.first_us <= onset else (len(before) / n_aff if n_aff else 0)
        downstream = len([p for p in pairs if p["source"] == t]) / max(len(top) - 1, 1)
        hist = prec[prec.source == t]
        hist_lift = float(hist.lift.max()) if len(hist) else None
        historical = min(1.0, np.log10(hist_lift + 1) / 2) if hist_lift else 0.0
        common = float(present_disc[tid]) if tid < len(present_disc) else 0.0
        specificity = 1 - common
        comps = {"earliness": earliness, "coverage": coverage, "downstream": downstream,
                 "historical_association": historical, "specificity": specificity}
        score = float(np.mean(list(comps.values())))
        sup, con = [], []
        rel_min = (row.first_us - onset) / 60e6
        (sup if rel_min <= 0 else con).append(
            f"First seen {abs(rel_min):.1f} min {'before' if rel_min <= 0 else 'after'} incident onset (line {int(row.first_line):,}).")
        if before:
            sup.append(f"Precedes the first alert on {len(before)} of {n_aff} affected midplanes.")
        if after:
            con.append(f"Appears only AFTER the first alert on {len(after)} midplanes (e.g. {', '.join(after[:3])}).")
        if absent and not global_only:
            con.append(f"Absent on {len(absent)} of {n_aff} affected midplanes.")
        ds = [p["target"] for p in pairs if p["source"] == t]
        if ds:
            sup.append(f"Followed within {delta_min} min by {', '.join(ds[:5])} (P ≥ 0.5, lift ≥ 1.5).")
        if hist_lift:
            sup.append(f"Discovery-period precursor of {', '.join(hist.target.unique()[:3])} (lift {hist_lift:.1f}, q<0.01).")
        else:
            con.append("No statistically significant historical precursor association.")
        if common > 0.2:
            con.append(f"Common in normal operation: present in {common:.0%} of discovery-period 5-min windows.")
        tinfo = store.tpl(tid)
        cand.append({"event_id": t, "template": tinfo["template"], "component": row.component,
                     "is_alert_template": tinfo["alert_ratio"] > 0.5, "score": round(score, 3), "components": {k: round(v, 3) for k, v in comps.items()},
                     "supporting_evidence": sup, "contradicting_evidence": con,
                     "temporal_relationship": f"first occurrence {rel_min:+.1f} min relative to onset",
                     "affected_midplanes": sorted(fmp.index.tolist())[:20], "first_line": int(row.first_line), "records": int(row.n)})
    cand = sorted(cand, key=lambda c: -c["score"])
    hyps = []
    for i, c in enumerate(cand[:5]):
        hyps.append({"id": f"H{i + 1}", "hypothesis": f"Shared trigger: {c['event_id']} '{c['template'][:90]}' ({c['component']})",
                     "label": "HYPOTHESIS — statistical association, not proven causation", **c,
                     "related_event_ids": [c["event_id"]] + [p["target"] for p in pairs if p["source"] == c["event_id"]][:6],
                     "confidence": _conf(c["score"], cand, i),
                     "explanation": _explain(c),
                     "recommended_investigation": _investigate(c)})
    if simultaneous:
        comps_ = by_comp.sort_values("n", ascending=False).index.tolist()[:3]
        hyps.insert(0, {"id": "H0", "hypothesis": f"Shared dependency outside the reporting nodes (e.g. file system / I/O / control path) — "
                                                   f"{len(first_alert_mp)} midplanes started alerting within {spread_s:.0f} s",
                        "label": "HYPOTHESIS — inferred from simultaneity; BGL does not record dependencies",
                        "score": None, "confidence": "medium",
                        "supporting_evidence": [f"{len(first_alert_mp)} midplanes' first alerts fall within {spread_s:.0f} s of each other — "
                                                "independent hardware faults would not synchronise like this.",
                                                f"Dominant components: {', '.join(comps_)}; categories: {', '.join(cats[:4])}."],
                        "contradicting_evidence": ["No dependency topology is available in BGL to confirm which shared service was involved.",
                                                   "Simultaneity can also come from a job-level event (e.g. one job spanning many midplanes)."],
                        "related_event_ids": [], "affected_midplanes": first_alert_mp.sort_values().index.tolist()[:20],
                        "temporal_relationship": f"spread of first alerts across midplanes: {spread_s:.0f} s",
                        "explanation": "When many locations fail within seconds, a common upstream dependency or a job-wide action is more plausible than many independent faults.",
                        "recommended_investigation": "Check shared services used by all affected midplanes at that time (Lustre/NFS servers, I/O nodes, control system) and the job allocation spanning them."})

    tpl_mps = df[df.tpl.isin(top)].groupby("tpl").midplane.apply(lambda s: s.value_counts().index[:6].tolist()).to_dict()
    graph = _graph(store, top, tpl_tot, pairs, by_mp, affected, by_comp, by_cat, anomalies, hyps, tpl_mps)
    return {
        "data_origin": "REAL", "use_case": 3, "incident": {
            "id": incident_id, "onset": iso(onset), "end": iso(end), "category": inc.category, "categories": json.loads(inc.categories),
            "n_records": int(inc.n_records), "n_midplanes": int(inc.n_midplanes), "major": bool(inc.major)},
        "window": {"start": iso(s0), "end": iso(s1), "lookback_min": lookback_min, "truncated": s1 < end, "delta_min": delta_min},
        "groups": {
            "midplanes": [{"midplane": m, "records": int(r.n), "alert_rows": int(r.alerts), "first": iso(r.first_us),
                           "components": r.components, "categories": r.categories} for m, r in by_mp.sort_values("first_us").head(40).iterrows()],
            "components": [{"component": c, "records": int(r.n), "templates": int(r.templates), "midplanes": int(r.midplanes)} for c, r in by_comp.sort_values("n", ascending=False).iterrows()],
            "categories": [{"category": c, "records": int(r.n), "midplanes": int(r.midplanes), "first": iso(r.first_us)} for c, r in by_cat.sort_values("first_us").iterrows()],
        },
        "temporal": {"first_alert_spread_seconds": spread_s, "simultaneous_onset": simultaneous,
                     "template_first_occurrence": [{"event_id": t, "template": store.tpl(int(t[1:]) - 1)["template"],
                                                    "minutes_from_onset": round((r.first_us - onset) / 60e6, 2), "records": int(r.n),
                                                    "midplanes": int(r.midplanes), "alert": bool(r.alert)}
                                                   for t, r in tpl_tot.loc[top].sort_values("first_us").iterrows()]},
        "correlations": pairs, "repeated_sequences": repeated,
        "sequence_similarity": {"mean_jaccard": sim_mean, "most_similar_pairs": sim_top},
        "anomalies": anomalies, "hypotheses": hyps, "graph": graph,
        "reasoning": _reasoning(hyps, simultaneous, spread_s, sim_mean, len(first_alert_mp)),
        "next_steps": [h["recommended_investigation"] for h in hyps[:3]],
        "disclaimer": "Correlation graph edges are statistical associations within this window. They are not proven causal links.",
    }


def _conf(score, cand, i):
    gap = score - (cand[i + 1]["score"] if i + 1 < len(cand) else 0)
    if score >= 0.6 and gap >= 0.05:
        return "medium"
    return "low" if score < 0.45 else "low-medium"


def _explain(c):
    k = c["components"]
    strong = [n for n, v in k.items() if v >= 0.6]
    weak = [n for n, v in k.items() if v < 0.3]
    return (f"Ranked by the mean of five evidence components (equal weights, no tuning): "
            + ", ".join(f"{n} {v:.2f}" for n, v in k.items()) + ". "
            + (f"Strong on {', '.join(strong)}. " if strong else "")
            + (f"Weak on {', '.join(weak)}." if weak else ""))


def _investigate(c):
    base = f"Pull all {c['records']:,} records of {c['event_id']} starting at line {c['first_line']:,}"
    if c["is_alert_template"]:
        return base + "; confirm whether it is the first failure or itself a symptom (compare with the earlier non-alert templates)."
    return base + f"; check the {c['component']} subsystem on {', '.join(c['affected_midplanes'][:3]) or 'the reporting nodes'} for the change that started it."


def _reasoning(hyps, simul, spread, sim_mean, n_aff):
    s = []
    if simul:
        s.append(f"{n_aff} midplanes began alerting within {spread:.0f} s, which points to a shared trigger rather than independent faults.")
    if sim_mean is not None:
        s.append(f"Affected midplanes share event order to a {'high' if sim_mean > 0.5 else 'moderate' if sim_mean > 0.2 else 'low'} degree "
                 f"(mean Jaccard of event bigrams {sim_mean:.2f}).")
    tc = [h for h in hyps if h.get("score") is not None]
    if tc:
        s.append(f"The top-ranked event-level candidate is {tc[0]['event_id']} (score {tc[0]['score']}); it remains a hypothesis — "
                 "BGL contains no ground-truth root cause.")
    return " ".join(s)


def _graph(store, top, tpl_tot, pairs, by_mp, affected, by_comp, by_cat, anomalies, hyps, tpl_mps) -> dict:
    G = nx.DiGraph()
    for c in by_comp.index:
        G.add_node(f"C:{c}", kind="component", label=c, records=int(by_comp.loc[c].n))
    for t in top:
        r = tpl_tot.loc[t]
        G.add_node(f"T:{t}", kind="template", label=t, records=int(r.n), alert=bool(r.alert),
                   template=store.tpl(int(t[1:]) - 1)["template"])
        G.add_edge(f"C:{r.component}", f"T:{t}", rel="emits")
    for m in affected.index[:15]:
        G.add_node(f"M:{m}", kind="midplane", label=m, records=int(by_mp.loc[m].n) if m in by_mp.index else 0)
    for c in by_cat.index:
        G.add_node(f"K:{c}", kind="category", label=c, records=int(by_cat.loc[c].n))
    for t in top:
        for m in tpl_mps.get(t, []):
            if G.has_node(f"M:{m}"):
                G.add_edge(f"T:{t}", f"M:{m}", rel="observed_on")
        cat = store.tpl(int(t[1:]) - 1)["top_category"]
        if tpl_tot.loc[t].alert and cat and G.has_node(f"K:{cat}"):
            G.add_edge(f"T:{t}", f"K:{cat}", rel="labelled_as")
    for p in pairs[:30]:
        G.add_edge(f"T:{p['source']}", f"T:{p['target']}", rel="precedes", weight=p["p_target_given_source"], lift=p["lift"],
                   lag_min=p["first_lag_min"], method=p["method"])
    for a in anomalies[:6]:
        G.add_node(f"A:{a['id']}", kind="anomaly", label=a["id"], score=a["peak_score"])
        for d in a["drivers"]:
            if G.has_node(f"T:{d}"):
                G.add_edge(f"A:{a['id']}", f"T:{d}", rel="driven_by")
    for h in hyps[:4]:
        G.add_node(f"H:{h['id']}", kind="hypothesis", label=h["id"], text=h["hypothesis"])
        for e in h.get("related_event_ids", [])[:5]:
            if G.has_node(f"T:{e}"):
                G.add_edge(f"H:{h['id']}", f"T:{e}", rel="explains (hypothesis)")
        if not h.get("related_event_ids"):
            for m in h.get("affected_midplanes", [])[:6]:
                if G.has_node(f"M:{m}"):
                    G.add_edge(f"H:{h['id']}", f"M:{m}", rel="explains (hypothesis)")
    pos = nx.spring_layout(G, seed=7, k=1.4 / np.sqrt(max(G.number_of_nodes(), 1)), iterations=200)
    cent = nx.degree_centrality(G)
    nodes = [{"id": n, **d, "x": round(float(pos[n][0]), 4), "y": round(float(pos[n][1]), 4), "centrality": round(cent[n], 3)}
             for n, d in G.nodes(data=True)]
    edges = [{"source": u, "target": v, **d} for u, v, d in G.edges(data=True)]
    return {"nodes": nodes, "edges": edges, "library": f"networkx {nx.__version__}"}


def evidence(store, incident_id: str, node_id: str, lookback_min: int = 60, max_focus_min: int = 120, limit: int = 40) -> dict:
    inc = store.incidents.loc[incident_id]
    s0 = int(inc.start_us) - lookback_min * MIN_US
    s1 = min(int(inc.end_us), int(inc.start_us) + max_focus_min * MIN_US)
    kind, val = node_id.split(":", 1)
    if kind == "T":
        rows = store.records("ts_us >= ? and ts_us <= ? and template_id = ?", [s0, s1, int(val[1:]) - 1], limit, "ts_us")
    elif kind == "M":
        rows = store.records("ts_us >= ? and ts_us <= ? and midplane = ? and (is_alert or level <> 'INFO')", [s0, s1, val], limit, "ts_us")
    elif kind == "C":
        rows = store.records("ts_us >= ? and ts_us <= ? and component = ?", [s0, s1, val], limit, "ts_us")
    elif kind == "K":
        rows = store.records("ts_us >= ? and ts_us <= ? and alert_category = ?", [s0, s1, val], limit, "ts_us")
    elif kind == "A":
        a = store.anomalies.loc[val]
        rows = store.records("ts_us >= ? and ts_us <= ?", [int(a.start_us), int(a.end_us)], limit, "ts_us")
    elif kind == "H":
        res = analyze(store, incident_id, lookback_min, max_focus_min)
        h = next(x for x in res["hypotheses"] if x["id"] == val)
        ids = [int(e[1:]) - 1 for e in h.get("related_event_ids", [])]
        if ids:
            rows = store.records(f"ts_us >= ? and ts_us <= ? and template_id in ({','.join(map(str, ids))})", [s0, s1], limit, "ts_us")
        else:
            mps = h.get("affected_midplanes", [])[:10]
            rows = store.records("ts_us >= ? and ts_us <= ? and is_alert and midplane in (" + ",".join("?" * len(mps)) + ")",
                                 [s0, s1, *mps], limit, "ts_us")
    else:
        raise ValueError("unknown node kind")
    return {"node": node_id, "records": rows, "data_origin": "REAL"}


def presets(store, k: int = 8) -> list[dict]:
    inc = store.incidents
    c = inc[(inc.major) & (inc.n_midplanes >= 4)].copy()
    c["ncat"] = c.categories.map(lambda s: len(json.loads(s)))
    c = c.sort_values(["ncat", "n_midplanes"], ascending=False).head(k)
    return [{"incident_id": i, "onset": iso(r.start_us), "category": r.category, "categories": int(r.ncat),
             "midplanes": int(r.n_midplanes), "records": int(r.n_records)} for i, r in c.iterrows()]
