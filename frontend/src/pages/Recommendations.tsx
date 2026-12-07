import { Fragment, useEffect, useState } from "react";
import { api, fmt } from "../api";
import { Card, Explain, Kpi, Loading, OriginBanner, tShort } from "../components/ui";

const ST_CLS: Record<string, string> = { Suggested: "idle", Approved: "warning", Rejected: "serious", Executed: "good", Failed: "critical" };
const ST_ICON: Record<string, string> = { Suggested: "•", Approved: "✓", Rejected: "✕", Executed: "■", Failed: "!" };
const Status = ({ s }: { s: string }) => <span className={`badge st-${ST_CLS[s] ?? "idle"}`}>{ST_ICON[s]} {s}</span>;

export default function Recommendations() {
  const [cat, setCat] = useState<any>(null);
  const [incs, setIncs] = useState<any[] | null>(null);
  const [inc, setInc] = useState("");
  const [gen, setGen] = useState<any>(null);
  const [wf, setWf] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [failNext, setFailNext] = useState(false);
  const [actor, setActor] = useState("operator");

  const refresh = (id = inc) => api(`/api/rec/list?incident_id=${id}`).then(setWf).catch((e) => setErr(e.message));
  useEffect(() => {
    api("/api/rec/catalogue").then(setCat).catch((e) => setErr(e.message));
    api("/api/rca/incidents?major_only=true").then((d) => { setIncs(d.incidents); setInc(d.incidents[d.incidents.length - 1]?.id ?? ""); }).catch((e) => setErr(e.message));
  }, []);
  useEffect(() => { if (inc) { setGen(null); refresh(inc); } }, [inc]);

  const generate = () => {
    setBusy(true); setErr(null);
    api(`/api/rec/generate?id=${inc}`, { method: "POST" }).then((d) => { setGen(d); refresh(); }).catch((e) => setErr(e.message)).finally(() => setBusy(false));
  };
  const move = (rec_id: string, to: string) => {
    setErr(null);
    api(`/api/rec/${encodeURIComponent(rec_id)}/transition`, { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ to, actor, note: "", simulate_failure: to === "Executed" && failNext }) })
      .then(() => refresh()).catch((e) => setErr(e.message));
  };

  if (!cat || !incs) return <Loading err={err} />;
  const recs: any[] = wf?.recommendations ?? [];
  const order: Record<string, number> = { P1: 0, P2: 1, P3: 2, P4: 3 };
  recs.sort((a, b) => order[a.priority] - order[b.priority]);
  return (
    <>
      <h1>Recommendations</h1>
      <p className="sub">Recommendations built from the patterns actually detected for an incident (Part 7 RCA, Part 5 risk at onset, Part 6 correlations, and the alert-category knowledge base). Each goes through an approval workflow before it can be run, and running it is simulated.</p>
      <OriginBanner origin="REAL" label="REAL evidence · SIMULATED execution" />
      <Explain><b>No real infrastructure operation is ever performed.</b> "Execute" calls a <b>SIMULATED remediation adapter</b>: it runs read-only pre-checks against the BGL records and reports what it <i>would</i> do. A recommendation is produced only when its trigger is met by detected evidence. Otherwise it is listed as suppressed, with the reason.</Explain>

      <Card title="Incident">
        <div className="controls">
          <select value={inc} onChange={(e) => setInc(e.target.value)} style={{ minWidth: 420 }}>
            {incs.map((i) => <option key={i.id} value={i.id}>{i.id} · {tShort(i.onset)} · {i.category} · {fmt(i.n_records)} rec · {i.n_midplanes} mp · {i.period}</option>)}
          </select>
          <button className="btn" onClick={generate} disabled={busy || !inc}>{busy ? "Generating…" : "Generate recommendations"}</button>
          <label>Acting as <input value={actor} onChange={(e) => setActor(e.target.value)} style={{ width: 130 }} /></label>
          <label><input type="checkbox" checked={failNext} onChange={(e) => setFailNext(e.target.checked)} /> make the next simulated execution fail (to test the Failed path)</label>
        </div>
        {gen && <p className="hint">Context: {gen.context.incident_major ? "major" : "minor"} incident · category {gen.context.category} ({gen.context.kb_subsystem}) · KB urgency {gen.context.kb_urgency} · risk band at onset {gen.context.risk_band_at_onset ?? "unavailable"}</p>}
      </Card>
      {err && <p className="err">{err}</p>}

      {wf && <div className="grid g5">{cat.statuses.map((s: string) => <Kpi key={s} l={s} v={fmt(recs.filter((r) => r.execution_status === s).length)} s="this incident" />)}</div>}

      <Card title={`Recommendations — ${inc}`} sub={recs.length ? "Click a row for all fields, supporting evidence and the simulated execution result." : "None stored yet: press Generate."}>
        {recs.length > 0 && <table>
          <thead><tr><th>ID</th><th>Priority</th><th>Action</th><th>Confidence</th><th>Risk of action</th><th>Approval</th><th>Status</th><th>Workflow</th></tr></thead>
          <tbody>{recs.map((r) => (
            <Fragment key={r.rec_id}>
              <tr className="clickable" onClick={() => setOpen(open === r.rec_id ? null : r.rec_id)}>
                <td className="mono" style={{ fontSize: 11 }}>{r.rec_id}</td><td><b>{r.priority}</b></td><td>{r.action.slice(0, 110)}{r.action.length > 110 ? "…" : ""}</td>
                <td>{r.confidence}</td><td>{r.risk_of_action}</td><td>{r.required_approval}</td><td><Status s={r.execution_status} /></td>
                <td onClick={(e) => e.stopPropagation()} style={{ whiteSpace: "nowrap" }}>
                  {cat.transitions[r.execution_status].filter((t: string) => t !== "Failed").map((t: string) => (
                    <button key={t} className="btn ghost" style={{ padding: "3px 8px", fontSize: 12, marginRight: 4 }} onClick={() => move(r.rec_id, t)}>
                      {t === "Executed" ? "Execute (SIMULATED)" : t === "Suggested" ? "Re-open" : t === "Approved" ? "Approve" : "Reject"}</button>))}
                </td>
              </tr>
              {open === r.rec_id && <tr><td colSpan={8}><Detail r={r} /></td></tr>}
            </Fragment>))}</tbody>
        </table>}
      </Card>

      {gen && <Card title="Suppressed — trigger not met by the evidence" sub="These catalogue entries were checked and deliberately NOT recommended">
        <table><thead><tr><th>Catalogue entry</th><th>Target</th><th>Reason</th></tr></thead>
          <tbody>{gen.suppressed.map((s: any, i: number) => <tr key={i}><td>{s.code}</td><td>{s.target}</td><td>{s.reason}</td></tr>)}</tbody></table>
      </Card>}

      <Card title="Audit log" sub="Every status change, with who made it and when (wall-clock time)">
        {wf?.audit?.length ? <table><thead><tr><th>At</th><th>Recommendation</th><th>From</th><th>To</th><th>Actor</th><th>Simulated</th></tr></thead>
          <tbody>{[...wf.audit].reverse().map((a: any, i: number) => <tr key={i}><td className="mono">{a.at.slice(0, 19).replace("T", " ")}</td><td className="mono" style={{ fontSize: 11 }}>{a.rec_id}</td><td>{a.from}</td><td><Status s={a.to} /></td><td>{a.actor}</td><td>{a.simulated ? "SIMULATED" : ""}</td></tr>)}</tbody></table>
          : <p className="hint">No transitions yet.</p>}
      </Card>

      <Card title="Remediation catalogue" sub="Every recommendation comes from one of these entries, and only when its trigger is met">
        <table><thead><tr><th>Code</th><th>Recommendation</th><th>Trigger</th><th>Risk of action</th><th>Required approval</th><th>Rollback</th></tr></thead>
          <tbody>{cat.catalogue.map((c: any) => <tr key={c.code}><td className="mono">{c.code}</td><td>{c.title}</td><td>{c.trigger}</td><td>{c.risk_of_action}</td><td>{c.required_approval}</td><td>{c.rollback}</td></tr>)}</tbody></table>
        <details style={{ marginTop: 8 }}><summary>Priority, confidence and workflow rules</summary><pre style={{ whiteSpace: "pre-wrap", fontSize: 12 }}>{cat.methodology}</pre></details>
      </Card>
    </>
  );
}

