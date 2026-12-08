/* Part 15 (end-to-end chain) and Part 16 (differentiators). All text from logs is rendered as plain text (React escapes it). */
import { ReactNode, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { Bar, BarChart, CartesianGrid, Cell, ComposedChart, Line, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api, fmt } from "../api";
import { LlmNarrative } from "../components/Llm";
import { axisProps, C, Card, EvidenceTable, Explain, gridProps, Kpi, Legend, Loading, OriginBanner, RiskBadge, Slider, tFull, tShort } from "../components/ui";

const pct = (v?: number | null, d = 1) => (v == null ? "—" : `${(v * 100).toFixed(d)}%`);
const post = (u: string, body?: any) => api(u, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body ?? {}) });

function Banner({ kind, children }: { kind: "real" | "synthetic" | "custom"; children: ReactNode }) {
  return <div className={`origin ${kind === "real" ? "real" : "synthetic"}`}>{kind === "real" ? "● " : "◆ "}{children}</div>;
}

type Inc = { id: string; onset: string; category: string; alert_records: number; midplanes: number; cached?: boolean };
function useDemo() {
  const [d, setD] = useState<{ default: string; test_period: string[]; incidents: Inc[] } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { api("/api/demo/incidents").then(setD).catch((e) => setErr(String(e.message ?? e))); }, []);
  return { d, err };
}

function IncPick({ list, v, set }: { list: Inc[]; v: string; set: (s: string) => void }) {
  return (
    <label className="ctl"><span>Incident (major, held-out test period)</span>
      <select value={v} onChange={(e) => set(e.target.value)}>
        {list.map((i) => <option key={i.id} value={i.id}>{i.id} · {i.category} · {tShort(i.onset)} · {fmt(i.alert_records)} alerts{i.cached ? " ✓" : ""}</option>)}
      </select></label>
  );
}

/* poll a background job then load the result */
function useJob(startUrl: string, jobUrl: string, resultUrl: string, body?: any) {
  const [job, setJob] = useState<any>(null);
  const [res, setRes] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const t = useRef<number | undefined>();
  const load = () => api(resultUrl).then((r) => { setRes(r); if (!r.available && r.job?.status === "running") poll(); }).catch((e) => setErr(e.message));
  const poll = () => {
    window.clearTimeout(t.current);
    t.current = window.setTimeout(() => api(jobUrl).then((j) => { setJob(j); if (j.status === "running") poll(); else if (j.status === "failed") setErr(j.message); else load(); }), 1200);
  };
  useEffect(() => { setRes(null); setJob(null); setErr(null); load(); return () => window.clearTimeout(t.current); }, [resultUrl]);
  const run = () => { setErr(null); post(startUrl, body).then((j) => { setJob(j); poll(); }).catch((e) => setErr(e.message)); };
  return { job, res, err, run };
}

/* ============================================================================ 15 end-to-end */
const STAGE_ICON: Record<string, string> = { events: "1", anomaly: "2", correlation: "3", prediction: "4", rca: "5", recommendations: "6", advisor: "7" };

export function E2EDemo() {
  const { d, err } = useDemo();
  const [inc, setInc] = useState("");
  useEffect(() => { if (d && !inc) setInc(d.default); }, [d]);
  if (!d) return <Loading err={err} />;
  return (
    <>
      <Card title="End-to-end incident intelligence" sub="Real BGL data → Event analysis → Anomaly detection → Correlation → Prediction → Root-cause hypotheses → Recommendations → Advisor. Each stage calls the same engine the individual pages use, is timed, and cites original BGL lines.">
        <div className="controls"><IncPick list={d.incidents} v={inc} set={setInc} /></div>
        {inc && <E2ERun key={inc} inc={inc} />}
      </Card>
    </>
  );
}

function E2ERun({ inc }: { inc: string }) {
  const { job, res, err, run } = useJob("/api/e2e/run", `/api/e2e/job?incident_id=${inc}`, `/api/e2e?incident_id=${inc}`, { incident_id: inc });
  const [open, setOpen] = useState<string | null>("prediction");
  const running = job?.status === "running" || res?.job?.status === "running";
  const r = res?.available ? res.report : null;
  return (
    <>
      <div className="controls">
        <button className="btn primary" disabled={running} onClick={run}>{running ? "Running… (≈25 s)" : r ? "Re-run analysis" : "Run end-to-end analysis"}</button>
        {r && <a className="btn" href={`/api/e2e/report.md?incident_id=${inc}`}>Download incident report (.md)</a>}
        {r && <span className="hint">Generated {tFull(r.generated_at)} · total {fmt(r.total_ms / 1000, 1)} s</span>}
      </div>
      {err && <div className="card err">{err}</div>}
      {r && !running && <LlmNarrative path={`/api/llm/report/${inc}`} title="Executive summary" action="Write summary"
        intro="A 3–5 sentence summary for a manager, written from this incident report only. Once accepted, it is added to the top of the downloaded report." />}
      {!r && !running && <div className="notrun">Not run yet for <b>{inc}</b>. Press <b>Run</b> to execute all seven stages on the real records.</div>}
      {r && (
        <>
          <div className="chain">
            {r.stages.map((s: any) => (
              <button key={s.id} className={`chain-st ${open === s.id ? "on" : ""}`} onClick={() => setOpen(open === s.id ? null : s.id)}>
                <span className="sn">{STAGE_ICON[s.id]}</span><b>{s.title}</b><span className="hint">{fmt(s.ms)} ms</span><span className="sum">{s.summary}</span>
              </button>
            ))}
          </div>
          {open && <StageDetail s={r.stages.find((x: any) => x.id === open)} inc={inc} />}
        </>
      )}
    </>
  );
}

