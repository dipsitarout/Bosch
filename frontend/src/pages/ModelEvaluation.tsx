import { useEffect, useState } from "react";
import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api, fmt } from "../api";
import { axisProps, C, Card, Explain, gridProps, Kpi, Loading, OriginBanner, PageHead, Tabs } from "../components/ui";
import Evaluation13, { Operational } from "./Evaluation13";
import { Shap } from "./Advanced";
import EarlyWarningStudy from "../components/EarlyWarningStudy";

function OpsTab() {
  const [d, setD] = useState<any>(null);
  useEffect(() => { api("/api/eval/report").then(setD).catch(() => setD({})); }, []);
  if (!d) return <Loading />;
  return <Operational o={d.operational} inf={d.report?.classification?.inference_latency} />;
}

const n = (v: any, d = 3) => (v == null || Number.isNaN(v) ? "—" : Number(v).toFixed(d));
const pct = (v: any, d = 1) => (v == null ? "—" : `${(v * 100).toFixed(d)}%`);
const Sk = ({ v }: { v: number }) => <span className={`badge ${v > 0.005 ? "st-good" : v >= -0.005 ? "st-idle" : "st-serious"}`}>{v > 0 ? "+" : ""}{n(v, 4)}</span>;

function Prediction({ rows }: { rows: any[] }) {
  const [h, setH] = useState(rows[0]?.horizon_min);
  const cur = rows.find((r) => r.horizon_min === h);
  return (
    <>
      <Card title="Selected model per horizon — test period (50–100 % of the timeline)" sub="Target: ≥1 BGL alert record in the next h minutes, issued every 5 min. Brier skill score (BSS) > 0 = better than always predicting the base rate.">
        <div className="tablewrap"><table>
          <thead><tr><th>Horizon</th><th>Selected model</th><th className="num">Base rate</th><th className="num">PR-AUC</th><th className="num">PR lift</th><th className="num">ROC-AUC</th>
            <th className="num">Brier</th><th className="num">Brier (base rate)</th><th>BSS</th><th className="num">ECE</th><th className="num">Log loss</th><th className="num">Count 80 % / 95 % coverage</th><th className="num">Test rows</th></tr></thead>
          <tbody>{rows.map((r) => (
            <tr key={r.horizon_min} className={`clickable ${r.horizon_min === h ? "sel" : ""}`} onClick={() => setH(r.horizon_min)}>
              <td><b>{r.horizon_min} min</b></td><td>{r.selected_model}</td><td className="num">{pct(r.prevalence)}</td><td className="num">{n(r.pr_auc)}</td><td className="num">{n(r.pr_lift, 2)}×</td>
              <td className="num">{n(r.roc_auc)}</td><td className="num">{n(r.brier, 4)}</td><td className="num">{n(r.brier_climatology, 4)}</td><td><Sk v={r.brier_skill_score} /></td>
              <td className="num">{n(r.ece, 4)}</td><td className="num">{n(r.log_loss, 4)}</td><td className="num">{pct(r.count_coverage_80)} / {pct(r.count_coverage_95)}</td><td className="num">{fmt(r.rows_test)}</td></tr>))}</tbody>
        </table></div>
      </Card>
      {cur && <div className="grid g2">
        <Card title={`All candidate models and reference baselines — ${cur.horizon_min} min`} sub="Click a horizon row above to switch.">
          <table><thead><tr><th>Model</th><th className="num">PR-AUC</th><th className="num">ROC-AUC</th><th className="num">Brier</th><th>BSS</th></tr></thead>
            <tbody>
              {Object.entries(cur.all_models).map(([k, v]: any) => <tr key={k}><td>{k}{k === cur.selected_model && <span className="badge st-good" style={{ marginLeft: 6 }}>selected</span>}</td>
                <td className="num">{n(v.pr_auc)}</td><td className="num">{n(v.roc_auc)}</td><td className="num">{n(v.brier, 4)}</td><td><Sk v={v.brier_skill_score} /></td></tr>)}
              {Object.entries(cur.reference ?? {}).map(([k, v]: any) => <tr key={k}><td><i>{k}</i> <span className="badge st-idle">reference</span></td>
                <td className="num">{n(v.pr_auc)}</td><td className="num">{n(v.roc_auc)}</td><td className="num">{n(v.brier, 4)}</td><td><Sk v={v.brier_skill_score} /></td></tr>)}
            </tbody></table>
          <p className="hint">{cur.skill}</p>
        </Card>
        <Card title={`Reliability diagram — ${cur.horizon_min} min (test)`} sub="Predicted probability vs observed frequency per bin. Diagonal = perfectly calibrated.">
          <ResponsiveContainer width="100%" height={260}>
            <LineChart data={cur.reliability} margin={{ right: 10 }}><CartesianGrid {...gridProps} />
              <XAxis dataKey="predicted" type="number" domain={[0, 1]} {...axisProps} tickFormatter={(v) => `${v * 100}%`} />
              <YAxis domain={[0, 1]} {...axisProps} tickFormatter={(v) => `${v * 100}%`} width={44} />
              <Tooltip formatter={(v: any) => pct(v)} labelFormatter={(l) => `predicted ${pct(Number(l))}`} />
              <ReferenceLine segment={[{ x: 0, y: 0 }, { x: 1, y: 1 }]} stroke={C.axis} strokeDasharray="4 3" />
              <Line dataKey="observed" name="Observed frequency" stroke={C.s1} strokeWidth={2} dot={{ r: 4 }} isAnimationActive={false} />
            </LineChart>
          </ResponsiveContainer>
        </Card>
      </div>}
    </>
  );
}

