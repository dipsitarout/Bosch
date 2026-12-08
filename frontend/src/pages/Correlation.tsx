import { useEffect, useMemo, useState } from "react";
import { api, fmt } from "../api";
import { C, Card, EvidenceTable, Explain, Kpi, Legend, Loading, OriginBanner, tFull, tShort } from "../components/ui";

const METHODS = ["temporal", "sequence", "category", "node", "component", "parameter", "pattern", "window"];
const M_LABEL: Record<string, string> = {
  temporal: "1 Temporal", sequence: "2 Event sequence", category: "3 Alert category", node: "4 Node (midplane)",
  component: "5 Component", parameter: "6 Shared parameter", pattern: "7 Repeated pattern", window: "8 Common abnormal window",
};
const M_COLOR: Record<string, string> = { temporal: C.s1, sequence: C.s2, category: C.s3, node: C.s4, component: C.s5, parameter: C.s6, pattern: C.s7, window: C.neutral };
const KIND: Record<string, { l: string; c: string }> = {
  T: { l: "template (event)", c: C.s1 }, C: { l: "alert category", c: C.s3 }, M: { l: "midplane", c: C.s4 },
  K: { l: "component", c: C.s5 }, D: { l: "anomaly detector", c: C.neutral },
};
const dt = (s: number | null) => (s == null ? "—" : s < 60 ? `${s.toFixed(1)} s` : s < 3600 ? `${(s / 60).toFixed(1)} min` : `${(s / 3600).toFixed(1)} h`);

