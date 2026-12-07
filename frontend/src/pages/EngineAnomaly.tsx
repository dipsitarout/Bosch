import { useEffect, useState } from "react";
import { CartesianGrid, ComposedChart, Line, ReferenceArea, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api, fmt } from "../api";
import { axisProps, C, Card, EvidenceTable, Explain, gridProps, Kpi, Legend, Loading, Num, OriginBanner, RiskBadge, tFull, tShort } from "../components/ui";

const RES = [1, 5, 15, 30, 60];

export default function EngineAnomaly() {
  const [st, setSt] = useState<any>(null);
  const [bench, setBench] = useState<any>(null);
  const [res, setRes] = useState(5);
  const [det, setDet] = useState("robust_z");
  const [metric, setMetric] = useState("severe");
  const [params, setParams] = useState<Record<string, number>>({});
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [sev, setSev] = useState("ALL");
  const [sel, setSel] = useState<any>(null);

  useEffect(() => {
    api("/api/engine/status").then(setSt).catch((e) => setErr(e.message));
    api("/api/engine/anomaly/benchmark").then(setBench).catch(() => null);
  }, []);
  const info = st?.detectors.find((x: any) => x.name === det);
  useEffect(() => { if (info) setParams(info.default_params); /* eslint-disable-next-line */ }, [det, st]);
  const run = () => {
    setD(null); setSel(null); setErr(null);
    api(`/api/engine/anomaly/run?resolution=${res}&detector=${det}&metric=${metric}&params=${encodeURIComponent(JSON.stringify(params))}`)
      .then(setD).catch((e) => setErr(e.message));
  };
  useEffect(() => { if (st) run(); /* eslint-disable-next-line */ }, [st]);

  if (!st) return <Loading err={err} />;
  const ev = d?.evaluation;
  const list = d ? d.anomalies.filter((a: any) => sev === "ALL" || a.severity === sev) : [];
  return (
    <>
      <h1>Anomaly Detection</h1>
      <p className="sub">Pluggable detectors over the multi-resolution features. Each anomaly is stored with ID, time span, severity, score, algorithm, baseline, observed value, threshold, records, explanation and model version.</p>
      <OriginBanner origin="REAL" />

      <Card title="Run a detector" right={<button className="btn" onClick={run}>Run</button>}>
        <div className="controls">
          <label className="ctl"><span>Detector</span><select value={det} onChange={(e) => setDet(e.target.value)}>
            {st.detectors.map((x: any) => <option key={x.name} value={x.name}>{x.name} ({x.kind})</option>)}</select></label>
          <label className="ctl"><span>Resolution</span><select value={res} onChange={(e) => setRes(+e.target.value)}>
            {RES.map((r) => <option key={r} value={r}>{r} min</option>)}</select></label>
          {info?.kind === "univariate" && <label className="ctl"><span>Metric</span><select value={metric} onChange={(e) => setMetric(e.target.value)}>
            {Object.entries(st.metrics).map(([k, v]: any) => <option key={k} value={k}>{k} — {v}</option>)}</select></label>}
          {Object.entries(params).map(([k, v]) => <Num key={k} label={k} value={v} step={k === "quantile" ? 0.001 : k === "n_estimators" ? 50 : 0.1} onChange={(x) => setParams({ ...params, [k]: x })} />)}
        </div>
        <p className="hint">{info?.description}</p>
      </Card>

      {!d ? <Loading err={err} /> : <>
        <div className="grid g5">
          <Kpi l="Anomalies (whole timeline)" v={fmt(d.n_anomalies)} s={Object.entries(d.severity_counts).map(([k, v]) => `${k} ${v}`).join(" · ")} />
          <Kpi l="Per day (evaluation)" v={ev.anomalies_per_day} s={`${ev.anomalies} in evaluation period`} />
          <Kpi l="Confirmed by alert labels" v={ev.precision_vs_alert_labels == null ? "—" : `${(ev.precision_vs_alert_labels * 100).toFixed(0)}%`} s={`${ev.confirmed_by_alert_labels} of ${ev.anomalies}`} />
          <Kpi l="Incidents overlapped" v={`${(ev.incident_recall * 100).toFixed(0)}%`} s={`${ev.incidents_overlapped} of ${ev.incidents}`} />
          <Kpi l="Major incidents overlapped" v={`${(ev.major_incident_recall * 100).toFixed(0)}%`} s={`${ev.major_incidents_overlapped} of ${ev.major_incidents}`} />
        </div>
        <p className="hint">Evaluation uses BGL alert labels only after detection — the detectors never see them. {ev.definition}</p>

        <Card title={`Anomaly records (${list.length} shown, highest severity first)`} right={
          <select value={sev} onChange={(e) => setSev(e.target.value)}>{["ALL", "CRITICAL", "HIGH", "MEDIUM", "LOW"].map((x) => <option key={x}>{x}</option>)}</select>}>
          <div style={{ maxHeight: 380, overflow: "auto" }}>
            <table>
              <thead><tr><th>Anomaly ID</th><th>Start (UTC)</th><th className="num">Duration</th><th>Severity</th><th className="num">Score</th><th className="num">Observed</th><th className="num">Baseline</th><th className="num">Threshold</th><th className="num">Records</th><th>Period</th></tr></thead>
              <tbody>{list.map((a: any) => (
                <tr key={a.anomaly_id} className={"clickable" + (sel?.anomaly_id === a.anomaly_id ? " sel" : "")} onClick={() => setSel(a)}>
                  <td className="mono">{a.anomaly_id}</td><td className="mono">{tShort(a.start)}</td><td className="num">{a.buckets * a.resolution_min} min</td>
                  <td><RiskBadge level={a.severity} /></td><td className="num">{a.score}</td><td className="num">{fmt(a.observed, 2)}</td>
                  <td className="num">{fmt(a.baseline, 2)}</td><td className="num">{a.threshold == null ? "—" : fmt(a.threshold, 2)}</td>
                  <td className="num">{fmt(a.records)}</td><td>{a.period.split(" ")[0]}</td></tr>))}</tbody>
            </table>
          </div>
          <p className="hint">Severity = size of the deviation (peak score relative to threshold). It is not risk and not a failure probability.</p>
        </Card>
        {sel && <AnomalyDetail a={sel} params={params} key={sel.anomaly_id} />}
      </>}

      {bench && <Card title="Detector benchmark (default parameters, evaluation period)" sub="All detectors × all resolutions. Compare noise (anomalies/day) against how many incidents they overlap.">
        <div style={{ maxHeight: 400, overflow: "auto" }}>
          <table>
            <thead><tr><th>Resolution</th><th>Detector</th><th>Kind</th><th className="num">Anomalies</th><th className="num">Per day</th><th className="num">Confirmed by labels</th><th className="num">Incident recall</th><th className="num">Major-incident recall</th></tr></thead>
            <tbody>{bench.rows.map((r: any) => (
              <tr key={r.resolution_min + r.detector}><td>{r.resolution_min} min</td><td className="mono">{r.detector}</td><td>{r.kind}</td>
                <td className="num">{fmt(r.anomalies)}</td><td className="num">{r.anomalies_per_day}</td>
                <td className="num">{r.precision_vs_alert_labels == null ? "—" : (r.precision_vs_alert_labels * 100).toFixed(0) + "%"}</td>
                <td className="num">{(r.incident_recall * 100).toFixed(0)}%</td><td className="num">{(r.major_incident_recall * 100).toFixed(0)}%</td></tr>))}</tbody>
          </table>
        </div>
        <p className="hint">{bench.severity_rule}</p>
      </Card>}
    </>
  );
}