function StageDetail({ s, inc }: { s: any; inc: string }) {
  const R = s.result;
  if (s.id === "events") return (
    <Card title="Event analysis — what is unusual in the window" sub={`Window ${tFull(R.window[0])} → ${tFull(R.window[1])}. Lift = records ÷ the same template's rate in the preceding 24 h.`}>
      <div className="grid g5 kpis"><Kpi l="Records" v={fmt(R.records)} /><Kpi l="Alert records" v={fmt(R.alert_records)} /><Kpi l="Event types" v={R.templates} /></div>
      <table><thead><tr><th>Event</th><th>Template</th><th className="num">Records</th><th className="num">Expected</th><th className="num">Lift</th><th>Component</th><th className="num">Midplanes</th><th className="num">Evidence line</th></tr></thead>
        <tbody>{R.top_events.map((e: any) => <tr key={e.event_id}><td className="mono">{e.event_id}</td><td className="msg">{e.template}</td><td className="num">{fmt(e.records)}</td>
          <td className="num">{fmt(e.expected_from_24h, 1)}</td><td className="num"><b>{e.lift}×</b></td><td>{e.component}</td><td className="num">{e.midplanes}</td>
          <td className="num"><Link to={`/logs?line=${e.evidence_line}`}>{fmt(e.evidence_line)}</Link></td></tr>)}</tbody></table>
      <h3>Grouped by midplane and component</h3>
      <table><thead><tr><th>Midplane</th><th>Component</th><th className="num">Records</th><th className="num">Alerts</th></tr></thead>
        <tbody>{R.by_node_component.map((x: any, i: number) => <tr key={i}><td className="mono">{x.midplane}</td><td>{x.component}</td><td className="num">{fmt(x.records)}</td><td className="num">{fmt(x.alerts)}</td></tr>)}</tbody></table>
      <h3>Enrichment (knowledge base)</h3>
      <table><thead><tr><th>Category</th><th>Meaning</th><th>Subsystem</th><th>Urgency</th><th className="num">Alert records</th></tr></thead>
        <tbody>{R.enrichment.map((x: any) => <tr key={x.category}><td className="mono">{x.category}</td><td>{x.title}</td><td>{x.subsystem}</td><td>{x.urgency}</td><td className="num">{fmt(x.records)}</td></tr>)}</tbody></table>
    </Card>);
  if (s.id === "anomaly") return (
    <Card title="Anomalies overlapping the window (ranked)" sub={`Ranking: ${R.ranking}. Minutes are relative to the episode onset; negative = before onset.`}>
      {!R.anomalies.length ? <p className="hint">No anomaly from these detectors overlaps the window.</p> :
        <table><thead><tr><th>Severity</th><th>Algorithm</th><th>Start</th><th className="num">Min from onset</th><th className="num">Observed</th><th className="num">Baseline</th><th>Explanation</th></tr></thead>
          <tbody>{R.anomalies.map((a: any) => <tr key={a.anomaly_id}><td><RiskBadge level={a.severity} /></td><td>{a.algorithm}</td><td className="mono">{tShort(a.start)}</td>
            <td className="num">{a.min_from_onset}</td><td className="num">{fmt(a.observed, 1)}</td><td className="num">{fmt(a.baseline, 1)}</td><td className="msg">{a.explanation}</td></tr>)}</tbody></table>}
    </Card>);
  if (s.id === "correlation") return (
    <Card title="Correlation timeline" sub="Event types significantly above their 24 h baseline before onset, in order of first appearance (Poisson test).">
      {!R.timeline.length ? <div className="notrun">No event type was significantly above its baseline before onset. The episode started abruptly, which is honest evidence that there was <b>no log precursor</b> for this incident.</div> :
        <table><thead><tr><th>Event</th><th>Template</th><th className="num">Min from onset</th><th className="num">Ratio</th><th className="num">First line</th></tr></thead>
          <tbody>{R.timeline.map((e: any) => <tr key={e.event_id}><td className="mono">{e.event_id}</td><td className="msg">{e.template}</td><td className="num">{e.min_from_onset}</td>
            <td className="num">{fmt(e.ratio, 1)}</td><td className="num"><Link to={`/logs?line=${e.first_line}`}>{fmt(e.first_line)}</Link></td></tr>)}</tbody></table>}
      <p className="hint">Evidence graph: {R.graph.nodes.length} nodes, {R.graph.edges.length} edges. <Link to={`/rca?id=${inc}`}>Open in Root Cause Analysis →</Link></p>
    </Card>);
  if (s.id === "prediction") return (
    <Card title="Predictions issued before onset" sub="What the engine would have said at 60, 30 and 15 minutes before the first alert, using only data available at that time.">
      <table><thead><tr><th className="num">Issued</th><th className="num">Horizon</th><th className="num">P(≥1 alert)</th><th className="num">Expected count (95%)</th><th>Risk</th><th>Confidence</th><th>Observed</th></tr></thead>
        <tbody>{R.predictions.map((p: any) => <tr key={p.issued_min_before_onset + "-" + p.horizon_min}><td className="num">−{p.issued_min_before_onset} min</td><td className="num">{p.horizon_min} min</td>
          <td className="num"><b>{p.probability == null ? "n/a" : pct(p.probability)}</b></td>
          <td className="num">{p.expected_count == null ? (p.reason ?? "—") : `${fmt(p.expected_count, 2)} [${fmt(p.count_interval_95?.[0], 1)}–${fmt(p.count_interval_95?.[1], 1)}]`}</td>
          <td>{p.risk_category ? <RiskBadge level={p.risk_category} /> : "—"}</td><td>{p.confidence ?? "—"}</td>
          <td className="hint">{p.observed_outcome ? `${fmt(p.observed_outcome.alert_records)} alert records` : "—"}</td></tr>)}</tbody></table>
      <div className="grid g5 kpis">
        <Kpi l="Operational risk at onset" v={pct(R.risk?.operational_risk?.probability)} s={R.risk?.operational_risk && <RiskBadge level={R.risk.operational_risk.band} />} />
        <Kpi l={R.warning_horizon.independent ? "Independent warning horizon" : "Warning horizon"} v={R.warning_horizon.lead_min == null ? "none" : R.warning_horizon.independent ? `${R.warning_horizon.lead_min} min` : `none (carry-over ${R.warning_horizon.lead_min} min)`} s={R.warning_horizon.note} />
      </div>
      <Explain>Low probabilities before onset are expected: on the held-out test set only 2 of 53 fresh alert episodes received a warning in the 15 minutes before (see Model Evaluation). The demo shows the evidence either way; it does not pick incidents to look good.</Explain>
    </Card>);
  if (s.id === "rca") return (
    <Card title="Root-cause hypotheses" sub="HYPOTHESES inferred from statistical evidence — not proven causes.">
      {R.hypotheses.map((h: any) => (
        <div key={h.id} className="ex"><b>{h.id}</b> {h.hypothesis} <span className="hint">score {h.ranking_score ?? "—"} · confidence {String(h.confidence)}</span>
          {h.supporting_evidence && <div className="hint">Supports: {Array.isArray(h.supporting_evidence) ? h.supporting_evidence.join(" · ") : String(h.supporting_evidence)}</div>}
          {h.contradicting_evidence && <div className="hint">Contradicts: {Array.isArray(h.contradicting_evidence) ? h.contradicting_evidence.join(" · ") : String(h.contradicting_evidence)}</div>}
          {h.supporting_records?.length > 0 && <EvidenceTable rows={h.supporting_records} max={3} />}
        </div>))}
    </Card>);
  if (s.id === "recommendations") return (
    <Card title="Recommendations" sub="Each action needs human approval; execution is simulated. Approve or reject on the Recommendations page.">
      <table><thead><tr><th>Priority</th><th>Recommendation</th><th>Reason</th><th>Expected impact</th><th>Status</th></tr></thead>
        <tbody>{R.recommendations.map((r: any) => <tr key={r.rec_id}><td><b>{r.priority}</b></td><td><b>{r.title}</b><div>{r.action}</div></td><td className="msg">{r.reason}</td>
          <td className="msg">{r.expected_impact}</td><td>{r.execution_status}</td></tr>)}</tbody></table>
      <Link to="/recommendations">Open Recommendations →</Link>
    </Card>);
  return (
    <Card title="Advisor answers" sub={`Session ${R.session_id}. Answers are grounded in the records and results above.`}>
      {R.qa.map((q: any) => <div key={q.question} className="ex"><b>Q: {q.question}</b><p style={{ whiteSpace: "pre-wrap" }}>{q.answer}</p>
        <div className="hint">{q.mode} · {q.citations.length} citations</div></div>)}
      <Link to={`/advisor?incident=${inc}`}>Continue in AI Advisor →</Link>
    </Card>);
}

