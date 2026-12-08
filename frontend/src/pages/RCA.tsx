import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api, fmt } from "../api";
import { LlmNarrative } from "../components/Llm";
import { axisProps, C, Card, EvidenceTable, Explain, Kpi, Legend, Loading, OriginBanner, tFull, tShort, gridProps } from "../components/ui";

const KIND: Record<string, { l: string; c: string }> = {
  hypothesis: { l: "hypothesis", c: C.s7 }, template: { l: "abnormal event (template)", c: C.s1 },
  midplane: { l: "midplane", c: C.s4 }, component: { l: "component", c: C.s5 }, category: { l: "alert category", c: C.s3 },
};

export default function RCA() {
  const [list, setList] = useState<any[] | null>(null);
  const [sp] = useSearchParams();
  const [majorOnly, setMajorOnly] = useState(!sp.get("id"));
  const [inc, setInc] = useState<string>(sp.get("id") ?? "");
  const [lb, setLb] = useState(60);
  const [r, setR] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [node, setNode] = useState<string | null>(null);

  useEffect(() => { api(`/api/rca/incidents?major_only=${majorOnly}`).then((d) => { setList(d.incidents); if (!inc && d.incidents.length) setInc(d.incidents[d.incidents.length - 1].id); }).catch((e) => setErr(e.message)); }, [majorOnly]);
  useEffect(() => {
    if (!inc) return;
    setBusy(true); setR(null); setNode(null); setErr(null);
    api(`/api/rca/analyze?id=${inc}&lookback_min=${lb}`).then(setR).catch((e) => setErr(e.message)).finally(() => setBusy(false));
  }, [inc, lb]);

  if (!list) return <Loading err={err} />;
  return (
    <>
      <h1>Root Cause Analysis</h1>
      <p className="sub">Evidence-driven analysis of one incident from the real BGL records: earliest abnormal event, the sequence that followed, alert-frequency change, recurring templates, related nodes and components, shared patterns, and ranked hypotheses. Every hypothesis comes with supporting and contradicting records.</p>
      <OriginBanner origin="REAL" />
      <Explain><b>All root causes shown here are HYPOTHESES.</b> BGL contains no ground-truth root causes. Hypotheses are ranked by statistical evidence and are never presented as a proven technical cause.</Explain>

      <Card title="Select incident">
        <div className="controls">
          <select value={inc} onChange={(e) => setInc(e.target.value)} style={{ minWidth: 420 }}>
            {list.map((i) => <option key={i.id} value={i.id}>{i.id} · {tShort(i.onset)} · {i.category} · {fmt(i.n_records)} rec · {i.n_midplanes} mp{i.major ? " · MAJOR" : ""} · {i.period}</option>)}
          </select>
          <label><input type="checkbox" checked={majorOnly} onChange={(e) => setMajorOnly(e.target.checked)} /> major incidents only</label>
          <label>Lookback <select value={lb} onChange={(e) => setLb(+e.target.value)}>{[30, 60, 120, 240].map((v) => <option key={v} value={v}>{v} min</option>)}</select></label>
          {busy && <span className="hint">analysing… (a few seconds)</span>}
        </div>
      </Card>
      {err && <p className="err">{err}</p>}
      {r && <Result r={r} inc={inc} lb={lb} node={node} setNode={setNode} />}
    </>
  );
}

