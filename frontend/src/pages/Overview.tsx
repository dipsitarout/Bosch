import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Area, AreaChart, Bar, BarChart, CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api, fmt } from "../api";
import { axisProps, C, Card, gridProps, Kpi, Legend, Loading, OriginBanner, PageHead, Tabs, tFull } from "../components/ui";
import Day1 from "./Day1";
import { E2EDemo } from "./Advanced";

const pct = (v: number, d = 1) => `${(v * 100).toFixed(d)}%`;
const day = (s: string) => s?.slice(5);
const ACT_ICON: Record<string, string> = { anomaly: "◆", prediction: "◔", pattern: "✦", rca: "⌖", recommendation: "➜" };
const ACT_LINK: Record<string, string> = { anomaly: "/anomaly", prediction: "/predict", pattern: "/events?tab=new", rca: "/rca", recommendation: "/recommendations" };

function Chart({ title, sub, children, h = 200, foot }: { title: string; sub?: string; children: any; h?: number; foot?: any }) {
  return (
    <div className="card chart">
      <div className="card-h"><h2>{title}</h2></div>
      {sub && <p className="hint">{sub}</p>}
      <ResponsiveContainer width="100%" height={h}>{children}</ResponsiveContainer>
      {foot}
    </div>
  );
}

function Dashboard() {
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { api("/api/dash/overview").then(setD).catch((e) => setErr(e.message)); }, []);
  if (!d) return <Loading err={err && `${err}. Process BGL.log under System Settings → Dataset Setup.`} />;
  const k = d.kpis;
  const s = d.series;
  const ts = d.test_start.slice(0, 10);
  const testLine = <ReferenceLine x={ts} stroke={C.ink2} strokeDasharray="4 3" label={{ value: "test period →", fill: C.ink2, fontSize: 10, position: "insideTopRight" }} />;
  const xa = <XAxis dataKey="day" {...axisProps} tickFormatter={day} minTickGap={40} />;
  const maxC = Math.max(...d.components.map((c: any) => c.records));

  return (
    <>
      <p className="sub">BlueGene/L system state as of the last record in the dataset (<b>{tFull(d.now)}</b>). {d.now_note}.</p>

      <div className="grid g6 kpis">
        <Kpi l="Dataset status" v={<span className="badge st-good">✓ {k.dataset_status}</span>} s={<span className="mono">SHA-256 {k.sha256.slice(0, 10)}…</span>} />
        <Kpi l="Total logs" v={fmt(k.total_logs)} s="lines in BGL.log" />
        <Kpi l="Normal records" v={fmt(k.normal_records)} s="label '-'" />
        <Kpi l="Alert records" v={fmt(k.alert_records)} s="non-'-' BGL label" />
        <Kpi l="Alert rate" v={pct(k.alert_rate, 2)} s="alerts / all lines" />
        <Kpi l="Incidents" v={fmt(k.incidents)} s={`${k.major_incidents} major`} />
        <Kpi l="Active anomalies" v={fmt(k.active_anomalies)} s={`last 24 h · ${k.reference_detector}`} />
        <Kpi l="High-risk windows" v={fmt(k.high_risk_windows_last_24h)} s={`last 24 h (5-min) · ${fmt(k.high_risk_windows_test_period)} in test period`} />
        <Kpi l="Nodes affected" v={fmt(k.nodes_affected)} s={`of ${fmt(k.nodes_total)} reporting locations`} />
        <Kpi l="Anomalies (eval. half)" v={fmt(k.anomalies_evaluation_period)} s="reference detector" />
        <Kpi l="Model status" v={<span className={`badge ${k.model_status.status === "READY" ? "st-good" : "st-warning"}`}>{k.model_status.status === "READY" ? "✓" : "!"} {k.model_status.status}</span>}
          s={`${Object.values(k.model_status).filter((v: any) => v?.present).length} artefacts present`} />
        <Kpi l="Last analysis" v={<span style={{ fontSize: 14 }}>{k.last_analysis?.slice(0, 16).replace("T", " ")}</span>} s="risk report generated (wall clock, UTC)" />
      </div>

      <div className="grid g2">
        <Chart title="Alert frequency over time" sub="Alert records per day · square-root scale so that days other than the June burst stay visible">
          <AreaChart data={s}><CartesianGrid {...gridProps} />{xa}<YAxis {...axisProps} width={48} scale="sqrt" domain={[0, "auto"]} tickFormatter={(v) => fmt(v)} />
            <Tooltip formatter={(v: any) => fmt(v)} /><Area isAnimationActive={false} dataKey="alerts" name="Alert records" stroke={C.critical} fill={C.critical} fillOpacity={0.15} strokeWidth={2} /></AreaChart>
        </Chart>
        <Chart title="Event activity" sub="All log records per day (normal + alert)">
          <AreaChart data={s}><CartesianGrid {...gridProps} />{xa}<YAxis {...axisProps} width={48} tickFormatter={(v) => fmt(v)} />
            <Tooltip formatter={(v: any) => fmt(v)} /><Area isAnimationActive={false} dataKey="events" name="Records" stroke={C.s1} fill={C.s1} fillOpacity={0.15} strokeWidth={2} /></AreaChart>
        </Chart>
        <Chart title="Anomaly trend" sub={`Anomalies started per day · ${k.reference_detector}`}>
          <BarChart data={s}><CartesianGrid {...gridProps} />{xa}<YAxis {...axisProps} width={36} allowDecimals={false} />
            <Tooltip /><Bar isAnimationActive={false} dataKey="anomalies" name="Anomalies" fill={C.s2} radius={[3, 3, 0, 0]} /></BarChart>
        </Chart>
        <Chart title="Prediction trend" sub="Daily mean of calibrated P(≥1 alert in next 60 min). Left of the dashed line = in-sample.">
          <LineChart data={s}><CartesianGrid {...gridProps} />{xa}<YAxis {...axisProps} width={44} tickFormatter={(v) => pct(v, 0)} />
            <Tooltip formatter={(v: any) => pct(v)} />{testLine}<Line isAnimationActive={false} dataKey="pred_mean" name="Mean probability" stroke={C.s7} dot={false} strokeWidth={2} /></LineChart>
        </Chart>
        <Chart foot={<Legend items={[{ c: C.critical, l: "Max risk" }, { c: C.neutral, l: "Mean risk" }]} />} title="Risk progression" sub="Daily maximum and mean composite risk score (0–1). Left of the dashed line = in-sample.">
          <LineChart data={s}><CartesianGrid {...gridProps} />{xa}<YAxis {...axisProps} width={36} domain={[0, 0.7]} />
            <Tooltip formatter={(v: any) => Number(v).toFixed(3)} />{testLine}
            <Line isAnimationActive={false} dataKey="risk_max" name="Max risk" stroke={C.critical} dot={false} strokeWidth={2} />
            <Line isAnimationActive={false} dataKey="risk_mean" name="Mean risk" stroke={C.neutral} dot={false} strokeWidth={2} /></LineChart>
        </Chart>
        <Chart title="Alert category distribution" sub="Top 12 of 41 categories, all alert records" h={260}>
          <BarChart data={d.categories.slice(0, 12)} layout="vertical" margin={{ left: 20 }}>
            <CartesianGrid {...gridProps} horizontal={false} vertical /><XAxis type="number" {...axisProps} tickFormatter={(v) => fmt(v)} />
            <YAxis type="category" dataKey="category" {...axisProps} width={78} interval={0} /><Tooltip formatter={(v: any) => fmt(v)} />
            <Bar isAnimationActive={false} dataKey="records" name="Alert records" fill={C.s1} radius={[0, 3, 3, 0]} /></BarChart>
        </Chart>
      </div>

      <div className="grid g2">
        <Card title="Component health" sub="Records and alert share per BGL component">
          <table><thead><tr><th>Component</th><th className="num">Records</th><th className="num">Alerts</th><th>Alert share</th></tr></thead>
            <tbody>{d.components.map((c: any) => (
              <tr key={c.component}><td className="mono">{c.component}</td><td className="num">{fmt(c.records)}</td><td className="num">{fmt(c.alerts)}</td>
                <td style={{ width: "34%" }}><div className="meter"><div style={{ width: `${(c.records / maxC) * 100}%` }}><div className="a" style={{ width: `${c.records ? (c.alerts / c.records) * 100 : 0}%` }} /></div></div>
                  <span className="hint">{c.records ? pct(c.alerts / c.records) : "—"}</span></td></tr>))}</tbody></table>
        </Card>
        <Card title="Node health — most alerting midplanes" sub="Alert records and distinct alerting nodes per midplane (top 15)">
          <table><thead><tr><th>Midplane</th><th className="num">Alert records</th><th className="num">Alerting nodes</th></tr></thead>
            <tbody>{d.midplanes.map((m: any) => (
              <tr key={m.midplane}><td><Link className="mono" to={`/logs?node=${m.midplane}&alerts_only=1`}>{m.midplane}</Link></td>
                <td className="num">{fmt(m.alerts)}</td><td className="num">{fmt(m.alerting_nodes)}</td></tr>))}</tbody></table>
        </Card>
      </div>

      <Card title="Recent activity" sub="The latest event of each kind. Anomaly, prediction and pattern times are dataset time; RCA and recommendation times are wall-clock times of the analysis runs.">
        <ul className="activity">
          {d.activity.map((a: any) => (
            <li key={a.kind}>
              <span className={`ai ${a.kind}`}>{ACT_ICON[a.kind]}</span>
              <div><div><b>{a.title}</b> {a.ref && <span className="mono hint">{a.ref}</span>}</div><div className="hint" style={{ margin: 0 }}>{a.text}</div></div>
              <div className="when">{a.at ? a.at.slice(0, 19).replace("T", " ") : "—"}<div className="hint" style={{ margin: 0 }}>{a.clock === "wall" ? "wall clock" : "dataset time"}</div></div>
              <Link to={ACT_LINK[a.kind]} className="go">Open →</Link>
            </li>
          ))}
        </ul>
      </Card>
    </>
  );
}

export default function Overview() {
  return (
    <>
      <PageHead title="Overview" />
      <OriginBanner origin="REAL" />
      <Tabs tabs={[
        { id: "dashboard", label: "System dashboard", el: <Dashboard /> },
        { id: "day1", label: "Day 1 workflow & findings", el: <Day1 /> },
        { id: "e2e", label: "End-to-end demo (Day 2)", el: <E2EDemo /> },
      ]} />
    </>
  );
}