/* ============================================================================ 16.1 drill-down */
export function DrillDown() {
  const { d } = useDemo();
  const [t, setT] = useState("");
  const [h, setH] = useState(15);
  const [r, setR] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    if (d && !t) { const i = d.incidents.find((x) => x.id === d.default); if (i) setT(new Date(Date.parse(i.onset) - 15 * 60000).toISOString().slice(0, 16)); }
  }, [d]);
  const go = () => { if (!t) return; setErr(null); setR(null); api(`/api/drilldown?t=${encodeURIComponent(t + ":00Z")}&horizon=${h}`).then(setR).catch((e) => setErr(e.message)); };
  useEffect(() => { if (t) go(); }, [t && d ? "x" : ""]);
  return (
    <>
      <OriginBanner origin="REAL" />
      <Card title="Evidence-first drill-down" sub="Prediction → Contributing features → Anomalies → Event templates → Original BGL records. Every number links down to the lines it came from.">
        <div className="controls">
          <label className="ctl"><span>Issue time (UTC)</span><input type="datetime-local" value={t} onChange={(e) => setT(e.target.value)} /></label>
          <label className="ctl"><span>Horizon</span><select value={h} onChange={(e) => setH(Number(e.target.value))}><option value={15}>15 min</option><option value={60}>60 min</option></select></label>
          <button className="btn primary" disabled={!t} onClick={go}>Drill down</button>
        </div>
      </Card>
      {err && <div className="card err">{err}</div>}
      {r && r.status !== "available" && <div className="notrun">No prediction at this time: {r.prediction?.reason ?? r.prediction?.status}</div>}
      {r?.status === "available" && (
        <div className="drill">
          <Card title="① Prediction">
            <div className="grid g5 kpis"><Kpi l={`P(≥1 alert in ${r.prediction.horizon_min} min)`} v={pct(r.prediction.probability)} s={r.prediction.confidence + " confidence"} />
              <Kpi l="Expected alert records" v={fmt(r.prediction.expected_count, 2)} s={`95% interval ${(r.prediction.uncertainty_interval?.count_95 ?? []).map((x: number) => fmt(x, 1)).join("–")}`} />
              <Kpi l="Risk" v={<RiskBadge level={r.prediction.risk_category} />} />
              <Kpi l="Observed afterwards" v={r.prediction.observed_outcome ? fmt(r.prediction.observed_outcome.alert_records) : "—"} s="alert records in the horizon" /></div>
            <p className="hint">{r.prediction.target_definition} · {r.prediction.model_version}</p>
          </Card>
          <Card title="② Contributing features" sub="log-rate contribution of each standardised feature in the selected count model (positive raises the expected count).">
            <table><thead><tr><th>Feature</th><th className="num">Value</th><th className="num">Contribution</th><th className="num">× rate</th><th>Links to</th></tr></thead>
              <tbody>{r.features.map((f: any) => <tr key={f.feature}><td className="mono">{f.feature}</td><td className="num">{fmt(f.value, 2)}</td>
                <td className="num" style={{ color: (f.log_rate_contribution ?? 0) > 0 ? C.critical : C.s1 }}>{f.log_rate_contribution == null ? "—" : f.log_rate_contribution.toFixed(3)}</td>
                <td className="num">{f.multiplier ?? "—"}</td><td className="hint">{f.links_to}</td></tr>)}</tbody></table>
          </Card>
          <Card title="③ Anomalies in the hour before" sub={`${tFull(r.window[0])} → ${tFull(r.window[1])}`}>
            {!r.anomalies.length ? <p className="hint">No detector flagged this hour. The prediction rests on the rate features alone.</p> :
              <table><tbody>{r.anomalies.map((a: any) => <tr key={a.anomaly_id}><td><RiskBadge level={a.severity} /></td><td>{a.algorithm}</td><td className="mono">{tShort(a.start)}</td><td className="msg">{a.explanation}</td></tr>)}</tbody></table>}
          </Card>
          <Card title="④ Event templates → ⑤ original records" sub="Templates in the last hour ranked by lift over their 24 h rate; expand to see the most recent original lines.">
            {!r.templates.length && <div className="notrun">No BGL records exist in this hour (a logging gap in the source file), so there are no templates or lines to show. The prediction is driven by the longer windows (6 h / 24 h sums) above.</div>}
            {r.templates.map((tp: any) => (
              <details key={tp.event_id} className="tpl">
                <summary><span className="mono">{tp.event_id}</span> <b>{tp.lift}×</b> <span className="hint">{fmt(tp.records_last_hour)} records ({fmt(tp.alerts)} alerts) vs {fmt(tp.expected_from_24h, 1)} expected</span>
                  <div className="msg">{tp.template}</div></summary>
                <EvidenceTable rows={tp.records} max={3} />
                <Link to={`/logs?event_id=${tp.event_id}`}>All records of {tp.event_id} →</Link>
              </details>))}
          </Card>
        </div>)}
    </>
  );
}

