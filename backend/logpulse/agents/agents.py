"""The five functional agents of Part 9. Every task calls a real LogPulse backend function; no LLM is used.

An agent is a named, ordered list of tasks. A task is (name, backend function it calls, method). The Supervisor runs
the tasks one by one (tracking, retries, validation), so an agent never manages its own control flow.
All numbers are computed deterministically by the backend functions named in each task.
"""
from __future__ import annotations

import hashlib
import json
import os
from collections import Counter

import numpy as np

from ..config import DATA_DIR, RAW_DIR
from ..engine import anomaly as ENG_A
from ..engine import correlation as ENG_K
from ..engine import features as ENG_F
from ..engine import predict as ENG_P
from ..engine import rca as ENG_RCA
from ..engine import recommend as ENG_REC
from ..engine import risk as ENG_R
from ..engine import templates as ENG_T
from ..engine import HORIZONS
from ..engine.anomaly import _segments
from ..ingest.parser import parse_line
from ..store import iso

MIN_US = 60_000_000
REPARSE_SAMPLE = 5000


class Ctx:
    """Per-run context handed to every task: the store, incident window, upstream outputs (read-only) and scratch space."""

    def __init__(self, store, incident_id: str, t_us: int, upstream: dict):
        self.store = store
        self.incident_id = incident_id
        self.inc = store.incidents.loc[incident_id]
        self.t_us = t_us
        self.onset, self.end = int(self.inc.start_us), int(self.inc.end_us)
        self.s0 = self.onset - 60 * MIN_US
        self.s1 = min(self.end, self.onset + 120 * MIN_US)
        self.upstream = upstream
        self.scratch: dict = {}
        self.out: dict = {}

    def q(self, sql: str, params=None):
        return self.store.query(sql.replace("{R}", f"read_parquet('{self.store.records_path}')"), params or [])


class Agent:
    key: str = ""
    name: str = ""
    depends_on: tuple[str, ...] = ()
    tasks: list[tuple[str, str, str]] = []          # (task name, backend function called, method name)

    def summary(self, out: dict) -> str:
        return ""


