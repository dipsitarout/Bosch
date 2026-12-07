"""Incident Investigation Agent.

A deterministic tool-using agent: it executes a fixed investigation plan in which every
step calls a data tool (evidence retrieval, risk history, precursor graph, cascade rules,
spatial history, case-based similarity), records what it looked at and what it found,
and then scores root-cause hypotheses from the gathered evidence. Every claim in the
final report links back to a step and, where possible, to raw log line numbers.

No generative model is involved, so the output is reproducible and auditable.
"""
from __future__ import annotations

import json
import re
import time
from collections import Counter, defaultdict

import numpy as np

from ..analytics.windows import W_US
from ..config import CONFIG
from ..store import Store, iso
from .knowledge import SUBSYSTEMS, URGENCY_RANK, lookup

FAMILY_PATTERNS = [
    ("memory", r"ddr|ecc|\bCE sym|cache|parity|tlb|storage interrupt|memory|dram"),
    ("cpu", r"machine check|floating|alignment|i-fetch|exception syndrome|instruction address"),
    ("storage", r"lustre|mount|nfs|file ?system|chdir|input/output error"),
    ("io", r"ciod|idoproxy|socket|ciostream|login|program image|node map"),
    ("network", r"torus|tree|link ?card|linkcard|receiver|packet|ethernet|ido chip"),
    ("power", r"power|temperature|fan|voltage|bulk"),
    ("control", r"bglmaster|mmcs|systemcontroller|ciodb|idoproxydb|serviceaction|service action|console"),
    ("kernel", r"rts|kernel|panic|core|terminated"),
]


def template_family(text: str) -> str | None:
    t = text.lower()
    for fam, pat in FAMILY_PATTERNS:
        if re.search(pat, t):
            return fam
    return None