/* ============================================================================ 16.2 similarity */
export function Similarity() {
  const { d, err } = useDemo();
  const [inc, setInc] = useState("");
  const [r, setR] = useState<any>(null);
  const [e2, setE2] = useState<string | null>(null);
  useEffect(() => { if (d && !inc) setInc(d.default); }, [d]);
  useEffect(() => { if (inc) { setR(null); api(`/api/similarity?incident_id=${inc}&k=10`).then(setR).catch((e) => setE2(e.message)); } }, [inc]);
  if (!d) return <Loading err={err} />;
  return (
    <>
      <OriginBanner origin="REAL" />
      <Card title="Historical incident similarity" sub="Which earlier alert episodes looked like this one? Scores combine four transparent components.">
        <div className="controls"><IncPick list={d.incidents} v={inc} set={setInc} /></div>
        {!r ? <Loading err={e2} /> : (
          <>
            <div className="origin synthetic">⚠ {r.disclaimer}</div>
            <table><thead><tr><th>Incident</th><th>Onset</th><th>Category</th><th className="num">Score</th><th>Sequence</th><th>Templates</th><th>Temporal</th><th>Categories</th><th>Shared events</th></tr></thead>
              <tbody>{r.similar.map((s: any) => (
                <tr key={s.incident}><td className="mono"><Link to={`/rca?id=${s.incident}`}>{s.incident}</Link>{s.major && <span className="hint"> major</span>}</td><td className="mono">{tShort(s.start)}</td>
                  <td>{s.category}</td><td className="num"><b>{s.score.toFixed(3)}</b></td>
                  {(["sequence", "templates", "temporal", "categories"] as const).map((k) => <td key={k}><div className="bar"><i style={{ width: `${s.components[k] * 100}%` }} /></div><span className="hint">{s.components[k].toFixed(2)}</span></td>)}
                  <td className="mono hint">{s.shared_templates.join(" ")}</td></tr>))}</tbody></table>
            <h3>Methodology</h3>
            <table><tbody>{Object.entries(r.methodology).filter(([k]) => k !== "weights").map(([k, v]) => <tr key={k}><td><b>{k}</b></td><td>{String(v)}</td>
              <td className="num">{r.methodology.weights[k] != null ? `weight ${r.methodology.weights[k]}` : ""}</td></tr>)}</tbody></table>
            <p className="hint">{r.candidates} earlier incidents compared.</p>
          </>)}
      </Card>
    </>
  );
}

/* ============================================================================ 16.3 replay */
export function Replay() {
  const { d, err } = useDemo();
  const [inc, setInc] = useState("");
  useEffect(() => { if (d && !inc) setInc(d.default); }, [d]);
  if (!d) return <Loading err={err} />;
  return (
    <>
      <OriginBanner origin="REAL" />
      <Card title="Incident replay" sub="A historical window replayed in true timestamp order: arriving records, alert activity, anomaly score, prediction updates, the agent workflow and its recommendations. Deterministic: the same incident always replays the same frames.">
        <div className="controls"><IncPick list={d.incidents} v={inc} set={setInc} /></div>
      </Card>
      {inc && <ReplayRun key={inc} inc={inc} />}
    </>
  );
}

