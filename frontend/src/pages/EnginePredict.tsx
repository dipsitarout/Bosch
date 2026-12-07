import { useEffect, useState } from "react";
import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api, fmt } from "../api";
import { axisProps, C, Card, EvidenceTable, Explain, gridProps, Kpi, Legend, Loading, OriginBanner, RiskBadge, tFull } from "../components/ui";

const HZ = [5, 15, 30, 60];
const pct = (x: number | null | undefined, d = 1) => (x == null ? "—" : `${(x * 100).toFixed(d)}%`);

export default function EnginePredict() {
  const [rep, setRep] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [t, setT] = useState("");
  const [h, setH] = useState(30);
  const [p, setP] = useState<any>(null);
  const [perr, setPerr] = useState<string | null>(null);
  useEffect(() => {
    api("/api/engine/predict/report").then((r) => { setRep(r); setT(r.examples[0].t.slice(0, 19)); }).catch((e) => setErr(e.message));
  }, []);
  const go = (tt = t, hh = h) => { setPerr(null); api(`/api/engine/predict?t=${encodeURIComponent(tt + "Z")}&horizon=${hh}`).then(setP).catch((e) => setPerr(e.message)); };
  useEffect(() => { if (rep && t) go(); /* eslint-disable-next-line */ }, [rep]);

  if (!rep) return <Loading err={err} />;
  return (
    <>
      <h1>Core engine · Predictive engine</h1>
      <p className="sub">Probability and expected number of BGL alert records in the next 5, 15, 30 and 60 minutes, with calibration, uncertainty, contributing features and evidence.</p>
      <OriginBanner origin="REAL" />

      <Card title="Make a prediction">
        <div className="controls">
          <label className="ctl"><span>Issue time (UTC)</span><input type="datetime-local" step={1} value={t} onChange={(e) => setT(e.target.value)} /></label>
          <label className="ctl"><span>Horizon</span><select value={h} onChange={(e) => setH(+e.target.value)}>{HZ.map((x) => <option key={x} value={x}>{x} min</option>)}</select></label>
          <button className="btn" onClick={() => go()}>Predict</button>
        </div>
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 8 }}>
          {rep.examples.map((e: any) => <button key={e.label} className="btn ghost" onClick={() => { const tt = e.t.slice(0, 19); setT(tt); go(tt, h); }}>{e.label}</button>)}
        </div>
      </Card>
      {perr && <div className="card err">{perr}</div>}
      {p && <PredictionView p={p} />}

      <Card title="Target definition, splits and leakage control">
        <pre style={{ whiteSpace: "pre-wrap", fontSize: 12, margin: 0 }}>{rep.target_and_protocol}</pre>
        <table style={{ marginTop: 8 }}><tbody>{Object.entries(rep.splits).map(([k, v]: any) => <tr key={k}><td><b>{k}</b></td><td className="mono">{tFull(v[0])} → {tFull(v[1])}</td></tr>)}</tbody></table>
      </Card>

      <Card title="Model comparison on the test period (never used for fitting or selection)" sub="Selection was made on the second half of the validation period by Brier score. Brier skill score > 0 means better than always predicting the base rate.">
        <table>
          <thead><tr><th>Horizon</th><th>Model</th><th className="num">Base rate</th><th className="num">PR-AUC</th><th className="num">PR lift</th><th className="num">ROC-AUC</th><th className="num">Brier</th><th className="num">Brier skill</th><th className="num">ECE</th><th className="num">Count MAE (log1p)</th><th className="num">80% / 95% interval coverage</th></tr></thead>
          <tbody>{HZ.flatMap((hz) => {
            const H = rep.horizons[hz];
            const rows = Object.entries(H.models).map(([k, m]: any) => (
              <tr key={hz + k} className={m.selected ? "sel" : ""}><td>{hz} min</td><td>{m.model}{m.selected && <b> ✓ selected</b>}</td>
                <td className="num">{pct(m.test.prevalence)}</td><td className="num">{m.test.pr_auc}</td><td className="num">{m.test.pr_lift}×</td><td className="num">{m.test.roc_auc}</td>
                <td className="num">{m.test.brier}</td><td className="num" style={{ color: m.test.brier_skill_score <= 0 ? C.critical : undefined }}>{m.test.brier_skill_score > 0 ? "+" : ""}{m.test.brier_skill_score}</td>
                <td className="num">{m.test.ece}</td><td className="num">{m.test_count.mae_log1p}</td><td className="num">{pct(m.test_count.coverage_80, 0)} / {pct(m.test_count.coverage_95, 0)}</td></tr>));
            const ref = Object.entries(H.reference).map(([k, m]: any) => (
              <tr key={hz + k} className="hint"><td>{hz} min</td><td>{k}</td><td className="num">{pct(m.prevalence)}</td><td className="num">{m.pr_auc}</td><td className="num">{m.pr_lift}×</td><td className="num">{m.roc_auc}</td><td className="num">{m.brier}</td><td className="num">{m.brier_skill_score}</td><td className="num">{m.ece}</td><td /><td /></tr>));
            return [...rows, ...ref];
          })}</tbody>
        </table>
        {HZ.map((hz) => <Explain key={hz}><b>{hz} min · {rep.horizons[hz].selected_model}:</b> {rep.horizons[hz].skill}</Explain>)}
      </Card>

      <div className="grid g2">
        <Card title="Reliability of the selected 30-min model (test period)" sub="Predicted probability vs. observed frequency, per probability bin. On the diagonal = well calibrated.">
          <Legend items={[{ c: C.s1, l: "observed frequency" }, { c: C.ink2, l: "perfect calibration", dash: true }]} />
          <ResponsiveContainer width="100%" height={220}>
            <LineChart data={rep.horizons["30"].test_reliability_selected} margin={{ left: 0, right: 12, top: 8 }}>
              <CartesianGrid {...gridProps} /><XAxis dataKey="predicted" type="number" domain={[0, 1]} {...axisProps} /><YAxis {...axisProps} domain={[0, 1]} width={40} />
              <Tooltip /><ReferenceLine segment={[{ x: 0, y: 0 }, { x: 1, y: 1 }]} stroke={C.ink2} strokeDasharray="5 4" />
              <Line dataKey="observed" stroke={C.s1} strokeWidth={2} isAnimationActive={false} />
            </LineChart>
          </ResponsiveContainer>
          <p className="hint">Bins: {rep.horizons["30"].test_reliability_selected.map((b: any) => `${b.bin} (n=${fmt(b.n)})`).join(" · ")}</p>
        </Card>
        <Card title="Per-category models (test PR-AUC vs. base rate)">
          <table><thead><tr><th>Category</th>{HZ.map((hz) => <th key={hz} className="num">{hz} min</th>)}</tr></thead>
            <tbody>{rep.horizons["60"] && Object.keys(rep.horizons["60"].categories).map((c) => (
              <tr key={c}><td className="mono">{c}</td>{HZ.map((hz) => { const x = rep.horizons[hz].categories[c]; const m = x?.test;
                return <td key={hz} className="num">{!m || m.pr_auc == null ? <span className="hint">not evaluable</span> : <>{m.pr_auc} <span className="hint">/ {pct(m.prevalence, 2)}</span></>}</td>; })}</tr>))}</tbody></table>
          <p className="hint">“not evaluable” = the category never (or always) occurs in the test period. Logistic regression per category, isotonic-calibrated on validation.</p>
        </Card>
      </div>

      <Card title="Limitations"><ul style={{ margin: 0 }}>{rep.limitations.map((l: string) => <li key={l} style={{ fontSize: 13 }}>{l}</li>)}</ul></Card>
    </>
  );
}

