import { useEffect, useState } from "react";
import { Bar, BarChart, CartesianGrid, ComposedChart, Line, LineChart, ReferenceLine, ResponsiveContainer, Scatter, Tooltip, XAxis, YAxis } from "recharts";
import { api, fmt } from "../api";
import { axisProps, C, Card, Checklist, EvidenceTable, Explain, gridProps, Legend, Loading, OriginBanner, Recs, Slider, StateBadge, tFull, tShort } from "../components/ui";

export default function UC5() {
  const [tab, setTab] = useState<"A" | "B" | "SYN">("A");
  return (
    <>
      <h1>UC5 · Normal periodic spikes versus genuine anomalies</h1>
      <p className="sub">Shows that LogPulse does not alarm every time a metric rises: a seasonal (time-of-day) baseline, persistence and hysteresis separate recurring behaviour from genuinely unusual behaviour.</p>
      <div className="tabs">
        <button className={tab === "A" ? "on" : ""} onClick={() => setTab("A")}>A · Expected recurring spike (REAL)</button>
        <button className={tab === "B" ? "on" : ""} onClick={() => setTab("B")}>B · Unexpected spike (REAL)</button>
        <button className={tab === "SYN" ? "on" : ""} onClick={() => setTab("SYN")}>Clean periodic scenario (SYNTHETIC)</button>
      </div>
      {tab === "SYN" ? <Synthetic /> : <Real example={tab} key={tab} />}
    </>
  );
}