function Result({ r, inc, lb, node, setNode }: any) {
  const e = r.earliest_abnormal_event, f = r.alert_frequency;
  const onset = r.incident.onset ?? r.incident.start;
  return (
    <>
      <div className="grid g5">
        <Kpi l="Incident" v={r.incident.id} s={`${r.incident.category} · ${r.incident.major ? "major" : "minor"}`} />
        <Kpi l="Onset" v={tShort(onset)} s={tFull(onset)} />
        <Kpi l="Abnormal events in window" v={fmt(r.sequence.length)} s="Poisson test vs. preceding 24 h" />
        <Kpi l="Hypotheses" v={fmt(r.hypotheses.length)} s="ranked, unverified" />
        <Kpi l="Affected midplanes" v={fmt(r.related.n_affected_midplanes)} s={`${fmt(r.related.n_alerting_nodes)} alerting nodes`} />
      </div>

      <Card title="1 · Earliest relevant abnormal event" sub={r.abnormality_test}>
        {e ? (<>
          <p><b>{e.event_id}</b> <span className="mono">{e.template}</span> ({e.component}) — first at {tFull(e.first)}, <b>{e.min_from_onset} min</b> from onset ({e.relation_to_onset}); {e.records_in_window} records vs. {e.expected_from_24h} expected{e.new_in_24h ? " (not seen in the previous 24 h)" : ` (${e.ratio}×)`}.</p>
          <EvidenceTable rows={[e.record]} />
        </>) : <p className="hint">No template passed the abnormality test in this window.</p>}
        {r.earliest_anomaly_engine_anomaly && <p className="hint">Earliest anomaly-engine anomaly (Part 4) overlapping the lookback: {r.earliest_anomaly_engine_anomaly.id} at {tFull(r.earliest_anomaly_engine_anomaly.start)} ({r.earliest_anomaly_engine_anomaly.min_from_onset} min from onset).</p>}
      </Card>

      <Card title="2 · Sequence of subsequent abnormal events" sub="Time order of first appearance in the analysis window">
        <table>
          <thead><tr><th>#</th><th>Event</th><th>Template</th><th>Component</th><th className="num">Min from onset</th><th className="num">Min after earliest</th><th className="num">Records</th><th className="num">Expected</th><th className="num">Midplanes</th><th className="num">First line</th></tr></thead>
          <tbody>{r.sequence.map((s: any, i: number) => (
            <tr key={s.event_id} className="clickable" onClick={() => setNode(`T:${s.event_id}`)}>
              <td>{i + 1}</td><td>{s.event_id}</td><td className="mono">{s.template.slice(0, 70)}</td><td>{s.component}</td>
              <td className="num">{s.min_from_onset}</td><td className="num">{s.min_from_earliest}</td><td className="num">{fmt(s.records_in_window)}</td>
              <td className="num">{s.expected_from_24h}</td><td className="num">{s.midplanes}</td><td className="num mono">{fmt(s.first_line)}</td></tr>))}</tbody>
        </table>
      </Card>

      <Card title="3 · Change in alert frequency" sub={`24 h baseline ${f.baseline_per_min_24h}/min · lookback ${f.lookback_per_min}/min · first 10 min ${f.first_10min_per_min}/min${f.change_first10_vs_baseline != null ? ` (${f.change_first10_vs_baseline}× baseline)` : ""} · peak ${f.peak_per_min}/min at ${tShort(f.peak_time)}`}>
        <ResponsiveContainer width="100%" height={220}>
          <LineChart data={f.series} margin={{ top: 8, right: 16, bottom: 0, left: 0 }}>
            <CartesianGrid {...gridProps} />
            <XAxis dataKey="t" tickFormatter={tShort} {...axisProps} minTickGap={40} />
            <YAxis {...axisProps} width={44} />
            <Tooltip labelFormatter={(v: any) => tFull(v)} formatter={(v: any) => [`${v} alerts/min`, "Alerts"]} />
            <ReferenceLine x={f.series.find((p: any) => p.t >= onset)?.t} stroke={C.critical} strokeDasharray="4 3" label={{ value: "onset", fill: C.ink2, fontSize: 11 }} />
            <Line dataKey="alerts" stroke={C.s1} strokeWidth={2} dot={false} isAnimationActive={false} />
          </LineChart>
        </ResponsiveContainer>
        <p className="hint">Alert records per minute, {lb} min before onset to at most 120 min after.</p>
      </Card>

      <div className="grid g2">
        <Card title="4 · Recurring templates" sub="Abnormal templates that also appeared in EARLIER incidents (≥ 3 = recurring)">
          <table>
            <thead><tr><th>Event</th><th>Template</th><th className="num">Earlier incidents</th><th className="num">of which major</th><th>Recurring</th></tr></thead>
            <tbody>{r.recurring_templates.map((t: any) => (
              <tr key={t.event_id}><td>{t.event_id}</td><td className="mono">{t.template.slice(0, 50)}</td><td className="num">{t.earlier_incidents}</td><td className="num">{t.earlier_major_incidents}</td><td>{t.recurring ? "yes" : "no"}</td></tr>))}</tbody>
          </table>
        </Card>
        <Card title="5 · Related nodes and components">
          <p><b>{r.related.n_affected_midplanes}</b> midplanes with alerts: <span className="mono">{r.related.affected_midplanes.join(", ")}</span></p>
          <p>Components: {r.related.components.map((c: any) => `${c.component} (${fmt(c.rows ?? c.n ?? c.records ?? 0)})`).join(", ")}</p>
          <p>Categories: {r.related.categories.map((c: any) => `${c.category} (${fmt(c.rows ?? c.n ?? c.records ?? 0)})`).join(", ")}</p>
          <h3>Part 6 node correlations among the affected midplanes</h3>
          {r.related.node_correlations_among_affected.length ? (
            <table><thead><tr><th>A</th><th>B</th><th className="num">phi</th><th>Replicated</th></tr></thead>
              <tbody>{r.related.node_correlations_among_affected.map((n: any) => <tr key={n.id}><td>{n.a}</td><td>{n.b}</td><td className="num">{n.phi}</td><td>{n.replicated ? "yes" : "no"}</td></tr>)}</tbody></table>
          ) : <p className="hint">None stored between these midplanes.</p>}
        </Card>
      </div>

      <Card title="6 · Potentially shared patterns" sub="Part 6 repeated patterns whose events all occur in this window, and Part 6 correlations among the abnormal events (likely same-report pairs excluded)">
        <div className="grid g2">
          <div>
            <h3>Repeated patterns present</h3>
            {r.shared.patterns_present.length ? <table><thead><tr><th>Pattern</th><th>Members</th><th className="num">Discovery</th><th className="num">Evaluation</th></tr></thead>
              <tbody>{r.shared.patterns_present.map((p: any) => <tr key={p.id}><td>{p.id}</td><td>{p.members.join(" → ")}</td><td className="num">{p.occurrences_discovery}</td><td className="num">{p.occurrences_evaluation}</td></tr>)}</tbody></table>
              : <p className="hint">None.</p>}
          </div>
          <div>
            <h3>Correlations among abnormal events</h3>
            {r.shared.correlations_among_abnormal_events.length ? <table><thead><tr><th>Source</th><th>Related</th><th>Method</th><th className="num">Score</th><th>Replicated</th></tr></thead>
              <tbody>{r.shared.correlations_among_abnormal_events.map((c: any) => <tr key={c.id}><td>{c.source}</td><td>{c.related}</td><td>{c.method}</td><td className="num">{c.score}</td><td>{c.replicated ? "yes" : "no"}</td></tr>)}</tbody></table>
              : <p className="hint">None.</p>}
          </div>
        </div>
      </Card>

      <Card title="Evidence graph — click any node to see its original BGL records" sub="Hypotheses → hypothesised trigger events → midplanes / components → alert categories. Edges between events are the abnormal-event sequence and Part 6 correlations.">
        <Graph g={r.graph} sel={node} onSel={setNode} />
        {node && <NodeRecords inc={inc} lb={lb} node={node} />}
      </Card>

      <Card title="7–10 · Ranked root cause hypotheses" sub={r.label}>
        {r.hypotheses.map((h: any) => <Hyp key={h.id} h={h} onSel={() => setNode(`H:${h.id}`)} />)}
      </Card>

      <LlmNarrative path={`/api/llm/rca/${inc}`} title="Plain-language explanation" action="Explain"
        intro="The LLM rewrites the top hypotheses above (with their supporting and contradicting evidence) for an on-call engineer. It sees only this analysis, never raw logs." />

      <Card title="Uncertainty — overall">
        <ul>{r.uncertainty.map((u: string, i: number) => <li key={i}>{u}</li>)}</ul>
        <details><summary>Methodology</summary><pre style={{ whiteSpace: "pre-wrap", fontSize: 12 }}>{r.methodology}</pre></details>
      </Card>
    </>
  );
}

