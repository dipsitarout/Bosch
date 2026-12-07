import { useEffect, useMemo, useState } from "react";
import { Area, CartesianGrid, ComposedChart, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api } from "../api";
import { axisProps, C, Card, Checklist, Explain, gridProps, Kpi, Legend, Loading, OriginBanner, Recs, RiskBadge, Slider } from "../components/ui";

const DEF = { seed: 42, duration_min: 480, initial_cpu: 35, initial_mem: 45, growth_rate: 15, growth_start_min: 120, spike_intensity: 15, noise: 2, degradation_threshold: 90 };

export default function UC2() {
  const [p, setP] = useState<any>(DEF);
  const [d, setD] = useState<any>(null);
  const [insp, setInsp] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);

  const run = async (q = p) => {
    try { setErr(null); setD(await api(`/api/uc2/simulate?${new URLSearchParams(Object.entries(q).map(([k, v]) => [k, String(v)]))}`)); }
    catch (e: any) { setErr(e.message); }
  };
  useEffect(() => { run(); api("/api/uc2/inspection").then(setInsp).catch(() => null); /* eslint-disable-next-line */ }, []);

  const data = useMemo(() => {
    if (!d) return [];
    const fan = new Map((d.forecast_fan ?? []).map((f: any) => [f.minute, f]));
    return d.series.map((r: any) => { const f: any = fan.get(r.minute); return f ? { ...r, band95: [f.lo95, f.hi95], band80: [f.lo80, f.hi80], fc: f.point } : r; });
  }, [d]);
  const ev = d?.events;
  const set = (k: string) => (v: number) => setP({ ...p, [k]: v });

  return (
    <>
      <h1>UC2 · CPU and memory consumption rising before degradation</h1>
      <p className="sub">Early warning of resource-driven degradation. BGL was inspected first and contains no CPU or memory measurements, so this module runs on a reproducible simulator.</p>
      <OriginBanner origin="SYNTHETIC" label="SYNTHETIC RESOURCE SCENARIO — NOT OBSERVED IN BGL DATA" />

      <Card title="Step 1 · Inspection of BGL for resource measurements" right={<span className="badge st-warning">! none found</span>}>
        <p>{insp?.conclusion ?? "…"}</p>
        <details><summary>Templates matching resource keywords ({insp?.matching_templates.length ?? 0})</summary>
          <table><thead><tr><th>Event</th><th>Template</th><th className="num">Records</th></tr></thead>
            <tbody>{insp?.matching_templates.map((t: any) => <tr key={t.event_id}><td className="mono">{t.event_id}</td><td className="mono">{t.template}</td><td className="num">{t.count.toLocaleString()}</td></tr>)}</tbody></table>
        </details>
      </Card>

      <Card title="Step 2 · Simulator input" right={<span><button className="btn ghost" onClick={() => { setP(DEF); run(DEF); }}>Reset</button> <button className="btn" onClick={() => run()}>Run simulation</button></span>}>
        <div className="controls">
          <Slider label="Initial CPU" unit="%" value={p.initial_cpu} min={5} max={80} onChange={set("initial_cpu")} />
          <Slider label="Initial memory" unit="%" value={p.initial_mem} min={5} max={80} onChange={set("initial_mem")} />
          <Slider label="Growth rate (memory)" unit=" %-pts/h" value={p.growth_rate} min={0} max={40} onChange={set("growth_rate")} />
          <Slider label="Growth starts at" unit=" min" value={p.growth_start_min} min={60} max={400} step={10} onChange={set("growth_start_min")} />
          <Slider label="Spike intensity" unit=" %-pts" value={p.spike_intensity} min={0} max={40} onChange={set("spike_intensity")} />
          <Slider label="Noise (σ)" value={p.noise} min={0} max={8} step={0.5} onChange={set("noise")} />
          <Slider label="Duration" unit=" min" value={p.duration_min} min={180} max={1440} step={30} onChange={set("duration_min")} />
          <Slider label="Degradation threshold" unit="%" value={p.degradation_threshold} min={60} max={98} onChange={set("degradation_threshold")} />
          <Slider label="Random seed" value={p.seed} min={1} max={100} onChange={set("seed")} />
        </div>
        <p className="hint">Same parameters + seed always reproduce the same run. CPU grows at 60% of the memory rate. Resource pressure = 0.4·CPU + 0.6·memory.</p>
      </Card>

      {!d ? <Loading err={err} /> : <>
        <Checklist items={[
          ["Input", "synthetic CPU & memory, 1-min steps"], ["Baseline", `median/MAD of first ${d.parameters.baseline_min} min`],
          ["Detectors", "EWMA z · OLS trend t-stat · CUSUM · persistence"], ["Forecast", `Holt linear, ${d.parameters.horizon_min}-min horizon, 80/95% PI`],
          ["Output", ev.detection_min != null ? `warning at minute ${ev.detection_min}` : "no warning"]]} />
        <div style={{ height: 14 }} />
        <div className="grid g5">
          <Kpi l="Growth starts (truth)" v={`min ${ev.growth_start_min}`} />
          <Kpi l="Change-point estimate" v={ev.change_point_estimate_min == null ? "—" : `min ${ev.change_point_estimate_min}`} s="hinge-regression breakpoint, data up to warning" />
          <Kpi l="Warning raised" v={ev.detection_min == null ? "none" : `min ${ev.detection_min}`} />
          <Kpi l="Simulated degradation" v={ev.degradation_min == null ? "not reached" : `min ${ev.degradation_min}`} s={`pressure ≥ ${d.parameters.degradation_threshold}%`} />
          <Kpi l="Lead time" v={ev.lead_minutes == null ? "—" : `${ev.lead_minutes} min`} s={ev.lead_minutes != null && ev.lead_minutes > 0 ? "warning BEFORE degradation" : ""} />
        </div>

        <Card title="Resource metrics, forecast and degradation threshold" sub="The forecast fan (80% / 95% prediction intervals) starts at the warning time.">
          <Legend items={[{ c: C.s1, l: "CPU %" }, { c: C.s2, l: "Memory %" }, { c: C.s3, l: "Resource pressure (EWMA)" }, { c: C.s7, l: "Forecast + 80/95% interval" }, { c: C.critical, l: "Degradation threshold", dash: true }]} />
          <ResponsiveContainer width="100%" height={320}>
            <ComposedChart data={data} margin={{ left: 0, right: 16, top: 8 }}>
              <CartesianGrid {...gridProps} />
              <XAxis dataKey="minute" {...axisProps} label={{ value: "minute", position: "insideBottomRight", fill: C.ink2, fontSize: 11 }} />
              <YAxis {...axisProps} domain={[0, 100]} width={40} unit="%" />
              <Tooltip />
              <Area dataKey="band95" stroke="none" fill={C.s7} fillOpacity={0.12} isAnimationActive={false} name="95% PI" />
              <Area dataKey="band80" stroke="none" fill={C.s7} fillOpacity={0.22} isAnimationActive={false} name="80% PI" />
              <Line dataKey="cpu" stroke={C.s1} dot={false} strokeWidth={1.2} strokeOpacity={0.7} isAnimationActive={false} />
              <Line dataKey="memory" stroke={C.s2} dot={false} strokeWidth={1.2} strokeOpacity={0.7} isAnimationActive={false} />
              <Line dataKey="pressure_ewma" name="pressure (EWMA)" stroke={C.s3} dot={false} strokeWidth={2.5} isAnimationActive={false} />
              <Line dataKey="fc" name="forecast" stroke={C.s7} dot={false} strokeWidth={2} strokeDasharray="4 3" isAnimationActive={false} />
              <ReferenceLine y={d.parameters.degradation_threshold} stroke={C.critical} strokeDasharray="6 4" />
              <ReferenceLine x={ev.growth_start_min} stroke={C.ink2} label={{ value: "growth starts", fill: C.ink2, fontSize: 11, position: "insideTopLeft" }} />
              {ev.detection_min != null && <ReferenceLine x={ev.detection_min} stroke={C.s1} strokeWidth={2} label={{ value: "WARNING", fill: C.s1, fontSize: 11, position: "insideTopLeft" }} />}
              {ev.degradation_min != null && <ReferenceLine x={ev.degradation_min} stroke={C.critical} strokeWidth={2} label={{ value: "simulated degradation", fill: C.critical, fontSize: 11, position: "insideTopRight" }} />}
            </ComposedChart>
          </ResponsiveContainer>
        </Card>

        <div className="grid g2">
          <Card title="Predicted risk: P(pressure crosses threshold within 30 min)" sub="LOW < 20% ≤ MEDIUM < 50% ≤ HIGH < 80% ≤ CRITICAL">
            <ResponsiveContainer width="100%" height={200}>
              <LineChart data={d.series} margin={{ left: 0, right: 12, top: 8 }}>
                <CartesianGrid {...gridProps} /><XAxis dataKey="minute" {...axisProps} /><YAxis {...axisProps} domain={[0, 1]} width={40} />
                <Tooltip />
                {[0.2, 0.5, 0.8].map((y) => <ReferenceLine key={y} y={y} stroke={C.axis} />)}
                <Line dataKey="p_exceed" stroke={C.s1} dot={false} strokeWidth={2} isAnimationActive={false} />
                {ev.degradation_min != null && <ReferenceLine x={ev.degradation_min} stroke={C.critical} />}
              </LineChart>
            </ResponsiveContainer>
          </Card>
          <Card title="Deviation from baseline (EWMA robust z)" sub="Sustained increase = z > 3 for 10 consecutive minutes.">
            <ResponsiveContainer width="100%" height={200}>
              <LineChart data={d.series} margin={{ left: 0, right: 12, top: 8 }}>
                <CartesianGrid {...gridProps} /><XAxis dataKey="minute" {...axisProps} /><YAxis {...axisProps} width={40} />
                <Tooltip /><ReferenceLine y={3} stroke={C.ink2} strokeDasharray="5 4" />
                <Line dataKey="z" stroke={C.s2} dot={false} strokeWidth={2} isAnimationActive={false} />
              </LineChart>
            </ResponsiveContainer>
          </Card>
        </div>

        <div className="grid g2">
          <Card title="At the moment of warning" right={d.at_detection && <RiskBadge level={d.at_detection.risk} />}>
            <Explain>{d.explanation}</Explain>
            {d.at_detection && <p className="hint">Trend {d.at_detection.slope_per_h} %-pts/h · forecast time-to-threshold {d.at_detection.minutes_to_threshold ?? "> horizon"} min · P(exceed) {(d.at_detection.p_exceed * 100).toFixed(0)}%</p>}
          </Card>
          <Card title="Uncertainty"><p style={{ fontSize: 13 }}>{d.uncertainty}</p>
            <details><summary>Methods</summary><ul style={{ fontSize: 12 }}>{d.model.detectors.map((x: string) => <li key={x}>{x}</li>)}</ul><p className="hint">Warning rule: {d.model.warning_rule}</p></details>
          </Card>
        </div>
        <Card title="Recommendation"><Recs recs={[d.recommendation]} /></Card>
      </>}
    </>
  );
}