export default function Correlation() {
  const [sum, setSum] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [methods, setMethods] = useState<string[]>(METHODS);
  const [repOnly, setRepOnly] = useState(false);
  const [hideSame, setHideSame] = useState(true);
  const [g, setG] = useState<any>(null);
  const [sel, setSel] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const [extras, setExtras] = useState<any>(null);

  useEffect(() => {
    api("/api/corr/summary").then(setSum).catch((e) => setErr(e.message));
    api("/api/corr/extras").then(setExtras).catch(() => null);
  }, []);
  useEffect(() => {
    api(`/api/corr/graph?methods=${methods.join(",")}&replicated_only=${repOnly}&hide_same_report=${hideSame}&max_edges=240`).then(setG).catch((e) => setErr(e.message));
  }, [methods, repOnly, hideSame]);

  if (!sum) return <Loading err={err} />;
  const go = () => {
    const v = q.trim(); if (!v) return;
    const id = /^E\d+$/i.test(v) ? `T:${v.toUpperCase()}` : /^R\w\w-M\d$/i.test(v) ? `M:${v.toUpperCase()}` : v.includes(":") ? v : /^[A-Z_]+$/.test(v) && ["KERNEL", "APP", "MMCS", "DISCOVERY", "HARDWARE", "MONITOR", "LINKCARD", "CMCS", "BGLMASTER", "SERV_NET"].includes(v) ? `K:${v}` : `C:${v.toUpperCase()}`;
    setSel(id);
  };
  return (
    <>
      <h1>Incident Correlation</h1>
      <p className="sub">Eight correlation methods over the real BGL records. Each correlation is mined on the discovery period and re-tested on the evaluation period. Select any event to see everything it relates to, with the original log lines.</p>
      <OriginBanner origin="REAL" />
      <Explain><b>Correlation is not causation.</b> A link means two events appear together or in order more often than chance. It does not show that one causes the other.</Explain>

      <Card title="Correlations by method" sub={`Graph: ${fmt(sum.graph.nodes)} events, ${fmt(sum.graph.edges)} stored correlations (NetworkX). ${fmt(sum.likely_same_report)} pairs are flagged as likely lines of one multi-line report.`}>
        <table>
          <thead><tr><th>Method</th><th>Relationship</th><th className="num">Stored</th><th className="num">Replicated in evaluation period</th></tr></thead>
          <tbody>{METHODS.map((m) => (
            <tr key={m}><td><i style={{ display: "inline-block", width: 10, height: 10, background: M_COLOR[m], borderRadius: 2, marginRight: 6 }} />{M_LABEL[m]}</td>
              <td className="hint">{relText(m)}</td><td className="num">{fmt(sum.counts[m] ?? 0)}</td>
              <td className="num">{sum.replication_rate[m] == null ? "—" : `${(sum.replication_rate[m] * 100).toFixed(0)}%`}</td></tr>))}</tbody>
        </table>
        <details style={{ marginTop: 8 }}><summary>Methods, thresholds and tests</summary><pre style={{ whiteSpace: "pre-wrap", fontSize: 12 }}>{sum.methodology}</pre></details>
      </Card>

      <Card title="Correlation graph — click an event" right={
        <span style={{ display: "flex", gap: 6, alignItems: "center" }}>
          <input placeholder="E179 · KERNDTLB · R41-M0 · KERNEL" value={q} onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => e.key === "Enter" && go()} style={{ width: 230 }} />
          <button className="btn" onClick={go}>Inspect</button>
        </span>}>
        <div className="controls" style={{ marginBottom: 6 }}>
          {METHODS.map((m) => (
            <label key={m} className="ctl" style={{ flexDirection: "row", alignItems: "center", gap: 4 }}>
              <input type="checkbox" checked={methods.includes(m)} onChange={() => setMethods(methods.includes(m) ? methods.filter((x) => x !== m) : [...methods, m])} />
              <span style={{ color: M_COLOR[m] === C.neutral ? undefined : undefined }}>{M_LABEL[m]}</span></label>))}
          <label className="ctl" style={{ flexDirection: "row", alignItems: "center", gap: 4 }}><input type="checkbox" checked={repOnly} onChange={() => setRepOnly(!repOnly)} /><span>replicated only</span></label>
          <label className="ctl" style={{ flexDirection: "row", alignItems: "center", gap: 4 }}><input type="checkbox" checked={hideSame} onChange={() => setHideSame(!hideSame)} /><span>hide same-report pairs</span></label>
        </div>
        <Legend items={[...Object.entries(KIND).map(([, v]) => ({ c: v.c, l: v.l })), ...methods.map((m) => ({ c: M_COLOR[m], l: `edge: ${m}` }))]} />
        {g ? <Overview g={g} sel={sel} onSel={setSel} /> : <p className="hint">Loading…</p>}
        <p className="hint">Strongest correlations per method (up to 240 edges); layout by NetworkX spring_layout. Dashed edges did not replicate in the evaluation period. Click a node to inspect it.</p>
      </Card>

      {sel && <Ego id={sel} key={sel} onSel={setSel} />}

      {extras && <div className="grid g2">
        <Card title={`7 · Repeated patterns (${extras.patterns.length})`} sub="Sequences of distinct events (≤ 10 min) seen ≥ 5 times on ≥ 3 days in the discovery period.">
          <div style={{ maxHeight: 360, overflow: "auto" }}>
            <table><thead><tr><th>ID</th><th>Members (median gap)</th><th className="num">Discovery</th><th className="num">Days</th><th className="num">Evaluation</th></tr></thead>
              <tbody>{extras.patterns.map((p: any) => (
                <tr key={p.id}><td className="mono">{p.id}</td>
                  <td className="mono">{p.members.map((m: string, i: number) => <span key={i}><a href="#" onClick={(e) => { e.preventDefault(); setSel(m); }}>{m.slice(2)}</a>{i < p.members.length - 1 && <span className="hint"> →{dt(p.median_gaps_s[i])}→ </span>}</span>)}</td>
                  <td className="num">{fmt(p.occurrences_discovery)}</td><td className="num">{p.days}</td><td className="num">{fmt(p.occurrences_evaluation)}</td></tr>))}</tbody></table>
          </div>
        </Card>
        <Card title={`8 · Common abnormal windows (${fmt(extras.windows_total)})`} sub="5-min buckets where ≥ 3 abnormal sources coincide (5 anomaly detectors + 10 components with robust z ≥ 4). Most simultaneous first.">
          <div style={{ maxHeight: 360, overflow: "auto" }}>
            <table><thead><tr><th>Start (UTC)</th><th className="num">Length</th><th className="num">Sources</th><th>Abnormal sources</th><th className="num">Alert records (validation)</th></tr></thead>
              <tbody>{extras.windows.slice(0, 80).map((w: any) => (
                <tr key={w.start}><td className="mono">{tShort(w.start)}</td><td className="num">{w.buckets * 5} min</td><td className="num">{w.max_simultaneous}</td>
                  <td style={{ fontSize: 11.5 }}>{w.sources.map((s: string) => <a key={s} href="#" style={{ marginRight: 6 }} onClick={(e) => { e.preventDefault(); setSel(s); }}>{s}</a>)}</td>
                  <td className="num">{fmt(w.alert_records_validation)}</td></tr>))}</tbody></table>
          </div>
        </Card>
      </div>}
    </>
  );
}

