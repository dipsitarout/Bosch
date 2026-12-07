import { useEffect, useMemo, useState } from "react";
import { Bar, BarChart, CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api, fmt } from "../api";
import { axisProps, C, Card, EvidenceTable, gridProps, Kpi, Legend, Loading, OriginBanner, tFull, tShort } from "../components/ui";

const NOV_CLS: Record<string, string> = { NOVEL: "st-critical", RECENT: "st-warning", ESTABLISHED: "st-good" };

export default function EngineTemplates() {
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const [nov, setNov] = useState("ALL");
  const [sort, setSort] = useState<"count" | "first_seen" | "alert_ratio">("count");
  const [sel, setSel] = useState<string | null>(null);
  useEffect(() => { api("/api/engine/templates").then(setD).catch((e) => setErr(e.message)); }, []);

  const rows = useMemo(() => {
    if (!d) return [];
    let r = d.templates.filter((t: any) => (nov === "ALL" || t.novelty.startsWith(nov)) &&
      (!q || t.template.toLowerCase().includes(q.toLowerCase()) || t.event_id.toLowerCase() === q.toLowerCase()));
    r = [...r].sort((a: any, b: any) => sort === "first_seen" ? (a.first_seen ?? "").localeCompare(b.first_seen ?? "") : b[sort] - a[sort]);
    return r;
  }, [d, q, nov, sort]);

  if (!d) return <Loading err={err} />;
  const s = d.summary, p = s.engine.parameters;
  return (
    <>
      <h1>Core engine · Template mining (Drain3)</h1>
      <p className="sub">Every BGL record is assigned to a Drain3 template. Inspect each template's parameters, first and latest occurrence, and novelty.</p>
      <OriginBanner origin="REAL" />
      <div className="grid g5">
        <Kpi l="Templates" v={fmt(s.n_templates)} s={`from ${fmt(s.engine.n_distinct_masked_messages)} distinct masked messages`} />
        <Kpi l="Cover 90% of records" v={fmt(s.coverage.templates_covering_90pct_records)} s="most frequent templates" />
        <Kpi l="Templates with alerts" v={fmt(s.coverage.templates_with_alerts)} />
        <Kpi l="Novel in evaluation period" v={fmt(s.novelty_counts.NOVEL ?? 0)} s={`first seen after ${tShort(s.discovery_end)}`} />
        <Kpi l="Singletons" v={fmt(s.coverage.singleton_templates)} s="seen exactly once" />
      </div>

      <div className="grid g2">
        <Card title="Drain3 configuration" sub="Masking is applied before Drain3 by the tested parser (tests/test_parser.py); Drain3 then clusters the masked messages.">
          <table><tbody>
            {[["Engine", `${p.engine} ${p.drain3_version}`], ["Tree depth", p.depth], ["Similarity threshold", p.similarity_threshold],
              ["Max children per node", p.max_children], ["Max clusters", p.max_clusters ?? "unlimited"],
              ["Parametrise numeric tokens", String(p.parametrize_numeric_tokens)], ["Pre-masking", p.preprocessing_masks.join(" ")],
              ["Drain3 wildcard", p.wildcard], ["Cluster events", Object.entries(s.engine.change_log).map(([k, v]) => `${k}: ${v}`).join(" · ")]]
              .map(([k, v]) => <tr key={k as string}><td className="hint">{k}</td><td className="mono">{String(v)}</td></tr>)}
          </tbody></table>
        </Card>
        <Card title="Template discovery over time" sub="Cumulative number of distinct templates seen. A flat curve means few new message types appear later.">
          <ResponsiveContainer width="100%" height={230}>
            <LineChart data={s.discovery_curve} margin={{ left: 0, right: 12, top: 8 }}>
              <CartesianGrid {...gridProps} /><XAxis dataKey="t" tickFormatter={tShort} {...axisProps} minTickGap={50} /><YAxis {...axisProps} width={44} />
              <Tooltip labelFormatter={tFull} />
              <ReferenceLine x={s.discovery_curve.find((r: any) => r.t >= s.discovery_end)?.t} stroke={C.ink2} strokeDasharray="5 4"
                label={{ value: "evaluation period →", fill: C.ink2, fontSize: 11, position: "insideTopLeft" }} />
              <Line dataKey="templates_seen" name="templates seen" stroke={C.s1} strokeWidth={2} dot={false} isAnimationActive={false} />
            </LineChart>
          </ResponsiveContainer>
        </Card>
      </div>

      <Card title={`Templates (${rows.length})`} right={
        <span style={{ display: "flex", gap: 8 }}>
          <input placeholder="Search text or E-id" value={q} onChange={(e) => setQ(e.target.value)} />
          <select value={nov} onChange={(e) => setNov(e.target.value)}>
            {["ALL", "NOVEL", "RECENT", "ESTABLISHED"].map((x) => <option key={x}>{x}</option>)}</select>
          <select value={sort} onChange={(e) => setSort(e.target.value as any)}>
            <option value="count">sort: count</option><option value="first_seen">sort: first seen</option><option value="alert_ratio">sort: alert ratio</option></select>
        </span>}>
        <div style={{ maxHeight: 420, overflow: "auto" }}>
          <table>
            <thead><tr><th>Event</th><th>Template</th><th className="num">Records</th><th className="num">Alert ratio</th><th className="num">Params</th><th>First seen</th><th>Latest</th><th>Novelty</th></tr></thead>
            <tbody>{rows.map((t: any) => (
              <tr key={t.event_id} className={"clickable" + (sel === t.event_id ? " sel" : "")} onClick={() => setSel(t.event_id)}>
                <td className="mono">{t.event_id}</td><td className="mono msg">{t.template}</td><td className="num">{fmt(t.count)}</td>
                <td className="num">{(t.alert_ratio * 100).toFixed(1)}%</td><td className="num">{t.n_parameters}</td>
                <td className="mono">{tShort(t.first_seen)}</td><td className="mono">{tShort(t.last_seen)}</td>
                <td><span className={`badge ${NOV_CLS[t.novelty.split(" ")[0]] ?? ""}`}>{t.novelty.split(" ")[0]}</span></td>
              </tr>))}</tbody>
          </table>
        </div>
        <p className="hint">Novelty: NOVEL = first seen in the evaluation period (second half); RECENT = first seen in the last 7 days of the discovery period; ESTABLISHED = older. Click a row for details.</p>
      </Card>
      {sel && <TemplateDetail id={sel} key={sel} />}
    </>
  );
}

