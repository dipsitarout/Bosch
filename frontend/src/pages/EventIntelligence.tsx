import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api, fmt } from "../api";
import { axisProps, C, Card, gridProps, Kpi, Loading, OriginBanner, PageHead, Tabs } from "../components/ui";
import EngineTemplates from "./EngineTemplates";
import EngineFeatures from "./EngineFeatures";

const DOW = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

function TplTable({ rows, max = 400 }: { rows: any[]; max?: number }) {
  return (
    <div className="tablewrap tall">
      <table>
        <thead><tr><th>Event</th><th>Template</th><th className="num">Records</th><th className="num">Alerts</th><th>Top category</th><th>Novelty</th><th>First seen</th><th>Last seen</th><th className="num">Nodes</th></tr></thead>
        <tbody>{rows.slice(0, max).map((t) => (
          <tr key={t.event_id}>
            <td><Link className="mono" to={`/logs?event_id=${t.event_id}`}>{t.event_id}</Link></td>
            <td className="mono msg">{t.template}</td><td className="num">{fmt(t.count)}</td><td className="num">{fmt(t.alert_count)}</td>
            <td>{t.top_category ? <span className="badge st-critical">{t.top_category}</span> : <span className="hint">—</span>}</td>
            <td><span className={`badge ${t.novelty.startsWith("NOVEL") ? "st-warning" : "st-idle"}`}>{t.novelty.split(" ")[0]}</span></td>
            <td className="mono nowrap">{t.first_seen?.slice(0, 10)}</td><td className="mono nowrap">{t.last_seen?.slice(0, 10)}</td><td className="num">{fmt(t.nodes)}</td>
          </tr>))}</tbody>
      </table>
    </div>
  );
}

function Heat({ data, k }: { data: any[]; k: "events" | "alerts" }) {
  const max = Math.max(...data.map((d) => d[k]));
  const cell = (dow: number, h: number) => data.find((d) => d.dow === dow && d.h === h)?.[k] ?? 0;
  return (
    <div className="heat">
      <div className="hrow"><span />{Array.from({ length: 24 }, (_, h) => <span key={h} className="hl">{h % 3 === 0 ? h : ""}</span>)}</div>
      {DOW.map((d, i) => (
        <div className="hrow" key={d}><span className="hl">{d}</span>
          {Array.from({ length: 24 }, (_, h) => {
            const v = cell(i, h);
            return <span key={h} className="hc" title={`${d} ${h}:00 UTC — ${fmt(v)} ${k}`} style={{ background: `rgba(${k === "alerts" ? "220,60,61" : "37,125,224"},${max ? 0.06 + 0.94 * Math.sqrt(v / max) : 0})` }} />;
          })}
        </div>))}
      <p className="hint">Colour intensity = √({k} / max) per UTC hour × weekday cell. Hover a cell for the exact count.</p>
    </div>
  );
}