function Hyp({ h, onSel }: { h: any; onSel: () => void }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="card" style={{ marginBottom: 10, borderLeft: `4px solid ${C.s7}` }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", gap: 8 }}>
        <div><span className="badge st-idle">HYPOTHESIS {h.id}</span> <b>{h.hypothesis}</b></div>
        <div className="hint">ranking score {h.ranking_score ?? "—"} · confidence {h.confidence}</div>
      </div>
      <p style={{ margin: "6px 0" }}>{h.explanation}</p>
      <table><tbody>
        <tr><th>Temporal relationship</th><td>{h.temporal_relationship}</td></tr>
        <tr><th>Affected nodes</th><td className="mono">{(h.affected_nodes ?? h.affected_midplanes ?? []).join(", ") || "—"}</td></tr>
        <tr><th>Affected components</th><td>{(h.affected_components ?? []).join(", ") || "—"}</td></tr>
        <tr><th>Related event IDs</th><td>{(h.related_event_ids ?? []).join(", ") || "—"}</td></tr>
        <tr><th>Uncertainty</th><td>{h.uncertainty}</td></tr>
        <tr><th>Recommended investigation</th><td>{Array.isArray(h.recommended_investigation) ? h.recommended_investigation.join(" ") : h.recommended_investigation}</td></tr>
      </tbody></table>
      <div className="grid g2">
        <div><h3>Supporting evidence</h3><ul>{h.supporting_evidence.map((s: string, i: number) => <li key={i}>{s}</li>)}</ul></div>
        <div><h3>Contradicting evidence</h3>{h.contradicting_evidence.length ? <ul>{h.contradicting_evidence.map((s: string, i: number) => <li key={i}>{s}</li>)}</ul> : <p className="hint">None found.</p>}</div>
      </div>
      <button className="btn ghost" onClick={() => setOpen(!open)}>{open ? "Hide" : "Show"} original BGL records ({h.supporting_records.length} supporting, {h.contradicting_records.length} contradicting)</button>
      <button className="btn ghost" onClick={onSel} style={{ marginLeft: 8 }}>Highlight in graph</button>
      {open && (<>
        <h3>Supporting records</h3><EvidenceTable rows={h.supporting_records} />
        <h3>Contradicting records</h3><p className="hint">{h.contradicting_records_note}</p><EvidenceTable rows={h.contradicting_records} />
      </>)}
    </div>
  );
}

