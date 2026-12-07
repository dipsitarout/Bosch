import { Fragment, useEffect, useRef, useState } from "react";
import { api, fmt } from "../api";
import { Card, EvidenceTable, Explain, Loading, OriginBanner, tShort } from "../components/ui";

const ORDER = ["supervisor", "log_intelligence", "anomaly_detection", "correlation_rca", "predictive_failure", "advisor"];
const ST: Record<string, [string, string]> = {
  pending: ["idle", "○"], running: ["warning", "▶"], retrying: ["serious", "↻"], completed: ["good", "✓"], failed: ["critical", "!"], skipped: ["idle", "–"],
  completed_with_errors: ["serious", "!"], queued: ["idle", "○"],
};
const Badge = ({ s }: { s: string }) => <span className={`badge st-${ST[s]?.[0] ?? "idle"}`}>{ST[s]?.[1] ?? "•"} {s}</span>;
const hms = (t?: string | null) => (t ? t.slice(11, 23) : "—");
const dur = (a?: string | null, b?: string | null) => (a && b ? `${((Date.parse(b) - Date.parse(a)) / 1000).toFixed(2)} s` : "—");
const FAULTS = [
  { l: "none", v: null },
  { l: "transient error in Anomaly agent (retried)", v: { agent: "anomaly_detection", task: "Detect abnormal behaviour", kind: "transient", times: 2 } },
  { l: "transient error that never clears (fails after 3 attempts)", v: { agent: "predictive_failure", task: "Forecast future alert activity", kind: "transient", times: 5 } },
  { l: "fatal error in Correlation/RCA agent", v: { agent: "correlation_rca", task: "Identify candidate root causes", kind: "fatal" } },
  { l: "fatal error in Log Intelligence (supervisor aborts)", v: { agent: "log_intelligence", task: "Parse records", kind: "fatal" } },
];

