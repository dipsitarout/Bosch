"""PART 8 — Actionable recommendation engine (REAL BGL evidence; SIMULATED execution only).

Recommendations are generated from the Part 7 RCA result of an incident and the Part 5 risk explanation at its onset.
Each entry of the REMEDIATION CATALOGUE has a trigger that must be met by actually detected patterns; if the trigger
is not met the recommendation is not produced (or is listed as SUPPRESSED with the reason, e.g. resource-pressure
checks, because BGL contains no resource measurements).

Priority rule (documented, deterministic):
  P1  incident is major AND (KB urgency critical/high OR risk band at onset CRITICAL)
  P2  incident is major OR KB urgency high/critical OR risk band HIGH/CRITICAL
  P3  otherwise
  P4  review-type actions that rest only on weak / indirect evidence
Confidence rule: HIGH = trigger evidence recurring in ≥ 10 earlier incidents or replicated Part 6 evidence;
  MEDIUM = trigger met with direct evidence in this incident; LOW = indirect evidence only (timing, or no data in BGL).

Workflow statuses: Suggested → Approved | Rejected;  Approved → Executed | Failed (via the simulated adapter);
  Failed → Suggested (re-open). Rejected and Executed are final. Every transition is written to an audit log.

NO REAL INFRASTRUCTURE OPERATION IS EVER PERFORMED. The remediation adapter is SIMULATED: it runs read-only
pre-condition checks against the BGL records and returns a SIMULATED result.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone

from ..agent import knowledge as KB
from ..config import DATA_DIR
from ..store import iso
from . import ENGINE_VERSION
from . import rca as RCA
from . import risk as RISK

STATUSES = ["Suggested", "Approved", "Rejected", "Executed", "Failed"]
TRANSITIONS = {"Suggested": {"Approved", "Rejected"}, "Approved": {"Executed", "Failed"}, "Failed": {"Suggested"},
               "Rejected": set(), "Executed": set()}
SIM_LABEL = "SIMULATED — no real infrastructure operation was performed"
WF_DIR = DATA_DIR / "workflow"
WF_PATH = WF_DIR / "recommendations.json"
_LOCK = threading.Lock()

CATALOGUE = [
    {"code": "INVESTIGATE_CATEGORY", "title": "Investigate a repeatedly appearing alert category",
     "trigger": "Alert category present in this incident AND in ≥ 3 earlier incidents",
     "risk_of_action": "None — read-only investigation", "required_approval": "On-call engineer",
     "rollback": "Not applicable (no change is made)."},
    {"code": "INSPECT_NODE", "title": "Inspect the affected node / midplane",
     "trigger": "Midplane with the most alert records in the incident (one per top-3 midplane)",
     "risk_of_action": "None — read-only inspection", "required_approval": "On-call engineer",
     "rollback": "Not applicable (no change is made)."},
    {"code": "EXAMINE_TEMPLATES", "title": "Examine recurring event templates",
     "trigger": "Abnormal template (Part 7 Poisson test) that also occurred in ≥ 3 earlier incidents",
     "risk_of_action": "None — read-only analysis", "required_approval": "On-call engineer",
     "rollback": "Not applicable (no change is made)."},
    {"code": "INVESTIGATE_BURST", "title": "Investigate an abnormal event burst",
     "trigger": "Alert rate in first 10 min ≥ 10× the 24 h baseline, or peak ≥ 50 alerts/min",
     "risk_of_action": "None — read-only investigation", "required_approval": "On-call engineer",
     "rollback": "Not applicable (no change is made)."},
    {"code": "VALIDATE_DEPENDENCY", "title": "Validate a suspected dependency issue",
     "trigger": "RCA hypothesis H0 (≥ 4 midplanes started alerting within 120 s)",
     "risk_of_action": "None — read-only validation against topology / dependency data outside BGL",
     "required_approval": "Incident commander", "rollback": "Not applicable (no change is made)."},
    {"code": "REVIEW_CHANGES", "title": "Review recent changes in the affected component",
     "trigger": "Top-ranked RCA hypothesis names a component",
     "risk_of_action": "None — read-only review", "required_approval": "On-call engineer",
     "rollback": "Not applicable (no change is made)."},
    {"code": "RESOURCE_PRESSURE", "title": "Examine resource pressure",
     "trigger": "Actual resource measurements (CPU, memory, disk, network utilisation) available",
     "risk_of_action": "None — read-only", "required_approval": "On-call engineer", "rollback": "Not applicable."},
    {"code": "DRAIN_NODE", "title": "Drain / isolate the affected node card from scheduling",
     "trigger": "Major incident whose KB family is memory or cpu, with alerts concentrated on ≤ 3 midplanes",
     "risk_of_action": "MEDIUM — reduces available capacity; running jobs on the card may need to be requeued",
     "required_approval": "Operations lead (change approval)",
     "rollback": "Return the node card to the scheduler pool once diagnostics pass."},
]
CAT = {c["code"]: c for c in CATALOGUE}


def catalogue() -> dict:
    return {"catalogue": CATALOGUE, "statuses": STATUSES, "transitions": {k: sorted(v) for k, v in TRANSITIONS.items()},
            "methodology": __doc__.strip(), "simulated_label": SIM_LABEL}


def _priority(major: bool, urgency: str, band: str | None, weak: bool = False) -> str:
    if weak:
        return "P4"
    hi = urgency in ("critical", "high")
    if major and (hi or band == "CRITICAL"):
        return "P1"
    if major or hi or band in ("HIGH", "CRITICAL"):
        return "P2"
    return "P3"


def _rec(incident_id, code, target, priority, action, reason, evidence, impact, confidence, ctx):
    c = CAT[code]
    return {"rec_id": f"REC-{incident_id}-{code}-{target}".replace(" ", "_"), "incident_id": incident_id, "catalogue_code": code,
            "title": c["title"], "priority": priority, "action": action, "reason": reason, "supporting_evidence": evidence,
            "expected_impact": impact, "confidence": confidence, "risk_of_action": c["risk_of_action"],
            "required_approval": c["required_approval"], "execution_status": "Suggested", "rollback": c["rollback"],
            "trigger": c["trigger"], "target": target, "context": ctx, "data_origin": "REAL", "engine_version": ENGINE_VERSION}


def generate(store, incident_id: str) -> dict:
    r = RCA.cached(incident_id, 60)
    inc = store.incidents.loc[incident_id]
    major = bool(inc.major)
    kb = KB.lookup(inc.category)
    rk = RISK.explain(store, int(inc.start_us))
    band = rk.get("operational_risk", {}).get("band") if rk.get("status") != "unavailable" else None
    ctx = {"incident_major": major, "category": inc.category, "kb_urgency": kb["urgency"], "kb_subsystem": kb["subsystem"],
           "risk_band_at_onset": band}
    pr = lambda weak=False: _priority(major, kb["urgency"], band, weak)
    out, suppressed = [], []
    prior = store.incidents[store.incidents.start_us < inc.start_us]
    cats = json.loads(inc.categories) if isinstance(inc.categories, str) else dict(inc.categories or {})
    for cat in sorted(cats, key=lambda c: -cats[c])[:5]:
        n_prev = int(prior.categories.astype(str).str.contains(f'"{cat}"', regex=False).sum())
        if n_prev < 3:
            suppressed.append({"code": "INVESTIGATE_CATEGORY", "target": cat, "reason": f"category seen in only {n_prev} earlier incidents (< 3)"})
            continue
        k = KB.lookup(cat)
        out.append(_rec(incident_id, "INVESTIGATE_CATEGORY", cat, _priority(major, k["urgency"], band),
                        f"Investigate alert category {cat} ({k['title']}, {k['subsystem']}). KB actions: " + " ".join(k["actions"][:2]),
                        f"{cat} occurs in this incident and in {n_prev} earlier incidents.",
                        [f"{n_prev} earlier incidents contain {cat}", f"KB urgency: {k['urgency']}"],
                        "Identify whether this category reflects a persistent fault on the same hardware.",
                        "HIGH" if n_prev >= 10 else "MEDIUM", ctx))
    for m in [x for x in r["related"]["affected_midplanes"]][:3]:
        n = store.query(f"select count(*) n, min(line_no) l from read_parquet('{store.records_path}') where is_alert and midplane = ? "
                        "and ts_us between ? and ?", [m, int(inc.start_us), int(inc.end_us)]).iloc[0]
        out.append(_rec(incident_id, "INSPECT_NODE", m, pr(), f"Inspect midplane {m}: review its hardware logs and the node cards that reported alerts.",
                        f"{int(n.n)} alert records on {m} during the incident.", [f"{int(n.n)} alert records; first at line {int(n.l)}"],
                        "Localise the fault to a node card / component on this midplane.", "MEDIUM", ctx))
    for t in [x for x in r["recurring_templates"] if x["recurring"]][:3]:
        out.append(_rec(incident_id, "EXAMINE_TEMPLATES", t["event_id"], pr(),
                        f"Examine recurring template {t['event_id']} '{t['template']}': compare its parameters across the {t['earlier_incidents']} earlier incidents.",
                        f"{t['event_id']} is abnormal in this window and occurred in {t['earlier_incidents']} earlier incidents ({t['earlier_major_incidents']} major).",
                        [f"Abnormal by Poisson test vs. preceding 24 h", f"{t['earlier_incidents']} earlier incidents"],
                        "Determine whether the same parameters (addresses, nodes) repeat — indicating one persistent fault.",
                        "HIGH" if t["earlier_incidents"] >= 10 else "MEDIUM", ctx))
    f = r["alert_frequency"]
    ch = f["change_first10_vs_baseline"]
    if (ch is not None and ch >= 10) or f["peak_per_min"] >= 50:
        out.append(_rec(incident_id, "INVESTIGATE_BURST", "burst", pr(),
                        f"Investigate the alert burst peaking at {f['peak_per_min']} alerts/min at {f['peak_time']}.",
                        f"First-10-min alert rate {f['first_10min_per_min']}/min vs. 24 h baseline {f['baseline_per_min_24h']}/min"
                        + (f" ({ch}×)." if ch is not None else " (no alerts in the baseline)."),
                        [f"peak {f['peak_per_min']}/min", f"baseline {f['baseline_per_min_24h']}/min"],
                        "Distinguish one fault reported many times from many independent faults.", "MEDIUM", ctx))
    else:
        suppressed.append({"code": "INVESTIGATE_BURST", "target": "burst", "reason": "no burst: < 10× baseline and peak < 50/min"})
    h0 = next((h for h in r["hypotheses"] if h["id"] == "H0"), None)
    if h0:
        out.append(_rec(incident_id, "VALIDATE_DEPENDENCY", "shared", pr(),
                        "Validate the suspected shared dependency (file system / I/O / service network) against topology and dependency data outside BGL.",
                        h0["hypothesis"], h0["supporting_evidence"][:3],
                        "Confirm or rule out a common cause behind the simultaneous multi-midplane onset.", "LOW", ctx))
    else:
        suppressed.append({"code": "VALIDATE_DEPENDENCY", "target": "shared", "reason": "no simultaneous multi-midplane onset (H0 not raised)"})
    top = next((h for h in r["hypotheses"] if h["id"] != "H0"), None)
    if top and top.get("component"):
        out.append(_rec(incident_id, "REVIEW_CHANGES", top["component"], pr(weak=True),
                        f"Review recent changes (firmware, configuration, maintenance) to component {top['component']} before {iso(int(inc.start_us))}.",
                        f"Top-ranked hypothesis {top['id']} ({top['event_id']}) involves {top['component']}. BGL holds no change records, so this review must use external change logs.",
                        [top["hypothesis"], f"ranking score {top['ranking_score']}"],
                        "Find a change that coincides with the onset; none can be confirmed from BGL alone.", "LOW", ctx))
    suppressed.append({"code": "RESOURCE_PRESSURE", "target": "-", "reason": "BGL contains no resource measurements (CPU/memory/disk/network utilisation); recommendation not produced"})
    aff = r["related"]["affected_midplanes"]
    if major and kb["family"] in ("memory", "cpu") and 0 < len(aff) <= 3:
        out.append(_rec(incident_id, "DRAIN_NODE", aff[0], pr(), f"Drain node cards on {', '.join(aff)} from scheduling and run diagnostics. " + kb["actions"][0],
                        f"Major {kb['family']} incident with alerts concentrated on {len(aff)} midplane(s).",
                        [f"{len(aff)} affected midplane(s)", f"KB family {kb['family']}"],
                        "Prevent new jobs from landing on suspected faulty hardware.", "MEDIUM", ctx))
    else:
        suppressed.append({"code": "DRAIN_NODE", "target": "-", "reason": "requires major memory/cpu incident on ≤ 3 midplanes"})
    order = {"P1": 0, "P2": 1, "P3": 2, "P4": 3}
    out.sort(key=lambda x: order[x["priority"]])
    with _LOCK:
        st = _load()
        for rec in out:
            if rec["rec_id"] in st["recs"]:
                rec["execution_status"] = st["recs"][rec["rec_id"]]["execution_status"]
                rec["result"] = st["recs"][rec["rec_id"]].get("result")
            st["recs"][rec["rec_id"]] = rec
        _save(st)
    return {"incident_id": incident_id, "recommendations": out, "suppressed": suppressed, "context": ctx,
            "label": "Recommendations are based on detected patterns; execution is SIMULATED only."}


def _load() -> dict:
    if WF_PATH.exists():
        return json.loads(WF_PATH.read_text(encoding="utf-8"))
    return {"recs": {}, "audit": []}


def _save(st: dict):
    WF_DIR.mkdir(parents=True, exist_ok=True)
    tmp = WF_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1, default=str), encoding="utf-8")
    tmp.replace(WF_PATH)


def listing(incident_id: str | None = None, status: str | None = None) -> dict:
    st = _load()
    recs = [r for r in st["recs"].values() if (not incident_id or r["incident_id"] == incident_id) and (not status or r["execution_status"] == status)]
    audit = [a for a in st["audit"] if not incident_id or a["incident_id"] == incident_id]
    counts = {s: sum(1 for r in st["recs"].values() if r["execution_status"] == s) for s in STATUSES}
    return {"recommendations": recs, "audit": audit[-200:], "counts": counts}


def transition(rec_id: str, to: str, actor: str = "operator", note: str = "", simulate_failure: bool = False) -> dict:
    with _LOCK:
        st = _load()
        if rec_id not in st["recs"]:
            raise KeyError(rec_id)
        rec = st["recs"][rec_id]
        frm = rec["execution_status"]
        if to == "Executed":
            if frm != "Approved":
                raise ValueError(f"cannot execute from {frm}: approval required first")
            res = _simulated_adapter(rec, simulate_failure)
            to = "Executed" if res["ok"] else "Failed"
            rec["result"] = res
        elif to not in TRANSITIONS.get(frm, set()):
            raise ValueError(f"transition {frm} → {to} not allowed")
        rec["execution_status"] = to
        st["audit"].append({"at": datetime.now(timezone.utc).isoformat(), "rec_id": rec_id, "incident_id": rec["incident_id"],
                            "from": frm, "to": to, "actor": actor, "note": note,
                            **({"simulated": True} if "result" in rec and to in ("Executed", "Failed") else {})})
        _save(st)
        return rec


def _simulated_adapter(rec: dict, simulate_failure: bool) -> dict:
    """SIMULATED remediation adapter. Runs read-only pre-condition checks against the BGL records; performs nothing."""
    from ..store import STORE
    steps, ok = [], True
    inc = STORE.incidents.loc[rec["incident_id"]] if rec["incident_id"] in STORE.incidents.index else None
    if inc is None:
        ok = False
        steps.append("pre-check: incident not found in the loaded dataset → FAIL")
    elif rec["catalogue_code"] in ("INSPECT_NODE", "DRAIN_NODE"):
        n = STORE.query(f"select count(*) n from read_parquet('{STORE.records_path}') where midplane = ? and ts_us between ? and ?",
                        [rec["target"], int(inc.start_us), int(inc.end_us)]).n.iat[0]
        steps.append(f"pre-check: target {rec['target']} has {int(n)} records in the incident window → {'OK' if n else 'FAIL'}")
        ok = ok and n > 0
    else:
        steps.append("pre-check: recommendation evidence still present in the dataset → OK")
    if simulate_failure:
        ok = False
        steps.append("simulated failure requested by the operator → FAIL")
    steps.append(f"SIMULATED: would perform '{rec['action'][:120]}' — nothing was executed")
    return {"ok": bool(ok), "label": SIM_LABEL, "adapter": "SimulatedRemediationAdapter", "steps": steps,
            "at": datetime.now(timezone.utc).isoformat()}