function Anomaly({ d }: { d: any }) {
  return (
    <>
      <Card title="Anomaly detector benchmark — evaluation half, default parameters" sub="Precision vs alert labels = share of anomalies containing BGL alert records. Incident recall = share of incidents overlapped by ≥1 anomaly.">
        <div className="tablewrap tall"><table>
          <thead><tr><th className="num">Res.</th><th>Detector</th><th>Metric</th><th className="num">Anomalies</th><th className="num">/ day</th><th className="num">Precision</th><th className="num">Incident recall</th><th className="num">Major recall</th></tr></thead>
          <tbody>{d.anomaly_engine.rows.map((r: any, i: number) => (
            <tr key={i}><td className="num">{r.resolution_min}m</td><td>{r.detector}</td><td className="mono">{r.metric ?? r.kind}</td><td className="num">{fmt(r.anomalies)}</td><td className="num">{n(r.anomalies_per_day, 2)}</td>
              <td className="num">{pct(r.precision_vs_alert_labels)}</td><td className="num">{pct(r.incident_recall)}</td><td className="num">{pct(r.major_incident_recall)}</td></tr>))}</tbody>
        </table></div>
        {d.anomaly_engine.label_overlap?.note && <p className="hint">{d.anomaly_engine.label_overlap.note}</p>}
      </Card>
      {d.window_anomaly_models && <Card title="Window-level anomaly models (template-count vectors)" sub="Evaluated against windows that contain alert records.">
        <table><thead><tr><th>View</th><th>Model</th><th className="num">ROC-AUC</th><th className="num">PR-AUC</th><th className="num">Precision</th><th className="num">Recall</th><th className="num">F1</th><th className="num">Positives / n</th></tr></thead>
          <tbody>{Object.entries(d.window_anomaly_models).flatMap(([view, ms]: any) => Object.entries(ms).filter(([, v]: any) => v && typeof v === "object" && "roc_auc" in v).map(([m, v]: any) => (
            <tr key={view + m}><td>{view}</td><td className="mono">{m}</td><td className="num">{n(v.roc_auc)}</td><td className="num">{n(v.pr_auc)}</td><td className="num">{n(v.precision)}</td>
              <td className="num">{n(v.recall)}</td><td className="num">{n(v.f1)}</td><td className="num">{fmt(v.positives)} / {fmt(v.n)}</td></tr>)))}</tbody></table>
      </Card>}
    </>
  );
}

