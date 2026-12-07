import { useEffect, useMemo, useState } from "react";
import { api, fmt } from "../api";
import { C, Card, Checklist, EvidenceTable, Explain, Kpi, Legend, Loading, Num, OriginBanner, tShort } from "../components/ui";

const KIND: Record<string, { c: string; l: string; shape: "circle" | "square" | "diamond" | "triangle" | "hex" | "star" }> = {
  component: { c: C.s1, l: "Component", shape: "square" },
  template: { c: C.s2, l: "Event template", shape: "circle" },
  midplane: { c: C.s3, l: "Midplane (location)", shape: "diamond" },
  category: { c: C.s4, l: "Alert category", shape: "triangle" },
  anomaly: { c: C.s5, l: "Anomaly", shape: "hex" },
  hypothesis: { c: C.s7, l: "Candidate root cause (hypothesis)", shape: "star" },
};

export default function UC3() {
  const [presets, setPresets] = useState<any[]>([]);
  const [q, setQ] = useState({ incident_id: "", lookback_min: 60, max_focus_min: 120, delta_min: 5 });
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [sel, setSel] = useState<any>(null);
  const [ev, setEv] = useState<any>(null);

  useEffect(() => {
    api("/api/uc3/presets").then((r) => { setPresets(r.presets); if (r.presets[0]) run({ ...q, incident_id: r.presets[0].incident_id }); })
      .catch((e) => setErr(e.message)); /* eslint-disable-next-line */
  }, []);

  const run = async (p = q) => {
    setQ(p); setErr(null); setSel(null); setEv(null);
    try { setD(await api(`/api/uc3/analyze?${new URLSearchParams(Object.entries(p).map(([k, v]) => [k, String(v)]))}`)); }
    catch (e: any) { setErr(e.message); }
  };

  const pick = async (node: any) => {
    setSel(node); setEv(null);
    try { setEv(await api(`/api/uc3/evidence?incident_id=${q.incident_id}&node_id=${encodeURIComponent(node.id)}&lookback_min=${q.lookback_min}&max_focus_min=${q.max_focus_min}`)); }
    catch (e: any) { setEv({ error: e.message }); }
  };

  const related = useMemo(() => {
    if (!d || !sel) return [];
    return d.graph.edges.filter((e: any) => e.source === sel.id || e.target === sel.id);
  }, [d, sel]);

  return (
    <>
      <h1>UC3 · Multiple errors caused by one underlying issue</h1>
      <p className="sub">Groups related abnormal events by the real entities in BGL (event templates, midplanes/nodes, components, alert categories), builds an event-correlation graph and ranks candidate shared causes. No microservices or dependencies are invented; every cause is a hypothesis.</p>
      <OriginBanner origin="REAL" />

      <Card title="Input">
        <div className="controls">
          <label className="ctl"><span>Incident (real, multi-midplane)</span>
            <select value={q.incident_id} onChange={(e) => run({ ...q, incident_id: e.target.value })}>
              {presets.map((p) => <option key={p.incident_id} value={p.incident_id}>{p.incident_id} · {p.category} · {p.onset.slice(0, 16).replace("T", " ")} · {p.midplanes} midplanes · {p.categories} categories</option>)}
            </select></label>
          <Num label="Lookback before onset (min)" value={q.lookback_min} onChange={(v) => setQ({ ...q, lookback_min: v })} />
          <Num label="Max focus after onset (min)" value={q.max_focus_min} onChange={(v) => setQ({ ...q, max_focus_min: v })} />
          <Num label="Correlation window Δ (min)" value={q.delta_min} onChange={(v) => setQ({ ...q, delta_min: v })} />
          <button className="btn" onClick={() => run()}>Analyse</button>
        </div>
      </Card>

      {!d ? <Loading err={err} /> : <>
        <Checklist items={[
          ["Input", `${d.incident.id}: ${tShort(d.window.start)} → ${tShort(d.window.end)}`],
          ["Baseline", "window base rate of each template; discovery-period frequency"],
          ["Algorithms", "co-occurrence · P(B|A) · lift · sequences · NetworkX graph"],
          ["Output", `${d.hypotheses.length} ranked hypotheses`],
          ["Evidence", "click any graph node"],
        ]} />
        <div style={{ height: 14 }} />
        <div className="grid g5">
          <Kpi l="Alert records" v={fmt(d.incident.n_records)} s={d.incident.major ? "major incident" : ""} />
          <Kpi l="Midplanes affected" v={d.incident.n_midplanes} />
          <Kpi l="Alert categories" v={Object.keys(d.incident.categories).length} s={Object.keys(d.incident.categories).slice(0, 3).join(", ")} />
          <Kpi l="First-alert spread" v={`${fmt(d.temporal.first_alert_spread_seconds)} s`} s={d.temporal.simultaneous_onset ? "simultaneous onset" : "staggered"} />
          <Kpi l="Sequence similarity" v={d.sequence_similarity.mean_jaccard == null ? "—" : d.sequence_similarity.mean_jaccard.toFixed(2)} s="mean Jaccard of event bigrams" />
        </div>

        <Card title="Reasoning"><Explain>{d.reasoning}</Explain><p className="hint">{d.disclaimer}</p></Card>

        <Card title="Evidence graph (NetworkX)" sub="Click a node to see its original BGL log records. Edge 'precedes' = co-occurrence association, not causation.">
          <Legend items={Object.values(KIND).map((k) => ({ c: k.c, l: k.l }))} />
          <div className="graph-wrap">
            <Graph g={d.graph} sel={sel} onPick={pick} />
            <div className="side">
              {!sel ? <p className="hint">Select a node.</p> : <>
                <b>{KIND[sel.kind]?.l}: {sel.label}</b>
                {sel.template && <div className="mono" style={{ margin: "4px 0" }}>{sel.template}</div>}
                {sel.text && <div style={{ margin: "4px 0" }}>{sel.text}</div>}
                {sel.records != null && <div className="hint">{fmt(sel.records)} records in window · centrality {sel.centrality}</div>}
                <div style={{ marginTop: 6 }}><b>Relationships</b></div>
                <ul style={{ paddingLeft: 16, margin: "4px 0" }}>{related.map((e: any, i: number) => (
                  <li key={i}>{e.source.split(":")[1]} <i>{e.rel}</i> {e.target.split(":")[1]}{e.lift && ` (P=${e.weight}, lift ${e.lift}, lag ${e.lag_min} min)`}</li>))}</ul>
                <div style={{ marginTop: 6 }}><b>Original log evidence</b></div>
                {!ev ? <p className="hint">Loading…</p> : ev.error ? <p className="err">{ev.error}</p> :
                  ev.records.length === 0 ? <p className="hint">No records.</p> :
                    ev.records.slice(0, 15).map((r: any) => (
                      <div key={r.line_no} className="mono" style={{ borderTop: "1px solid var(--line)", padding: "4px 0", wordBreak: "break-all" }}>
                        <b>#{fmt(r.line_no)}</b> {r.raw}</div>))}
              </>}
            </div>
          </div>
        </Card>

        <Card title="Candidate root causes (ranked hypotheses)" sub="Score = mean of five evidence components with equal weights: earliness, coverage of affected midplanes, downstream events, historical precursor association (discovery period), specificity (rare in normal operation).">
          {d.hypotheses.map((h: any) => (
            <div key={h.id} className={`hyp ${sel?.id === "H:" + h.id ? "sel" : ""}`}>
              <div className="card-h">
                <div><b>{h.id}</b> · {h.hypothesis}</div>
                <span>{h.score != null && <span className="badge idle" style={{ marginRight: 6 }}>score {h.score}</span>}<span className="badge st-warning">confidence: {h.confidence}</span></span>
              </div>
              <div className="hint">{h.label} · {h.temporal_relationship}{h.component ? ` · component ${h.component}` : ""}</div>
              <div className="grid g2">
                <div><b style={{ fontSize: 12 }}>Supporting evidence</b><ul className="pro">{h.supporting_evidence.map((x: string) => <li key={x}>{x}</li>)}</ul></div>
                <div><b style={{ fontSize: 12 }}>Contradicting evidence</b><ul className="con">{h.contradicting_evidence.length ? h.contradicting_evidence.map((x: string) => <li key={x}>{x}</li>) : <li>None found.</li>}</ul></div>
              </div>
              {h.components && <div className="hint">{Object.entries(h.components).map(([k, v]: any) => `${k} ${v}`).join(" · ")}</div>}
              <div style={{ fontSize: 13 }}><b>Explanation:</b> {h.explanation}</div>
              <div style={{ fontSize: 13 }}><b>Recommended investigation:</b> {h.recommended_investigation}</div>
              {h.related_event_ids?.length > 0 && <div className="hint">Related events: {h.related_event_ids.join(", ")} · affected midplanes: {(h.affected_midplanes ?? []).slice(0, 8).join(", ")}</div>}
            </div>))}
        </Card>

        <div className="grid g2">
          <Card title="Event correlations" sub={`P(target within Δ=${d.window.delta_min} min | source) ≥ 0.5 and lift ≥ 1.5.`}>
            <div style={{ maxHeight: 320, overflow: "auto" }}>
              <table><thead><tr><th>Source</th><th>Related</th><th className="num">P(B|A)</th><th className="num">Lift</th><th className="num">Δt first (min)</th></tr></thead>
                <tbody>{d.correlations.slice(0, 40).map((p: any, i: number) => (
                  <tr key={i}><td className="mono">{p.source}</td><td className="mono">{p.target}</td><td className="num">{p.p_target_given_source}</td><td className="num">{p.lift}</td><td className="num">{p.first_lag_min}</td></tr>))}</tbody></table>
            </div>
          </Card>
          <Card title="Timestamp proximity — first occurrence of each event">
            <div style={{ maxHeight: 320, overflow: "auto" }}>
              <table><thead><tr><th>Event</th><th>Template</th><th className="num">min vs onset</th><th className="num">Midplanes</th></tr></thead>
                <tbody>{d.temporal.template_first_occurrence.map((t: any) => (
                  <tr key={t.event_id}><td className="mono">{t.event_id}{t.alert && <span className="badge st-critical" style={{ marginLeft: 4 }}>alert</span>}</td>
                    <td className="mono">{t.template.slice(0, 60)}</td><td className="num">{t.minutes_from_onset}</td><td className="num">{t.midplanes}</td></tr>))}</tbody></table>
            </div>
          </Card>
        </div>

        <div className="grid g3">
          <Card title="Repeated event sequences" sub="Consecutive first-occurrence pairs seen on ≥2 midplanes.">
            <table><tbody>{d.repeated_sequences.length === 0 && <tr><td>None repeated.</td></tr>}
              {d.repeated_sequences.map((r: any, i: number) => <tr key={i}><td className="mono">{r.sequence.join(" → ")}</td><td className="num">{r.midplanes} midplanes</td></tr>)}</tbody></table>
          </Card>
          <Card title="Grouped by component">
            <table><thead><tr><th>Component</th><th className="num">Records</th><th className="num">Templates</th><th className="num">Midplanes</th></tr></thead>
              <tbody>{d.groups.components.map((c: any) => <tr key={c.component}><td>{c.component}</td><td className="num">{fmt(c.records)}</td><td className="num">{c.templates}</td><td className="num">{c.midplanes}</td></tr>)}</tbody></table>
          </Card>
          <Card title="Shared alert categories">
            <table><thead><tr><th>Category</th><th className="num">Records</th><th className="num">Midplanes</th><th>First</th></tr></thead>
              <tbody>{d.groups.categories.map((c: any) => <tr key={c.category}><td className="mono">{c.category}</td><td className="num">{fmt(c.records)}</td><td className="num">{c.midplanes}</td><td className="mono">{tShort(c.first)}</td></tr>)}</tbody></table>
          </Card>
        </div>

        <Card title="Recommended next steps"><ol>{d.next_steps.map((s: string) => <li key={s} style={{ marginBottom: 6 }}>{s}</li>)}</ol></Card>
        {ev?.records && sel && <Card title={`Evidence records for ${sel.label}`}><EvidenceTable rows={ev.records} /></Card>}
      </>}
    </>
  );
}

function Shape({ shape, r, fill, stroke }: { shape: string; r: number; fill: string; stroke: string }) {
  const p = (pts: number[][]) => pts.map((x) => x.join(",")).join(" ");
  if (shape === "square") return <rect x={-r} y={-r} width={2 * r} height={2 * r} rx={2} fill={fill} stroke={stroke} strokeWidth={2} />;
  if (shape === "diamond") return <polygon points={p([[0, -r * 1.25], [r * 1.25, 0], [0, r * 1.25], [-r * 1.25, 0]])} fill={fill} stroke={stroke} strokeWidth={2} />;
  if (shape === "triangle") return <polygon points={p([[0, -r * 1.3], [r * 1.2, r], [-r * 1.2, r]])} fill={fill} stroke={stroke} strokeWidth={2} />;
  if (shape === "hex") return <polygon points={p([0, 1, 2, 3, 4, 5].map((i) => [r * 1.15 * Math.cos(i * Math.PI / 3), r * 1.15 * Math.sin(i * Math.PI / 3)]))} fill={fill} stroke={stroke} strokeWidth={2} />;
  if (shape === "star") return <polygon points={p(Array.from({ length: 10 }, (_, i) => { const rr = i % 2 ? r * 0.6 : r * 1.5; const a = -Math.PI / 2 + i * Math.PI / 5; return [rr * Math.cos(a), rr * Math.sin(a)]; }))} fill={fill} stroke={stroke} strokeWidth={2} />;
  return <circle r={r} fill={fill} stroke={stroke} strokeWidth={2} />;
}

function Graph({ g, sel, onPick }: { g: any; sel: any; onPick: (n: any) => void }) {
  const W = 820, H = 560, pad = 40;
  const xs = g.nodes.map((n: any) => n.x), ys = g.nodes.map((n: any) => n.y);
  const [x0, x1, y0, y1] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
  const X = (x: number) => pad + ((x - x0) / (x1 - x0 || 1)) * (W - 2 * pad);
  const Y = (y: number) => pad + ((y - y0) / (y1 - y0 || 1)) * (H - 2 * pad);
  const pos = new Map(g.nodes.map((n: any) => [n.id, [X(n.x), Y(n.y)]]));
  const near = new Set<string>();
  if (sel) g.edges.forEach((e: any) => { if (e.source === sel.id) near.add(e.target); if (e.target === sel.id) near.add(e.source); });
  return (
    <svg viewBox={`0 0 ${W} ${H}`} width="100%" role="img" aria-label="Event correlation graph">
      <defs><marker id="arr" viewBox="0 0 10 10" refX="16" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="#9aa5b1" /></marker></defs>
      {g.edges.map((e: any, i: number) => {
        const a: any = pos.get(e.source), b: any = pos.get(e.target);
        if (!a || !b) return null;
        const on = sel && (e.source === sel.id || e.target === sel.id);
        return <line key={i} x1={a[0]} y1={a[1]} x2={b[0]} y2={b[1]} stroke={on ? "#14202e" : e.rel === "precedes" ? "#9aa5b1" : "#d5dbe2"}
          strokeWidth={on ? 2 : e.rel === "precedes" ? 1.2 + 2 * (e.weight ?? 0) : 1} strokeDasharray={e.rel.startsWith("explains") ? "4 3" : undefined}
          markerEnd={e.rel === "precedes" ? "url(#arr)" : undefined} opacity={sel && !on ? 0.25 : 1} />;
      })}
      {g.nodes.map((n: any) => {
        const [x, y]: any = pos.get(n.id); const k = KIND[n.kind]; const r = 6 + Math.min(10, Math.sqrt(n.centrality * 300));
        const dim = sel && sel.id !== n.id && !near.has(n.id);
        return (
          <g key={n.id} transform={`translate(${x},${y})`} onClick={() => onPick(n)} style={{ cursor: "pointer" }} opacity={dim ? 0.3 : 1}>
            <title>{k?.l}: {n.label}{n.template ? " — " + n.template : ""}{n.text ? " — " + n.text : ""}</title>
            <circle r={r + 8} fill="transparent" />
            <Shape shape={k?.shape ?? "circle"} r={r} fill={k?.c ?? C.neutral} stroke={sel?.id === n.id ? "#14202e" : "#fff"} />
            <text y={-r - 6} textAnchor="middle" fontSize={10.5} fill="#333">{n.label}</text>
          </g>);
      })}
    </svg>
  );
}