# ====================================================================== Agent 1
class LogIntelligenceAgent(Agent):
    key, name = "log_intelligence", "Log Intelligence Agent"
    tasks = [
        ("Validate dataset", "hashlib.sha256(BGL.log) vs manifest; records.parquet row count", "validate"),
        ("Parse records", "ingest.parser.parse_line (re-parse raw lines of the window)", "parse"),
        ("Extract structured fields", "duckdb over records.parquet", "fields"),
        ("Mine event templates", "Drain3 template assignments (templates.parquet)", "templates"),
        ("Extract parameters", "engine.templates.detail", "parameters"),
        ("Identify malformed data", "parser_stats.json + parse_status in window", "malformed"),
        ("Generate event statistics", "duckdb aggregation", "statistics"),
        ("Report data quality", "null-field / confidence / timestamp checks", "quality"),
    ]

    def validate(self, c: Ctx):
        m = c.store.manifest
        raw = RAW_DIR / m.get("original_filename", "BGL.log")
        size_ok = raw.exists() and raw.stat().st_size == m["file_size_bytes"]
        sha, how = None, "raw file missing"
        if raw.exists():
            cache = DATA_DIR / "workflow" / "sha_cache.json"
            key = f"{raw.stat().st_size}:{raw.stat().st_mtime_ns}"
            cached = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
            if cached.get("key") == key:
                sha, how = cached["sha256"], f"cached full-file hash (file unchanged since {cached['computed_at']})"
            else:
                h = hashlib.sha256()
                with open(raw, "rb") as f:
                    for chunk in iter(lambda: f.read(1 << 22), b""):
                        h.update(chunk)
                sha, how = h.hexdigest(), "computed now over the full file"
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_text(json.dumps({"key": key, "sha256": sha, "computed_at": iso(int(os.path.getmtime(raw) * 1e6))}), encoding="utf-8")
        n = int(c.q("select count(*) n from {R}").n.iat[0])
        exp = int(m["counts"]["lines"]) if "lines" in m["counts"] else int(m["counts"].get("total", n))
        c.out["dataset_valid"] = bool(size_ok and sha == m["sha256"] and n == exp)
        c.out["sha256_verified"] = sha == m["sha256"]
        c.out["window"] = {"from": iso(c.s0), "to": iso(c.s1), "onset": iso(c.onset), "rule": "60 min before onset → min(incident end, onset + 120 min)"}
        c.scratch["validation"] = {"file": str(raw), "size_matches_manifest": size_ok, "sha256": sha, "sha256_method": how,
                                   "manifest_sha256": m["sha256"], "records_in_parquet": n, "lines_in_manifest": exp}
        c.out["validation"] = c.scratch["validation"]
        return f"dataset valid={c.out['dataset_valid']} · SHA-256 {'matches' if c.out['sha256_verified'] else 'DOES NOT match'} ({how}) · {n:,} records"

    def parse(self, c: Ctx):
        d = c.q("select line_no, raw, label, alert_category, ts_us, node, component, level from {R} where ts_us between ? and ? "
                f"order by line_no limit {REPARSE_SAMPLE}", [c.s0, c.s1])
        n_total = int(c.q("select count(*) n from {R} where ts_us between ? and ?", [c.s0, c.s1]).n.iat[0])
        fields = ["label", "alert_category", "ts_us", "node", "component", "level"]
        agree, mism = 0, []
        for r in d.itertuples():
            p = parse_line(r.raw, int(r.line_no))
            bad = [f for f in fields if not _same(p.get(f), getattr(r, f))]
            if bad:
                mism.append({"line_no": int(r.line_no), "fields": bad})
            else:
                agree += 1
        c.out["records_in_window"] = n_total
        c.out["reparse_agreement"] = round(agree / max(1, len(d)), 4)
        c.out["reparse"] = {"sampled": len(d), "agree": agree, "mismatches": mism[:10], "fields_compared": fields}
        return f"re-parsed {len(d):,} of {n_total:,} raw lines in the window: {agree:,} identical to stored fields"

    def fields(self, c: Ctx):
        d = c.q("""select count(distinct node) nodes, count(distinct midplane) midplanes, count(distinct component) components,
                          count(distinct template_id) templates, count(distinct alert_category) categories,
                          sum(is_alert::int) alerts, min(ts_us) first_us, max(ts_us) last_us from {R} where ts_us between ? and ?""", [c.s0, c.s1]).iloc[0]
        c.out["fields"] = {k: (int(d[k]) if d[k] == d[k] else 0) for k in ("nodes", "midplanes", "components", "templates", "categories", "alerts")}
        c.out["fields"]["first_record"], c.out["fields"]["last_record"] = iso(d.first_us), iso(d.last_us)
        return f"{c.out['fields']['nodes']} nodes, {c.out['fields']['components']} components, {c.out['fields']['templates']} templates, {c.out['fields']['alerts']:,} alert records"

    def templates(self, c: Ctx):
        d = c.q("select template_id t, count(*) n, sum(is_alert::int) a from {R} where ts_us between ? and ? group by t order by n desc, t", [c.s0, c.s1])
        tbl = {x["template_id"]: x for x in ENG_T.table(c.store)}
        c.out["templates_in_window"] = [{"event_id": f"E{int(r.t) + 1}", "template": c.store.tpl(int(r.t))["template"], "records": int(r.n),
                                         "alert_records": int(r.a), "novelty": tbl.get(int(r.t), {}).get("novelty"),
                                         "first_seen_ever": tbl.get(int(r.t), {}).get("first_seen")} for r in d.head(25).itertuples()]
        c.scratch["n_templates"] = len(d)
        return f"{len(d)} distinct Drain3 templates in the window; top {c.out['templates_in_window'][0]['event_id'] if len(d) else '-'}"

    def parameters(self, c: Ctx):
        res = []
        for t in c.out["templates_in_window"][:3]:
            dt = ENG_T.detail(c.store, t["event_id"])
            res.append({"event_id": t["event_id"], "template": dt["template"],
                        "parameters": [{"position": p["position"], "type": p["type"], "distinct_in_sample": p["distinct_in_sample"],
                                        "top_values": p["top_values"][:3]} for p in dt["parameters"]]})
        c.out["parameters"] = res
        return f"parameters extracted for {len(res)} top templates"

    def malformed(self, c: Ctx):
        d = c.q("select parse_status s, count(*) n from {R} where ts_us between ? and ? group by s", [c.s0, c.s1])
        c.out["malformed"] = {"window": {r.s: int(r.n) for r in d.itertuples()}, "whole_dataset": _parser_stats()["status_counts"]}
        bad = sum(v for k, v in c.out["malformed"]["window"].items() if k != "standard")
        return f"{bad} non-standard records in the window"

    def statistics(self, c: Ctx):
        g = lambda col: {str(r.k): int(r.n) for r in c.q(f"select {col} k, count(*) n from {{R}} where ts_us between ? and ? group by k order by n desc, k limit 10", [c.s0, c.s1]).itertuples()}
        c.out["statistics"] = {"by_level": g("level"), "by_component": g("component"), "by_alert_category": g("coalesce(alert_category, 'normal')"),
                               "top_midplanes": g("coalesce(midplane, 'NO-LOCATION')"),
                               "top_alert_midplanes": {str(r.k): int(r.n) for r in c.q("select midplane k, count(*) n from {R} where ts_us between ? and ? "
                                                       "and is_alert and midplane is not null group by k order by n desc, k limit 10", [c.s0, c.s1]).itertuples()}}
        return f"levels {list(c.out['statistics']['by_level'])[:3]}, categories {list(c.out['statistics']['by_alert_category'])[:3]}"

    def quality(self, c: Ctx):
        d = c.q("""select count(*) n, sum((node is null)::int) null_node, sum((component is null)::int) null_component,
                          sum((level is null)::int) null_level, avg(parse_confidence) mean_conf, min(parse_confidence) min_conf
                   from {R} where ts_us between ? and ?""", [c.s0, c.s1]).iloc[0]
        ps = _parser_stats()
        c.out["data_quality"] = {"records": int(d.n), "null_node": int(d.null_node or 0), "null_component": int(d.null_component or 0),
                                 "null_level": int(d.null_level or 0), "mean_parse_confidence": round(float(d.mean_conf or 0), 4),
                                 "min_parse_confidence": float(d.min_conf or 0), "timestamp_inconsistent_whole_dataset": ps.get("timestamp_inconsistent"),
                                 "decode_errors_whole_dataset": ps.get("decode_errors"),
                                 "verdict": "GOOD" if (d.mean_conf or 0) >= 0.99 and c.out["reparse_agreement"] >= 0.99 else "CHECK"}
        return f"data quality {c.out['data_quality']['verdict']} · mean parse confidence {c.out['data_quality']['mean_parse_confidence']}"

    def summary(self, o):
        return (f"Dataset {'VALID' if o['dataset_valid'] else 'INVALID'} · {o['records_in_window']:,} records in window · "
                f"re-parse agreement {o['reparse_agreement']:.2%} · quality {o['data_quality']['verdict']}")