class Investigation:
    def __init__(self, store: Store, incident_id: str):
        self.s = store
        self.id = incident_id
        self.steps: list[dict] = []
        self.scores: dict[str, float] = defaultdict(float)
        self.support: dict[str, list[str]] = defaultdict(list)

    def _step(self, name: str, tool: str, inputs: dict, fn):
        t = time.perf_counter()
        try:
            out, finding = fn()
            status = "ok"
        except Exception as e:  # keep investigating; record the failure
            out, finding, status = None, f"Step failed: {type(e).__name__}: {e}", "error"
        self.steps.append({"step": len(self.steps) + 1, "name": name, "tool": tool, "inputs": inputs,
                           "finding": finding, "status": status,
                           "duration_ms": round((time.perf_counter() - t) * 1000, 1)})
        return out

    def _vote(self, fam: str | None, w: float, why: str):
        if fam:
            self.scores[fam] += w
            self.support[fam].append(why)

    # ------------------------------------------------------------------
    def run(self) -> dict:
        s = self.s
        inc = s.incidents.loc[self.id]
        cats = json.loads(inc.categories)
        mps = json.loads(inc.midplanes)
        H = CONFIG.horizon_minutes * 60 * 1_000_000
        o = int(inc.onset_window)

        # 1 — scope
        def scope():
            dur = inc.duration_s / 60
            major = bool(inc.major)
            f = (f"{'MAJOR ' if major else ''}incident with {inc.n_records:,} alert records across "
                 f"{len(cats)} categor{'y' if len(cats) == 1 else 'ies'}, {inc.n_nodes} nodes and "
                 f"{inc.n_midplanes} midplanes over {dur:.1f} min. Dominant category {inc.category} "
                 f"({cats[inc.category]:,} records).")
            for c, n in cats.items():
                self._vote(lookup(c)["family"], 3.0 * n / inc.n_records, f"{n:,} {c} alert records")
            return {"major": major, "duration_min": dur}, f
        self._step("Scope the incident", "incident_store.get", {"incident_id": self.id}, scope)

        # 2 — evidence
        def evidence():
            ev = s.evidence(int(inc.start_us), int(inc.end_us), alerts_only=True, limit=400)
            first_by_cat = {}
            for r in ev:
                first_by_cat.setdefault(r["alert_category"], r)
            sample = list(first_by_cat.values())[:8]
            f = (f"Retrieved first alert line of each category; incident opens at line {inc.first_line:,} "
                 f"({iso(inc.start_us)}) and closes at line {inc.last_line:,}.")
            return sample, f
        sample = self._step("Retrieve raw evidence", "log_store.query",
                            {"from_line": int(inc.first_line), "to_line": int(inc.last_line), "alerts_only": True}, evidence)

        # 3 — pre-incident risk & anomaly
        def pre():
            lo = max(0, o - 24)
            d = s.windows.iloc[lo:o]
            r_max = float(d.risk.max()) if len(d) else 0.0
            alarm_w = d.index[d.alarm.values] if len(d) else []
            lead = (o - int(alarm_w[0])) * CONFIG.window_minutes if len(alarm_w) else None
            a_max = float(d.anom_pre.max()) if len(d) else 0.0
            oos = bool(s.windows.risk_oos.iloc[max(o - 1, 0)])
            parts = [f"Peak forecast risk in the 2 h before onset: {r_max:.2f}"
                     + ("" if oos else " (in-sample: discovery period)")]
            parts.append(f"an alarm was active {lead} min before onset" if lead else "no alarm was raised before onset")
            parts.append(f"peak precursor-anomaly score {a_max:.2f} ({'ANOMALOUS' if a_max >= 1 else 'within normal envelope'})")
            if a_max >= 1:
                pk = lo + int(np.argmax(d.anom_pre.values))
                for c in s.anomaly_models["precursor"].contributions(s.wd.T[pk], top=3):
                    t = s.tpl(c["template_id"])
                    self._vote(template_family(t["template"]), 0.6 * c["share"],
                               f"pre-onset anomaly driven by {t['event_id']} '{t['template'][:60]}'")
            return {"risk_max": r_max, "lead_min": lead, "anomaly_max": a_max, "out_of_sample": oos}, "; ".join(parts) + "."
        pre_out = self._step("Inspect pre-incident risk and behaviour", "forecaster.history",
                             {"window_range": [max(0, o - 24), o]}, pre)

        # 4 — precursors
        def precursors():
            pc = json.loads(inc.precursors)
            out = []
            for p in pc[:6]:
                t = s.tpl(p["template_id"])
                out.append(dict(p, template=t["template"]))
                self._vote(template_family(t["template"]), min(2.0, np.log10(p["lift"] + 1)),
                           f"precursor {p['event_id']} seen {int(p['count_before'])}x before onset (lift {p['lift']:.1f} toward {p['target']})")
            if not out:
                return [], "No statistically significant precursor template (q<0.01, mined on discovery period) was observed in the hour before onset."
            f = (f"{len(pc)} significant precursor template(s) present in the hour before onset; strongest: "
                 f"{out[0]['event_id']} '{out[0]['template'][:70]}' (lift {out[0]['lift']:.1f}, q={out[0]['q_value']:.1e}).")
            return out, f
        prec = self._step("Match significant precursors", "relation_graph.precursors",
                          {"lookback_min": CONFIG.horizon_minutes, "q_max": 0.01}, precursors)

        # 5 — cascades
        def cascades():
            val = {(r["source"], r["target"]): r for r in s.summary["relations"]["cascade_validation"]["per_rule"]}
            rules = s.cascades[(s.cascades.q_value < 0.05) & (s.cascades.source.isin(list(cats)))]
            exp = []
            for _, r in rules.iterrows():
                v = val.get((r.source, r.target), {})
                exp.append({"source": r.source, "target": r.target, "discovery_lift": float(r.lift),
                            "median_lag_min": float(r.median_lag_min), "same_midplane_share": float(r.same_midplane_share),
                            "validated_precision": v.get("precision"), "validated_lift": v.get("lift"),
                            "fired_in_evaluation": v.get("fired")})
            nxt = s.incidents[(s.incidents.start_us > inc.end_us) & (s.incidents.start_us <= inc.end_us + H)]
            follow = [{"id": i, "category": r.category, "gap_min": (r.start_us - inc.end_us) / 60e6} for i, r in nxt.iterrows()]
            if not exp:
                f = "No validated cascade rule starts from this incident's categories."
            else:
                best = max(exp, key=lambda e: (e["validated_precision"] or 0))
                f = (f"{len(exp)} cascade rule(s) apply; most reliable: {best['source']} → {best['target']} "
                     f"(out-of-sample precision {(best['validated_precision'] or 0):.0%}, median lag {best['median_lag_min']:.1f} min).")
            if follow:
                f += f" Within {CONFIG.horizon_minutes} min after it ended, {len(follow)} further incident(s) started."
            return {"expected": exp, "observed_followups": follow}, f
        casc = self._step("Project cascades", "relation_graph.cascades", {"source_categories": list(cats)}, cascades)

        # 6 — spatial
        def spatial():
            tot = sum(mps.values()) or 1
            top = sorted(mps.items(), key=lambda kv: -kv[1])[:5]
            share = top[0][1] / tot if top else 0
            mpt = s.midplanes.set_index("midplane")
            hist = [{"midplane": m, "alerts_in_incident": n,
                     "lifetime_incidents": int(mpt.incidents.get(m, 0)),
                     "lifetime_nonalert_errors": int(mpt.nonalert_errors.get(m, 0))} for m, n in top]
            racks = sorted({m.split("-")[0] for m in mps})
            if inc.n_midplanes <= 2 and share > 0.6:
                pattern = "LOCALISED"
                self._vote("memory", 0.8, f"failure confined to {top[0][0]} (hardware-like spatial signature)")
                self._vote("cpu", 0.5, f"failure confined to {top[0][0]}")
            elif inc.n_midplanes >= CONFIG.major_min_midplanes:
                pattern = "SYSTEM-WIDE"
                for fam in ("storage", "io", "control"):
                    self._vote(fam, 0.7, f"simultaneous failure across {inc.n_midplanes} midplanes (shared-service signature)")
            else:
                pattern = "CLUSTERED"
            f = (f"{pattern}: {inc.n_midplanes} midplane(s) in {len(racks)} rack(s); top midplane "
                 f"{top[0][0] if top else 'n/a'} holds {share:.0%} of located alerts.")
            hot = [h for h in hist if h["lifetime_incidents"] >= 10]
            if hot:
                f += f" Recurring hotspot(s): {', '.join(h['midplane'] + ' (' + str(h['lifetime_incidents']) + ' incidents)' for h in hot[:3])}."
            return {"pattern": pattern, "top_midplanes": hist, "racks": racks}, f
        spat = self._step("Analyse spatial footprint", "topology.midplane_history", {"midplanes": list(mps)[:12]}, spatial)

        # 7 — similar
        def similar():
            sims = json.loads(inc.similar)
            out = []
            for d in sims:
                r = s.incidents.loc[d["id"]]
                out.append({"id": d["id"], "similarity": d["similarity"], "start": iso(r.start_us), "category": r.category,
                            "major": bool(r.major), "n_records": int(r.n_records), "duration_min": r.duration_s / 60,
                            "earlier": bool(r.start_us < inc.start_us)})
            prior = [x for x in out if x["earlier"]]
            if not out:
                return [], "No comparable incidents."
            f = (f"Closest historical case {out[0]['id']} (cosine {out[0]['similarity']:.2f}, {out[0]['category']}). "
                 f"{len(prior)} of top {len(out)} similar cases occurred earlier — "
                 f"{'a recurring pattern' if len(prior) >= 3 else 'limited precedent'}.")
            return out, f
        sim = self._step("Retrieve similar historical incidents", "case_base.cosine_search", {"k": 6}, similar)

        # 8 — hypotheses
        def hypotheses():
            tot = sum(self.scores.values()) or 1
            ranked = sorted(self.scores.items(), key=lambda kv: -kv[1])[:3]
            hyps = [{"family": fam, "subsystem": SUBSYSTEMS[fam], "confidence": round(v / tot, 3),
                     "evidence": self.support[fam][:5]} for fam, v in ranked]
            f = "; ".join(f"{h['subsystem']} ({h['confidence']:.0%})" for h in hyps)
            return hyps, "Ranked root-cause hypotheses: " + f + "."
        hyps = self._step("Score root-cause hypotheses", "reasoner.evidence_vote", {"families": len(self.scores)}, hypotheses) or []

        # 9 — recommendations
        def recommend():
            kb = lookup(inc.category)
            recs = []
            seen = set()
            fams = [h["family"] for h in hyps] or [kb["family"]]
            from .knowledge import _FAMILY_ACTIONS
            for fam in fams[:2]:
                for a in _FAMILY_ACTIONS[fam]:
                    if a not in seen:
                        seen.add(a)
                        recs.append({"action": a, "basis": f"knowledge base · {SUBSYSTEMS[fam]}", "priority": "P1" if fam == fams[0] else "P2"})
            if spat and spat["pattern"] == "LOCALISED" and spat["top_midplanes"]:
                m = spat["top_midplanes"][0]["midplane"]
                recs.insert(0, {"action": f"Drain midplane {m} from scheduling and run hardware diagnostics before re-admission.",
                                "basis": "spatial analysis (localised failure)", "priority": "P1"})
            if casc and casc["expected"]:
                for e in sorted(casc["expected"], key=lambda e: -(e["validated_precision"] or 0))[:2]:
                    if (e["validated_precision"] or 0) >= 0.2:
                        recs.insert(0, {"action": f"Expect {e['target']} within ~{max(1, round(e['median_lag_min']))} min "
                                                  f"(validated precision {e['validated_precision']:.0%}); pre-emptively hold new job starts on affected midplanes.",
                                        "basis": "validated cascade rule", "priority": "P1"})
            if prec:
                recs.append({"action": f"Add a watch rule on precursor {prec[0]['event_id']} ('{prec[0]['template'][:50]}…') to raise early warning next time.",
                             "basis": "precursor mining", "priority": "P2"})
            urg = max((lookup(c)["urgency"] for c in cats), key=lambda u: URGENCY_RANK[u])
            return {"urgency": urg, "actions": recs[:8], "knowledge_base": kb}, f"{len(recs[:8])} actions, urgency {urg.upper()}."
        recs = self._step("Recommend preventive actions", "knowledge_base.lookup", {"category": inc.category}, recommend)

        return {
            "incident_id": self.id, "data_origin": "REAL",
            "agent": "LogPulse Investigation Agent v1 (deterministic, evidence-scored)",
            "steps": self.steps, "hypotheses": hyps, "recommendations": recs,
            "evidence_sample": sample or [], "precursors": prec or [], "cascades": casc,
            "spatial": spat, "similar": sim or [], "pre_incident": pre_out,
            "report_markdown": self._markdown(inc, hyps, recs, prec, spat, pre_out),
        }

    def _markdown(self, inc, hyps, recs, prec, spat, pre) -> str:
        L = [f"# Incident report {self.id}", "",
             f"*Data origin: REAL (BGL). Generated by LogPulse Investigation Agent.*", "",
             f"- **Window:** {iso(inc.start_us)} → {iso(inc.end_us)} ({inc.duration_s / 60:.1f} min)",
             f"- **Scale:** {inc.n_records:,} alert records, {inc.n_nodes} nodes, {inc.n_midplanes} midplanes"
             f"{' — MAJOR' if inc.major else ''}",
             f"- **Categories:** {', '.join(f'{k} ({v})' for k, v in json.loads(inc.categories).items())}",
             f"- **Evidence lines:** {inc.first_line:,} – {inc.last_line:,}", "", "## Investigation trace"]
        for st in self.steps:
            L.append(f"{st['step']}. **{st['name']}** (`{st['tool']}`): {st['finding']}")
        L += ["", "## Root-cause hypotheses"]
        for h in hyps:
            L.append(f"- **{h['subsystem']}** — confidence {h['confidence']:.0%}")
            for e in h["evidence"][:3]:
                L.append(f"  - {e}")
        if recs:
            L += ["", f"## Recommended actions (urgency {recs['urgency'].upper()})"]
            for a in recs["actions"]:
                L.append(f"- [{a['priority']}] {a['action']} _(basis: {a['basis']})_")
        return "\n".join(L)


def investigate(store: Store, incident_id: str) -> dict:
    return Investigation(store, incident_id).run()