function PredictionView({ p }: { p: any }) {
  if (p.status !== "available") return (
    <Card title={`Prediction ${p.prediction_id}`} right={<span className="badge st-idle">○ UNAVAILABLE</span>}>
      <Explain><b>No prediction issued.</b> {p.reason}</Explain>
      <p className="hint">Issued at {tFull(p.issued_at)} · horizon {p.horizon_min} min · dataset {p.dataset_checksum.slice(0, 12)}…</p>
    </Card>
  );
  return (
    <Card title={<>Prediction {p.prediction_id} <span className="hint">· {p.period}</span></>} right={<RiskBadge level={p.risk_category} />}>
      <p className="hint">{p.target_definition}</p>
      <div className="grid g5">
        <Kpi l={`P(≥1 alert in ${p.horizon_min} min)`} v={pct(p.probability)} s={`base rate ${pct(p.base_rate)} · 90% interval ${pct(p.uncertainty_interval.probability_90[0])}–${pct(p.uncertainty_interval.probability_90[1])}`} />
        <Kpi l="Expected alert records" v={fmt(p.expected_count, 2)} s={`80%: ${p.count_interval_80[0]}–${p.count_interval_80[1]} · 95%: ${p.count_interval_95[0]}–${p.count_interval_95[1]}`} />
        <Kpi l="Risk category" v={<RiskBadge level={p.risk_category} />} s="provisional (Part 5)" />
        <Kpi l="Confidence" v={p.confidence} />
        <Kpi l="Observed outcome" v={p.observed_outcome ? fmt(p.observed_outcome.alert_records) : "—"} s="hindsight, for validation only" />
      </div>
      <Explain><b>Model skill:</b> {p.skill}</Explain>
      <p className="hint">Confidence basis: {p.confidence_basis}</p>
      <div className="grid g2">
        <div>
          <h3>Contributing features</h3>
          <table><thead><tr><th>Feature</th><th className="num">Value</th><th className="num">Contribution (log-rate)</th><th>Effect</th></tr></thead>
            <tbody>{p.contributing_features.map((c: any) => <tr key={c.feature}><td className="mono">{c.feature}</td><td className="num">{c.value}</td>
              <td className="num">{c.log_rate_contribution ?? "—"}</td><td>{c.effect}{c.multiplier != null && c.log_rate_contribution !== 0 && <span className="hint"> (×{c.multiplier})</span>}</td></tr>)}</tbody></table>
          <h3>Category probabilities</h3>
          <table><thead><tr><th>Category</th><th className="num">P(≥1 in horizon)</th><th className="num">Last 1 h</th><th className="num">Last 24 h</th></tr></thead>
            <tbody>{p.categories.map((c: any) => <tr key={c.category}><td className="mono">{c.category}</td><td className="num">{pct(c.probability)}</td><td className="num">{c.alerts_last_1h}</td><td className="num">{c.alerts_last_24h}</td></tr>)}</tbody></table>
        </div>
        <div>
          <h3>Calibration</h3>
          <table><tbody>
            {[["Method", p.calibration.method], ["Selected model", p.calibration.model],
              ["Test bin for this probability", p.calibration.test_bin ? `${p.calibration.test_bin.bin}: predicted ${pct(p.calibration.test_bin.predicted)}, observed ${pct(p.calibration.test_bin.observed)} (n=${fmt(p.calibration.test_bin.n)})` : "—"],
              ["Test Brier / skill", `${p.calibration.test_metrics.brier} / ${p.calibration.test_metrics.brier_skill_score}`], ["Test ECE", p.calibration.test_metrics.ece],
              ["Uncertainty method", p.uncertainty_interval.method], ["Model version", p.model_version], ["Dataset checksum", p.dataset_checksum]]
              .map(([k, v]) => <tr key={k as string}><td className="hint" style={{ width: 190 }}>{k}</td><td className="mono" style={{ fontSize: 11.5 }}>{String(v)}</td></tr>)}
          </tbody></table>
          <h3>Evidence — last hour before issue time</h3>
          <p className="hint">{Object.entries(p.evidence.last_hour).map(([k, v]) => `${k.replace(/_/g, " ")}: ${fmt(v as number)}`).join(" · ")}</p>
        </div>
      </div>
      <EvidenceTable rows={p.evidence.records} />
      <details><summary>Limitations</summary><ul>{p.limitations.map((l: string) => <li key={l} style={{ fontSize: 12 }}>{l}</li>)}</ul></details>
    </Card>
  );
}