# ====================================================================== Agent 2
class AnomalyDetectionAgent(Agent):
    key, name = "anomaly_detection", "Anomaly Detection Agent"
    depends_on = ("log_intelligence",)
    DETS = [("robust_z", "severe"), ("ewma", "severe"), ("cusum", "severe"), ("isolation_forest", None), ("pca_spe", None)]
    tasks = [
        ("Generate features", "engine.features.load(5) — causal 5-min features", "features"),
        ("Establish baselines", "trailing-24 h robust baselines (features *_baseline / *_scale)", "baselines"),
        ("Detect abnormal behaviour", "engine.anomaly.run × 5 detectors", "detect"),
        ("Identify alert bursts", "alerts_z ≥ 4 segments (engine.anomaly._segments)", "bursts"),
        ("Detect new event patterns", "templates first seen in window / unseen in 24 h", "new_patterns"),
        ("Calculate anomaly scores", "max detector score vs its threshold", "scores"),
        ("Produce evidence", "store.records at the peak bucket", "evidence"),
    ]

    def features(self, c: Ctx):
        df = ENG_F.load(5)
        w = df[(df.start_us >= c.s0) & (df.start_us <= c.s1)].copy()
        c.scratch["w"] = w
        cols = ["events", "severe", "alerts", "nodes", "templates", "new_templates", "template_entropy"]
        c.out["features"] = {"resolution_min": 5, "buckets": len(w), "causal": True,
                             "totals": {k: float(w[k].sum()) for k in cols if k != "template_entropy"},
                             "series": [{"t": iso(int(r.start_us)), **{k: round(float(getattr(r, k)), 3) for k in ("alerts", "alerts_z", "severe", "severe_z")}}
                                        for r in w.itertuples()]}
        return f"{len(w)} five-minute buckets × {len(df.columns)} causal features"

    def baselines(self, c: Ctx):
        w = c.scratch["w"]
        pre = w[w.start_us < c.onset]
        row = pre.iloc[-1] if len(pre) else w.iloc[0]
        c.out["baselines"] = {m: {"median_24h": round(float(row[f"{m}_baseline"]), 3), "robust_scale": round(float(row[f"{m}_scale"]), 3)}
                              for m in ("events", "severe", "alerts", "nodes", "templates")}
        c.out["baselines"]["at"] = iso(int(row.start_us))
        return f"baselines at {c.out['baselines']['at']}: alerts median {c.out['baselines']['alerts']['median_24h']}"

    def detect(self, c: Ctx):
        det = []
        for name, metric in self.DETS:
            r = ENG_A.run(c.store, 5, name, metric or "severe", None, c.s0, c.s1)
            for a in r["anomalies"]:
                det.append({k: a[k] for k in ("anomaly_id", "algorithm", "metric", "start", "end", "peak", "severity", "score", "score_threshold",
                                              "baseline", "observed", "threshold", "records", "explanation")})
        c.out["detections"] = sorted(det, key=lambda a: a["start"])
        return f"{len(det)} anomalies from {len({d['algorithm'] for d in det})} of 5 detectors in the window"

    def bursts(self, c: Ctx):
        w = c.scratch["w"].reset_index(drop=True)
        flag = (w.alerts_z.to_numpy() >= 4)
        c.out["bursts"] = [{"start": iso(int(w.start_us[a])), "end": iso(int(w.start_us[b]) + 5 * MIN_US), "alerts": int(w.alerts[a:b + 1].sum()),
                            "peak_z": round(float(w.alerts_z[a:b + 1].max()), 2)} for a, b in _segments(flag, 0)]
        return f"{len(c.out['bursts'])} alert bursts (alerts robust z ≥ 4)"

    def new_patterns(self, c: Ctx):
        d = c.q("""with w as (select template_id t, min(ts_us) f, count(*) n from {R} where ts_us between ? and ? group by t),
                        b as (select distinct template_id t from {R} where ts_us >= ? and ts_us < ?)
                   select w.t, w.f, w.n from w left join b on w.t = b.t where b.t is null order by w.f, w.t""", [c.s0, c.s1, c.s0 - 1440 * MIN_US, c.s0])
        tbl = {x["template_id"]: x for x in ENG_T.table(c.store)}
        c.out["new_patterns"] = [{"event_id": f"E{int(r.t) + 1}", "template": c.store.tpl(int(r.t))["template"], "first_in_window": iso(int(r.f)),
                                  "records": int(r.n), "novelty_overall": tbl.get(int(r.t), {}).get("novelty"),
                                  "first_seen_ever": tbl.get(int(r.t), {}).get("first_seen")} for r in d.itertuples()]
        return f"{len(d)} templates not seen in the 24 h before the window"

    def scores(self, c: Ctx):
        s = {}
        for d in c.out["detections"]:
            k = d["algorithm"]
            if k not in s or d["score"] > s[k]["max_score"]:
                s[k] = {"max_score": d["score"], "score_threshold": d["score_threshold"], "severity": d["severity"], "at": d["peak"]}
        c.out["scores"] = s
        return ", ".join(f"{k} {v['max_score']:.2f}" for k, v in s.items()) or "no detector fired"

    def evidence(self, c: Ctx):
        w = c.scratch["w"]
        if not len(w):
            c.out["evidence"] = []
            return "no buckets"
        pk = int(w.start_us.iat[int(np.argmax(w.alerts_z.to_numpy()))])
        c.out["evidence"] = c.store.records("ts_us >= ? and ts_us < ? and is_alert", [pk, pk + 5 * MIN_US], 10, "ts_us, line_no")
        return f"{len(c.out['evidence'])} alert records from the peak bucket {iso(pk)}"

    def summary(self, o):
        return f"{len(o['detections'])} anomalies · {len(o['bursts'])} bursts · {len(o['new_patterns'])} new patterns"


