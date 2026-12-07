import { useEffect, useState } from "react";
import { CartesianGrid, ComposedChart, Line, LineChart, ReferenceArea, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api } from "../api";
import { axisProps, C, Card, Checklist, Explain, gridProps, Kpi, Legend, Loading, OriginBanner, Recs, Slider, StateBadge } from "../components/ui";

const DEF = { seed: 11, duration_min: 240, base_p50_ms: 120, requests_per_min: 400, degradation_start_min: 120, growth_pct_per_min: 1.5, noise: 0.05, outage_p99_ms: 1500 };
const STATE_FILL: Record<string, string> = { "LATENCY INCREASE": C.warning, WARNING: C.serious, "HIGH RISK": C.critical, "SIMULATED DEGRADATION": "#8b1a1b" };

export default function UC4() {
  const [p, setP] = useState<any>(DEF);
  const [d, setD] = useState<any>(null);
  const [insp, setInsp] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const run = async (q = p) => {
    try { setErr(null); setD(await api(`/api/uc4/simulate?${new URLSearchParams(Object.entries(q).map(([k, v]) => [k, String(v)]))}`)); }
    catch (e: any) { setErr(e.message); }
  };
  useEffect(() => { run(); api("/api/uc4/inspection").then(setInsp).catch(() => null); /* eslint-disable-next-line */ }, []);
  const set = (k: string) => (v: number) => setP({ ...p, [k]: v });

  const bands: { s: string; a: number; b: number }[] = [];
  d?.series.forEach((r: any) => {
    const last = bands[bands.length - 1];
    if (last && last.s === r.state) last.b = r.minute; else bands.push({ s: r.state, a: r.minute, b: r.minute });
  });
  const ev = d?.events;

  return (
    <>
      <h1>UC4 · Response-time spike before outage</h1>
      <p className="sub">Detects rising response latency and shows early warning before a degradation point. BGL was inspected and holds no response-time measurements, so all latency values below are generated.</p>
      <OriginBanner origin="SYNTHETIC" label="SYNTHETIC LATENCY SCENARIO — NOT OBSERVED IN BGL DATA · no value on this page comes from BGL" />

      <Card title="Step 1 · Inspection of BGL for latency measurements" right={<span className="badge st-warning">! none found</span>}>
        <p>{insp?.conclusion ?? "…"}</p>
        <details><summary>Time-related templates found ({insp?.matching_templates.length ?? 0})</summary>
          <table><thead><tr><th>Event</th><th>Template</th><th className="num">Records</th></tr></thead>
            <tbody>{insp?.matching_templates.map((t: any) => <tr key={t.event_id}><td className="mono">{t.event_id}</td><td className="mono">{t.template}</td><td className="num">{t.count.toLocaleString()}</td></tr>)}</tbody></table>
        </details>
      </Card>

      <Card title="Step 2 · Simulator input" right={<span><button className="btn ghost" onClick={() => { setP(DEF); run(DEF); }}>Reset</button> <button className="btn" onClick={() => run()}>Run simulation</button></span>}>
        <div className="controls">
          <Slider label="Baseline p50" unit=" ms" value={p.base_p50_ms} min={20} max={500} step={10} onChange={set("base_p50_ms")} />
          <Slider label="Requests / min" value={p.requests_per_min} min={100} max={2000} step={50} onChange={set("requests_per_min")} />
          <Slider label="Degradation starts" unit=" min" value={p.degradation_start_min} min={60} max={200} step={5} onChange={set("degradation_start_min")} />
          <Slider label="Latency growth" unit=" %/min" value={p.growth_pct_per_min} min={0} max={5} step={0.1} onChange={set("growth_pct_per_min")} />
          <Slider label="Noise" value={p.noise} min={0} max={0.3} step={0.01} onChange={set("noise")} />
          <Slider label="Outage threshold (p99)" unit=" ms" value={p.outage_p99_ms} min={300} max={5000} step={100} onChange={set("outage_p99_ms")} />
          <Slider label="Duration" unit=" min" value={p.duration_min} min={120} max={600} step={10} onChange={set("duration_min")} />
          <Slider label="Random seed" value={p.seed} min={1} max={100} onChange={set("seed")} />
        </div>
      </Card>

      {!d ? <Loading err={err} /> : <>
        <Checklist items={[
          ["Input", `${p.requests_per_min} synthetic requests/min`], ["Baseline", "median/MAD of log p95, first 60 min"],
          ["Detectors", "robust z · EWMA · CUSUM · acceleration · latency↔error correlation"], ["Forecast", "Holt on log p99, 15-min horizon"],
          ["Output", "NORMAL → … → SIMULATED DEGRADATION"]]} />
        <div style={{ height: 14 }} />
        <Card title="State progression">
          <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
            <StateBadge state="NORMAL" />
            {Object.entries(d.first_entry).map(([s, m]: any) => <span key={s}>→ <StateBadge state={s} /> <span className="hint">{m == null ? "not reached" : `min ${m}`}</span></span>)}
          </div>
          <div style={{ height: 10 }} />
          <div className="grid g4">
            <Kpi l="Degradation starts (truth)" v={`min ${ev.degradation_start_min}`} />
            <Kpi l="WARNING raised" v={ev.warning_min == null ? "none" : `min ${ev.warning_min}`} />
            <Kpi l="Simulated degradation point" v={ev.simulated_degradation_min == null ? "not reached" : `min ${ev.simulated_degradation_min}`} s={`expected p99 ≥ ${p.outage_p99_ms} ms`} />
            <Kpi l="Lead time" v={ev.lead_minutes == null ? "—" : `${ev.lead_minutes} min`} />
          </div>
        </Card>

        <Card title="Response latency percentiles" sub="Shaded background = detected state. Dashed line = simulated outage threshold.">
          <Legend items={[{ c: C.s1, l: "p50" }, { c: C.s2, l: "p95" }, { c: C.s3, l: "p99" }, { c: C.s7, l: "Baseline p95" }, { c: C.critical, l: "Outage threshold (p99)", dash: true }]} />
          <ResponsiveContainer width="100%" height={300}>
            <ComposedChart data={d.series} margin={{ left: 0, right: 16, top: 8 }}>
              <CartesianGrid {...gridProps} />
              <XAxis dataKey="minute" type="number" domain={["dataMin", "dataMax"]} {...axisProps} />
              <YAxis {...axisProps} width={56} unit=" ms" />
              <Tooltip />
              {bands.filter((b) => STATE_FILL[b.s]).map((b, i) => <ReferenceArea key={i} x1={b.a} x2={b.b + 1} fill={STATE_FILL[b.s]} fillOpacity={0.12} />)}
              <Line dataKey="p50" stroke={C.s1} dot={false} strokeWidth={2} isAnimationActive={false} />
              <Line dataKey="p95" stroke={C.s2} dot={false} strokeWidth={2} isAnimationActive={false} />
              <Line dataKey="p99" stroke={C.s3} dot={false} strokeWidth={2} isAnimationActive={false} />
              <Line dataKey="baseline_p95" stroke={C.s7} dot={false} strokeWidth={1.5} isAnimationActive={false} />
              <ReferenceLine y={p.outage_p99_ms} stroke={C.critical} strokeDasharray="6 4" />
              {ev.warning_min != null && <ReferenceLine x={ev.warning_min} stroke={C.serious} strokeWidth={2} label={{ value: "WARNING", fill: C.ink2, fontSize: 11, position: "insideTopLeft" }} />}
              {ev.simulated_degradation_min != null && <ReferenceLine x={ev.simulated_degradation_min} stroke={C.critical} strokeWidth={2} label={{ value: "simulated degradation", fill: C.critical, fontSize: 11, position: "insideTopRight" }} />}
            </ComposedChart>
          </ResponsiveContainer>
        </Card>

        <div className="grid g3">
          <Card title="Robust z of smoothed p95" sub="WARNING = z > 3 for 5 min">
            <Mini data={d.series} k="z" c={C.s2} thr={3} />
          </Card>
          <Card title="Error rate" sub={`latency↔error correlation (30-min) at warning: ${ev.warning_min != null ? d.series[ev.warning_min].latency_error_corr ?? "—" : "—"}`}>
            <Mini data={d.series} k="error_rate" c={C.s1} />
          </Card>
          <Card title="P(p99 > threshold within 15 min)" sub="HIGH RISK = WARNING and P ≥ 0.5">
            <Mini data={d.series} k="p_exceed" c={C.s7} thr={0.5} domain={[0, 1]} />
          </Card>
        </div>

        <div className="grid g2">
          <Card title="Prediction & explanation"><Explain>{d.explanation}</Explain>
            <details style={{ marginTop: 8 }}><summary>State rules</summary><ul style={{ fontSize: 12 }}>{Object.entries(d.model.states).map(([k, v]: any) => <li key={k}><b>{k}</b>: {v}</li>)}</ul></details></Card>
          <Card title="Uncertainty"><p style={{ fontSize: 13 }}>{d.uncertainty}</p>
            <details><summary>Methods</summary><ul style={{ fontSize: 12 }}>{d.model.detectors.map((x: string) => <li key={x}>{x}</li>)}</ul></details></Card>
        </div>
        <Card title="Recommendation"><Recs recs={[d.recommendation]} /></Card>
      </>}
    </>
  );
}

function Mini({ data, k, c, thr, domain }: { data: any[]; k: string; c: string; thr?: number; domain?: [number, number] }) {
  return (
    <ResponsiveContainer width="100%" height={170}>
      <LineChart data={data} margin={{ left: 0, right: 10, top: 6 }}>
        <CartesianGrid {...gridProps} /><XAxis dataKey="minute" {...axisProps} /><YAxis {...axisProps} width={44} domain={domain ?? ["auto", "auto"]} />
        <Tooltip />{thr != null && <ReferenceLine y={thr} stroke={C.ink2} strokeDasharray="5 4" />}
        <Line dataKey={k} stroke={c} dot={false} strokeWidth={2} isAnimationActive={false} />
      </LineChart>
    </ResponsiveContainer>
  );
}
