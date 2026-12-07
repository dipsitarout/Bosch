import { useEffect, useState } from "react";
import { Bar, BarChart, CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api, fmt } from "../api";
import { axisProps, C, Card, EvidenceTable, Explain, gridProps, Kpi, Legend, tFull } from "../components/ui";

const n = (v: any, d = 3) => (v == null || Number.isNaN(v) ? "—" : Number(v).toFixed(d));
const pct = (v: any, d = 1) => (v == null ? "—" : `${(Number(v) * 100).toFixed(d)}%`);
const ORDER = ["majority", "hist_rate", "threshold", "logreg", "rf", "gb"];
const COL: Record<string, string> = { hist_rate: C.s4, threshold: C.s2, logreg: C.s1, rf: C.s3, gb: C.s7 };
const ci = (c: any) => (c ? <span className="hint"> [{n(c.lo)}–{n(c.hi)}]</span> : null);

export function useEvalJob(kind: "eval" | "day1", onDone: () => void) {
  const [job, setJob] = useState<any>(null);
  useEffect(() => {
    if (job?.status !== "running") return;
    const t = window.setInterval(() => api(`/api/${kind === "eval" ? "eval" : "day1"}/job`).then((j) => { setJob(j); if (j.status !== "running") onDone(); }), 1500);
    return () => window.clearInterval(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job?.status]);
  const start = () => api(`/api/${kind === "eval" ? "eval" : "day1"}/run`, { method: "POST" }).then(setJob).catch((e) => setJob({ status: "failed", message: e.message }));
  return { job, setJob, start };
}

export function JobBar({ job, start, label }: { job: any; start: () => void; label: string }) {
  return (
    <span className="controls" style={{ gap: 10, alignItems: "center" }}>
      {job?.status === "running" && <span className="hint" style={{ margin: 0 }}>{Math.round((job.progress ?? 0) * 100)}% · {job.message}</span>}
      {job?.status === "failed" && <span className="err">{job.message}</span>}
      <button className="btn" disabled={job?.status === "running"} onClick={start}>{job?.status === "running" ? "Running…" : label}</button>
    </span>
  );
}

function Confusion({ cm, title, sel }: { cm: any; title: string; sel?: boolean }) {
  const tot = cm.tp + cm.fp + cm.tn + cm.fn;
  const cell = (v: number, k: string, good: boolean) => (
    <div className={`cm ${good ? "g" : "b"}`} style={{ opacity: 0.45 + 0.55 * Math.sqrt(v / Math.max(1, tot)) }} title={k}>
      <b>{fmt(v)}</b><span>{k}</span></div>);
  return (
    <div className={`cmwrap ${sel ? "sel" : ""}`}>
      <div className="cmt">{title}{sel && <span className="badge st-good" style={{ marginLeft: 6 }}>selected</span>}</div>
      <div className="cmgrid">
        <span /><span className="cmh">pred. alert</span><span className="cmh">pred. none</span>
        <span className="cmh v">actual alert</span>{cell(cm.tp, "TP", true)}{cell(cm.fn, "FN", false)}
        <span className="cmh v">actual none</span>{cell(cm.fp, "FP", false)}{cell(cm.tn, "TN", true)}
      </div>
    </div>
  );
}

function Example({ e }: { e: any }) {
  const [open, setOpen] = useState(false);
  return (
    <div className={`ex ${e.kind}`}>
      <div className="exh"><span className={`badge ${e.kind === "TP" ? "st-good" : e.kind === "FP" ? "st-warning" : "st-critical"}`}>{e.kind}</span>
        <span className="mono">{tFull(e.issued_at)}</span></div>
      <div className="exm">P = <b>{pct(e.probability)}</b> · {e.warned ? "warned" : "no warning"} · observed in next 15 min: <b>{fmt(e.observed_alerts_next_h)}</b> alert records</div>
      <div className="hint" style={{ margin: 0 }}>alerts last 15 min {e.alerts_last_15m} · last 1 h {e.alerts_last_1h} · {fmt(e.minutes_since_alert, 0)} min since last alert</div>
      <button className="link" onClick={() => setOpen(!open)}>{open ? "hide" : "show"} evidence records</button>
      {open && <>
        {e.records_in_target_window.length > 0 && <><h3>Alert records in the target window</h3><EvidenceTable rows={e.records_in_target_window} /></>}
        <h3>Records in the hour before issue</h3><EvidenceTable rows={e.records_before_issue} />
      </>}
    </div>
  );
}

export default function Evaluation13() {
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const load = () => api("/api/eval/report").then((r) => { setD(r); if (r.job?.status === "running") setJob(r.job); }).catch((e) => setErr(e.message));
  const { job, setJob, start } = useEvalJob("eval", load);
  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);
  const [curveModel, setCurveModel] = useState<string | null>(null);
  if (err) return <div className="card err">{err}</div>;
  if (!d) return <div className="card hint">Loading…</div>;
  const runBar = <JobBar job={job} start={start} label={d.available ? "Re-run evaluation" : "Run evaluation"} />;
  if (!d.available) return (
    <Card title="Prediction evaluation" right={runBar}>
      <div className="notrun"><b>Not evaluated.</b> No evaluation report exists yet. Run it to fit all six models on the chronological 70/15/15 split (≈ 1–2 min).</div>
    </Card>);
  const r = d.report; const c = r.classification; const p = r.protocol;
  const sel = c.models[c.selected]; const t = sel.test; const b = c.bootstrap_ci ?? {};
  const cm = curveModel ?? c.selected;
  const roc = ORDER.filter((k) => c.curves?.[k]).map((k) => ({ k, pts: c.curves[k].roc }));
  const prc = ORDER.filter((k) => c.curves?.[k]).map((k) => ({ k, pts: c.curves[k].pr }));
  const ew = r.early_warning; const fc = r.count_forecast;
  const hist = (c.probability_histogram ?? []).map((h: any, _: number, all: any[]) => {
    const N = all.reduce((s, x) => s + x.negatives, 0), P = all.reduce((s, x) => s + x.positives, 0);
    return { bin: h.bin, neg: h.negatives / Math.max(1, N), pos: h.positives / Math.max(1, P), negatives: h.negatives, positives: h.positives };
  });

  return (
    <>
      <Card title="Protocol" right={runBar} sub={`Report generated ${tFull(r.generated_at)} · runtime ${r.runtime_seconds} s · dataset SHA-256 ${r.dataset_sha256.slice(0, 12)}…`}>
        <div className="grid g3">
          <div><h3>Target</h3><p className="tight">{p.target}. Issued every 5 min at bucket end; {p.issue_time}.</p></div>
          <div><h3>Chronological split</h3>
            <table className="kv"><tbody>{(["train", "validation", "test"] as const).map((k) => (
              <tr key={k}><th>{k} ({pct(p.split[k], 0)})</th><td className="mono">{c.periods[k][0].slice(0, 10)} → {c.periods[k][1].slice(0, 10)}</td>
                <td className="num">{fmt(c.rows[k])} rows</td><td className="num">{pct(c.prevalence[k])} positive</td></tr>))}</tbody></table></div>
          <div><h3>Leakage control</h3><ul className="tight">
            <li>{p.embargo}</li><li>{p.preprocessing}</li><li>{p.tuning}</li><li>{p.test_use}</li><li>{p.overlap}</li></ul></div>
        </div>
        <p className="hint">{p.split_note} Known limitation: {p.known_limitation}</p>
      </Card>

      <Card title={`Test-set summary — ${sel.label} (selected on validation)`} sub={`${c.selection_rule}. Decision threshold ${n(sel.threshold, 3)} (${sel.threshold_rule}); calibration: ${sel.calibration}.`}>
        <div className="grid g6 kpis">
          <Kpi l="PR-AUC" v={n(t.pr_auc)} s={<>base rate {pct(t.prevalence)} · lift {n(t.pr_lift, 2)}×{ci(b.pr_auc)}</>} />
          <Kpi l="ROC-AUC" v={n(t.roc_auc)} s={ci(b.roc_auc)} />
          <Kpi l="Brier score" v={n(t.brier, 4)} s={<>skill {n(t.brier_skill, 3)} vs training base rate{ci(b.brier_skill)}</>} />
          <Kpi l="Precision" v={pct(t.precision)} s={ci(b.precision)} />
          <Kpi l="Recall" v={pct(t.recall)} s={ci(b.recall)} />
          <Kpi l="F1" v={n(t.f1)} s={ci(b.f1)} />
          <Kpi l="Specificity" v={pct(t.specificity)} />
          <Kpi l="False-positive rate" v={pct(t.fpr, 2)} />
          <Kpi l="False-negative rate" v={pct(t.fnr)} />
          <Kpi l="Accuracy" v={pct(t.accuracy)} s="misleading alone: 'never warn' scores higher" />
          <Kpi l="ECE" v={n(t.ece, 4)} s="expected calibration error" />
          <Kpi l="Warnings issued" v={fmt(t.warnings)} s={`of ${fmt(c.rows.test)} test issue times`} />
        </div>
        <p className="hint">[…] = 95 % moving-block bootstrap interval (1-day blocks, {b.pr_auc?.n ?? 0} resamples). Non-overlapping subsample (every 3rd issue time, {fmt(c.non_overlapping.rows)} rows):
          PR-AUC {n(c.non_overlapping.pr_auc)}, Brier skill {n(c.non_overlapping.brier_skill)}, F1 {n(c.non_overlapping.f1)}.</p>
        <Explain>Majority-class accuracy on this test set is {pct(c.models.majority.test.accuracy)} while warning on nothing — which is why precision–recall and Brier skill, not accuracy, are the headline metrics.</Explain>
      </Card>

      <Card title="Model comparison" sub="All models fitted on train, tuned and thresholded on validation, scored once on test. Sorted from simplest baseline to most complex model.">
        <div className="tablewrap"><table>
          <thead><tr><th>Model</th><th>Hyper-parameters</th><th>Calib.</th><th className="num">Val PR-AUC</th><th className="num">Test PR-AUC</th><th className="num">ROC-AUC</th>
            <th className="num">Brier skill</th><th className="num">Precision</th><th className="num">Recall</th><th className="num">F1</th><th className="num">Specificity</th><th className="num">FPR</th><th className="num">FNR</th><th className="num">Accuracy</th></tr></thead>
          <tbody>{ORDER.map((k) => { const m = c.models[k]; const x = m.test; return (
            <tr key={k} className={k === c.selected ? "sel" : ""} title={m.description}>
              <td><b>{m.label}</b>{k === c.selected && <span className="badge st-good" style={{ marginLeft: 6 }}>selected</span>}<div className="hint" style={{ margin: 0 }}>{m.description}</div></td>
              <td className="mono">{Object.entries(m.hyperparameters).map(([a, v]) => `${a}=${v}`).join(", ") || "—"}{k === "threshold" && ` k=${m.threshold}`}</td>
              <td>{m.calibration}</td><td className="num">{n(m.validation.pr_auc)}</td><td className="num"><b>{n(x.pr_auc)}</b></td><td className="num">{n(x.roc_auc)}</td>
              <td className="num">{n(x.brier_skill)}</td><td className="num">{pct(x.precision)}</td><td className="num">{pct(x.recall)}</td><td className="num">{n(x.f1)}</td>
              <td className="num">{pct(x.specificity)}</td><td className="num">{pct(x.fpr, 2)}</td><td className="num">{pct(x.fnr)}</td><td className="num">{pct(x.accuracy)}</td></tr>); })}</tbody>
        </table></div>
      </Card>

      <Card title="Confusion matrices (test, each model at its validation-tuned threshold)">
        <div className="cms">{ORDER.map((k) => <Confusion key={k} cm={c.models[k].test.confusion} title={c.models[k].label} sel={k === c.selected} />)}</div>
      </Card>

      <div className="grid g2">
        <Card title="ROC curve (test)" sub="True-positive rate vs false-positive rate. Diagonal = random.">
          <ResponsiveContainer width="100%" height={300}>
            <LineChart margin={{ right: 12 }}><CartesianGrid {...gridProps} />
              <XAxis dataKey="fpr" type="number" domain={[0, 1]} {...axisProps} tickFormatter={(v) => `${v * 100}%`} />
              <YAxis dataKey="tpr" type="number" domain={[0, 1]} {...axisProps} tickFormatter={(v) => `${v * 100}%`} width={44} />
              <Tooltip formatter={(v: any) => pct(v)} />
              <ReferenceLine segment={[{ x: 0, y: 0 }, { x: 1, y: 1 }]} stroke={C.axis} strokeDasharray="4 3" />
              {roc.map(({ k, pts }) => <Line key={k} data={pts} dataKey="tpr" name={c.models[k].label} stroke={COL[k]} dot={false} strokeWidth={k === c.selected ? 3 : 1.5} isAnimationActive={false} />)}
            </LineChart>
          </ResponsiveContainer>
          <Legend items={roc.map(({ k }) => ({ c: COL[k], l: `${c.models[k].label} (${n(c.models[k].test.roc_auc)})` }))} />
        </Card>
        <Card title="Precision–recall curve (test)" sub="The relevant view for rare targets. Dashed line = base rate (a random model).">
          <ResponsiveContainer width="100%" height={300}>
            <LineChart margin={{ right: 12 }}><CartesianGrid {...gridProps} />
              <XAxis dataKey="recall" type="number" domain={[0, 1]} {...axisProps} tickFormatter={(v) => `${v * 100}%`} />
              <YAxis dataKey="precision" type="number" domain={[0, 1]} {...axisProps} tickFormatter={(v) => `${v * 100}%`} width={44} />
              <Tooltip formatter={(v: any) => pct(v)} />
              <ReferenceLine y={c.prevalence.test} stroke={C.axis} strokeDasharray="4 3" />
              {prc.map(({ k, pts }) => <Line key={k} data={pts} dataKey="precision" name={c.models[k].label} stroke={COL[k]} dot={false} strokeWidth={k === c.selected ? 3 : 1.5} isAnimationActive={false} />)}
            </LineChart>
          </ResponsiveContainer>
          <Legend items={prc.map(({ k }) => ({ c: COL[k], l: `${c.models[k].label} (${n(c.models[k].test.pr_auc)})` }))} />
        </Card>
      </div>

      <div className="grid g2">
        <Card title="Calibration curve (test)" right={<select value={cm} onChange={(e) => setCurveModel(e.target.value)}>{ORDER.filter((k) => c.calibration_curve?.[k]).map((k) => <option key={k} value={k}>{c.models[k].label}</option>)}</select>}
          sub={`Mean predicted probability vs observed frequency per bin, with 95 % binomial intervals. Calibration used: ${c.models[cm].calibration} (validation Brier: ${Object.entries(c.models[cm].calibration_val_brier ?? {}).map(([k, v]: any) => `${k} ${n(v, 4)}`).join(", ") || "n/a"}).`}>
          <ResponsiveContainer width="100%" height={260}>
            <LineChart data={c.calibration_curve[cm]} margin={{ right: 12 }}><CartesianGrid {...gridProps} />
              <XAxis dataKey="predicted" type="number" domain={[0, 1]} {...axisProps} tickFormatter={(v) => `${v * 100}%`} />
              <YAxis domain={[0, 1]} {...axisProps} tickFormatter={(v) => `${v * 100}%`} width={44} />
              <Tooltip formatter={(v: any) => pct(v)} labelFormatter={(l) => `predicted ${pct(Number(l))}`} />
              <ReferenceLine segment={[{ x: 0, y: 0 }, { x: 1, y: 1 }]} stroke={C.axis} strokeDasharray="4 3" />
              <Line dataKey="observed" name="Observed" stroke={COL[cm] ?? C.s1} strokeWidth={2} dot={{ r: 4 }} isAnimationActive={false} />
              <Line dataKey="lo" name="95 % low" stroke={C.neutral} strokeDasharray="2 3" dot={false} isAnimationActive={false} />
              <Line dataKey="hi" name="95 % high" stroke={C.neutral} strokeDasharray="2 3" dot={false} isAnimationActive={false} />
            </LineChart>
          </ResponsiveContainer>
          <table><thead><tr><th>Bin</th><th className="num">n</th><th className="num">Predicted</th><th className="num">Observed</th></tr></thead>
            <tbody>{c.calibration_curve[cm].map((x: any) => <tr key={x.bin}><td className="mono">{x.bin}</td><td className="num">{fmt(x.n)}</td><td className="num">{pct(x.predicted)}</td><td className="num">{pct(x.observed)}</td></tr>)}</tbody></table>
        </Card>
        <Card title={`Predicted probability distribution — ${sel.label} (test)`} sub="Share of each class per probability bin. Good separation = positives further right than negatives.">
          <ResponsiveContainer width="100%" height={260}>
            <BarChart data={hist}><CartesianGrid {...gridProps} /><XAxis dataKey="bin" {...axisProps} interval={1} />
              <YAxis {...axisProps} tickFormatter={(v) => pct(v, 0)} width={44} />
              <Tooltip formatter={(v: any, name: any, it: any) => `${pct(v)} (${fmt(name === "No alert followed" ? it.payload.negatives : it.payload.positives)})`} />
              <Bar dataKey="neg" name="No alert followed" fill={C.neutral} radius={[2, 2, 0, 0]} isAnimationActive={false} />
              <Bar dataKey="pos" name="Alert followed" fill={C.critical} radius={[2, 2, 0, 0]} isAnimationActive={false} />
            </BarChart>
          </ResponsiveContainer>
          <Legend items={[{ c: C.neutral, l: "No alert followed (negatives)" }, { c: C.critical, l: "Alert followed (positives)" }]} />
          {c.feature_importance && <><h3>Top features — {c.feature_importance.kind}</h3>
            <table><tbody>{c.feature_importance.features.slice(0, 8).map((f: any) => <tr key={f.feature}><td className="mono">{f.feature}</td>
              <td style={{ width: "55%" }}><div className="meter" style={{ width: "100%" }}><div style={{ width: `${(f.value / c.feature_importance.features[0].value) * 100}%`, background: C.s1 }} /></div></td></tr>)}</tbody></table></>}
        </Card>
      </div>

      <Card title="Early-warning evaluation (test period)" sub="Target = future alert activity. BGL has no independent outage timestamps, so none are invented.">
        <div className="grid g6 kpis">
          <Kpi l="Alert episodes" v={fmt(ew.episodes)} s={`${ew.fresh_episodes} fresh (after ≥ 60 min quiet)`} />
          <Kpi l="Fresh episodes warned" v={`${ew.fresh_warned} / ${ew.fresh_episodes}`} s={`detection rate ${pct(ew.detection_rate_fresh)}`} />
          <Kpi l="Missed" v={fmt(ew.fresh_missed)} />
          <Kpi l="Median lead time" v={ew.lead_min.median != null ? `${n(ew.lead_min.median, 1)} min` : "—"} s={ew.lead_min.p25 != null ? `IQR ${n(ew.lead_min.p25, 0)}–${n(ew.lead_min.p75, 0)} min` : "no warned episodes"} />
          <Kpi l="False warnings" v={fmt(ew.false_warnings)} s={`${n(ew.false_warnings_per_day, 2)} per day over ${ew.test_days} days`} />
          <Kpi l="Warning persistence" v={pct(ew.mean_persistence)} s="mean, warned episodes" />
        </div>
        <details><summary>Definitions</summary><table className="kv"><tbody>{Object.entries(ew.definitions).map(([k, v]: any) => <tr key={k}><th>{k.replace(/_/g, " ")}</th><td>{v}</td></tr>)}</tbody></table></details>
        <div className="tablewrap tall" style={{ marginTop: 10 }}><table>
          <thead><tr><th>First alert (subsequent alert time)</th><th>Fresh</th><th>First warning</th><th className="num">Lead</th><th className="num">Persistence</th><th className="num">Max P before</th><th className="num">Alerts</th><th className="num">Duration</th><th>Outcome</th></tr></thead>
          <tbody>{ew.episodes_table.map((e: any, i: number) => (
            <tr key={i}><td className="mono">{e.episode_start.slice(0, 19).replace("T", " ")}</td><td>{e.fresh ? "yes" : "no"}</td>
              <td className="mono">{e.first_warning ? e.first_warning.slice(0, 16).replace("T", " ") : "—"}</td><td className="num">{e.lead_min != null ? `${e.lead_min} min` : "—"}</td>
              <td className="num">{e.persistence != null ? pct(e.persistence, 0) : "—"}</td><td className="num">{pct(e.max_probability_before)}</td>
              <td className="num">{fmt(e.alerts_in_episode)}</td><td className="num">{e.duration_min} min</td>
              <td>{!e.fresh ? <span className="badge st-idle">not fresh</span> : e.warned ? <span className="badge st-good">✓ warned</span> : <span className="badge st-critical">✗ missed</span>}</td></tr>))}</tbody>
        </table></div>
      </Card>

      <Card title="Prediction examples (test)" sub={r.examples.note}>
        <div className="grid g3">
          {([["true_positive", "Correct warnings (TP)"], ["false_positive", "False-positive examples"], ["false_negative", "False-negative examples"]] as const).map(([k, l]) => (
            <div key={k}><h3>{l}</h3>{r.examples[k].length ? r.examples[k].map((e: any, i: number) => <Example key={i} e={e} />) : <p className="hint">None in the test set.</p>}</div>))}
        </div>
      </Card>

      <Card title="Other horizons (same protocol, comparison only)">
        <table><thead><tr><th>Horizon</th><th className="num">Test prevalence</th><th>Selected (validation)</th>{ORDER.map((k) => <th key={k} className="num">{c.models[k].label.split(" ")[0]} PR-AUC</th>)}<th className="num">Selected Brier skill</th></tr></thead>
          <tbody>{r.other_horizons.map((o: any) => (
            <tr key={o.horizon_min}><td><b>{o.horizon_min} min</b></td><td className="num">{pct(o.prevalence_test)}</td><td>{o.models[o.selected].label}</td>
              {ORDER.map((k) => <td key={k} className={`num ${k === o.selected ? "strong" : ""}`}>{n(o.models[k].test_pr_auc)}</td>)}
              <td className="num">{n(o.models[o.selected].test_brier_skill)}</td></tr>))}</tbody></table>
      </Card>

      <Card title={`Alert-count forecasting — ${fc.target}`} sub={fc.selection_rule}>
        <table><thead><tr><th>Model</th><th className="num">MAE</th><th className="num">RMSE</th><th className="num">MAE log(1+y)</th><th className="num">MAE (y ≥ 1)</th><th className="num">MAPE (y ≥ 1)</th></tr></thead>
          <tbody>{Object.entries(fc.models).map(([k, m]: any) => (
            <tr key={k} className={k === fc.selected ? "sel" : ""}><td>{m.label}{k === fc.selected && <span className="badge st-good" style={{ marginLeft: 6 }}>selected</span>}</td>
              <td className="num">{n(m.test.mae, 2)}</td><td className="num">{n(m.test.rmse, 2)}</td><td className="num">{n(m.test.mae_log1p, 3)}</td>
              <td className="num">{n(m.test.mae_nonzero, 1)}</td><td className="num">{pct(m.test.mape_nonzero, 0)}</td></tr>))}</tbody></table>
        <p className="hint">{fc.mape_note}</p>
        <h3>Prediction-interval coverage (test) — {fc.interval.method}</h3>
        <table><thead><tr><th>Nominal</th><th className="num">Empirical coverage</th><th className="num">Median width</th></tr></thead>
          <tbody>{Object.values(fc.interval.coverage).map((v: any) => <tr key={v.nominal}><td>{pct(v.nominal, 0)}</td><td className="num">{pct(v.empirical_test)}</td><td className="num">{n(v.median_width_records, 1)} records</td></tr>)}</tbody></table>
        <p className="hint">{pct(fc.test_zero_share)} of test windows contain no alert, so most intervals are [0, small] and coverage is dominated by zero windows.</p>
      </Card>
    </>
  );
}