# ====================================================================== Agent 3
class CorrelationRcaAgent(Agent):
    key, name = "correlation_rca", "Correlation and RCA Agent"
    depends_on = ("log_intelligence",)
    tasks = [
        ("Identify candidate root causes", "engine.rca.analyze", "candidates"),
        ("Correlate related events", "engine.correlation.ego (Part 6 stored correlations)", "correlate"),
        ("Analyse sequences", "engine.rca → abnormal-event sequence", "sequences"),
        ("Build graphs", "engine.rca._graph (NetworkX)", "graph"),
        ("Rank hypotheses", "engine.rca → ranked hypotheses", "rank"),
        ("Attach evidence", "engine.rca → supporting / contradicting records", "evidence"),
    ]

    def candidates(self, c: Ctx):
        r = ENG_RCA.cached(c.incident_id, 60)
        c.scratch["rca"] = r
        c.out["candidates"] = [{"id": h["id"], "event_id": h.get("event_id"), "hypothesis": h["hypothesis"]} for h in r["hypotheses"]]
        return f"{len(r['hypotheses'])} candidate root causes"

    def correlate(self, c: Ctx):
        r = c.scratch["rca"]
        focus = [s["event_id"] for s in r["sequence"][:3]] or [h["event_id"] for h in r["hypotheses"] if h.get("event_id")][:3]
        cor = []
        for e in focus:
            try:
                eg = ENG_K.ego(c.store, f"T:{e}", True)
            except (KeyError, ValueError):
                continue
            for x in eg["correlations"][:8]:
                cor.append({"focus": e, **{k: x[k] for k in ("correlation_id", "method", "source", "related", "score", "score_name", "relationship_type", "replicated")}})
        c.out["correlations"] = cor
        return f"{len(cor)} stored correlations for {len(focus)} focus events ({sum(x['replicated'] for x in cor)} replicated)"

    def sequences(self, c: Ctx):
        c.out["sequence"] = c.scratch["rca"]["sequence"]
        return f"{len(c.out['sequence'])} abnormal events in time order"

    def graph(self, c: Ctx):
        g = c.scratch["rca"]["graph"]
        c.out["graph"] = g
        return f"evidence graph: {len(g['nodes'])} nodes, {len(g['edges'])} edges"

    def rank(self, c: Ctx):
        keep = ("id", "hypothesis", "label", "event_id", "component", "ranking_score", "confidence", "temporal_relationship", "affected_nodes",
                "affected_components", "related_event_ids", "supporting_evidence", "contradicting_evidence", "explanation",
                "recommended_investigation", "uncertainty")
        c.out["ranked_hypotheses"] = [{k: h.get(k) for k in keep} for h in c.scratch["rca"]["hypotheses"]]
        top = c.out["ranked_hypotheses"][0] if c.out["ranked_hypotheses"] else None
        return f"top: {top['id']} {top['hypothesis'][:60]}" if top else "no hypotheses"

    def evidence(self, c: Ctx):
        r = c.scratch["rca"]
        c.out["evidence"] = {"earliest_abnormal_event": r["earliest_abnormal_event"], "alert_frequency": {k: v for k, v in r["alert_frequency"].items() if k != "series"},
                             "records_by_hypothesis": {h["id"]: {"supporting": h["supporting_records"][:5], "contradicting": h["contradicting_records"][:5]}
                                                       for h in r["hypotheses"]}, "uncertainty": r["uncertainty"]}
        n = sum(len(v["supporting"]) + len(v["contradicting"]) for v in c.out["evidence"]["records_by_hypothesis"].values())
        return f"{n} original BGL records attached across hypotheses"

    def summary(self, o):
        t = o["ranked_hypotheses"][0] if o["ranked_hypotheses"] else None
        return f"{len(o['ranked_hypotheses'])} hypotheses · top {t['id']} (score {t['ranking_score']})" if t else "no hypotheses"


