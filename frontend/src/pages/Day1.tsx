import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api, bytes, fmt } from "../api";
import { axisProps, C, Card, gridProps, Kpi, Legend, tFull } from "../components/ui";
import { JobBar, useEvalJob } from "./Evaluation13";

const pct = (v: any, d = 1) => (v == null ? "—" : `${(Number(v) * 100).toFixed(d)}%`);
const Ev = ({ lines }: { lines?: number[] }) => lines?.length ? <span className="evl">{lines.map((l) => <Link key={l} to={`/logs?line=${l}`} title="Open in Log Explorer">#{l}</Link>)}</span> : <span className="hint">—</span>;

function Step({ n, title, done, children }: { n: number; title: string; done: boolean; children: any }) {
  return (
    <div className="card step">
      <div className="sn">{n}</div>
      <div style={{ minWidth: 0 }}>
        <div className="card-h"><h2>Step {n} — {title}</h2>{done ? <span className="badge st-good">✓ complete</span> : <span className="badge st-idle">○ not run</span>}</div>
        {children}
      </div>
    </div>
  );
}

export default function Day1() {
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const load = () => api("/api/day1").then((r) => { setD(r); if (r.job?.status === "running") setJob(r.job); }).catch((e) => setErr(e.message));
  const { job, setJob, start } = useEvalJob("day1", load);
  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);
  if (err) return <div className="card err">{err}</div>;
  if (!d) return <div className="card hint">Loading…</div>;
  const bar = <JobBar job={job} start={start} label={d.available ? "Re-run Day-1 workflow" : "Run Day-1 workflow"} />;
  if (!d.available) return <Card title="Day 1 — build the system's eyes" right={bar}><div className="notrun"><b>Not run.</b> Run the workflow to generate the Day-1 findings from the ingested BGL data (≈ 20 s).</div></Card>;
  const r = d.report; const [s1, s2, s3, s4, s5] = [1, 2, 3, 4, 5].map((i) => r.steps[`step${i}`]);
  return (
    <>
      <Card title="Day 1 — build the system's eyes" right={bar}
        sub={`Generated ${tFull(r.generated_at)} in ${r.runtime_seconds} s. Every finding links to the original BGL.log lines (#n → Log Explorer).`}>
        <div className="controls">
          <a className="btn ghost" href="/api/day1/report.md" download>⇩ Findings report (Markdown)</a>
          <a className="btn ghost" href="/api/day1/catalogue.csv" download>⇩ Event catalogue (CSV)</a>
        </div>
      </Card>

      <Step n={1} title="Ingest and explore" done>
        <div className="grid g5 kpis">
          <Kpi l="File" v={<span style={{ fontSize: 15 }}>{s1.file.name}</span>} s={`${bytes(s1.file.size_bytes)} · SHA-256 ${s1.file.sha256.slice(0, 10)}… ✓`} />
          <Kpi l="Records" v={fmt(s1.record_counts.lines)} s={`${fmt(s1.record_counts.normal)} normal · ${fmt(s1.record_counts.alert)} alert (${pct(s1.record_counts.alert_rate, 2)})`} />
          <Kpi l="Alert categories" v={s1.alert_categories.count} />
          <Kpi l="Nodes" v={fmt(s1.nodes.distinct_nodes)} s={`${s1.nodes.distinct_midplanes} midplanes`} />
          <Kpi l="Time span (UTC)" v={<span style={{ fontSize: 14 }}>{String(s1.timestamps.first?.utc).slice(0, 10)} → {String(s1.timestamps.last?.utc).slice(0, 10)}</span>}
            s={`${s1.timestamps.missing} missing · ${fmt(s1.timestamps.out_of_order_lines)} out of order`} />
        </div>
        <div className="grid g2">
          <div><h3>Record structure</h3><table className="kv"><tbody>{s1.structure.map((f: any) => <tr key={f.field}><th>{f.field}</th><td>{f.meaning}</td></tr>)}</tbody></table></div>
          <div>
            <h3>Alert categories (top 10)</h3>
            <table><thead><tr><th>Category</th><th className="num">Records</th><th className="num">Share</th><th>Evidence</th></tr></thead>
              <tbody>{s1.alert_categories.top.map((c: any) => <tr key={c.category}><td className="mono">{c.category}</td><td className="num">{fmt(c.records)}</td><td className="num">{pct(c.share)}</td><td><Ev lines={s1.alert_categories.evidence[c.category]} /></td></tr>)}</tbody></table>
            <h3>Node identifiers</h3>
            <p className="tight">{s1.nodes.format}. {fmt(s1.nodes.null_location_in_source)} records carry the literal location <span className="mono">NULL</span> in the source ({s1.nodes.null_location_note}) <Ev lines={s1.nodes.null_location_evidence} />; {s1.nodes.missing_node} had an unparseable location.</p>
            <h3>Data quality</h3>
            <p className="tight">Parse status: {Object.entries(s1.quality.parse_status).map(([k, v]: any) => `${k} ${fmt(v)}`).join(" · ")}. Decode errors {fmt(s1.quality.decode_errors)}. Duplicate raw lines {fmt(s1.quality.duplicate_raw_lines)}.
              Epoch vs text timestamp inconsistencies: {fmt(s1.timestamps.epoch_vs_text_inconsistent)}. Missing-node examples <Ev lines={s1.quality.missing_node_evidence} />, recovered <Ev lines={s1.quality.recovered_evidence} />.</p>
          </div>
        </div>
      </Step>

      <Step n={2} title="Parse and structure logs" done>
        <div className="grid g2">
          <div>
            <table className="kv"><tbody>
              <tr><th>Alert labels</th><td>{s2.labels.alert_flag}; category = {s2.labels.alert_category}</td></tr>
              <tr><th>Timestamps</th><td>{s2.timestamps}</td></tr>
              <tr><th>Nodes</th><td>{s2.nodes}</td></tr>
              <tr><th>Templates</th><td>{s2.templates.engine} · {s2.templates.count} templates · event IDs {s2.templates.event_ids}</td></tr>
              <tr><th>Parameters</th><td>{s2.templates.parameter_slots_by_type ? Object.entries(s2.templates.parameter_slots_by_type).map(([k, v]: any) => `${k}: ${v}`).join(" · ") : "—"}</td></tr>
              <tr><th>Storage</th><td>{s2.storage.format} · {s2.storage.size_mib} MiB</td></tr>
            </tbody></table>
          </div>
          <div>
            <h3>Example — line <Link to={`/logs?line=${s2.example.line_no}`}>#{s2.example.line_no}</Link></h3>
            <div className="mono raw block">{s2.example.raw}</div>
            <p className="tight" style={{ marginTop: 6 }}>→ <b>{s2.example.event_id}</b> <span className="mono">{s2.example.template}</span> · node {s2.example.node} · {s2.example.level} · {s2.example.alert_category ?? "normal"}</p>
            <details style={{ marginTop: 8 }}><summary>Structured columns ({s2.parsed_fields.length})</summary>
              <p className="mono hint">{s2.parsed_fields.map((c: any) => `${c.column} ${c.type}`).join(" · ")}</p></details>
          </div>
        </div>
      </Step>

      <Step n={3} title="Discover key events and metrics" done>
        <div className="grid g2">
          <div>
            <h3>Most frequent events (top 5 = {pct(s3.event_frequencies.top5_share)} of all records)</h3>
            <table><thead><tr><th>Event</th><th className="num">Records</th><th className="num">Alert ratio</th><th>Template</th></tr></thead>
              <tbody>{s3.event_frequencies.top.slice(0, 10).map((t: any) => <tr key={t.event_id}><td><Link className="mono" to={`/logs?event_id=${t.event_id}`}>{t.event_id}</Link></td><td className="num">{fmt(t.count)}</td><td className="num">{t.alert_ratio}</td><td><span className="mono clip" style={{ maxWidth: 260 }}>{t.template}</span></td></tr>)}</tbody></table>
            <h3>Important alert categories — {s3.important_categories.rule}</h3>
            <table><thead><tr><th>Category</th><th className="num">Major inc.</th><th className="num">Incidents</th><th className="num">Records</th><th className="num">Nodes</th></tr></thead>
              <tbody>{s3.important_categories.top.slice(0, 8).map((c: any) => <tr key={c.category}><td className="mono">{c.category}</td><td className="num">{c.major_incidents_led}</td><td className="num">{c.incidents_led}</td><td className="num">{fmt(c.records)}</td><td className="num">{fmt(c.nodes)}</td></tr>)}</tbody></table>
          </div>
          <div>
            <h3>Baseline behaviour per 5-min bucket ({s3.baseline.period})</h3>
            <table><thead><tr><th>Metric</th><th className="num">Median</th><th className="num">p95</th><th className="num">p99</th><th className="num">Non-zero</th></tr></thead>
              <tbody>{Object.entries(s3.baseline.per_5min_bucket).map(([k, v]: any) => <tr key={k}><td>{k}</td><td className="num">{fmt(v.median, 1)}</td><td className="num">{fmt(v.p95, 1)}</td><td className="num">{fmt(v.p99, 1)}</td><td className="num">{pct(v.share_nonzero)}</td></tr>)}</tbody></table>
            <p className="hint">Busiest hour {s3.baseline.busiest_hour_utc}:00 UTC, quietest {s3.baseline.quietest_hour_utc}:00 UTC (mean records per 5-min bucket). Alert-bearing templates: {s3.alert_ratios.alert_bearing_templates}, of which {s3.alert_ratios.pure_alert_templates} are always alerts.</p>
            <h3>Temporal trend (monthly)</h3>
            <ResponsiveContainer width="100%" height={170}>
              <BarChart data={s3.temporal_trend}><CartesianGrid {...gridProps} /><XAxis dataKey="month" {...axisProps} /><YAxis {...axisProps} width={56} tickFormatter={(v) => fmt(v)} />
                <Tooltip formatter={(v: any) => fmt(v)} />
                <Bar dataKey="records" name="Records" fill={C.s1} radius={[2, 2, 0, 0]} isAnimationActive={false} />
                <Bar dataKey="alerts" name="Alert records" fill={C.critical} radius={[2, 2, 0, 0]} isAnimationActive={false} /></BarChart>
            </ResponsiveContainer>
            <Legend items={[{ c: C.s1, l: "All records" }, { c: C.critical, l: "Alert records" }]} />
            <h3>Repeated event patterns</h3>
            <table><tbody>{s3.repeated_patterns.slice(0, 6).map((p: any) => <tr key={p.id}><td className="mono">{p.id}</td><td className="mono">{p.events.join(" → ")}</td><td className="num">{fmt(p.occurrences)}×</td><td className="num">{p.days} days</td><td>{p.replicated_in_evaluation ? <span className="badge st-good">replicated</span> : <span className="badge st-idle">not replicated</span>}</td></tr>)}</tbody></table>
          </div>
        </div>
      </Step>

      <Step n={4} title="Detect early anomalies" done>
        <table><thead><tr><th>Family</th><th>Detector</th><th>Metric</th><th className="num">Anomalies (eval. half)</th><th>Strongest (evaluation half)</th></tr></thead>
          <tbody>{s4.detectors.map((x: any) => (
            <tr key={x.detector}><td><span className="badge st-idle">{x.family}</span></td><td className="mono">{x.detector}</td><td>{x.metric}</td><td className="num">{fmt(x.anomalies_evaluation_half)}</td>
              <td>{x.top.slice(0, 2).map((a: any) => <div key={a.id} className="hint" style={{ margin: "0 0 4px" }}><b>{a.start.slice(0, 16).replace("T", " ")}</b> {a.severity} · {a.explanation.slice(0, 120)} <Ev lines={a.evidence_lines} /></div>)}</td></tr>))}</tbody></table>
        <div className="grid g3" style={{ marginTop: 14 }}>
          <div><h3>Alert bursts ({s4.bursts.count})</h3><p className="hint">{s4.bursts.rule}</p>
            <table><tbody>{s4.bursts.top.slice(0, 6).map((b: any) => <tr key={b.start}><td className="mono">{b.start.slice(0, 16).replace("T", " ")}</td><td className="num">{fmt(b.alerts)}</td><td><Ev lines={b.evidence_lines.slice(0, 1)} /></td></tr>)}</tbody></table></div>
          <div><h3>Rare events ({s4.rare_events.count})</h3><p className="hint">{s4.rare_events.rule}; {s4.rare_events.first_seen_in_evaluation_half} first seen in the evaluation half, {s4.rare_events.with_alert} with alert labels.</p>
            <table><tbody>{s4.rare_events.items.slice(0, 6).map((x: any) => <tr key={x.event_id}><td className="mono">{x.event_id}</td><td className="mono clip" style={{ maxWidth: 200 }}>{x.template}</td><td className="num">{x.records}</td><td><Ev lines={x.evidence_lines} /></td></tr>)}</tbody></table></div>
          <div><h3>Unusual temporal patterns ({s4.unusual_temporal.count} of {fmt(s4.unusual_temporal.hours_examined)} h)</h3><p className="hint">{s4.unusual_temporal.rule}</p>
            <table><tbody>{s4.unusual_temporal.top.slice(0, 6).map((x: any) => <tr key={x.hour_start}><td className="mono">{x.hour_start.slice(0, 13).replace("T", " ")}h</td><td className="num">{fmt(x.records)} vs {fmt(x.typical_for_this_hour_of_week, 0)}</td><td className="num">z {x.robust_z}</td><td><Ev lines={x.evidence_lines.slice(0, 1)} /></td></tr>)}</tbody></table></div>
        </div>
      </Step>

      <Step n={5} title="Summarise findings" done>
        <h3>Dataset summary</h3><p className="tight">{s5.dataset_summary}</p>
        <div className="grid g2">
          <div><h3>Alert statistics</h3><p className="tight">Top categories: {s5.alert_statistics.by_category_top.map((c: any) => `${c.category} ${pct(c.share)}`).join(", ")}. Most incident-relevant: {s5.alert_statistics.important_categories.map((c: any) => c.category).join(", ")}. {s5.alert_statistics.alert_bearing_templates} of {s5.event_catalogue.templates} templates ever carry an alert label.</p>
            <h3>Anomaly report</h3><p className="tight">{s5.anomaly_report.detectors.map((x: any) => `${x.detector} ${x.anomalies_evaluation_half}`).join(" · ")} anomalies in the evaluation half; {s5.anomaly_report.bursts} alert bursts; {s5.anomaly_report.rare_events} rare templates; {s5.anomaly_report.unusual_hours} unusual hours.</p></div>
          <div><h3>Early-warning report</h3>
            {s5.early_warning_report ? <p className="tight">{s5.early_warning_report.model} (Part 13 test period): {s5.early_warning_report.warned} of {s5.early_warning_report.fresh_episodes} fresh alert episodes were warned before they started
              (median lead {s5.early_warning_report.median_lead_min} min), {s5.early_warning_report.missed} were missed, {Number(s5.early_warning_report.false_warnings_per_day).toFixed(2)} false warnings per day.
              Test PR-AUC {Number(s5.early_warning_report.test_pr_auc).toFixed(3)} vs base rate {pct(s5.early_warning_report.test_prevalence)}. <Link to="/evaluation">Full evaluation →</Link></p>
              : <div className="notrun"><b>Not evaluated.</b> {s5.early_warning_status}</div>}
            <h3>Evidence references</h3><p className="tight">{s5.evidence_references}</p></div>
        </div>
      </Step>
    </>
  );
}