function ReplayRun({ inc }: { inc: string }) {
  const [res, setRes] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const [i, setI] = useState(0);
  const [play, setPlay] = useState(false);
  const load = () => api(`/api/replay/${inc}`).then((r) => { setRes(r); if (r.available) setRunning(false); return r; });
  useEffect(() => { load().then((r) => r.job?.status === "running" && setRunning(true)).catch((e) => setErr(e.message)); }, [inc]);
  useEffect(() => { if (!running) return; const h = window.setInterval(() => load().catch((e) => setErr(e.message)), 2500); return () => window.clearInterval(h); }, [running]);
  const run = () => { setErr(null); post(`/api/replay/${inc}`, {}).then(() => setRunning(true)).catch((e) => setErr(e.message)); };
  const R = res?.available ? res.replay : null;
  useEffect(() => {
    if (!play || !R) return;
    const h = window.setInterval(() => setI((x) => { if (x >= R.frames.length - 1) { setPlay(false); return x; } return x + 1; }), 700);
    return () => window.clearInterval(h);
  }, [play, R]);
  if (err) return <div className="card err">{err}</div>;
  if (!R) return (
    <Card><div className="notrun">{running ? "Computing frames and running the agent workflow (≈20 s)…" : <>Not replayed yet. <button className="btn primary" onClick={run}>Prepare replay</button></>}</div></Card>);
  const f = R.frames[i];
  const data = R.frames.map((x: any, k: number) => ({ ...x, k, alertsShown: k <= i ? x.alerts : null, riskShown: k <= i ? x.risk : null, p15Shown: k <= i ? x.p15 : null }));
  const agentsVisible = R.agent_trigger_frame != null && i >= R.agent_trigger_frame;
  return (
    <>
      <Card title={`Replay ${inc}`} right={<span className="hint">{tFull(R.window[0])} → {tFull(R.window[1])} · onset {tFull(R.onset)}</span>}>
        <div className="controls">
          <button className="btn" onClick={() => setI(0)}>⏮</button>
          <button className="btn" onClick={() => setI(Math.max(0, i - 1))}>◀</button>
          <button className="btn primary" onClick={() => { if (i >= R.frames.length - 1) setI(0); setPlay(!play); }}>{play ? "Pause" : "Play"}</button>
          <button className="btn" onClick={() => setI(Math.min(R.frames.length - 1, i + 1))}>▶</button>
          <input type="range" min={0} max={R.frames.length - 1} value={i} onChange={(e) => setI(Number(e.target.value))} style={{ flex: 1 }} />
          <b className="mono">{tShort(f.t)} UTC · {f.min_from_onset > 0 ? "+" : ""}{f.min_from_onset} min</b>
        </div>
        <div className="grid g5 kpis">
          <Kpi l="Records (5 min)" v={fmt(f.records)} /><Kpi l="Alert records" v={fmt(f.alerts)} /><Kpi l="Anomaly score" v={f.anomaly_score.toFixed(3)} s={`alerts z ${f.alerts_z}`} />
          <Kpi l="P(alert in 15 min)" v={pct(f.p15)} /><Kpi l="Operational risk" v={pct(f.risk)} s={<RiskBadge level={f.band} />} />
        </div>
        <Legend items={[{ c: C.s2, l: "alert records per 5 min (left)" }, { c: C.critical, l: "operational risk (right)" }, { c: C.s1, l: "P(alert in 15 min) (right)" }]} />
        <ResponsiveContainer width="100%" height={220}>
          <ComposedChart data={data} margin={{ top: 8, right: 10, bottom: 0, left: 0 }}>
            <CartesianGrid {...gridProps} /><XAxis dataKey="t" tickFormatter={(v) => v.slice(11, 16)} {...axisProps} />
            <YAxis yAxisId="a" {...axisProps} width={44} /><YAxis yAxisId="p" orientation="right" domain={[0, 1]} tickFormatter={(v) => `${v * 100}%`} {...axisProps} width={44} />
            <Tooltip formatter={(v: any, n: string) => (n === "alertsShown" ? fmt(v) : pct(v))} labelFormatter={(v) => tFull(String(v))} />
            <Bar yAxisId="a" dataKey="alertsShown" fill={C.s2} isAnimationActive={false} />
            <Line yAxisId="p" dataKey="riskShown" stroke={C.critical} strokeWidth={2} dot={false} isAnimationActive={false} />
            <Line yAxisId="p" dataKey="p15Shown" stroke={C.s1} strokeWidth={2} dot={false} isAnimationActive={false} />
            <ReferenceLine yAxisId="a" x={R.frames.find((x: any) => x.min_from_onset >= 0)?.t} stroke="#444" strokeDasharray="4 3" label={{ value: "onset", fontSize: 11, fill: "#444" }} />
            {R.agent_trigger_frame != null && <ReferenceLine yAxisId="a" x={R.frames[R.agent_trigger_frame].t} stroke={C.s7} label={{ value: "agents", fontSize: 11, fill: C.s7, position: "insideTopLeft" }} />}
          </ComposedChart>
        </ResponsiveContainer>
      </Card>
      <div className="grid2">
        <Card title="Event arrival (first 12 records of this step)" sub={f.new_event_types.length ? `New event types this step: ${f.new_event_types.join(" ")}` : "No new event types this step."}>
          {!f.arrivals.length ? <p className="hint">No records in this 5-minute step.</p> :
            <table><tbody>{f.arrivals.map((a: any) => <tr key={a.line_no}><td className="num mono"><Link to={`/logs?line=${a.line_no}`}>{a.line_no}</Link></td><td className="mono">{a.t.slice(11, 19)}</td>
              <td>{a.alert ? <span className="badge st-critical">{a.alert}</span> : <span className="hint">–</span>}</td><td className="mono">{a.event_id}</td><td className="msg">{a.message}</td></tr>)}</tbody></table>}
        </Card>
        <Card title="Agent execution & recommendations" sub={R.agent_trigger_frame != null ? `Triggered at ${tShort(R.frames[R.agent_trigger_frame].t)} (${R.frames[R.agent_trigger_frame].agent_trigger}).` : "No trigger in this window."}>
          {!agentsVisible ? <p className="hint">The agent workflow starts when the replay reaches the trigger.</p> : !R.agents ? <p className="hint">Agents were not run for this replay.</p> : (
            <>
              <table><tbody>{R.agents.agents.map((a: any) => <tr key={a.agent}><td><b>{a.agent}</b></td><td>{a.status}</td><td className="num">{a.duration_ms != null ? `${fmt(a.duration_ms)} ms` : ""}</td><td className="msg">{a.summary}</td></tr>)}</tbody></table>
              <h3>Recommendations</h3>
              {R.agents.recommendations.map((r: any) => <div key={r.rec_id} className="ex"><b>[{r.priority}]</b> {r.title}<div className="hint">{r.action}</div></div>)}
              <Link to={`/agents?wf=${R.agents.workflow_id}`}>Workflow {R.agents.workflow_id} →</Link>
            </>)}
        </Card>
      </div>
      <p className="hint">{R.deterministic}</p>
    </>
  );
}