function Real({ example }: { example: "A" | "B" }) {
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { api(`/api/uc5/analyze?example=${example}`).then(setD).catch((e) => setErr(e.message)); }, [example]);
  if (!d) return <Loading err={err} />;
  const s = d.series.map((r: any) => ({ ...r, naive_pt: r.naive_alarm ? r.observed : null, ctx_pt: r.contextual_alarm ? r.observed : null }));
  const v = d.validation;
  const se = d.seasonality_evidence;
  const prof = se.hour_of_day_profile.map((x: number, h: number) => ({ h: `${String(h).padStart(2, "0")}h`, weekday: +x.toFixed(3), weekend: +se.weekend_profile[h].toFixed(3) }));
  return (
    <>
      <OriginBanner origin="REAL" />
      <Checklist items={[
        ["Input", `hourly event counts, ${tShort(d.series[0].t)} → ${tShort(d.series[d.series.length - 1].t)}`],
        ["Baseline", "STL seasonal profile (discovery period) + trailing 7-day level"],
        ["Detectors", `naive z vs contextual residual z · persistence ${d.parameters.persist} · hysteresis ${d.parameters.on}/${d.parameters.off}`],
        ["Output", d.verdict.label], ["Validation", `false alarms −${(v.false_positive_reduction * 100).toFixed(0)}%`]]} />
      <div style={{ height: 14 }} />
      <Card title={`Focus hour ${tFull(d.focus.t)} (local hour ${d.focus.local_hour}:00${d.focus.weekend ? ", weekend" : ""})`} right={<StateBadge state={d.verdict.label} />}>
        <Explain>{d.verdict.explanation}</Explain>
        <p className="hint">Alerts in this hour: {d.verdict.alerts_in_hour} · Uncertainty: {d.verdict.uncertainty}</p>
      </Card>

      <Card title="Observed vs seasonal expectation (events per hour, ±3 days)" sub="Expected = trailing weekly level + time-of-day/weekday seasonal component learned on the discovery period.">
        <Legend items={[{ c: C.s1, l: "Observed events" }, { c: C.s3, l: "Seasonal expectation" }, { c: C.s2, l: "Naive alarm" }, { c: C.critical, l: "Contextual alarm" }]} />
        <ResponsiveContainer width="100%" height={300}>
          <ComposedChart data={s} margin={{ left: 0, right: 12, top: 8 }}>
            <CartesianGrid {...gridProps} />
            <XAxis dataKey="t" tickFormatter={tShort} {...axisProps} minTickGap={50} />
            <YAxis {...axisProps} scale="log" domain={[1, "auto"]} allowDataOverflow width={60} />
            <Tooltip labelFormatter={tFull} />
            <Line dataKey={(r: any) => Math.max(1, r.observed)} name="observed" stroke={C.s1} dot={false} strokeWidth={1.8} isAnimationActive={false} />
            <Line dataKey={(r: any) => Math.max(1, r.expected)} name="expected" stroke={C.s3} dot={false} strokeWidth={2} isAnimationActive={false} />
            <Scatter dataKey="naive_pt" name="naive alarm" fill={C.s2} shape="circle" isAnimationActive={false} />
            <Scatter dataKey="ctx_pt" name="contextual alarm" fill={C.critical} shape="diamond" isAnimationActive={false} />
            <ReferenceLine x={d.focus.t} stroke="#14202e" strokeWidth={1.5} label={{ value: "focus", fontSize: 11, position: "insideTopLeft" }} />
          </ComposedChart>
        </ResponsiveContainer>
        <p className="hint">Logarithmic scale (BGL volume spans several orders of magnitude).</p>
      </Card>

      <div className="grid g2">
        <Card title="Naive z vs contextual (seasonal residual) z">
          <Legend items={[{ c: C.s2, l: "naive z (vs last 24 h)" }, { c: C.s1, l: "residual z (vs seasonal expectation)" }]} />
          <ResponsiveContainer width="100%" height={210}>
            <LineChart data={s} margin={{ left: 0, right: 12, top: 6 }}>
              <CartesianGrid {...gridProps} /><XAxis dataKey="t" tickFormatter={tShort} {...axisProps} minTickGap={50} /><YAxis {...axisProps} width={40} />
              <Tooltip labelFormatter={tFull} />
              <ReferenceLine y={d.parameters.naive_z} stroke={C.s2} strokeDasharray="5 4" />
              <ReferenceLine y={d.parameters.on} stroke={C.s1} strokeDasharray="5 4" />
              <Line dataKey="naive_z" stroke={C.s2} dot={false} strokeWidth={1.8} isAnimationActive={false} />
              <Line dataKey="residual_z" stroke={C.s1} dot={false} strokeWidth={1.8} isAnimationActive={false} />
              <ReferenceLine x={d.focus.t} stroke="#14202e" />
            </LineChart>
          </ResponsiveContainer>
        </Card>
        <Card title="Seasonality evidence in real BGL" sub={se.interpretation}>
          <Legend items={[{ c: C.s1, l: "weekday" }, { c: C.s2, l: "weekend" }]} />
          <ResponsiveContainer width="100%" height={180}>
            <BarChart data={prof} margin={{ left: 0, right: 8, top: 6 }} barGap={2}>
              <CartesianGrid {...gridProps} /><XAxis dataKey="h" {...axisProps} interval={2} /><YAxis {...axisProps} width={44} />
              <Tooltip /><Bar dataKey="weekday" fill={C.s1} radius={[3, 3, 0, 0]} /><Bar dataKey="weekend" fill={C.s2} radius={[3, 3, 0, 0]} />
            </BarChart>
          </ResponsiveContainer>
          <p className="hint">Seasonal component (log scale) by LLNL local hour. STL seasonal strength {se.stl_seasonal_strength.toFixed(2)}; autocorrelation 24 h {se.acf["24"].toFixed(2)}, 168 h {se.acf["168"].toFixed(2)}.</p>
        </Card>
      </div>

      <Card title="False-positive behaviour during validation (evaluation half of the timeline)" sub={v.ground_truth_note}>
        <table>
          <thead><tr><th>Detector</th><th className="num">Alarm hours</th><th className="num">Alarms / day</th><th className="num">False-positive hours</th><th className="num">FP / day</th><th className="num">Precision vs alert hours</th><th className="num">Recall of alert hours</th></tr></thead>
          <tbody>{[["Naive (raw z ≥ " + d.parameters.naive_z + ")", v.naive], ["Contextual (seasonal + persistence + hysteresis)", v.contextual]].map(([n, x]: any) => (
            <tr key={n}><td>{n}</td><td className="num">{fmt(x.alarm_hours)}</td><td className="num">{x.alarms_per_day.toFixed(2)}</td><td className="num">{fmt(x.false_positive_hours)}</td>
              <td className="num">{x.false_positives_per_day.toFixed(2)}</td><td className="num">{x.precision_vs_alert_hours.toFixed(3)}</td><td className="num">{x.recall_of_alert_hours.toFixed(3)}</td></tr>))}</tbody>
        </table>
        <Explain>
          Context removes <b>{(v.false_positive_reduction * 100).toFixed(0)}%</b> of false-alarm hours; {v.naive_alarms_explained_by_seasonality} of {v.naive.alarm_hours} naive alarms
          fall at hours whose value matches the seasonal expectation. Honest limitation: in BGL, alert activity is not driven by event volume, so precision against alert hours stays similar
          ({v.naive.precision_vs_alert_hours.toFixed(2)} → {v.contextual.precision_vs_alert_hours.toFixed(2)}) and fewer alert hours are flagged. Parameters were chosen on the discovery period by a fixed rule (max precision with recall ≥ 50% of naive).
        </Explain>
      </Card>

      <div className="grid g2">
        <Card title="Templates in the focus hour">
          <table><thead><tr><th>Event</th><th>Template</th><th className="num">Records</th></tr></thead>
            <tbody>{d.templates_in_focus_hour.map((t: any) => <tr key={t.event_id}><td className="mono">{t.event_id}</td><td className="mono">{t.template.slice(0, 80)}</td><td className="num">{fmt(t.hour_count)}</td></tr>)}</tbody></table>
        </Card>
        <Card title="Recommendation"><Recs recs={[d.recommendation]} /></Card>
      </div>
      <Card title="Evidence records — focus hour"><EvidenceTable rows={d.evidence} /></Card>
    </>
  );
}