function RiskEval({ r }: { r: any }) {
  const l = r.major_incident_lead;
  return (
    <>
      <div className="grid g5 kpis">
        <Kpi l="Risk PR-AUC (test)" v={n(r.test?.pr_auc)} s={`base rate ${pct(r.test?.base_rate)}`} />
        <Kpi l="Risk ROC-AUC" v={n(r.test?.roc_auc)} />
        <Kpi l="Brier skill" v={<Sk v={r.test?.brier_skill_score} />} />
        <Kpi l="Major incidents warned early" v={`${l?.warned_before_start} / ${l?.not_already_active}`} s="not already active at warning time" />
        <Kpi l="Median lead (when warned)" v={l?.median_lead_min != null ? `${l.median_lead_min} min` : "—"} />
      </div>
      <Card title="Risk bands on the test period" sub="Does a higher band really mean more major-incident activity?">
        <table><thead><tr><th>Band</th><th className="num">Share of time</th><th className="num">5-min buckets</th><th className="num">Observed major activity rate</th></tr></thead>
          <tbody>{r.bands_on_test?.map((b: any) => <tr key={b.band}><td><b>{b.band}</b></td><td className="num">{pct(b.share_of_time)}</td><td className="num">{fmt(b.buckets)}</td><td className="num">{pct(b.observed_major_activity_rate)}</td></tr>)}</tbody></table>
      </Card>
      <Card title="Risk factors" sub="Weights of the composite risk score and each factor's stand-alone test ROC-AUC.">
        <table><thead><tr><th>Factor</th><th>Definition</th><th className="num">Weight</th><th className="num">Test AUC alone</th></tr></thead>
          <tbody>{r.factors?.map((f: any) => <tr key={f.key}><td>{f.label}</td><td className="hint">{f.definition}</td><td className="num">{n(f.weight)}</td><td className="num">{n(f.test_auc_alone)}</td></tr>)}</tbody></table>
      </Card>
    </>
  );
}

function Other({ d }: { d: any }) {
  const p = d.parser;
  const u5 = d.use_cases.uc5_validation;
  return (
    <>
      <div className="grid g2">
        <Card title="Parser (all 4,747,963 lines)">
          <table><tbody>
            {Object.entries(p.status_counts).map(([k, v]: any) => <tr key={k}><th>{k}</th><td className="num">{fmt(v)}</td><td className="hint">confidence {p.parse_confidence_levels[k]}</td></tr>)}
            <tr><th>Templates (Drain3)</th><td className="num">{p.templates}</td><td /></tr>
            <tr><th>Decode errors</th><td className="num">{fmt(p.decode_errors)}</td><td /></tr>
            <tr><th>Inconsistent timestamps</th><td className="num">{fmt(p.timestamp_inconsistent)}</td><td /></tr>
          </tbody></table>
        </Card>
        <Card title="Correlation replication rate" sub="Share of correlations found in the discovery half that re-appear in the evaluation half.">
          <table><thead><tr><th>Method</th><th className="num">Found</th><th className="num">Replicated</th></tr></thead>
            <tbody>{Object.entries(d.correlation.replication_rate ?? {}).map(([k, v]: any) => <tr key={k}><td>{k}</td><td className="num">{fmt(d.correlation.counts?.[k])}</td><td className="num">{pct(v)}</td></tr>)}</tbody></table>
          <p className="hint">{fmt(d.correlation.likely_same_report)} pairs flagged as "likely the same report" (logged together by construction) are excluded from insights.</p>
        </Card>
      </div>
      <div className="grid g2">
        <Card title="Scenario 1 forecaster (test period)" sub={`Selected: ${d.use_cases.uc1_selected}`}>
          <table><thead><tr><th>Model</th><th className="num">PR-AUC</th><th className="num">ROC-AUC</th><th className="num">Precision</th><th className="num">Recall</th><th className="num">F1</th></tr></thead>
            <tbody>{Object.entries(d.use_cases.uc1_forecaster ?? {}).map(([k, v]: any) => <tr key={k}><td>{k}{v.selected && <span className="badge st-good" style={{ marginLeft: 6 }}>selected</span>}</td>
              <td className="num">{n(v.pr_auc)}</td><td className="num">{n(v.roc_auc)}</td><td className="num">{n(v.precision)}</td><td className="num">{n(v.recall)}</td><td className="num">{n(v.f1)}</td></tr>)}</tbody></table>
          <p className="hint">Base rate {pct(Object.values(d.use_cases.uc1_forecaster ?? {})[0] && (Object.values(d.use_cases.uc1_forecaster)[0] as any).prevalence)}.</p>
        </Card>
        {u5 && <Card title="Scenario 5 — seasonal context vs naive alarms" sub={u5.period}>
          <table><thead><tr><th /><th className="num">Alarm hours</th><th className="num">False positives / day</th><th className="num">Precision</th><th className="num">Recall</th></tr></thead>
            <tbody>{(["naive", "contextual"] as const).map((k) => <tr key={k}><td>{k}</td><td className="num">{u5[k].alarm_hours}</td><td className="num">{n(u5[k].false_positives_per_day, 2)}</td>
              <td className="num">{pct(u5[k].precision_vs_alert_hours)}</td><td className="num">{pct(u5[k].recall_of_alert_hours)}</td></tr>)}</tbody></table>
          <p className="hint">False-positive reduction {pct(u5.false_positive_reduction)} at the cost of lower recall. {u5.ground_truth_note}</p>
        </Card>}
      </div>
      <Card title="Root cause analysis"><p style={{ margin: 0 }}>{d.rca}</p></Card>
    </>
  );
}