/* ============================================================================ 16.4 what-if */
export function WhatIf() {
  const { d } = useDemo();
  const [t, setT] = useState("");
  const [p, setP] = useState({ mult: 2, acc: 0, burst: 0, res: false, resG: 0.1, lat: false, latG: 2 });
  const [r, setR] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { if (d && !t) { const i = d.incidents.find((x) => x.id === d.default); if (i) setT(new Date(Date.parse(i.onset) - 15 * 60000).toISOString().slice(0, 16)); } }, [d]);
  const run = () => {
    setErr(null);
    post("/api/whatif", { time: t + ":00Z", horizon: 15, alert_multiplier: p.mult, acceleration: p.acc, burst: p.burst,
      resource_growth: p.res ? p.resG : null, latency_growth: p.lat ? p.latG : null }).then(setR).catch((e) => setErr(e.message));
  };
  const rows: [string, string, (x: any) => string][] = [["P(≥1 alert in 15 min)", "probability", (x) => pct(x)], ["Expected alert records", "expected_count", (x) => fmt(x, 2)],
    ["Operational risk", "risk", (x) => pct(x)]];
  return (
    <>
      <Banner kind="synthetic">WHAT-IF SIMULATION — a modified copy of real BGL features is re-scored by the real models. Results are SIMULATED, not observed.</Banner>
      <Card title="What-if risk simulation" sub="Change the last hour of alert activity before a real moment and see how the prediction and risk respond.">
        <div className="controls">
          <label className="ctl"><span>Moment (UTC)</span><input type="datetime-local" value={t} onChange={(e) => setT(e.target.value)} /></label>
          <Slider label="Alert frequency ×" value={p.mult} min={0} max={10} step={0.5} onChange={(v) => setP({ ...p, mult: v })} />
          <Slider label="Acceleration (+alerts per 5 min, growing)" value={p.acc} min={0} max={50} onChange={(v) => setP({ ...p, acc: v })} />
          <Slider label="Burst in final 5 min" value={p.burst} min={0} max={500} step={10} onChange={(v) => setP({ ...p, burst: v })} />
        </div>
        <div className="controls">
          <label className="ctl"><span><input type="checkbox" checked={p.res} onChange={(e) => setP({ ...p, res: e.target.checked })} /> Resource growth (SYNTHETIC)</span></label>
          {p.res && <Slider label="CPU/memory growth rate" value={p.resG} min={0} max={1} step={0.02} onChange={(v) => setP({ ...p, resG: v })} />}
          <label className="ctl"><span><input type="checkbox" checked={p.lat} onChange={(e) => setP({ ...p, lat: e.target.checked })} /> Latency growth (SYNTHETIC)</span></label>
          {p.lat && <Slider label="Latency growth %/min" value={p.latG} min={0} max={10} step={0.5} onChange={(v) => setP({ ...p, latG: v })} />}
          <button className="btn primary" disabled={!t} onClick={run}>Simulate</button>
        </div>
      </Card>
      {err && <div className="card err">{err}</div>}
      {r && (
        <>
          <Card title="Baseline vs simulated" sub={r.held_constant}>
            <table><thead><tr><th></th><th className="num">Baseline (observed)</th><th className="num">Simulated</th><th className="num">Change</th></tr></thead>
              <tbody>{rows.map(([l, k, f]) => <tr key={k}><td>{l}</td><td className="num">{f(r.baseline[k])}</td><td className="num"><b>{f(r.simulated[k])}</b></td>
                <td className="num" style={{ color: r.change[k] > 0 ? C.critical : C.s1 }}>{r.change[k] > 0 ? "+" : ""}{k === "expected_count" ? fmt(r.change[k], 2) : pct(r.change[k])}</td></tr>)}
                <tr><td>Risk band</td><td className="num"><RiskBadge level={r.baseline.risk_band} /></td><td className="num"><RiskBadge level={r.simulated.risk_band} /></td><td /></tr>
                <tr><td>Alert records in the last hour</td><td className="num">{fmt(r.baseline.alerts_last_hour)}</td><td className="num">{fmt(r.simulated.alerts_last_hour)}</td><td /></tr></tbody></table>
            <h3>Uncertainty</h3>
            <p>95% interval for the simulated count: {r.uncertainty.count_interval_95.map((x: number) => fmt(x, 1)).join(" – ")} alert records.
              {r.uncertainty.probability_bin && <> On the test set, predictions in the {r.uncertainty.probability_bin} bin were followed by an alert {pct(r.uncertainty.observed_rate_in_bin_on_test)} of the time (n = {fmt(r.uncertainty.n_in_bin)}).</>}</p>
            <p className="hint">{r.uncertainty.note}</p>
          </Card>
          {r.resource && <SynthBlock title="Resource growth" b={r.resource} />}
          {r.latency && <SynthBlock title="Latency growth" b={r.latency} />}
        </>)}
    </>
  );
}

function SynthBlock({ title, b }: { title: string; b: any }) {
  const keys = Array.from(new Set([...Object.keys(b.baseline ?? {}), ...Object.keys(b.simulated ?? {})])).filter((k) => typeof (b.simulated?.[k] ?? b.baseline?.[k]) !== "object");
  return (
    <Card title={`${title} — SYNTHETIC`}>
      <Banner kind="synthetic">{b.label}</Banner>
      <table><thead><tr><th></th><th className="num">No growth</th><th className="num">Simulated</th></tr></thead>
        <tbody>{keys.map((k) => <tr key={k}><td className="mono">{k}</td><td className="num">{String(b.baseline?.[k] ?? "—")}</td><td className="num">{String(b.simulated?.[k] ?? "—")}</td></tr>)}</tbody></table>
      {b.uncertainty && <p className="hint">Uncertainty: {typeof b.uncertainty === "string" ? b.uncertainty : JSON.stringify(b.uncertainty)}</p>}
    </Card>
  );
}

/* ============================================================================ 16.5 custom upload */
export function CustomUpload() {
  const [r, setR] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const send = (f: File) => {
    setErr(null); setR(null);
    if (f.size > 20 * 2 ** 20) { setErr("File larger than the 20 MiB custom-input limit."); return; }
    const fd = new FormData(); fd.append("file", f); setBusy(true);
    api("/api/custom/analyze", { method: "POST", body: fd }).then(setR).catch((e) => setErr(e.message)).finally(() => setBusy(false));
  };
  return (
    <>
      <Banner kind="custom">CUSTOM INPUT — analysed in isolation. Never part of the BGL benchmark, never mixed into evaluation results.</Banner>
      <Card title="Custom log stress test" sub="Upload any text log (.log .txt .out .csv, ≤ 20 MiB). BGL lines are parsed with the BGL parser; anything else goes through a safe fallback parser (timestamp patterns, level keywords, Drain3 templates). File content is treated as data only. Nothing in it is executed.">
        <input type="file" accept=".log,.txt,.out,.csv" disabled={busy} onChange={(e) => e.target.files?.[0] && send(e.target.files[0])} />
        {busy && <span className="hint"> analysing…</span>}
      </Card>
      {err && <div className="card err">{err}</div>}
      {r && (
        <>
          <Card title={`${r.analysis_id} · ${r.file.name}`} sub={r.label}>
            <div className="grid g5 kpis"><Kpi l="Lines analysed" v={fmt(r.file.lines_analysed)} s={r.file.truncated ? "truncated at 200,000" : undefined} /><Kpi l="Format" v={r.format.detected} s={`${fmt(r.format.bgl_lines)} BGL lines`} />
              <Kpi l="Timestamped" v={fmt(r.format.timestamped_lines)} s={`${fmt(r.format.unparsed_timestamp_lines)} without timestamp`} /><Kpi l="Templates" v={fmt(r.templates)} />
              <Kpi l="Error-like lines" v={fmt(r.error_like_lines)} /><Kpi l="Volume anomalies" v={r.anomalies.length} s={r.anomaly_rule} /></div>
            <p className="hint">Levels: {Object.entries(r.levels).map(([k, v]) => `${k} ${fmt(v as number)}`).join(" · ")} · SHA-256 {r.file.sha256.slice(0, 16)}… · {r.safety}</p>
          </Card>
          {r.timeline.length > 0 && (
            <Card title="Records per minute">
              <ResponsiveContainer width="100%" height={180}>
                <BarChart data={r.timeline}><CartesianGrid {...gridProps} /><XAxis dataKey="t" tickFormatter={(v) => v.slice(5, 16).replace("T", " ")} {...axisProps} /><YAxis {...axisProps} width={44} />
                  <Tooltip /><Bar dataKey="records" fill={C.s1} isAnimationActive={false} /><Bar dataKey="errors" fill={C.critical} isAnimationActive={false} /></BarChart>
              </ResponsiveContainer>
              <Legend items={[{ c: C.s1, l: "records" }, { c: C.critical, l: "error-like" }]} />
            </Card>)}
          <div className="grid2">
            <Card title="Most frequent templates"><table><tbody>{r.top_templates.map((t: any) => <tr key={t.template_id}><td className="mono">{t.template_id}</td><td className="num">{fmt(t.records)}</td><td className="msg">{t.template}</td></tr>)}</tbody></table></Card>
            <Card title="Rare templates (seen once)">{!r.rare_templates.length ? <p className="hint">None.</p> : <table><tbody>{r.rare_templates.map((t: any) => <tr key={t.template_id}><td className="mono">{t.template_id}</td><td className="msg">{t.template}</td></tr>)}</tbody></table>}</Card>
          </div>
          {r.anomalies.length > 0 && <Card title="Volume anomalies"><table><tbody>{r.anomalies.map((a: any) => <tr key={a.t}><td className="mono">{a.t}</td><td className="num">{fmt(a.records)} records</td><td className="num">z {a.robust_z}</td></tr>)}</tbody></table></Card>}
        </>)}
    </>
  );
}