function Graph({ g, sel, onSel }: { g: any; sel: string | null; onSel: (s: string) => void }) {
  const W = 1000, H = Math.max(360, 26 * Math.max(...[0, 1, 2, 3].map((l) => g.nodes.filter((n: any) => n.layer === l).length)));
  const P = useMemo(() => {
    const xs = g.nodes.map((n: any) => n.x), ys = g.nodes.map((n: any) => n.y);
    const [x0, x1, y0, y1] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
    const o: Record<string, any> = {};
    g.nodes.forEach((n: any) => { o[n.id] = { ...n, px: 90 + ((n.x - x0) / (x1 - x0 || 1)) * (W - 300), py: 20 + ((n.y - y0) / (y1 - y0 || 1)) * (H - 40) }; });
    return o;
  }, [g, H]);
  const adj = new Set<string>();
  g.edges.forEach((e: any) => { if (e.source === sel) adj.add(e.target); if (e.target === sel) adj.add(e.source); });
  return (
    <div>
      <Legend items={Object.values(KIND).map((k) => ({ c: k.c, l: k.l }))} />
      <svg viewBox={`0 0 ${W} ${H}`} width="100%" style={{ background: "#fbfcfe", borderRadius: 8, border: "1px solid #e7e7e7" }}>
        {g.edges.map((e: any, i: number) => {
          const a = P[e.source], b = P[e.target]; if (!a || !b) return null;
          const on = !sel || e.source === sel || e.target === sel;
          return <line key={i} x1={a.px} y1={a.py} x2={b.px} y2={b.py} stroke={e.rel.startsWith("Part 6") ? C.s2 : "#9aa5b1"} strokeWidth={on && sel ? 2 : 1}
            strokeOpacity={on ? 0.7 : 0.08} strokeDasharray={e.rel === "next abnormal event" ? "4 3" : undefined}><title>{e.rel}</title></line>;
        })}
        {Object.values(P).map((n: any) => {
          const on = !sel || n.id === sel || adj.has(n.id);
          return (
            <g key={n.id} onClick={() => onSel(n.id)} style={{ cursor: "pointer" }} opacity={on ? 1 : 0.2}>
              <circle cx={n.px} cy={n.py} r={10} fill="transparent" />
              <circle cx={n.px} cy={n.py} r={n.kind === "hypothesis" ? 8 : 6} fill={KIND[n.kind]?.c ?? C.neutral} stroke={n.id === sel ? "#14202e" : "#fff"} strokeWidth={n.id === sel ? 2.5 : 1.5} />
              <text x={n.px + 11} y={n.py + 4} fontSize={10.5} fill="#3a4a5e">{n.label}{n.kind === "template" && n.t != null ? ` (${n.t} min)` : ""}</text>
              <title>{n.id}: {n.text}</title>
            </g>
          );
        })}
      </svg>
      <p className="hint">Grey dashed edge: next abnormal event in time. Orange edge: Part 6 correlation. Click a node to list the records behind it.</p>
    </div>
  );
}

function NodeRecords({ inc, lb, node }: { inc: string; lb: number; node: string }) {
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { setD(null); setErr(null); api(`/api/rca/records?id=${inc}&lookback_min=${lb}&node=${encodeURIComponent(node)}`).then(setD).catch((e) => setErr(e.message)); }, [inc, lb, node]);
  if (!d) return <Loading err={err} />;
  return (
    <div style={{ marginTop: 10 }}>
      <h3>Original BGL records — {node} {d.title && d.title !== node.slice(2) ? `· ${d.title}` : ""}</h3>
      {d.label && <p className="hint">{d.label}</p>}
      {d.note && <p className="hint">{d.note}</p>}
      {d.records ? <EvidenceTable rows={d.records} max={40} /> : (<>
        <h4>Supporting</h4><EvidenceTable rows={d.supporting} />
        <h4>Contradicting</h4><p className="hint">{d.contradicting_note}</p><EvidenceTable rows={d.contradicting} />
      </>)}
    </div>
  );
}
