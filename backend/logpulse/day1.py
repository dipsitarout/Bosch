"""Part 14 — Day 1: "build the system's eyes".

Runs the five Day-1 steps end to end over the ingested BGL data and writes a findings report
(data/reports/day1.json + day1_report.md). Every finding carries evidence references (BGL.log line numbers).
Steps that depend on artefacts that do not exist yet are reported as NOT RUN — nothing is filled in.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from .config import PROCESSED_DIR, REPORT_DIR
from .store import iso

DAY1_JSON = REPORT_DIR / "day1.json"
DAY1_MD = REPORT_DIR / "day1_report.md"
MIN_US = 60_000_000
BGL_FIELDS = [
    ("label", "'-' for normal records, otherwise the alert category (e.g. KERNDTLB)"),
    ("epoch", "Unix seconds"), ("date", "YYYY.MM.DD"), ("node", "reporting location, e.g. R02-M1-N0-C:J12-U11"),
    ("timestamp", "local time YYYY-MM-DD-HH.MM.SS.ffffff (LLNL, UTC−7/−8)"), ("node (repeat)", "location again"),
    ("type", "RAS / …"), ("component", "KERNEL, APP, DISCOVERY, MMCS, …"), ("level", "INFO … FATAL / FAILURE"), ("message", "free text"),
]


def _ev(store, where: str, params: list, n: int = 5) -> list[int]:
    return store.query(f"select line_no from read_parquet('{store.records_path}') where {where} order by line_no limit {n}", params).line_no.astype(int).tolist()


# ------------------------------------------------------------------------------------------- step 1
def step1(store) -> dict:
    m, R = store.manifest, store.records_path
    q = store.query
    ts = q(f"""select count(*) filter (where ts_us is null) no_ts,
                      count(*) filter (where ts_us < prev) out_of_order,
                      max(prev - ts_us) filter (where ts_us < prev) max_backstep_us
               from (select ts_us, lag(ts_us) over (order by line_no) prev from read_parquet('{R}'))""").iloc[0]
    nodes = q(f"""select count(distinct node) nodes, count(distinct midplane) midplanes, count(*) filter (where node is null and parse_status <> 'standard') missing_node,
                         count(*) filter (where node is null and parse_status = 'standard') null_in_source
                  from read_parquet('{R}')""").iloc[0]
    kinds = q(f"select location_kind k, count(*) n from read_parquet('{R}') group by k order by n desc")
    dup = int(q(f"select count(*) - count(distinct raw) d from read_parquet('{R}')").d.iat[0])
    ps = json.loads((PROCESSED_DIR / "parser_stats.json").read_text(encoding="utf-8"))
    cats = sorted(m["alert_category_distribution"].items(), key=lambda x: -x[1])
    return {
        "file": {"name": m.get("original_filename"), "size_bytes": m.get("file_size_bytes"), "sha256": m["sha256"], "validated": True,
                 "validation": "SHA-256 computed on ingestion and re-checked by the Log Intelligence agent; file name, encoding and line format verified"},
        "structure": [{"field": f, "meaning": d} for f, d in BGL_FIELDS],
        "record_counts": {"lines": m["counts"]["lines"], "normal": m["counts"]["normal_records"], "alert": m["counts"]["alert_records"],
                          "alert_rate": m["counts"]["alert_records"] / m["counts"]["lines"]},
        "alert_categories": {"count": len(cats), "top": [{"category": k, "records": v, "share": v / m["counts"]["alert_records"]} for k, v in cats[:10]],
                             "evidence": {k: _ev(store, "alert_category = ?", [k], 3) for k, _ in cats[:10]}},
        "timestamps": {"first": m.get("first_timestamp"), "last": m.get("last_timestamp"), "missing": int(ts.no_ts),
                       "out_of_order_lines": int(ts.out_of_order), "max_backward_step_s": (int(ts.max_backstep_us) / 1e6) if pd.notna(ts.max_backstep_us) else 0,
                       "epoch_vs_text_inconsistent": ps.get("timestamp_inconsistent"),
                       "note": "Analysis uses UTC derived from the epoch field; out-of-order lines are kept in file order and sorted by time where needed."},
        "nodes": {"distinct_nodes": int(nodes.nodes), "distinct_midplanes": int(nodes.midplanes), "missing_node": int(nodes.missing_node), "null_location_in_source": int(nodes.null_in_source),
                  "null_location_note": "BGL writes the literal NULL as location for system-level messages (e.g. MMCS daemons); these are valid records without a node",
                  "null_location_evidence": _ev(store, "node is null and parse_status = 'standard'", [], 3),
                  "location_kinds": [{"kind": r.k, "records": int(r.n)} for r in kinds.itertuples()],
                  "format": "R<rack>-M<midplane>-N<node card>-C:J<slot>-U<unit>; midplane = first two parts"},
        "quality": {"parse_status": ps["status_counts"], "decode_errors": ps.get("decode_errors"), "duplicate_raw_lines": dup,
                    "missing_node_evidence": _ev(store, "parse_status = 'missing_node'", [], 3),
                    "recovered_evidence": _ev(store, "parse_status = 'recovered'", [], 3)},
    }


# ------------------------------------------------------------------------------------------- step 2
def _engine_label(e) -> str:
    if isinstance(e, dict):
        return f"{e.get('engine', 'Drain3')} {e.get('drain3_version', '')} (depth {e.get('depth')}, similarity {e.get('similarity_threshold')}, pre-masking {', '.join(e.get('preprocessing_masks') or [])})"
    return str(e or "Drain3")


def step2(store) -> dict:
    from .engine import templates as T
    m = store.manifest
    tp = store.templates
    cols = store.query(f"describe select * from read_parquet('{store.records_path}')")
    params = {}
    for tpl in tp.template:
        for k in T._template_regex(tpl)[1]:
            params[k] = params.get(k, 0) + 1
    ex = store.records("line_no = ?", [int(_ev(store, "is_alert", [], 1)[0])], 1)[0]
    return {
        "parsed_fields": [{"column": r.column_name, "type": r.column_type} for r in cols.itertuples()],
        "labels": {"alert_flag": "is_alert = label ≠ '-'", "alert_category": "the label itself"},
        "timestamps": "ts_us = epoch-derived UTC µs; event_time = local text timestamp",
        "nodes": "node, midplane, location_kind parsed from the location field",
        "templates": {"engine": _engine_label(m.get("template_engine")), "engine_parameters": m.get("template_engine") if isinstance(m.get("template_engine"), dict) else None, "count": int(len(tp)), "event_ids": "E1 … E%d (E = template_id + 1)" % len(tp),
                      "parameter_slots_by_type": params or None},
        "storage": {"format": "Parquet (columnar, zstd), queried with DuckDB", "path": str(store.records_path),
                    "size_mib": round((PROCESSED_DIR / "records.parquet").stat().st_size / 2 ** 20, 1)},
        "example": {"line_no": ex["line_no"], "raw": ex["raw"], "event_id": ex.get("event_id") or f"E{int(ex['template_id']) + 1}",
                    "template": store.tpl(int(ex["template_id"]))["template"], "node": ex["node"], "alert_category": ex["alert_category"], "level": ex["level"]},
    }


# ------------------------------------------------------------------------------------------- step 3
def step3(store) -> dict:
    from .engine import features as F
    from .engine import templates as T
    tbl = T.table(store)
    df = F.load(5)
    disc = df[df.start_us < int(store.summary["discovery_end_us"])]
    base = {k: {"median": float(disc[k].median()), "p95": float(disc[k].quantile(.95)), "p99": float(disc[k].quantile(.99)),
                "share_nonzero": float((disc[k] > 0).mean())} for k in ("events", "alerts", "severe", "nodes", "templates")}
    hourly = disc.groupby("hour_utc").events.mean()          # median is 0 at every hour (most buckets are empty)
    inc = store.incidents
    cat_inc = inc.category.value_counts()
    nodes = store.query(f"select alert_category c, count(distinct node) n from read_parquet('{store.records_path}') where is_alert group by c")
    nmap = dict(zip(nodes.c, nodes.n))
    cats = sorted(store.manifest["alert_category_distribution"].items(), key=lambda x: -x[1])
    imp = sorted(({"category": k, "records": v, "nodes": int(nmap.get(k, 0)), "incidents_led": int(cat_inc.get(k, 0)),
                   "major_incidents_led": int(inc[inc.major].category.value_counts().get(k, 0))} for k, v in cats),
                 key=lambda x: (-x["major_incidents_led"], -x["incidents_led"], -x["records"]))
    ex = json.loads((PROCESSED_DIR / "correlation_extras.json").read_text(encoding="utf-8"))
    pats = sorted(ex["patterns"], key=lambda p: -(p["occurrences_discovery"] + p["occurrences_evaluation"]))[:10]
    monthly = store.query(f"""select strftime(to_timestamp(ts_us/1e6), '%Y-%m') m, count(*) n, sum(is_alert::int) a
                              from read_parquet('{store.records_path}') where ts_us is not null group by m order by m""")
    return {
        "event_frequencies": {"top": [{k: t[k] for k in ("event_id", "template", "count", "alert_count", "alert_ratio")} for t in sorted(tbl, key=lambda t: -t["count"])[:15]],
                              "top5_share": sum(t["count"] for t in sorted(tbl, key=lambda t: -t["count"])[:5]) / store.manifest["counts"]["lines"]},
        "alert_ratios": {"alert_bearing_templates": sum(1 for t in tbl if t["alert_count"] > 0),
                         "pure_alert_templates": sum(1 for t in tbl if t["alert_ratio"] == 1),
                         "top": [{k: t[k] for k in ("event_id", "template", "alert_count", "alert_ratio", "top_category")} for t in sorted(tbl, key=lambda t: -t["alert_count"])[:10]]},
        "important_categories": {"rule": "ranked by major incidents led, then incidents led, then records", "top": imp[:10]},
        "baseline": {"period": "discovery half (first 50 % of the timeline)", "per_5min_bucket": base,
                     "busiest_hour_utc": int(hourly.idxmax()), "quietest_hour_utc": int(hourly.idxmin())},
        "temporal_trend": [{"month": r.m, "records": int(r.n), "alerts": int(r.a)} for r in monthly.itertuples()],
        "repeated_patterns": [{"id": p["id"], "events": [x[2:] for x in p["members"]], "occurrences": p["occurrences_discovery"] + p["occurrences_evaluation"],
                               "days": p["days"], "replicated_in_evaluation": p["occurrences_evaluation"] > 0} for p in pats],
    }


# ------------------------------------------------------------------------------------------- step 4
def step4(store) -> dict:
    from .engine import anomaly as A
    from .engine import features as F
    disc_end = int(store.summary["discovery_end_us"])
    dets = [("baseline", "robust_z", "severe"), ("statistical", "ewma", "severe"), ("statistical", "cusum", "severe"), ("ml", "isolation_forest", None), ("ml", "pca_spe", None)]
    det_out = []
    for fam, d, metric in dets:
        r = A.run(store, 5, d, metric) if metric else A.run(store, 5, d)
        ev = [a for a in r["anomalies"] if int(a["start_us"]) >= disc_end]
        top = sorted(ev, key=lambda a: -float(a["severity_ratio"] or 0))[:3]
        det_out.append({"family": fam, "detector": d, "metric": metric or "19 count features", "anomalies_total": r["n_anomalies"],
                        "anomalies_evaluation_half": len(ev), "evaluation": r.get("evaluation"),
                        "top": [{"id": a["anomaly_id"], "start": a["start"], "severity": a["severity"], "observed": a["observed"], "baseline": a["baseline"],
                                 "threshold": a["threshold"], "explanation": a["explanation"],
                                 "evidence_lines": _ev(store, "ts_us >= ? and ts_us < ?", [int(a["start_us"]), int(a["end_us"])], 3)} for a in top]})
    df = F.load(5)
    b = df[(df.alerts_z >= 4) & (df.alerts >= 10)]
    runs, prev = [], None
    for i, r in b.iterrows():
        if prev is not None and i == prev + 1:
            runs[-1]["end"] = r.start_us + 5 * MIN_US; runs[-1]["alerts"] += int(r.alerts); runs[-1]["peak_z"] = max(runs[-1]["peak_z"], float(r.alerts_z))
        else:
            runs.append({"start": int(r.start_us), "end": int(r.start_us + 5 * MIN_US), "alerts": int(r.alerts), "peak_z": float(r.alerts_z)})
        prev = i
    bursts = sorted(runs, key=lambda x: -x["alerts"])
    rare = store.templates[store.templates["count"] <= 5]
    rare_occ = []
    if len(rare):
        ids = ",".join(str(int(t)) for t in rare.template_id)
        occ = store.query(f"""select template_id, min(line_no) first_line, min(ts_us) first_us, count(*) n, max(is_alert::int) any_alert
                              from read_parquet('{store.records_path}') where template_id in ({ids}) group by template_id order by first_us""")
        for r in occ.itertuples():
            rare_occ.append({"event_id": f"E{int(r.template_id) + 1}", "template": store.tpl(int(r.template_id))["template"], "records": int(r.n),
                             "first_seen": iso(int(r.first_us)), "evaluation_half": int(r.first_us) >= disc_end, "alert": bool(r.any_alert),
                             "evidence_lines": [int(r.first_line)]})
    # unusual temporal pattern: hour-of-week activity vs the same hour-of-week in the discovery half (robust z)
    h = store.query(f"""select (ts_us // 3600000000) hr, count(*) n, sum(is_alert::int) a from read_parquet('{store.records_path}')
                        where ts_us is not null group by hr""").set_index("hr")
    full = pd.DataFrame(index=np.arange(h.index.min(), h.index.max() + 1)).join(h).fillna(0)
    full["how"] = ((full.index * 3600) // 3600 % 168 + 96) % 168            # 1970-01-01 was a Thursday -> shift so 0 = Monday 00 UTC
    tr = full[full.index * 3_600_000_000 < disc_end]
    med = tr.groupby("how").n.median(); mad = tr.groupby("how").n.apply(lambda x: (x - x.median()).abs().median())
    full["ln"] = np.log1p(full.n)
    tr = full[full.index * 3_600_000_000 < disc_end]
    lmed = tr.groupby("how").ln.median(); lmad = tr.groupby("how").ln.apply(lambda x: (x - x.median()).abs().median())
    full["z"] = (full.ln - full.how.map(lmed)) / np.maximum(1.4826 * full.how.map(lmad), 0.25)
    ev = full[(full.index * 3_600_000_000 >= disc_end) & (full.z >= 4) & (full.n >= 3 * full.how.map(med).clip(lower=1))].sort_values("z", ascending=False)
    temporal = [{"hour_start": iso(int(i * 3_600_000_000)), "records": int(r.n), "typical_for_this_hour_of_week": float(med[r.how]),
                 "robust_z": round(float(r.z), 1), "alerts": int(r.a),
                 "evidence_lines": _ev(store, "ts_us >= ? and ts_us < ?", [int(i * 3_600_000_000), int((i + 1) * 3_600_000_000)], 3)} for i, r in ev.head(15).iterrows()]
    return {
        "detectors": det_out,
        "bursts": {"rule": "5-min buckets with alerts robust-z ≥ 4 and ≥ 10 alert records, consecutive buckets merged", "count": len(bursts),
                   "top": [{"start": iso(x["start"]), "end": iso(x["end"]), "alerts": x["alerts"], "peak_z": round(x["peak_z"], 1),
                            "evidence_lines": _ev(store, "is_alert and ts_us >= ? and ts_us < ?", [x["start"], x["end"]], 3)} for x in bursts[:10]]},
        "rare_events": {"rule": "templates with ≤ 5 records in the whole dataset", "count": len(rare_occ),
                        "first_seen_in_evaluation_half": sum(r["evaluation_half"] for r in rare_occ), "with_alert": sum(r["alert"] for r in rare_occ),
                        "items": rare_occ[-25:][::-1]},
        "unusual_temporal": {"rule": "hourly record count vs the same hour-of-week in the discovery half: robust z ≥ 4 on log(1+count) AND ≥ 3× the typical count (evaluation half only)", "hours_examined": int((full.index * 3_600_000_000 >= disc_end).sum()),
                             "count": int(len(ev)), "top": temporal},
    }


# ------------------------------------------------------------------------------------------- step 5
def step5(store, s1, s2, s3, s4) -> dict:
    from . import evaluation as EV
    ev = EV.load()
    ew = ev["early_warning"] if ev else None
    sel = ev and ev["classification"]["models"][ev["classification"]["selected"]]
    uc1 = json.loads((REPORT_DIR / "uc1_forecast.json").read_text(encoding="utf-8")) if (REPORT_DIR / "uc1_forecast.json").exists() else None
    return {
        "dataset_summary": f"{s1['record_counts']['lines']:,} BGL records from {str(s1['timestamps']['first'].get('utc', ''))[:10]} to "
                           f"{str(s1['timestamps']['last'].get('utc', ''))[:10]}; {s1['record_counts']['alert']:,} alert records "
                           f"({s1['record_counts']['alert_rate']:.2%}) in {s1['alert_categories']['count']} categories; "
                           f"{s1['nodes']['distinct_nodes']:,} reporting locations on {s1['nodes']['distinct_midplanes']} midplanes; "
                           f"{s2['templates']['count']} event templates. SHA-256 {s1['file']['sha256'][:12]}… verified.",
        "event_catalogue": {"templates": s2["templates"]["count"], "download": "/api/day1/catalogue.csv",
                            "top5_share": s3["event_frequencies"]["top5_share"]},
        "alert_statistics": {"by_category_top": s1["alert_categories"]["top"][:5], "important_categories": s3["important_categories"]["top"][:5],
                             "alert_bearing_templates": s3["alert_ratios"]["alert_bearing_templates"]},
        "anomaly_report": {"detectors": [{k: d[k] for k in ("family", "detector", "anomalies_evaluation_half")} for d in s4["detectors"]],
                           "bursts": s4["bursts"]["count"], "rare_events": s4["rare_events"]["count"], "unusual_hours": s4["unusual_temporal"]["count"]},
        "early_warning_report": None if not ev else {
            "source": "Part 13 evaluation (test period, 15-min target)", "model": sel["label"],
            "fresh_episodes": ew["fresh_episodes"], "warned": ew["fresh_warned"], "missed": ew["fresh_missed"],
            "median_lead_min": ew["lead_min"]["median"], "false_warnings_per_day": ew["false_warnings_per_day"],
            "test_pr_auc": sel["test"]["pr_auc"], "test_prevalence": sel["test"]["prevalence"],
            "uc1_selected_forecaster": uc1 and uc1.get("selected_model")},
        "early_warning_status": None if ev else "NOT RUN — run the Part 13 evaluation first",
        "evidence_references": "Every finding above lists BGL.log line numbers (evidence_lines). Open them in Log Explorer: /logs?line=<n>.",
    }


# ------------------------------------------------------------------------------------------- run / report
def run(store, progress=None) -> dict:
    pr = progress or (lambda f, m: None)
    t0 = time.time()
    steps, timing = {}, {}
    for k, fn, frac in (("step1", step1, .2), ("step2", step2, .35), ("step3", step3, .55), ("step4", step4, .9)):
        t = time.time(); steps[k] = fn(store); timing[k] = round(time.time() - t, 1); pr(frac, f"{k} done")
    steps["step5"] = step5(store, steps["step1"], steps["step2"], steps["step3"], steps["step4"])
    rep = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "data_origin": "REAL", "dataset_sha256": store.manifest["sha256"],
           "steps": steps, "timing_seconds": timing, "runtime_seconds": round(time.time() - t0, 1)}
    DAY1_JSON.write_text(json.dumps(rep, default=_js), encoding="utf-8")
    DAY1_MD.write_text(markdown(rep), encoding="utf-8")
    pr(1.0, f"Day-1 report written in {rep['runtime_seconds']} s")
    return rep


def _js(o):
    if isinstance(o, np.integer): return int(o)
    if isinstance(o, np.floating): return None if np.isnan(o) else float(o)
    if isinstance(o, np.bool_): return bool(o)
    return str(o)


def load() -> dict | None:
    return json.loads(DAY1_JSON.read_text(encoding="utf-8")) if DAY1_JSON.exists() else None


def markdown(rep: dict) -> str:
    s1, s2, s3, s4, s5 = (rep["steps"][f"step{i}"] for i in range(1, 6))
    L = ["# LogPulse — Day 1 findings (BGL)", "", f"Generated {rep['generated_at']} · data origin REAL · SHA-256 `{rep['dataset_sha256']}`", "",
         "## 1. Dataset summary", "", s5["dataset_summary"], "",
         f"- Timestamps: {s1['timestamps']['missing']} missing, {s1['timestamps']['out_of_order_lines']:,} out-of-order lines (max backward step {s1['timestamps']['max_backward_step_s']:.0f} s)",
         f"- Nodes: {s1['nodes']['distinct_nodes']:,} distinct; {s1['nodes']['null_location_in_source']:,} records carry the literal location NULL in the source (system messages); {s1['nodes']['missing_node']} records had an unparseable location",
         f"- Parse status: " + ", ".join(f"{k} {v:,}" for k, v in s1["quality"]["parse_status"].items()) + f"; duplicate raw lines {s1['quality']['duplicate_raw_lines']:,}", "",
         "## 2. Alert statistics", "", "| Category | Records | Share | Evidence lines |", "|---|---:|---:|---|"]
    for c in s1["alert_categories"]["top"]:
        L.append(f"| {c['category']} | {c['records']:,} | {c['share']:.1%} | {', '.join(map(str, s1['alert_categories']['evidence'].get(c['category'], [])))} |")
    L += ["", "Most important categories (by major incidents led): " + ", ".join(f"{c['category']} ({c['major_incidents_led']} major)" for c in s3["important_categories"]["top"][:5]), "",
          "## 3. Event catalogue (top 10 by frequency)", "", "| Event | Records | Alert ratio | Template |", "|---|---:|---:|---|"]
    for t in s3["event_frequencies"]["top"][:10]:
        L.append(f"| {t['event_id']} | {t['count']:,} | {t['alert_ratio']} | `{t['template'][:90]}` |")
    L += ["", f"Full catalogue: {s2['templates']['count']} templates (CSV download in the app).", "", "## 4. Anomaly report", "",
          "| Family | Detector | Anomalies (evaluation half) |", "|---|---|---:|"]
    for d in s4["detectors"]:
        L.append(f"| {d['family']} | {d['detector']} | {d['anomalies_evaluation_half']} |")
    L += ["", f"Alert bursts: {s4['bursts']['count']} ({s4['bursts']['rule']}). Largest:"]
    for b in s4["bursts"]["top"][:5]:
        L.append(f"- {b['start']} → {b['end']}: {b['alerts']:,} alert records, peak z {b['peak_z']} (lines {', '.join(map(str, b['evidence_lines']))})")
    L += ["", f"Rare events: {s4['rare_events']['count']} templates with ≤ 5 records; {s4['rare_events']['first_seen_in_evaluation_half']} first seen in the evaluation half.",
          f"Unusual hours: {s4['unusual_temporal']['count']} of {s4['unusual_temporal']['hours_examined']:,} hours examined ({s4['unusual_temporal']['rule']}).", "", "## 5. Early-warning report", ""]
    e = s5["early_warning_report"]
    if e:
        L += [f"- Model: {e['model']} (Part 13, test period, target ≥1 alert in next 15 min)",
              f"- Fresh alert episodes: {e['fresh_episodes']}; warned before start: {e['warned']}; missed: {e['missed']}",
              f"- Median lead when warned: {e['median_lead_min']} min; false warnings: {e['false_warnings_per_day']:.2f} per day",
              f"- Test PR-AUC {e['test_pr_auc']:.3f} vs prevalence {e['test_prevalence']:.3f}"]
    else:
        L.append(s5["early_warning_status"])
    L += ["", "## Evidence references", "", s5["evidence_references"], "",
          "_BGL records alerts, not outages. No outage times are claimed. Independent prototype; not affiliated with Bosch._"]
    return "\n".join(L)


def catalogue_csv(store) -> str:
    from .engine import templates as T
    df = pd.DataFrame(T.table(store))
    keep = [c for c in ("event_id", "template", "count", "alert_count", "alert_ratio", "top_category", "n_parameters", "first_seen", "last_seen", "active_days", "nodes", "novelty") if c in df.columns]
    return df[keep].to_csv(index=False)


if __name__ == "__main__":
    from .store import STORE
    STORE.load()
    r = run(STORE, lambda f, m: print(f"[{f:.0%}] {m}", flush=True))
    print(markdown(r))