function relText(m: string) {
  return ({ temporal: "co-occurs in the same 5-min window", sequence: "is followed by, within 5 min", category: "alert category followed by another within 60 min",
    node: "midplanes alert in the same 5-min window", component: "component activity moves together (lagged)", parameter: "messages share parameter values",
    pattern: "consecutive members of a repeated pattern", window: "abnormal in the same windows" } as any)[m];
}

function Overview({ g, sel, onSel }: { g: any; sel: string | null; onSel: (s: string) => void }) {
  const W = 900, Hh = 560, pad = 30;
  const xs = g.nodes.map((n: any) => n.x), ys = g.nodes.map((n: any) => n.y);
  const [x0, x1, y0, y1] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
  // the scaled screen position must come AFTER ...n, otherwise the raw layout coordinates (in [-1, 1]) overwrite it
  const P = useMemo(() => Object.fromEntries(g.nodes.map((n: any) => [n.id, {
    ...n, x: pad + ((n.x - x0) / (x1 - x0 || 1)) * (W - 2 * pad), y: pad + ((n.y - y0) / (y1 - y0 || 1)) * (Hh - 2 * pad) }])), [g]);
  const adj = new Set<string>();
  if (sel) g.edges.forEach((e: any) => { if (e.source === sel) adj.add(e.target); if (e.target === sel) adj.add(e.source); });
  return (
    <div className="graph-wrap">
      <svg viewBox={`0 0 ${W} ${Hh}`} width="100%" style={{ background: "#fbfcfe", borderRadius: 8, border: "1px solid #e7e7e7" }}>
        {g.edges.map((e: any) => {
          const a = P[e.source], b = P[e.target]; if (!a || !b) return null;
          const on = !sel || e.source === sel || e.target === sel;
          return <line key={e.id} x1={a.x} y1={a.y} x2={b.x} y2={b.y} stroke={M_COLOR[e.method]} strokeWidth={on && sel ? 2 : 1.2}
            strokeOpacity={on ? 0.75 : 0.08} strokeDasharray={e.replicated ? undefined : "4 3"} />;
        })}
        {Object.values(P).map((n: any) => {
          const on = !sel || n.id === sel || adj.has(n.id);
          const r = 4 + Math.min(8, Math.sqrt(n.degree) * 1.6);
          return (
            <g key={n.id} onClick={() => onSel(n.id)} style={{ cursor: "pointer" }} opacity={on ? 1 : 0.18}>
              <circle cx={n.x} cy={n.y} r={r + 2} fill="#fff" />
              <circle cx={n.x} cy={n.y} r={r} fill={KIND[n.kind]?.c ?? C.neutral} stroke={n.id === sel ? "#14202e" : "#fff"} strokeWidth={n.id === sel ? 2.5 : 1} />
              {(n.degree >= 6 || n.id === sel || adj.has(n.id)) && <text x={n.x + r + 3} y={n.y + 4} fontSize={10.5} fill="#3a4a5e">{n.id.slice(2)}</text>}
              <title>{n.id} · {n.degree} links</title>
            </g>
          );
        })}
      </svg>
    </div>
  );
}