export default function Agents() {
  const [incs, setIncs] = useState<any[] | null>(null);
  const [graph, setGraph] = useState<any>(null);
  const [inc, setInc] = useState("");
  const [fault, setFault] = useState(0);
  const [wf, setWf] = useState<string | null>(null);
  const [st, setSt] = useState<any>(null);
  const [events, setEvents] = useState<any[]>([]);
  const [live, setLive] = useState(false);
  const [runs, setRuns] = useState<any[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const es = useRef<EventSource | null>(null);
  const tmr = useRef<any>(null);

  const loadRuns = () => api("/api/agents/runs").then((d) => setRuns(d.runs)).catch(() => null);
  useEffect(() => {
    api("/api/rca/incidents?major_only=true").then((d) => { setIncs(d.incidents); setInc(d.incidents[d.incidents.length - 1]?.id ?? ""); }).catch((e) => setErr(e.message));
    api("/api/agents/graph").then(setGraph).catch(() => null);
    loadRuns();
    return () => es.current?.close();
  }, []);

  const refresh = (id: string) => {
    clearTimeout(tmr.current);
    tmr.current = setTimeout(() => api(`/api/agents/runs/${id}`).then(setSt).catch(() => null), 150);
  };
  const follow = (id: string) => {
    es.current?.close();
    setWf(id); setEvents([]); setSt(null); setLive(true);
    const s = new EventSource(`/api/agents/runs/${id}/events`);
    es.current = s;
    s.addEventListener("trace", (m: MessageEvent) => { const ev = JSON.parse(m.data); setEvents((p) => [...p, ev]); refresh(id); });
    s.addEventListener("end", () => { s.close(); setLive(false); api(`/api/agents/runs/${id}`).then(setSt); loadRuns(); });
    s.onerror = () => { s.close(); setLive(false); };
  };
  const run = () => {
    setErr(null);
    api("/api/agents/run", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ incident_id: inc, fault: FAULTS[fault].v }) })
      .then((d) => follow(d.workflow_id)).catch((e) => setErr(e.message));
  };

  if (!incs) return <Loading err={err} />;
  return (
    <>
      <h1>Agent Activity</h1>
      <p className="sub">Five functional agents and a Supervisor, orchestrated with LangGraph. Every agent task calls a real LogPulse backend function. The agents share one Pydantic incident state, and every output is validated before it enters that state. Activity streams live over Server-Sent Events, and every run is persisted with a full trace.</p>
      <OriginBanner origin="REAL" />
      <Explain><b>No LLM is used anywhere in this workflow.</b> These are not chatbots. Every number comes from the deterministic engines built in Parts 1–8. Root causes stay labelled HYPOTHESIS, and recommendations still need approval (execution is simulated).</Explain>

      <Card title="Run a workflow">
        <div className="controls">
          <label>Incident<br /><select value={inc} onChange={(e) => setInc(e.target.value)} style={{ minWidth: 380 }}>
            {incs.map((i) => <option key={i.id} value={i.id}>{i.id} · {tShort(i.onset)} · {i.category} · {fmt(i.n_records)} rec · {i.period}</option>)}
          </select></label>
          <label>Fault injection (demo of retries / error handling)<br /><select value={fault} onChange={(e) => setFault(+e.target.value)}>
            {FAULTS.map((f, i) => <option key={i} value={i}>{f.l}</option>)}</select></label>
          <button className="btn" onClick={run} disabled={live || !inc}>{live ? "Running…" : "Run agents"}</button>
        </div>
        <p className="hint">Analysis time = incident onset: the predictive agent uses only data up to that moment. Faults are clearly marked INJECTED in the trace.</p>
      </Card>
      {err && <p className="err">{err}</p>}

      {graph && <Card title="Architecture — LangGraph StateGraph" sub={graph.retry_policy}><Flow st={st} /></Card>}

      {st && <>
        <Card title={`Workflow ${st.workflow_id}`} right={<Badge s={st.status} />}
          sub={`${st.incident_id} · analysis time ${st.analysis_time} · started ${hms(st.created_at)} · ${st.completed_at ? `finished ${hms(st.completed_at)} (${dur(st.created_at, st.completed_at)})` : "running…"}`}>
          <div className="grid g3">{ORDER.map((k) => st.agents[k] && <AgentCard key={k} a={st.agents[k]} />)}</div>
        </Card>
        <div className="grid g2">
          <Card title="Live agent activity (Server-Sent Events)" sub={live ? "streaming…" : `${events.length} events`}>
            <div style={{ maxHeight: 420, overflow: "auto", fontSize: 12.5 }}>
              {[...events].reverse().map((e) => (
                <div key={e.seq} style={{ borderBottom: "1px solid #eee", padding: "3px 0" }}>
                  <span className="mono hint">{hms(e.at)}</span> <b>{e.agent}</b> <span className="mono">{e.event}</span>{e.task ? ` · ${e.task}` : ""}
                  {e.attempt > 1 && <span className="hint"> (attempt {e.attempt})</span>}
                  {e.duration_ms != null && <span className="hint"> · {e.duration_ms} ms</span>}
                  {(e.output || e.message) && <div className="hint">{e.output || e.message}</div>}
                  {e.error && <div className="err">{e.error}</div>}
                </div>))}
            </div>
          </Card>
          {st.final ? <Final st={st} /> : <Card title="Final incident intelligence result"><p className="hint">Produced by the Supervisor when all agents finish.</p></Card>}
        </div>
        {st.final && <Advisor st={st} />}
        <Card title="Complete workflow trace" sub="Every event, in order, as persisted to data/workflow/runs/<id>.events.jsonl and logged as structured JSON to data/logs/agents.jsonl">
          <Trace wf={st.workflow_id} n={events.length} />
        </Card>
      </>}

      <Card title="Persisted workflows" sub="Every run is saved; click one to replay its trace">
        {runs.length ? <table><thead><tr><th>Workflow</th><th>Incident</th><th>Status</th><th>Started (wall clock)</th><th>Result</th></tr></thead>
          <tbody>{runs.map((r) => <tr key={r.workflow_id} className={`clickable${r.workflow_id === wf ? " sel" : ""}`} onClick={() => follow(r.workflow_id)}>
            <td className="mono">{r.workflow_id}</td><td>{r.incident_id}{r.fault_injection ? " · fault demo" : ""}</td><td><Badge s={r.status} /></td><td className="mono">{hms(r.created_at)} {r.created_at?.slice(0, 10)}</td><td>{r.headline}</td></tr>)}</tbody></table>
          : <p className="hint">No runs yet.</p>}
      </Card>
    </>
  );
}

