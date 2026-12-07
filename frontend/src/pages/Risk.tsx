import { useEffect, useState } from "react";
import { Bar, BarChart, CartesianGrid, Cell, ComposedChart, Line, ReferenceArea, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api, fmt } from "../api";
import { axisProps, C, Card, Explain, gridProps, Kpi, Legend, Loading, OriginBanner, RiskBadge, tFull, tShort } from "../components/ui";

const BAND_C: Record<string, string> = { LOW: C.good, MEDIUM: C.warning, HIGH: C.serious, CRITICAL: C.critical };
const pct = (x: number | null | undefined, d = 1) => (x == null ? "—" : `${(x * 100).toFixed(d)}%`);
const toLocalInput = (us: number) => new Date(us / 1000).toISOString().slice(0, 16);

export default function Risk() {
  const [rep, setRep] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [range, setRange] = useState<[number, number] | null>(null);
  const [tl, setTl] = useState<any>(null);
  const [focus, setFocus] = useState<number | null>(null);
  const [ex, setEx] = useState<any>(null);

  useEffect(() => {
    api("/api/risk/report").then((r) => {
      setRep(r);
      const e = r.examples[0];
      if (e) { setRange([e.start, e.end]); setFocus(e.focus + 300_000_000); }
    }).catch((e) => setErr(e.message));
  }, []);
  useEffect(() => { if (range) api(`/api/risk/timeline?start_us=${range[0]}&end_us=${range[1]}`).then(setTl).catch((e) => setErr(e.message)); }, [range]);
  useEffect(() => { if (focus) api(`/api/risk/explain?t_us=${focus}`).then(setEx).catch((e) => setErr(e.message)); }, [focus]);

  if (!rep) return <Loading err={err} />;
  const bands: { b: string; a: string; z: string }[] = [];
  tl?.points.forEach((p: any, i: number) => {
    const l = bands[bands.length - 1];
    const nx = tl.points[i + 1]?.t ?? p.t;
    if (l && l.b === p.band) l.z = nx; else bands.push({ b: p.band, a: p.t, z: nx });
  });
  const majors: { a: string; z: string }[] = [];
  tl?.points.forEach((p: any, i: number) => {
    if (!p.major) return;
    const prev = tl.points[i - 1];
    const nx = tl.points[i + 1]?.t ?? p.t;
    if (prev?.major && majors.length) majors[majors.length - 1].z = nx; else majors.push({ a: p.t, z: nx });
  });
  const ml = rep.major_incident_lead;
  return (
    <>
      <h1>Risk intelligence</h1>
      <p className="sub">A transparent operational-risk score. Weights are learned from data, the output is calibrated on validation data, and every risk level shows the factors behind it and why it changed.</p>
      <OriginBanner origin="REAL" />

      <Card title="What the risk score means">
        <Explain>
          <b>Operational risk</b> = calibrated probability that <b>major-incident alert activity</b> (≥ 8 midplanes or ≥ 1,000 alert records) is present in the
          <b> next 60 minutes</b>. Bands: <RiskBadge level="CRITICAL" /> ≥ 50 % · <RiskBadge level="HIGH" /> ≥ 25 % · <RiskBadge level="MEDIUM" /> ≥ {pct(rep.medium_threshold)} (2 × base rate) · <RiskBadge level="LOW" /> otherwise.
          It is not the same as the anomaly score, the alert probability, the model confidence or the prediction uncertainty — those are shown separately below.
        </Explain>
        <details><summary>Full methodology</summary><pre style={{ whiteSpace: "pre-wrap", fontSize: 12 }}>{rep.methodology}</pre></details>
      </Card>

      <div className="grid g2">
        <Card title="Factors and learned weights" sub="Logistic-regression coefficients on standardised factors, fitted on the fit period only — no hand-picked weights.">
          <table>
            <thead><tr><th>Factor</th><th className="num">Weight</th><th className="num">Ranking power alone (test AUC)</th></tr></thead>
            <tbody>{rep.factors.map((f: any) => (
              <tr key={f.key}><td title={f.definition}><b>{f.label}</b><div className="hint">{f.definition}</div></td>
                <td className="num" style={{ color: f.weight < 0 ? C.s2 : undefined }}>{f.weight > 0 ? "+" : ""}{f.weight.toFixed(3)}</td>
                <td className="num">{f.test_auc_alone.toFixed(3)}</td></tr>))}</tbody>
          </table>
          <p className="hint">Weights are learned jointly. Correlated factors share credit, so a factor can get a negative weight even though it rises before incidents on its own (e.g. alert acceleration vs. alert rate). Read contributions together, not one at a time. AUC 0.5 = no ranking power.</p>
        </Card>
        <Card title="Does it work? (test period, never used for fitting or calibration)">
          <table>
            <thead><tr><th>Band</th><th className="num">Share of time</th><th className="num">Observed major activity in next 60 min</th><th className="num">vs. base rate</th></tr></thead>
            <tbody>{rep.bands_on_test.map((b: any) => (
              <tr key={b.band}><td><RiskBadge level={b.band} /></td><td className="num">{pct(b.share_of_time)}</td><td className="num">{pct(b.observed_major_activity_rate)}</td>
                <td className="num">{b.observed_major_activity_rate == null ? "—" : `${(b.observed_major_activity_rate / rep.test.base_rate).toFixed(1)}×`}</td></tr>))}</tbody>
          </table>
          <div className="grid g4" style={{ marginTop: 10 }}>
            <Kpi l="Base rate (test)" v={pct(rep.test.base_rate)} /><Kpi l="ROC-AUC" v={rep.test.roc_auc} /><Kpi l="PR-AUC" v={rep.test.pr_auc} s={`${(rep.test.pr_auc / rep.test.base_rate).toFixed(1)}× base`} />
            <Kpi l="Brier skill" v={rep.test.brier_skill_score.toFixed(3)} s="> 0 = beats base rate" />
          </div>
          <Explain>
            The bands separate well: time spent in CRITICAL was followed by major activity {(rep.bands_on_test[3].observed_major_activity_rate / rep.test.base_rate).toFixed(0)}× more often than average.
            But calibration drifts: CRITICAL was calibrated as ≥ 50 % and is {pct(rep.bands_on_test[3].observed_major_activity_rate)} on the test period, and overall Brier skill is slightly negative.
            <b> Early warning is limited:</b> of {ml.not_already_active} test-period major incidents that were not already active, only {ml.warned_before_start} reached HIGH/CRITICAL in the 6 h before they started.
            The score is mostly a fast <b>nowcast</b> — it rises within the first 5 minutes of an incident.
          </Explain>
        </Card>
      </div>

      <Card title="Risk timeline" sub="Click anywhere on the chart to explain the risk at that time." right={
        <span style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
          {rep.examples.map((e: any) => <button key={e.label} className="btn ghost" onClick={() => { setRange([e.start, e.end]); setFocus(e.focus + 300_000_000); }}>{e.label}</button>)}
        </span>}>
        {range && <div className="controls" style={{ marginBottom: 6 }}>
          <label className="ctl"><span>From (UTC)</span><input type="datetime-local" value={toLocalInput(range[0])} onChange={(e) => setRange([Date.parse(e.target.value + ":00Z") * 1000, range[1]])} /></label>
          <label className="ctl"><span>To (UTC)</span><input type="datetime-local" value={toLocalInput(range[1])} onChange={(e) => setRange([range[0], Date.parse(e.target.value + ":00Z") * 1000])} /></label>
        </div>}
        <Legend items={[{ c: C.s1, l: "operational risk (calibrated)" }, { c: C.ink2, l: "band thresholds", dash: true }, { c: C.critical, l: "major activity (hindsight, shaded)" }]} />
        {tl ? <>
          <ResponsiveContainer width="100%" height={260}>
            <ComposedChart data={tl.points} margin={{ left: 0, right: 12, top: 8 }} onClick={(e: any) => { const p = e?.activePayload?.[0]?.payload; if (p) setFocus(p.t_us + 300_000_000); }}>
              <CartesianGrid {...gridProps} /><XAxis dataKey="t" tickFormatter={tShort} {...axisProps} minTickGap={60} />
              <YAxis {...axisProps} domain={[0, 1]} width={40} tickFormatter={(v) => `${v * 100}%`} />
              <Tooltip labelFormatter={tFull} formatter={(v: any, n: any) => [n === "risk" ? pct(v) : v, n]} />
              {majors.map((m) => <ReferenceArea key={m.a} x1={m.a} x2={m.z} fill={C.critical} fillOpacity={0.1} />)}
              {[0.5, 0.25, rep.medium_threshold].map((y) => <ReferenceLine key={y} y={y} stroke={C.ink2} strokeDasharray="4 4" />)}
              {ex?.t && <ReferenceLine x={tl.points.reduce((b: any, p: any) => (Math.abs(p.t_us - (focus! - 300_000_000)) < Math.abs(b.t_us - (focus! - 300_000_000)) ? p : b), tl.points[0])?.t} stroke="#14202e" strokeWidth={1.5} />}
              <Line dataKey="risk" stroke={C.s1} dot={false} strokeWidth={2} isAnimationActive={false} />
            </ComposedChart>
          </ResponsiveContainer>
          <div className="bandstrip">{bands.map((b, i) => <span key={i} title={`${b.b} ${tShort(b.a)}`} style={{ flex: 1, background: BAND_C[b.b] }} />)}</div>
          <p className="hint">Band strip under the chart: <span style={{ color: C.good }}>■</span> LOW <span style={{ color: C.warning }}>■</span> MEDIUM <span style={{ color: C.serious }}>■</span> HIGH <span style={{ color: C.critical }}>■</span> CRITICAL. {tl.transitions.length} band changes in this range{tl.display_step > 1 ? ` · display shows max per ${tl.display_step} buckets` : ""}.</p>
        </> : <p className="hint">Loading…</p>}
      </Card>

      {ex && ex.status === "available" && <Explanation e={ex} />}
      {ex && ex.status !== "available" && <div className="card err">{ex.reason}</div>}
    </>
  );
}