function Detail({ r }: { r: any }) {
  const rows: [string, any][] = [
    ["Recommendation ID", <span className="mono">{r.rec_id}</span>], ["Priority", r.priority], ["Action", r.action], ["Reason", r.reason],
    ["Supporting evidence", <ul style={{ margin: 0 }}>{r.supporting_evidence.map((s: string, i: number) => <li key={i}>{s}</li>)}</ul>],
    ["Expected impact", r.expected_impact], ["Confidence", r.confidence], ["Risk of action", r.risk_of_action],
    ["Required approval", r.required_approval], ["Execution status", <Status s={r.execution_status} />], ["Rollback considerations", r.rollback],
    ["Catalogue trigger", r.trigger],
  ];
  return (
    <div>
      <table><tbody>{rows.map(([k, v]) => <tr key={k}><th style={{ width: 200, textAlign: "left" }}>{k}</th><td>{v}</td></tr>)}</tbody></table>
      {r.result && (
        <div className="explain" style={{ marginTop: 8 }}>
          <b>{r.result.label}</b> · adapter {r.result.adapter} · {r.result.ok ? "pre-checks passed" : "FAILED"}
          <ul>{r.result.steps.map((s: string, i: number) => <li key={i}>{s}</li>)}</ul>
        </div>
      )}
    </div>
  );
}