/* ============================================================================ 16.6 alert fatigue */
export function Fatigue() {
  const [r, setR] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { api("/api/fatigue").then(setR).catch((e) => setErr(e.message)); }, []);
  if (!r) return <Loading err={err} />;
  const row = (l: string, f: (x: any) => ReactNode) => <tr><td>{l}</td><td className="num">{f(r.naive)}</td><td className="num"><b>{f(r.contextual)}</b></td></tr>;
  return (
    <>
      <OriginBanner origin="REAL" />
      <Card title="Alert-fatigue reduction" sub={`Period: ${r.period}. Baseline = ${r.baseline}. Method = ${r.method}.`}>
        <div className="grid g5 kpis"><Kpi l="Raw alert records" v={fmt(r.raw_alert_records)} s="what a naive per-record pager would send" /><Kpi l="Hours with alert records" v={fmt(r.hours_with_alert_records)} s={`of ${fmt(r.hours_in_period)} hours`} />
          <Kpi l="Expected-pattern alarms suppressed" v={fmt(r.suppressed_expected_pattern)} s="naive alarms explained by the weekly profile" /><Kpi l="False-positive reduction" v={pct(r.false_positive_reduction, 0)} /></div>
        <table><thead><tr><th>Hourly alarm metric</th><th className="num">Naive baseline</th><th className="num">Contextual (LogPulse)</th></tr></thead>
          <tbody>{row("Alarm hours", (x) => fmt(x.alarm_hours))}{row("False-positive hours", (x) => fmt(x.false_positive_hours))}{row("False-positive rate", (x) => pct(x.false_positive_rate))}
            {row("Recall of alert hours", (x) => pct(x.recall))}{row("Precision", (x) => pct(x.precision))}{row("Alarms per day", (x) => fmt(x.per_day, 2))}</tbody></table>
        <Explain>{r.verdict}</Explain>
        <p className="hint">{r.ground_truth_note}</p>
      </Card>
    </>
  );
}

/* ============================================================================ 16.7 SHAP */
export function Shap() {
  const [t, setT] = useState("");
  const [r, setR] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const load = (q = "") => { setErr(null); api(`/api/shap${q}`).then(setR).catch((e) => setErr(e.message)); };
  useEffect(() => load(), []);
  if (!r) return <Loading err={err} />;
  const bars = r.status === "available" ? [...r.positive, ...r.negative].sort((a: any, b: any) => b.shap - a.shap) : [];
  return (
    <>
      <OriginBanner origin="REAL" />
      <Card title="SHAP explanation of the selected Part 13 model" sub="TreeExplainer on the exact random forest that was evaluated (held-out test rows only).">
        <div className="controls">
          <label className="ctl"><span>Issue time (UTC, test period)</span><input type="datetime-local" value={t} onChange={(e) => setT(e.target.value)} /></label>
          <button className="btn primary" disabled={!t} onClick={() => load(`?t=${encodeURIComponent(t + ":00Z")}`)}>Explain</button>
          <button className="btn" onClick={() => load()}>Highest-probability test row</button>
        </div>
        {err && <div className="card err">{err}</div>}
        {r.status !== "available" ? <div className="notrun">{r.reason}{r.test_period && <> Test period: {tFull(r.test_period[0])} → {tFull(r.test_period[1])}.</>}</div> : (
          <>
            <div className="grid g5 kpis"><Kpi l="Issued at" v={tShort(r.issued_at)} s={`horizon ${r.horizon_min} min`} /><Kpi l="Base value" v={pct(r.base_value)} s="mean RF output on training data" />
              <Kpi l="RF raw probability" v={pct(r.raw_probability)} s={`base + ΣSHAP = ${pct(r.sum_check, 2)}`} /><Kpi l="Calibrated probability" v={pct(r.calibrated_probability)} s={`${r.calibration} calibration`} />
              <Kpi l="Observed" v={r.observed ? "alert followed" : "no alert"} /></div>
            <Legend items={[{ c: C.critical, l: "raises the probability" }, { c: C.s1, l: "lowers the probability" }]} />
            <ResponsiveContainer width="100%" height={Math.max(160, bars.length * 26)}>
              <BarChart data={bars} layout="vertical" margin={{ left: 40, right: 20 }}><CartesianGrid {...gridProps} horizontal={false} vertical />
                <XAxis type="number" {...axisProps} tickFormatter={(v) => v.toFixed(3)} /><YAxis type="category" dataKey="feature" width={150} {...axisProps} />
                <Tooltip formatter={(v: any) => Number(v).toFixed(4)} /><ReferenceLine x={0} stroke="#888" />
                <Bar dataKey="shap" isAnimationActive={false}>{bars.map((b: any) => <Cell key={b.feature} fill={b.shap > 0 ? C.critical : C.s1} />)}</Bar></BarChart>
            </ResponsiveContainer>
            <table><thead><tr><th>Feature</th><th className="num">Value</th><th className="num">SHAP</th></tr></thead>
              <tbody>{bars.map((b: any) => <tr key={b.feature}><td className="mono">{b.feature}</td><td className="num">{fmt(b.value, 3)}</td><td className="num">{b.shap.toFixed(4)}</td></tr>)}</tbody></table>
            <h3>Global importance (mean |SHAP| over 400 test rows)</h3>
            <table><tbody>{r.global.map((g: any) => <tr key={g.feature}><td className="mono">{g.feature}</td><td><div className="bar"><i style={{ width: `${(g.mean_abs_shap / r.global[0].mean_abs_shap) * 100}%` }} /></div></td>
              <td className="num">{g.mean_abs_shap.toFixed(4)}</td></tr>)}</tbody></table>
            <h3>Limitations</h3><ul>{r.limitations.map((l: string) => <li key={l}>{l}</li>)}</ul>
            <p className="hint">Confidence: {r.confidence}. Decision threshold {fmt(r.threshold, 3)}.</p>
          </>)}
      </Card>
    </>
  );
}