# ====================================================================== Agent 4
class PredictiveFailureAgent(Agent):
    key, name = "predictive_failure", "Predictive Failure Agent"
    depends_on = ("log_intelligence",)
    tasks = [
        ("Forecast future alert activity", "engine.predict.predict × horizons 5/15/30/60", "forecast"),
        ("Calculate future alert probability", "calibrated probabilities from the forecasts", "probability"),
        ("Predict alert counts", "expected counts + conformal intervals", "counts"),
        ("Estimate risk progression", "engine.risk.timeline + engine.risk.explain", "risk"),
        ("Calculate uncertainty", "Wilson / split-conformal intervals", "uncertainty"),
        ("Explain model outputs", "skill statement + contributing features", "explain"),
    ]

    def forecast(self, c: Ctx):
        fs = [ENG_P.predict(c.store, c.t_us, h) for h in HORIZONS]
        c.scratch["fs"] = fs
        c.out["issue_time"] = iso(c.t_us)
        keep = ("prediction_id", "horizon_min", "status", "probability", "expected_count", "count_interval_80", "count_interval_95", "confidence",
                "risk_category", "base_rate", "skill", "observed_outcome", "model_version")
        c.out["forecasts"] = [{k: f.get(k) for k in keep} for f in fs]
        ok = [f for f in fs if f.get("status") != "unavailable"]
        return f"{len(ok)} of {len(fs)} horizons available at {iso(c.t_us)}"

    def probability(self, c: Ctx):
        c.out["probabilities"] = {f"{f['horizon_min']}m": f.get("probability") for f in c.scratch["fs"]}
        return ", ".join(f"{k}: {v:.1%}" if v is not None else f"{k}: unavailable" for k, v in c.out["probabilities"].items())

    def counts(self, c: Ctx):
        c.out["expected_counts"] = {f"{f['horizon_min']}m": {"expected": f.get("expected_count"), "interval_80": f.get("count_interval_80"),
                                                             "interval_95": f.get("count_interval_95")} for f in c.scratch["fs"]}
        return ", ".join(f"{k}: {v['expected']}" for k, v in c.out["expected_counts"].items())

    def risk(self, c: Ctx):
        tl = ENG_R.timeline(c.t_us - 6 * 60 * MIN_US, c.t_us + 5 * MIN_US)
        ex = ENG_R.explain(c.store, c.t_us)
        pts = tl["points"]
        c.out["risk_progression"] = {
            "now": None if ex.get("status") == "unavailable" else ex["operational_risk"],
            "last_6h": {"max_risk": max((p["risk"] for p in pts), default=None), "points": len(pts),
                        "bands": dict(Counter(p["band"] for p in pts)), "transitions": tl["transitions"][-10:]},
            "change": None if ex.get("status") == "unavailable" else ex.get("change"),
            "top_contributions": [] if ex.get("status") == "unavailable" else ex["contributions"][:5],
            "note": "Part 5 risk = calibrated probability of MAJOR-incident activity in the next 60 min; it behaves as a nowcast on BGL.",
        }
        now = c.out["risk_progression"]["now"]
        return f"risk now {now['band']} ({now['probability']:.1%}); {len(tl['transitions'])} band changes in the last 6 h" if now else "risk unavailable"

    def uncertainty(self, c: Ctx):
        c.out["uncertainty"] = {f"{f['horizon_min']}m": f.get("uncertainty_interval") for f in c.scratch["fs"]}
        return "Wilson intervals for probabilities, split-conformal intervals for counts"

    def explain(self, c: Ctx):
        c.out["explanation"] = {f"{f['horizon_min']}m": {"skill": f.get("skill"), "confidence_basis": f.get("confidence_basis"),
                                                         "contributing_features": (f.get("contributing_features") or [])[:5],
                                                         "limitations": f.get("limitations")} for f in c.scratch["fs"]}
        sk = c.scratch["fs"][-1].get("skill")
        txt = sk.get("statement", str(sk)) if isinstance(sk, dict) else (sk or "no skill information")
        return str(txt)[:160]

    def summary(self, o):
        p = o["probabilities"].get("60m")
        return f"P(alert in 60 min) = {p:.1%}" if p is not None else "prediction unavailable"