function Flow({ st }: { st: any }) {
  const s = (k: string) => st?.agents?.[k]?.status ?? "pending";
  const box = (k: string, label: string) => {
    const c = ({ completed: "#0aac23", running: "#fbb315", retrying: "#f18a59", failed: "#dc3c3d", skipped: "#c2c2c2" } as Record<string, string>)[s(k)] ?? "#c2c2c2";
    return <div style={{ border: `2px solid ${c}`, borderRadius: 8, padding: "6px 10px", background: "#fff", minWidth: 150, textAlign: "center", fontSize: 13 }}>
      <b>{label}</b><div className="hint">{ST[s(k)]?.[1]} {s(k)}</div></div>;
  };
  const arrow = <div style={{ alignSelf: "center", color: "#9aa5b1", fontSize: 20 }}>→</div>;
  return (
    <div style={{ display: "flex", gap: 10, alignItems: "stretch", flexWrap: "wrap" }}>
      {box("supervisor", "Supervisor: plan")}{arrow}{box("log_intelligence", "1 Log Intelligence")}{arrow}
      <div style={{ alignSelf: "center", fontSize: 12 }} className="hint">gate:<br />dataset valid?</div>{arrow}
      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>{box("anomaly_detection", "2 Anomaly Detection")}{box("correlation_rca", "3 Correlation & RCA")}{box("predictive_failure", "4 Predictive Failure")}</div>
      {arrow}{box("advisor", "5 Advisor & Remediation")}{arrow}{box("supervisor", "Supervisor: consolidate")}
    </div>
  );
}

function AgentCard({ a }: { a: any }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="card" style={{ margin: 0 }}>
      <div style={{ display: "flex", justifyContent: "space-between", gap: 6 }}><b>{a.name}</b><Badge s={a.status} /></div>
      <table style={{ fontSize: 12.5, marginTop: 4 }}><tbody>
        <tr><th style={{ textAlign: "left", width: 110 }}>Current task</th><td>{a.current_task ?? (a.status === "completed" ? "done" : "—")}</td></tr>
        <tr><th style={{ textAlign: "left" }}>Start</th><td className="mono">{hms(a.started_at)}</td></tr>
        <tr><th style={{ textAlign: "left" }}>Completion</th><td className="mono">{hms(a.completed_at)} {a.completed_at && `(${dur(a.started_at, a.completed_at)})`}</td></tr>
        <tr><th style={{ textAlign: "left" }}>Output</th><td>{a.output_summary ?? "—"}</td></tr>
        {a.errors?.length > 0 && <tr><th style={{ textAlign: "left" }}>Errors</th><td className="err">{a.errors.join("; ")}</td></tr>}
      </tbody></table>
      <button className="btn ghost" style={{ padding: "2px 8px", fontSize: 12, marginTop: 6 }} onClick={() => setOpen(!open)}>{open ? "Hide" : "Show"} {a.tasks.length} tasks</button>
      {open && <table style={{ fontSize: 12, marginTop: 6 }}><thead><tr><th>Task</th><th>Status</th><th className="num">Tries</th><th className="num">ms</th></tr></thead>
        <tbody>{a.tasks.map((t: any) => <Fragment key={t.name}><tr><td title={t.function}>{t.name}<div className="hint mono" style={{ fontSize: 10.5 }}>{t.function}</div></td>
          <td><Badge s={t.status} /></td><td className="num">{t.attempts}</td><td className="num">{t.duration_ms ?? "—"}</td></tr>
          {(t.output_summary || t.error) && <tr><td colSpan={4} className={t.error ? "err" : "hint"}>{t.error || t.output_summary}</td></tr>}</Fragment>)}</tbody></table>}
    </div>
  );
}

function Refs({ ev }: { ev: any[] }) {
  const [line, setLine] = useState<number | null>(null);
  const [rows, setRows] = useState<any[] | null>(null);
  useEffect(() => { if (line != null) { setRows(null); api(`/api/evidence/line/${line}?context=0`).then((d) => setRows(d.records)); } }, [line]);
  if (!ev?.length) return <span className="hint">no evidence references</span>;
  return (
    <span>
      {ev.map((e, i) => e.type === "record"
        ? <a key={i} href="#" onClick={(x) => { x.preventDefault(); setLine(line === e.line_no ? null : e.line_no); }} className="mono" style={{ marginRight: 8 }}>line {fmt(e.line_no)}</a>
        : <span key={i} className="mono hint" style={{ marginRight: 8 }}>{e.type}:{String(e.id).slice(0, 40)}</span>)}
      {line != null && (rows ? <EvidenceTable rows={rows} /> : <Loading />)}
    </span>
  );
}