export default function ModelEvaluation() {
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { api("/api/dash/evaluation").then(setD).catch((e) => setErr(e.message)); }, []);
  if (!d) return <><PageHead title="Model Evaluation" /><Loading err={err} /></>;
  const p60 = d.prediction.find((p: any) => p.horizon_min === 60);
  const p5 = d.prediction.find((p: any) => p.horizon_min === 5);
  return (
    <>
      <PageHead title="Model Evaluation" sub="Actual metrics on held-out BGL data, read from the generated evaluation reports. Nothing on this page is hand-entered." />
      <OriginBanner origin="REAL" />
      <Explain>
        <b>Two evaluations.</b> “Prediction evaluation” is the controlled Part 13 study: target ≥1 alert in the next 15 min, chronological 70/15/15 split, six models incl. baselines,
        everything tuned on validation and reported once on test. The “Engine” tabs evaluate the production engines (Parts 4–6) on their own 40/10/50 split.<br />
        <b>Engine headline.</b> 5-min prediction BSS {p5 ? n(p5.brier_skill_score, 4) : "—"}; 60-min BSS {p60 ? n(p60.brier_skill_score, 4) : "—"} (PR lift {p60 ? n(p60.pr_lift, 2) : "—"}×).
        Risk warned {d.risk.major_incident_lead?.warned_before_start} of {d.risk.major_incident_lead?.not_already_active} test-period major incidents before they started: it behaves mainly as a nowcast.
      </Explain>
      <div className="embedded" style={{ marginTop: 16 }}>
        <Tabs tabs={[
          { id: "evaluation", label: "Prediction evaluation (70/15/15)", el: <Evaluation13 /> },
          { id: "operational", label: "Operational metrics", el: <OpsTab /> },
          { id: "shap", label: "SHAP explanations", el: <Shap /> },
          { id: "early", label: "Early-warning study", el: <EarlyWarningStudy /> },
          { id: "prediction", label: "Engine: multi-horizon prediction", el: <Prediction rows={d.prediction} /> },
          { id: "risk", label: "Engine: risk", el: <RiskEval r={d.risk} /> },
          { id: "anomaly", label: "Engine: anomaly detection", el: <Anomaly d={d} /> },
          { id: "other", label: "Parser · correlation · scenarios · RCA", el: <Other d={d} /> },
        ]} />
      </div>
      <p className="hint">Reports generated (UTC): {Object.entries(d.generated).map(([k, v]: any) => `${k} ${v?.slice(0, 16).replace("T", " ") ?? "—"}`).join(" · ")}</p>
    </>
  );
}