function AnomalyDetail({ a, params }: { a: any; params: any }) {
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    api(`/api/engine/anomaly/detail?anomaly_id=${a.anomaly_id}&resolution=${a.resolution_min}&detector=${a.algorithm}&metric=${a.metric ?? "severe"}&params=${encodeURIComponent(JSON.stringify(params))}`)
      .then(setD).catch((e) => setErr(e.message));
  }, [a, params]);
  if (!d) return <Loading err={err} />;
  const m = d.metric;
  return (
    <Card title={<>Anomaly {d.anomaly_id}</>} right={<RiskBadge level={d.severity} />}>
      <table><tbody>
        {[["Start → end (UTC)", `${tFull(d.start)} → ${tFull(d.end)}`], ["Peak", tFull(d.peak)], ["Algorithm", `${d.algorithm} ${JSON.stringify(d.algorithm_params)}`],
          ["Metric · resolution", `${d.metric ?? "19 count features"} · ${d.resolution_min} min`], ["Score (peak)", `${d.score} (threshold ${d.score_threshold}; ratio ${d.severity_ratio})`],
          ["Observed / baseline / threshold", `${fmt(d.observed, 2)} / ${fmt(d.baseline, 2)} / ${d.threshold == null ? "—" : fmt(d.threshold, 2)} (${d.unit})`],
          ["Records in interval", `${fmt(d.records)} (${fmt(d.severe_records)} severe-level)`],
          ["Alert labels in interval (validation only)", fmt(d.labels_in_interval.alert_records)], ["Period", d.period], ["Model version", d.model_version]]
          .map(([k, v]) => <tr key={k}><td className="hint" style={{ width: 260 }}>{k}</td><td className="mono">{v}</td></tr>)}
      </tbody></table>
      <Explain>{d.explanation}</Explain>
      {d.drivers && <p className="hint">Drivers (z vs. discovery period, log scale): {d.drivers.map((x: any) => `${x.feature} = ${fmt(x.value)} (z ${x.z_vs_discovery})`).join(" · ")}</p>}
      <h3>Context (24 buckets before → 12 after)</h3>
      <Legend items={[...(m ? [{ c: C.s1, l: m }, { c: C.s7, l: `${m} baseline` }] : [{ c: C.s1, l: "events" }, { c: C.s3, l: "templates" }]), { c: C.critical, l: "alert records (validation)" }]} />
      <ResponsiveContainer width="100%" height={240}>
        <ComposedChart data={d.context.points} margin={{ left: 0, right: 12, top: 8 }}>
          <CartesianGrid {...gridProps} /><XAxis dataKey="t" tickFormatter={tShort} {...axisProps} minTickGap={50} /><YAxis {...axisProps} width={56} />
          <Tooltip labelFormatter={tFull} />
          <ReferenceArea x1={d.context.points.find((p: any) => p.t >= d.start)?.t} x2={[...d.context.points].reverse().find((p: any) => p.t < d.end)?.t} fill={C.critical} fillOpacity={0.08} />
          {m ? <>
            <Line dataKey={m} stroke={C.s1} dot={false} strokeWidth={2} isAnimationActive={false} />
            <Line dataKey={`${m}_baseline`} stroke={C.s7} dot={false} strokeWidth={1.5} strokeDasharray="5 3" isAnimationActive={false} />
          </> : <>
            <Line dataKey="events" stroke={C.s1} dot={false} strokeWidth={2} isAnimationActive={false} />
            <Line dataKey="templates" stroke={C.s3} dot={false} strokeWidth={2} isAnimationActive={false} />
          </>}
          <Line dataKey="alerts" stroke={C.critical} dot={false} strokeWidth={1.5} isAnimationActive={false} />
        </ComposedChart>
      </ResponsiveContainer>
      <h3>Top templates in the interval</h3>
      <table><thead><tr><th>Event</th><th>Template</th><th className="num">In interval</th><th className="num">Alert ratio</th></tr></thead>
        <tbody>{d.top_templates.map((t: any) => <tr key={t.event_id}><td className="mono">{t.event_id}</td><td className="mono msg">{t.template}</td><td className="num">{fmt(t.interval_count)}</td><td className="num">{(t.alert_ratio * 100).toFixed(1)}%</td></tr>)}</tbody></table>
      <h3>Records (severe-level first)</h3>
      <EvidenceTable rows={d.evidence} />
    </Card>
  );
}