function Final({ st }: { st: any }) {
  const f = st.final;
  return (
    <Card title="Final incident intelligence result" sub="Consolidated by the Supervisor from validated agent outputs">
      <p><b>{f.headline}</b></p>
      <table style={{ fontSize: 13 }}><thead><tr><th>Agent</th><th>Finding</th><th>Evidence (click a line)</th></tr></thead>
        <tbody>{f.key_findings.map((k: any, i: number) => <tr key={i}><td>{k.agent}</td><td>{k.finding}</td><td><Refs ev={k.evidence} /></td></tr>)}</tbody></table>
      {f.errors.length > 0 && <><h3>Errors</h3><ul className="err">{f.errors.map((e: string, i: number) => <li key={i}>{e}</li>)}</ul></>}
      <h3>Caveats</h3><ul>{f.caveats.map((c: string, i: number) => <li key={i}>{c}</li>)}</ul>
    </Card>
  );
}

function Advisor({ st }: { st: any }) {
  const A = st.outputs?.advisor;
  const [q, setQ] = useState("");
  const [ans, setAns] = useState<any[]>([]);
  if (!A) return <Card title="Advisor"><p className="hint">The Advisor agent did not complete, so no report or answers are available.</p></Card>;
  const ask = () => { if (!q.trim()) return; api(`/api/agents/runs/${st.workflow_id}/ask`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ question: q }) }).then((d) => setAns((p) => [d, ...p])); };
  return (
    <div className="grid g2">
      <Card title="Advisor — engineer questions" sub="Answered deterministically from the shared state, with evidence references. No LLM.">
        <div className="controls"><input value={q} onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => e.key === "Enter" && ask()} placeholder="Ask about this incident…" style={{ flex: 1, minWidth: 260 }} />
          <button className="btn" onClick={ask}>Ask</button></div>
        {[...ans, ...A.standard_answers].map((a: any, i: number) => (
          <div key={i} style={{ borderBottom: "1px solid #eee", padding: "6px 0" }}>
            <b>{a.question}</b>{!a.grounded && <span className="badge st-idle" style={{ marginLeft: 6 }}>not answerable</span>}
            <div>{a.answer}</div><div style={{ fontSize: 12 }}><Refs ev={a.evidence} /></div>
          </div>))}
      </Card>
      <Card title="Incident report (prepared by the Advisor agent)">
        <pre style={{ whiteSpace: "pre-wrap", fontSize: 12.5, maxHeight: 520, overflow: "auto" }}>{A.report_markdown}</pre>
        <button className="btn ghost" onClick={() => { const b = new Blob([A.report_markdown], { type: "text/markdown" }); const u = URL.createObjectURL(b); const x = document.createElement("a"); x.href = u; x.download = `${st.incident_id}_${st.workflow_id}.md`; x.click(); }}>Download report (.md)</button>
      </Card>
    </div>
  );
}

function Trace({ wf, n }: { wf: string; n: number }) {
  const [t, setT] = useState<any[] | null>(null);
  useEffect(() => { api(`/api/agents/runs/${wf}/trace`).then((d) => setT(d.events)); }, [wf, n]);
  if (!t) return <Loading />;
  return (
    <div style={{ maxHeight: 480, overflow: "auto" }}>
      <table style={{ fontSize: 12 }}><thead><tr><th className="num">#</th><th>Time</th><th>Agent</th><th>Event</th><th>Task</th><th>Status</th><th className="num">Attempt</th><th className="num">ms</th><th>Output / error</th></tr></thead>
        <tbody>{t.map((e) => <tr key={e.seq}><td className="num">{e.seq}</td><td className="mono">{hms(e.at)}</td><td>{e.agent}</td><td className="mono">{e.event}</td><td>{e.task ?? ""}</td>
          <td>{e.status ? <Badge s={e.status} /> : ""}</td><td className="num">{e.attempt ?? ""}</td><td className="num">{e.duration_ms ?? ""}</td>
          <td className={e.error ? "err" : ""}>{e.error || e.output || e.message || ""}</td></tr>)}</tbody></table>
    </div>
  );
}