/* ============================================================================ 17–20 database, API & security */
const ROUTES: [string, string[]][] = [
  ["Dataset", ["POST /api/dataset/upload", "GET /api/dataset/status", "POST /api/dataset/ingest", "GET /api/dataset/manifest", "GET /api/dataset/statistics"]],
  ["Logs", ["GET /api/logs", "GET /api/logs/{id}", "GET /api/logs/search"]],
  ["Events", ["GET /api/events", "GET /api/events/templates", "GET /api/events/statistics"]],
  ["Anomalies", ["GET /api/anomalies", "GET /api/anomalies/{id}", "POST /api/anomalies/run"]],
  ["Predictions", ["POST /api/predictions/run", "GET /api/predictions", "GET /api/predictions/{id}"]],
  ["Incidents", ["GET /api/incidents", "GET /api/incidents/{id}", "GET /api/incidents/{id}/timeline", "GET /api/incidents/{id}/evidence", "GET /api/incidents/{id}/root-causes"]],
  ["Recommendations", ["GET /api/recommendations", "POST /api/recommendations/{id}/approve", "POST /api/recommendations/{id}/reject", "POST /api/recommendations/{id}/simulate"]],
  ["Agents", ["GET /api/agents", "GET /api/agents/history", "GET /api/agents/stream"]],
  ["Advisor", ["POST /api/advisor/chat"]],
  ["Evaluation", ["POST /api/evaluation/run", "GET /api/evaluation", "GET /api/evaluation/models"]],
  ["Scenarios", ["GET /api/scenarios", "POST /api/scenarios/{id}/run", "GET /api/scenarios/{id}/results"]],
  ["System", ["GET /api/health", "GET /api/system/status"]],
];

export function DbApi() {
  const [s, setS] = useState<any>(null);
  const [a, setA] = useState<any>(null);
  const [job, setJob] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const load = () => { api("/api/system/status").then(setS).catch((e) => setErr(e.message)); api("/api/audit?page_size=15").then(setA); };
  useEffect(load, []);
  const sync = () => post("/api/db/sync").then((j) => { setJob(j); const h = window.setInterval(() => api("/api/db/job").then((j2) => { setJob(j2); if (j2.status !== "running") { window.clearInterval(h); load(); } }), 2000); }).catch((e) => setErr(e.message));
  if (!s) return <Loading err={err} />;
  const db = s.database;
  return (
    <>
      <Card title="Database" sub={db.log_records_policy} right={<button className="btn" onClick={sync} disabled={job?.status === "running"}>{job?.status === "running" ? `Syncing… ${pct(job.progress, 0)} ${job.message}` : "Sync from artefacts"}</button>}>
        {!db.ok ? <div className="card err">{db.error}</div> : (
          <>
            <p className="hint">{db.dialect} · {db.url} · schema {db.schema_version}. Set LOGPULSE_DB_URL to a PostgreSQL URL to migrate.</p>
            <div className="tblgrid">{Object.entries(db.tables).map(([k, v]) => <div key={k}><span className="mono">{k}</span><b>{fmt(v as number)}</b></div>)}</div>
          </>)}
      </Card>
      <div className="grid2">
        <Card title="Runtime">
          <table><tbody>
            <tr><td>Process memory</td><td>{fmt(s.process.rss_mib)} MiB · {s.process.threads} threads · Python {s.process.python}</td></tr>
            <tr><td>Free disk (data dir)</td><td>{s.disk.data_dir_free_gib} GiB</td></tr>
            <tr><td>LLM</td><td>{s.llm.available ? `available (${s.llm.model})` : s.llm.reason}</td></tr>
            <tr><td>Upload limits</td><td>BGL {fmt(s.limits.bgl_upload_bytes / 2 ** 20)} MiB · custom {fmt(s.limits.custom_upload_bytes / 2 ** 20)} MiB · JSON {fmt(s.limits.json_body_bytes / 1024)} KiB</td></tr>
            {s.models.map((m: any) => <tr key={m.artefact}><td className="mono">{m.artefact}</td><td>{fmt(m.size_bytes / 1024)} KiB · {tShort(m.modified)}</td></tr>)}
          </tbody></table>
        </Card>
        <Card title="Audit log (latest)" sub="Every state-changing API call is recorded.">
          <table><tbody>{a?.items.map((x: any) => <tr key={x.id}><td className="mono">{tShort(x.at)}</td><td>{x.action}</td><td>{x.actor}</td><td className="num">{x.status_code ?? ""}</td></tr>)}</tbody></table>
        </Card>
      </div>
      <Card title="REST API (Part 18)" sub="All routes validate input (Pydantic), return paginated envelopes {items, total, page, page_size, pages} for lists, and use 400/404/409/413/422 errors. Interactive schema: /docs.">
        <div className="routes">{ROUTES.map(([g, rs]) => <div key={g}><b>{g}</b>{rs.map((r) => <div key={r} className="mono">{r}</div>)}</div>)}</div>
        <a className="btn" href="/docs" target="_blank" rel="noreferrer">Open OpenAPI docs</a>
      </Card>
    </>
  );
}