export default function EventIntelligence() {
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [q, setQ] = useState("");
  useEffect(() => { api("/api/dash/events").then(setD).catch((e) => setErr(e.message)); }, []);
  const filtered = useMemo(() => !d ? [] : d.catalogue.filter((t: any) => !q || `${t.event_id} ${t.template} ${t.top_category ?? ""}`.toLowerCase().includes(q.toLowerCase())), [d, q]);
  if (!d) return <><PageHead title="Event Intelligence" /><Loading err={err} /></>;
  const ds = d.discovery;

  const catalogue = (
    <Card title={`Template catalogue (${filtered.length} of ${d.catalogue.length})`} right={<input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Filter: E12, ddr, KERNDTLB…" />}>
      <TplTable rows={filtered} />
    </Card>
  );
  const freq = (
    <div className="grid g2">
      <Card title="Most frequent event templates" sub="Records per template, top 20">
        <ResponsiveContainer width="100%" height={460}>
          <BarChart data={d.frequent} layout="vertical" margin={{ left: 10 }}>
            <CartesianGrid {...gridProps} horizontal={false} vertical /><XAxis type="number" {...axisProps} tickFormatter={(v) => fmt(v)} />
            <YAxis type="category" dataKey="event_id" {...axisProps} width={48} />
            <Tooltip formatter={(v: any) => fmt(v)} labelFormatter={(l) => { const t = d.frequent.find((x: any) => x.event_id === l); return `${l}: ${t?.template.slice(0, 80)}`; }} />
            <Bar isAnimationActive={false} dataKey="count" name="Records" fill={C.s1} radius={[0, 3, 3, 0]} /></BarChart>
        </ResponsiveContainer>
      </Card>
      <Card title={`Rare events (${d.rare.length})`} sub={`Definition: ${d.definitions.rare}`}><TplTable rows={d.rare} /></Card>
    </div>
  );
  const fresh = (
    <>
      <Card title={`Newly appearing templates — NOVEL (${d.new.length})`} sub={`${d.definitions.new}. Newest first.`}><TplTable rows={d.new} /></Card>
    </>
  );
  const trans = (
    <Card title="Event transitions" sub={d.definitions.transitions}>
      <div className="tablewrap tall"><table>
        <thead><tr><th>ID</th><th>From</th><th></th><th>To</th><th className="num">Lift</th><th className="num">Median Δt</th><th>Replicated</th></tr></thead>
        <tbody>{d.transitions.map((t: any) => (
          <tr key={t.id}><td className="mono hint">{t.id}</td>
            <td><Link className="mono" to={`/logs?event_id=${t.from}`}>{t.from}</Link><div className="hint mono clip">{t.from_template}</div></td><td>→</td>
            <td><Link className="mono" to={`/logs?event_id=${t.to}`}>{t.to}</Link><div className="hint mono clip">{t.to_template}</div></td>
            <td className="num">{t.lift}×</td><td className="num">{t.delta_t_s != null ? `${fmt(t.delta_t_s, 0)} s` : "—"}</td>
            <td>{t.replicated ? <span className="badge st-good">✓ yes</span> : <span className="badge st-idle">no</span>}</td></tr>))}</tbody>
      </table></div>
      <p className="hint">Association, not causation. Lift = P(B follows A) / P(B in any 5-min window).</p>
    </Card>
  );
  const temporal = (
    <>
      <div className="grid g2">
        <Card title="Alert records by hour × weekday (UTC)"><Heat data={d.temporal} k="alerts" /></Card>
        <Card title="All records by hour × weekday (UTC)"><Heat data={d.temporal} k="events" /></Card>
      </div>
      <Card title="Alert category distribution" sub="All 41 categories">
        <ResponsiveContainer width="100%" height={300}>
          <BarChart data={d.categories}><CartesianGrid {...gridProps} /><XAxis dataKey="category" {...axisProps} angle={-50} textAnchor="end" height={80} interval={0} fontSize={10} />
            <YAxis {...axisProps} scale="log" domain={[0.5, "auto"]} width={56} tickFormatter={(v) => fmt(v)} allowDataOverflow />
            <Tooltip formatter={(v: any) => fmt(v)} /><Bar isAnimationActive={false} dataKey="records" name="Alert records" fill={C.critical} radius={[3, 3, 0, 0]} /></BarChart>
        </ResponsiveContainer>
        <p className="hint">Log scale: counts span from {fmt(d.categories.at(-1).records)} to {fmt(d.categories[0].records)} records.</p>
      </Card>
    </>
  );

  return (
    <>
      <PageHead title="Event Intelligence" sub="Drain3 event templates mined from the BGL messages: catalogue, frequency, rare and new events, transitions and temporal patterns." />
      <OriginBanner origin="REAL" />
      <div className="grid g5 kpis">
        <Kpi l="Templates" v={fmt(d.catalogue.length)} s="Drain3 event types" />
        <Kpi l="Rare (≤ 5 records)" v={fmt(d.rare.length)} />
        <Kpi l="Novel (eval. half)" v={fmt(d.new.length)} />
        <Kpi l="Replicated transitions" v={fmt(d.transitions.filter((t: any) => t.replicated).length)} s={`of ${d.transitions.length} shown`} />
        <Kpi l="Alert-bearing templates" v={fmt(d.catalogue.filter((t: any) => t.alert_count > 0).length)} s={ds?.n_templates ? `of ${ds.n_templates}` : undefined} />
      </div>
      <div className="embedded">
        <Tabs tabs={[
          { id: "catalogue", label: "Template catalogue", el: catalogue },
          { id: "frequency", label: "Frequency & rare events", el: freq },
          { id: "new", label: "New templates", el: fresh },
          { id: "transitions", label: "Transitions", el: trans },
          { id: "temporal", label: "Categories & temporal patterns", el: temporal },
          { id: "drain3", label: "Template mining (Drain3)", el: <EngineTemplates /> },
          { id: "features", label: "Feature windows", el: <EngineFeatures /> },
        ]} />
      </div>
    </>
  );
}