export function Operational({ o, inf }: { o: any; inf: any }) {
  if (!o) return <div className="card notrun"><b>Not evaluated.</b> Operational metrics are measured when the evaluation is run.</div>;
  const rf = o.recorded_full_run;
  return (
    <>
      <Card title="Throughput" sub={`Measured ${tFull(o.measured_at)} on this machine (${o.machine.cpu_count} logical CPUs, ${o.machine.total_memory_gib} GiB RAM).`}>
        <div className="grid g4 kpis">
          <Kpi l="Ingestion (full run, recorded)" v={`${fmt(rf.ingest_records_per_second)} rec/s`} s={`${fmt(rf.lines)} lines in ${rf.ingest_seconds} s · ${rf.ingest_mb_per_second} MB/s · parallel parse + hash + Parquet`} />
          <Kpi l="Read + SHA-256" v={o.ingestion_read_hash ? `${fmt(o.ingestion_read_hash.mb_per_second)} MB/s` : "Not evaluated"} s={o.ingestion_read_hash && `${fmt(o.ingestion_read_hash.bytes / 2 ** 20)} MiB in ${o.ingestion_read_hash.seconds} s`} />
          <Kpi l="Parsing (single process)" v={o.parsing ? `${fmt(o.parsing.records_per_second)} rec/s` : "Not evaluated"} s={o.parsing && `${fmt(o.parsing.lines)} random lines in ${o.parsing.seconds} s`} />
          <Kpi l="Template mining (mask + Drain3)" v={o.template_mining ? `${fmt(o.template_mining.records_per_second)} rec/s` : "Not evaluated"}
            s={o.template_mining && `masking ${fmt(o.template_mining.masking_records_per_second)} rec/s · Drain3 ${fmt(o.template_mining.drain3_calls_per_second)} distinct msg/s (${fmt(o.template_mining.distinct_masked_messages)} distinct)`} />
        </div>
        {o.template_mining && <p className="hint">{o.template_mining.mode}</p>}
      </Card>
      <Card title="Latency and resources">
        <div className="grid g4 kpis">
          <Kpi l="Detection latency" v={`${o.detection_latency.median_ms} ms`} s={`p95 ${o.detection_latency.p95_ms} ms · ${o.detection_latency.what}`} />
          <Kpi l="Model inference (single)" v={inf ? `${inf.single_median_ms} ms` : "Not evaluated"} s={inf && `${inf.model}; p95 ${inf.single_p95_ms} ms · batch ${fmt(inf.batch_rows_per_second)} rows/s`} />
          <Kpi l="Engine prediction + evidence" v={`${o.engine_prediction_latency.median_ms} ms`} s={o.engine_prediction_latency.what} />
          <Kpi l="End-to-end incident analysis" v={`${o.end_to_end_incident_analysis.seconds} s`} s={`${o.end_to_end_incident_analysis.what} (${o.end_to_end_incident_analysis.incident})`} />
          <Kpi l="Multi-agent workflow" v={o.agent_workflow.median_seconds != null ? `${o.agent_workflow.median_seconds} s` : "Not evaluated"} s={`median of ${o.agent_workflow.runs} recorded runs`} />
          <Kpi l="Full analytics build (recorded)" v={rf.analytics_seconds != null ? `${rf.analytics_seconds} s` : "—"} s="all analytics artefacts from parsed records" />
          <Kpi l="Memory (RSS)" v={`${fmt(o.memory.rss_mib)} MiB`} s={`peak ${fmt(o.memory.peak_mib)} MiB · ${o.memory.what}`} />
        </div>
      </Card>
    </>
  );
}