function TemplateDetail({ id }: { id: string }) {
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { api(`/api/engine/templates/${id}`).then(setD).catch((e) => setErr(e.message)); }, [id]);
  if (!d) return <Loading err={err} />;
  return (
    <Card title={<>Template {d.event_id} <span className="hint">· Drain3 cluster {d.drain3_cluster_id}</span></>}
      right={<span className={`badge ${NOV_CLS[d.novelty.split(" ")[0]] ?? ""}`}>{d.novelty}</span>}>
      <p className="mono" style={{ fontSize: 14, background: "#f4f6f9", padding: 10, borderRadius: 6 }}>{d.template}</p>
      <div className="grid g5">
        <Kpi l="Records" v={fmt(d.count)} s={`${fmt(d.alert_count)} alert-labelled`} />
        <Kpi l="First occurrence" v={tShort(d.first_seen)} s={`line ${fmt(d.first_line)}`} />
        <Kpi l="Latest occurrence" v={tShort(d.last_seen)} s={`line ${fmt(d.last_line)}`} />
        <Kpi l="Active days" v={d.active_days} s={`${fmt(d.nodes)} distinct nodes`} />
        <Kpi l="Distinct masked messages" v={d.drain3_distinct_messages} s="merged by Drain3" />
      </div>
      <div className="grid g2">
        <div>
          <h3>Parameters</h3>
          {d.parameters.length === 0 ? <p className="hint">This template has no variable parts.</p> :
            <table><thead><tr><th>#</th><th>Type</th><th className="num">Distinct (sample)</th><th>Most common values in sample</th></tr></thead>
              <tbody>{d.parameters.map((p: any) => (
                <tr key={p.position}><td>{p.position}</td><td className="mono">{p.type}</td><td className="num">{p.distinct_in_sample}</td>
                  <td className="mono" style={{ fontSize: 11.5 }}>{p.top_values.map((v: any) => `${v.value} (${v.count})`).join(" · ")}</td></tr>))}</tbody></table>}
          <p className="hint">Values extracted from a reproducible random sample of {d.parameter_sample.records_sampled} records ({d.parameter_sample.matched_template} matched the template exactly). {d.parameter_sample.method}.</p>
          {Object.keys(d.categories).length > 0 && <p className="hint">Alert categories: {Object.entries(d.categories).map(([k, v]: any) => `${k} ${fmt(v)}`).join(" · ")}</p>}
        </div>
        <div>
          <h3>Occurrences per day</h3>
          <Legend items={[{ c: C.s1, l: "records" }, { c: C.critical, l: "alert-labelled" }]} />
          <ResponsiveContainer width="100%" height={200}>
            <BarChart data={d.daily} margin={{ left: 0, right: 8, top: 6 }} barGap={0}>
              <CartesianGrid {...gridProps} /><XAxis dataKey="t" tickFormatter={tShort} {...axisProps} minTickGap={40} />
              <YAxis {...axisProps} width={50} scale="log" domain={[1, "auto"]} allowDataOverflow />
              <Tooltip labelFormatter={tFull} />
              <Bar dataKey="count" fill={C.s1} isAnimationActive={false} />
              <Bar dataKey="alerts" fill={C.critical} isAnimationActive={false} />
            </BarChart>
          </ResponsiveContainer>
          <p className="hint">Log scale.</p>
        </div>
      </div>
      <h3>First records</h3><EvidenceTable rows={d.first_records} />
      <h3>Latest records</h3><EvidenceTable rows={d.latest_records} />
    </Card>
  );
}