function Ego({ id, onSel }: { id: string; onSel: (s: string) => void }) {
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [hide, setHide] = useState(true);
  const [m, setM] = useState("ALL");
  const [ev, setEv] = useState<string | null>(null);
  useEffect(() => { setD(null); api(`/api/corr/node?id=${encodeURIComponent(id)}&hide_same_report=${hide}`).then(setD).catch((e) => setErr(e.message)); }, [id, hide]);
  if (!d) return <Loading err={err} />;
  const rows = d.correlations.filter((r: any) => m === "ALL" || r.method === m);
  const byM = d.correlations.reduce((a: any, r: any) => ({ ...a, [r.method]: (a[r.method] ?? 0) + 1 }), {});
  return (
    <Card title={<>Selected event <span className="mono">{d.node.id}</span> <span className="hint">· {d.node.kind}</span></>}
      right={<label className="ctl" style={{ flexDirection: "row", alignItems: "center", gap: 4 }}><input type="checkbox" checked={hide} onChange={() => setHide(!hide)} /><span>hide same-report pairs</span></label>}>
      <p className="mono" style={{ background: "#f4f6f9", padding: 8, borderRadius: 6 }}>{d.node.label}{d.node.subsystem && <span className="hint"> · {d.node.subsystem}</span>}</p>
      <div className="grid g4">
        <Kpi l="Related events" v={fmt(d.related.length)} /><Kpi l="Correlations" v={fmt(d.correlations.length)} s={Object.entries(byM).map(([k, v]) => `${k} ${v}`).join(" · ")} />
        <Kpi l="In repeated patterns" v={d.patterns.length} /><Kpi l="Abnormal windows" v={d.abnormal_windows.length} />
      </div>
      <div className="tabs" style={{ marginTop: 10 }}>
        {["ALL", ...Object.keys(byM)].map((x) => <button key={x} className={x === m ? "on" : ""} onClick={() => setM(x)}>{x === "ALL" ? "All" : M_LABEL[x]}</button>)}
      </div>
      <div style={{ maxHeight: 420, overflow: "auto" }}>
        <table>
          <thead><tr><th>ID</th><th>Method</th><th>Source → related</th><th>Relationship</th><th className="num">Δt</th><th className="num">Score</th><th>Replicated</th><th /></tr></thead>
          <tbody>{rows.map((r: any) => {
            const other = r.source === id ? r.related : r.source;
            return (
              <tr key={r.correlation_id} className={ev === r.correlation_id ? "sel" : ""}>
                <td className="mono">{r.correlation_id}</td><td>{r.method}</td>
                <td className="mono">{r.source === id ? <b>{r.source.slice(2)}</b> : <a href="#" onClick={(e) => { e.preventDefault(); onSel(other); }}>{r.source.slice(2)}</a>} → {r.related === id ? <b>{r.related.slice(2)}</b> : <a href="#" onClick={(e) => { e.preventDefault(); onSel(other); }}>{r.related.slice(2)}</a>}
                  {r.likely_same_report && <span className="badge st-idle" style={{ marginLeft: 4 }}>same report?</span>}</td>
                <td className="hint">{r.relationship_type}</td><td className="num">{dt(r.delta_t_s)}</td>
                <td className="num" title={r.score_name}>{r.score.toFixed(3)}</td>
                <td>{r.replicated ? <span className="badge st-good">✓ yes</span> : <span className="badge st-idle">✗ no</span>}</td>
                <td><button className="btn ghost" onClick={() => setEv(ev === r.correlation_id ? null : r.correlation_id)}>Evidence</button></td>
              </tr>);
          })}</tbody>
        </table>
      </div>
      {ev && <EvidencePanel id={ev} key={ev} />}
      <p className="hint">Related events: {d.related.slice(0, 40).map((n: any) => <a key={n.id} href="#" style={{ marginRight: 8 }} onClick={(e) => { e.preventDefault(); onSel(n.id); }} title={n.label}>{n.id.slice(2)}</a>)}{d.related.length > 40 && "…"}</p>
    </Card>
  );
}

function EvidencePanel({ id }: { id: string }) {
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { api(`/api/corr/evidence?id=${id}`).then(setD).catch((e) => setErr(e.message)); }, [id]);
  if (!d) return <Loading err={err} />;
  const c = d.correlation;
  return (
    <div className="card" style={{ background: "#fbfcfe" }}>
      <h3>Evidence for {c.correlation_id} — {c.relationship_type}</h3>
      <table><tbody>
        {[["Source event", `${c.source} — ${d.source.label}`], ["Related event", `${c.related} — ${d.related.label}`],
          ["Time difference (median)", dt(c.delta_t_s)], ["Method", c.method], ["Score", `${c.score} (${c.score_name})`],
          ["Replicated in evaluation period", c.replicated ? "yes" : "no"]].map(([k, v]) => <tr key={k}><td className="hint" style={{ width: 220 }}>{k}</td><td className="mono">{v}</td></tr>)}
      </tbody></table>
      <details open><summary>Statistics</summary><pre style={{ fontSize: 11.5, whiteSpace: "pre-wrap" }}>{JSON.stringify(c.evidence, null, 1)}</pre></details>
      <Explain>{d.note}</Explain>
      {d.instances.map((ins: any, i: number) => (
        <div key={i}>
          <p className="hint">Example {i + 1}: source at {tFull(ins.source_time)} → related at {tFull(ins.related_time)} (Δ {dt(ins.delta_s)}){ins.value && <> · shared value <span className="mono">{ins.value}</span></>}</p>
          <EvidenceTable rows={ins.records} max={6} />
        </div>))}
    </div>
  );
}