function Synthetic() {
  const DEF = { seed: 7, spike_hour: 2, spike_amplitude: 1.6, noise: 0.25, anomaly_day: 16, anomaly_hour: 14, anomaly_amplitude: 2.0 };
  const [p, setP] = useState<any>(DEF);
  const [d, setD] = useState<any>(null);
  const run = (q = p) => api(`/api/uc5/synthetic?${new URLSearchParams(Object.entries(q).map(([k, v]) => [k, String(v)]))}`).then(setD);
  useEffect(() => { run(); /* eslint-disable-next-line */ }, []);
  const set = (k: string) => (v: number) => setP({ ...p, [k]: v });
  const s = d?.series.map((r: any) => ({ ...r, naive_pt: r.naive_alarm ? r.observed : null, ctx_pt: r.contextual_alarm ? r.observed : null }));
  return (
    <>
      <OriginBanner origin="SYNTHETIC" label={d?.label ?? "SYNTHETIC PERIODIC SCENARIO — NOT OBSERVED IN BGL DATA"} />
      <Card title="Scenario input" right={<button className="btn" onClick={() => run()}>Run</button>} sub="A scheduled daily burst (e.g. a nightly job) plus one injected genuine anomaly. Seasonal profile learned on the first 7 days; alarms evaluated afterwards.">
        <div className="controls">
          <Slider label="Daily spike hour" value={p.spike_hour} min={0} max={23} onChange={set("spike_hour")} />
          <Slider label="Spike amplitude (log)" value={p.spike_amplitude} min={0.2} max={3} step={0.1} onChange={set("spike_amplitude")} />
          <Slider label="Noise (log σ)" value={p.noise} min={0.05} max={0.8} step={0.05} onChange={set("noise")} />
          <Slider label="Anomaly day" value={p.anomaly_day} min={8} max={20} onChange={set("anomaly_day")} />
          <Slider label="Anomaly hour" value={p.anomaly_hour} min={0} max={23} onChange={set("anomaly_hour")} />
          <Slider label="Anomaly amplitude (log)" value={p.anomaly_amplitude} min={0} max={3} step={0.1} onChange={set("anomaly_amplitude")} />
          <Slider label="Seed" value={p.seed} min={1} max={100} onChange={set("seed")} />
        </div>
      </Card>
      {!d ? <Loading /> : <>
        <div className="grid g2">
          {[["Naive detector", d.naive], ["Contextual detector", d.contextual]].map(([n, x]: any) => (
            <Card key={n} title={n}>
              <div className="grid g4">
                <div className="kpi"><div className="l">Alarm hours</div><div className="v">{x.alarm_hours}</div></div>
                <div className="kpi"><div className="l">False positives</div><div className="v">{x.false_positive_hours}</div></div>
                <div className="kpi"><div className="l">Periodic spikes alarmed</div><div className="v">{x.periodic_spikes_alarmed}</div></div>
                <div className="kpi"><div className="l">Injected anomaly</div><div className="v">{x.detected_anomaly ? "✓ detected" : "✗ missed"}</div></div>
              </div>
            </Card>))}
        </div>
        <Card title="Synthetic event rate with alarms">
          <Legend items={[{ c: C.s1, l: "Observed (synthetic)" }, { c: C.s3, l: "Seasonal expectation" }, { c: C.s2, l: "Naive alarm" }, { c: C.critical, l: "Contextual alarm" }]} />
          <ResponsiveContainer width="100%" height={300}>
            <ComposedChart data={s} margin={{ left: 0, right: 12, top: 8 }}>
              <CartesianGrid {...gridProps} /><XAxis dataKey="t" {...axisProps} minTickGap={60} /><YAxis {...axisProps} width={56} />
              <Tooltip />
              <Line dataKey="observed" stroke={C.s1} dot={false} strokeWidth={1.6} isAnimationActive={false} />
              <Line dataKey="expected" stroke={C.s3} dot={false} strokeWidth={2} isAnimationActive={false} />
              <Scatter dataKey="naive_pt" fill={C.s2} isAnimationActive={false} />
              <Scatter dataKey="ctx_pt" fill={C.critical} shape="diamond" isAnimationActive={false} />
              <ReferenceLine x={d.series[7 * 24].t} stroke={C.ink2} label={{ value: "seasonal profile learned →", fontSize: 11, fill: C.ink2, position: "insideTopRight" }} />
            </ComposedChart>
          </ResponsiveContainer>
        </Card>
        <Explain>
          The naive detector alarms on {d.naive.periodic_spikes_alarmed} scheduled daily bursts; the contextual detector recognises them as the recurring pattern
          ({d.contextual.periodic_spikes_alarmed} alarmed) and {d.contextual.detected_anomaly ? "still detects" : "misses"} the injected genuine anomaly.
          False positives: {d.naive.false_positive_hours} → {d.contextual.false_positive_hours}. These are synthetic values only.
        </Explain>
      </>}
    </>
  );
}