# ====================================================================== Agent 5
class AdvisorAgent(Agent):
    key, name = "advisor", "Advisor and Remediation Agent"
    depends_on = ("log_intelligence", "anomaly_detection", "correlation_rca", "predictive_failure")
    tasks = [
        ("Explain the analysis", "deterministic templates over the shared state", "explain"),
        ("Summarise incident", "deterministic summary", "summarise"),
        ("Explain root cause hypotheses", "engine.rca hypotheses (from shared state)", "hypotheses"),
        ("Generate recommendations", "engine.recommend.generate", "recommend"),
        ("Answer engineer questions", "agents.advisor_answers (deterministic Q&A over state)", "answers"),
        ("Prepare incident report", "markdown report builder", "report"),
    ]

    def explain(self, c: Ctx):
        u = c.upstream
        L, A, R, P = (u.get(k) for k in ("log_intelligence", "anomaly_detection", "correlation_rca", "predictive_failure"))
        ex = []
        if L:
            ex.append(f"Data: {L['records_in_window']:,} BGL records in the analysis window; dataset {'verified' if L['dataset_valid'] else 'NOT verified'} "
                      f"(SHA-256 {'matches' if L['sha256_verified'] else 'mismatch'}); re-parse agreement {L['reparse_agreement']:.2%}.")
        if A:
            ex.append(f"Detection: {len(A['detections'])} anomalies from {len(A['scores'])} detectors, {len(A['bursts'])} alert bursts, "
                      f"{len(A['new_patterns'])} templates unseen in the previous 24 h.")
        if R and R["ranked_hypotheses"]:
            h = R["ranked_hypotheses"][0]
            ex.append(f"Root cause: top HYPOTHESIS {h['id']} — {h['hypothesis']} (ranking score {h['ranking_score']}, confidence {h['confidence']}). Not a proven cause.")
        if P:
            p60 = P["probabilities"].get("60m")
            ex.append(f"Prediction at {P['issue_time']}: P(≥1 alert in 60 min) = {p60:.1%}." if p60 is not None else "Prediction unavailable at this time.")
        missing = [k for k in ("log_intelligence", "anomaly_detection", "correlation_rca", "predictive_failure") if not u.get(k)]
        if missing:
            ex.append(f"Not available (agent failed or skipped): {', '.join(missing)} — conclusions above exclude them.")
        c.out["explanation"] = ex
        return f"{len(ex)} explanation statements"

    def summarise(self, c: Ctx):
        i = c.inc
        cats = json.loads(i.categories) if isinstance(i.categories, str) else dict(i.categories)
        c.out["summary"] = (f"{c.incident_id}: {'MAJOR' if i.major else 'minor'} incident starting {iso(c.onset)}, lasting "
                            f"{round((c.end - c.onset) / MIN_US, 1)} min, {int(i.n_records):,} alert records on {int(i.n_midplanes)} midplanes; "
                            f"categories {', '.join(f'{k} ({v})' for k, v in sorted(cats.items(), key=lambda x: -x[1])[:4])}.")
        return c.out["summary"][:140]

    def hypotheses(self, c: Ctx):
        R = c.upstream.get("correlation_rca")
        c.out["hypothesis_explanations"] = [] if not R else [
            {"id": h["id"], "label": h["label"], "plain_language": f"{h['hypothesis']}. {h['explanation']}",
             "for": h["supporting_evidence"][:3], "against": h["contradicting_evidence"][:3], "uncertainty": h["uncertainty"]}
            for h in R["ranked_hypotheses"][:3]]
        return f"{len(c.out['hypothesis_explanations'])} hypotheses explained"

    def answers(self, c: Ctx):
        from .advisor_answers import STANDARD_QUESTIONS, answer
        c.out["standard_answers"] = [answer(q, c.upstream, c.incident_id, c.out) for q in STANDARD_QUESTIONS]
        return f"{len(c.out['standard_answers'])} standard engineer questions answered from evidence"

    def recommend(self, c: Ctx):
        g = ENG_REC.generate(c.store, c.incident_id)
        c.out["recommendations"] = [{k: r[k] for k in ("rec_id", "priority", "title", "action", "reason", "confidence", "risk_of_action",
                                                       "required_approval", "execution_status", "rollback", "supporting_evidence", "expected_impact")}
                                    for r in g["recommendations"]]
        c.out["suppressed"] = g["suppressed"]
        return f"{len(g['recommendations'])} recommendations ({sum(r['priority'] == 'P1' for r in g['recommendations'])} P1), {len(g['suppressed'])} suppressed"

    def report(self, c: Ctx):
        o, u = c.out, c.upstream
        L = ["# Incident intelligence report — " + c.incident_id, "", "_Generated deterministically by LogPulse agents from REAL BGL data. "
             "No LLM was used. Root causes are hypotheses, not proven causes._", "", "## Summary", o["summary"], "", "## Analysis"]
        L += [f"- {x}" for x in o["explanation"]]
        L += ["", "## Root cause hypotheses (ranked, unverified)"]
        L += [f"- **{h['id']}** — {h['plain_language']}  \n  Uncertainty: {h['uncertainty']}" for h in o["hypothesis_explanations"]] or ["- none"]
        P = u.get("predictive_failure")
        if P:
            L += ["", "## Prediction at " + P["issue_time"]]
            L += [f"- {k}: P = {'unavailable' if v is None else f'{v:.1%}'}" for k, v in P["probabilities"].items()]
        L += ["", "## Recommendations (approval required; execution is SIMULATED)"]
        L += [f"- [{r['priority']}] {r['action']} — _{r['reason']}_ (confidence {r['confidence']}, approval: {r['required_approval']})" for r in o["recommendations"]]
        L += ["", "## Evidence", "Every figure above links to original BGL lines in the LogPulse UI (RCA and Agents pages)."]
        o["report_markdown"] = "\n".join(L)
        return f"report: {len(L)} lines"

    def summary(self, o):
        return f"{len(o['recommendations'])} recommendations · report ready"


AGENTS: dict[str, Agent] = {a.key: a for a in (LogIntelligenceAgent(), AnomalyDetectionAgent(), CorrelationRcaAgent(), PredictiveFailureAgent(), AdvisorAgent())}


def _same(a, b) -> bool:
    if a is None or (isinstance(a, float) and np.isnan(a)):
        return b is None or (isinstance(b, float) and np.isnan(b))
    if b is None or (isinstance(b, float) and np.isnan(b)):
        return False
    if isinstance(a, bool) or isinstance(b, (bool, np.bool_)):
        return bool(a) == bool(b)
    if isinstance(a, (int, np.integer)) and isinstance(b, (int, np.integer, float)):
        return int(a) == int(b)
    return str(a) == str(b)


def _parser_stats() -> dict:
    from ..config import PROCESSED_DIR
    return json.loads((PROCESSED_DIR / "parser_stats.json").read_text(encoding="utf-8"))