function Explanation({ e }: { e: any }) {
  const contrib = [...e.contributions].sort((a: any, b: any) => b.contribution - a.contribution);
  return (
    <Card title={<>Risk at {tFull(e.t)} <span className="hint">· {e.period}</span></>} right={<RiskBadge level={e.operational_risk.band} />}>
      <h3>Five separate quantities — they answer different questions</h3>
      <div className="grid g5">
        <Kpi l="① Operational risk score" v={<>{e.operational_risk.score_0_100} <RiskBadge level={e.operational_risk.band} /></>} s={e.operational_risk.definition} />
        <Kpi l="② Anomaly score" v={<>{e.anomaly_score.score.toFixed(3)} {e.anomaly_score.flagged ? <span className="badge st-serious">! above threshold</span> : <span className="badge st-good">✓ normal</span>}</>}
          s={`threshold ${e.anomaly_score.threshold.toFixed(3)} · ${e.anomaly_score.definition}`} />
        <Kpi l="③ Predicted alert probability" v={pct(e.predicted_alert_probability.probability)} s={e.predicted_alert_probability.definition} />
        <Kpi l="④ Model confidence" v={e.model_confidence.level ?? "—"} s={e.model_confidence.basis} />
        <Kpi l="⑤ Prediction uncertainty" v={e.prediction_uncertainty ? `${pct(e.prediction_uncertainty.probability_90[0])} – ${pct(e.prediction_uncertainty.probability_90[1])}` : "—"}
          s={e.prediction_uncertainty ? `90 % interval for ③ · alert count 80 %: ${e.prediction_uncertainty.count_80.join("–")}` : "unavailable"} />
      </div>

      <div className="grid g2">
        <div>
          <h3>Why is the risk {e.operational_risk.band}? — contributing factors</h3>
          <ResponsiveContainer width="100%" height={290}>
            <BarChart data={contrib} layout="vertical" margin={{ left: 10, right: 20, top: 4 }}>
              <CartesianGrid stroke={C.grid} horizontal={false} />
              <XAxis type="number" {...axisProps} /><YAxis type="category" dataKey="label" width={190} {...axisProps} />
              <Tooltip formatter={(v: any) => [`${v > 0 ? "+" : ""}${Number(v).toFixed(3)} log-odds`, "contribution"]} />
              <ReferenceLine x={0} stroke={C.axis} />
              <Bar dataKey="contribution" radius={[0, 4, 4, 0]} isAnimationActive={false}>
                {contrib.map((c: any) => <Cell key={c.key} fill={c.contribution >= 0 ? C.s2 : C.s1} />)}
              </Bar>
            </BarChart>
          </ResponsiveContainer>
          <p className="hint">Contribution = weight × (value − fit-period mean) / fit-period std, in log-odds. Orange pushes risk up, blue pulls it down. Intercept {e.intercept}; total logit {e.logit}.</p>
        </div>
        <div>
          <h3>Why did it change?</h3>
          {Object.entries(e.change).map(([k, c]: any) => <Explain key={k}>{c.why}</Explain>)}
          <table style={{ marginTop: 8 }}>
            <thead><tr><th>Factor</th><th className="num">Value now</th><th className="num">1 h ago</th><th className="num">Δ contribution</th></tr></thead>
            <tbody>{e.change["1 h earlier"].deltas.map((d: any) => (
              <tr key={d.key}><td>{d.label}</td><td className="num">{d.value_now}</td><td className="num">{d.value_then}</td>
                <td className="num" style={{ color: d.delta_contribution > 0.05 ? C.s2 : d.delta_contribution < -0.05 ? C.s1 : undefined }}>{d.delta_contribution > 0 ? "+" : ""}{d.delta_contribution}</td></tr>))}</tbody>
          </table>
          <p className="hint">Most abnormal component now: <b>{e.top_component}</b>. Hindsight (validation only): alerts in this bucket {fmt(e.observed.alerts_this_bucket)}, major activity now {String(e.observed.major_activity_now)}, in next 60 min {String(e.observed.major_activity_next_60min)}.</p>
        </div>
      </div>
      <details><summary>Model skill note for ③–⑤</summary><p className="hint">{e.model_confidence.skill}</p></details>
    </Card>
  );
}
