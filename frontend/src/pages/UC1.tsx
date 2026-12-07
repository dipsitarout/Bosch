import { useEffect, useMemo, useState } from "react";
import { Bar, CartesianGrid, ComposedChart, Line, LineChart, ReferenceArea, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api, fmt } from "../api";
import { axisProps, C, Card, Checklist, EvidenceTable, Explain, gridProps, Kpi, Legend, Loading, Num, OriginBanner, Recs, tFull, tShort } from "../components/ui";

export default function UC1() {
  const [meta, setMeta] = useState<any>(null);
  const [q, setQ] = useState<any>({ incident_id: "", resolution: 5, baseline_hours: 24, z_threshold: 3.5, ewma_alpha: 0.3, persistence_k: 3, cusum_h: 5 });
  const [custom, setCustom] = useState({ start: "", end: "" });
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api("/api/uc1/presets").then((m) => { setMeta(m); if (m.presets[0]) setQ((x: any) => ({ ...x, incident_id: m.presets[0].incident_id })); })
      .catch((e) => setErr(e.message));
  }, []);

  const run = async (over?: any) => {
    const p = { ...q, ...over };
    const params = new URLSearchParams();
    Object.entries(p).forEach(([k, v]) => v !== "" && v != null && params.set(k, String(v)));
    if (!p.incident_id && custom.start && custom.end) {
      params.set("start_us", String(Date.parse(custom.start + "Z") * 1000));
      params.set("end_us", String(Date.parse(custom.end + "Z") * 1000));
    }
    setBusy(true); setErr(null);
    try { setD(await api(`/api/uc1/analyze?${params}`)); } catch (e: any) { setErr(e.message); }
    setBusy(false);
  };
  useEffect(() => { if (q.incident_id) run(); /* eslint-disable-next-line */ }, [meta]);

  const s = d?.series ?? [];
  const markers = useMemo(() => {
    if (!d) return {} as any;
    const near = (us?: number) => us == null ? undefined : s.reduce((b: any, r: any) => (r.t_us <= us ? r : b), s[0])?.t;
    return { onset: near(d.reference_incident?.onset_us), warn: d.earliest_warning?.t, peak: d.kpis.peak_t };
  }, [d]);

  return (
    <>
      <h1>UC1 · Increasing errors before failure</h1>
      <p className="sub">Detects progressively increasing alert activity in the real BGL timeline, finds the earliest significant warning and forecasts future alert activity. BGL labels alert records; it does not record outages, so no outage is claimed.</p>
      <OriginBanner origin="REAL" />

      <Card title="Input">
        <div className="controls">
          <label className="ctl"><span>Demo case (real major incident)</span>
            <select value={q.incident_id} onChange={(e) => setQ({ ...q, incident_id: e.target.value })}>
              <option value="">— custom time range —</option>
              {meta?.presets.map((p: any) => (
                <option key={p.incident_id} value={p.incident_id}>{p.incident_id} · {p.category} · {p.onset.slice(0, 16).replace("T", " ")} · warning {p.lead_minutes_to_peak} min before peak</option>))}
            </select></label>
          {!q.incident_id && <>
            <label className="ctl"><span>Start (UTC)</span><input type="datetime-local" value={custom.start} onChange={(e) => setCustom({ ...custom, start: e.target.value })} /></label>
            <label className="ctl"><span>End (UTC)</span><input type="datetime-local" value={custom.end} onChange={(e) => setCustom({ ...custom, end: e.target.value })} /></label>
          </>}
          <label className="ctl"><span>Resolution</span>
            <select value={q.resolution} onChange={(e) => setQ({ ...q, resolution: Number(e.target.value) })}>
              {meta?.resolutions.map((r: number) => <option key={r} value={r}>{r} min</option>)}</select></label>
          <Num label="Baseline (hours)" value={q.baseline_hours} onChange={(v) => setQ({ ...q, baseline_hours: v })} min={1} />
          <Num label="Robust-z threshold" value={q.z_threshold} step={0.5} onChange={(v) => setQ({ ...q, z_threshold: v })} />
          <Num label="EWMA α" value={q.ewma_alpha} step={0.05} onChange={(v) => setQ({ ...q, ewma_alpha: v })} />
          <Num label="Persistence k" value={q.persistence_k} onChange={(v) => setQ({ ...q, persistence_k: v })} min={1} />
          <Num label="CUSUM h" value={q.cusum_h} step={0.5} onChange={(v) => setQ({ ...q, cusum_h: v })} />
          <button className="btn" disabled={busy} onClick={() => run()}>{busy ? "Analysing…" : "Analyse"}</button>
        </div>
        <p className="hint">Timestamps have microsecond precision, so every resolution from 1 to 60 min is valid. Ranges are limited to 3,000 buckets.</p>
      </Card>

      {!d ? <Loading err={err} /> : <>
        {err && <div className="card err">{err}</div>}
        <Checklist items={[
          ["Input", `${tShort(d.range.start)} → ${tShort(d.range.end)} at ${d.resolution_minutes} min`],
          ["Baseline", `trailing ${d.parameters.baseline_hours} h median/MAD + historical p99 ${fmt(d.historical_baseline.p99)}`],
          ["Detectors", "robust z (MAD) · EWMA control limit · CUSUM · rate/acceleration · non-alert errors"],
          ["Prediction", d.forecast_model.selected_model],
          ["Output", d.earliest_warning ? `earliest warning ${tShort(d.earliest_warning.t)}` : "no significant warning"],
        ]} />
        <div style={{ height: 14 }} />
        <div className="grid g6">
          <Kpi l="Total records" v={fmt(d.kpis.total_records)} />
          <Kpi l="Alert records" v={fmt(d.kpis.alert_records)} />
          <Kpi l="Non-alert records" v={fmt(d.kpis.non_alert_records)} />
          <Kpi l="Alert rate" v={d.kpis.alert_rate == null ? "—" : (d.kpis.alert_rate * 100).toFixed(2) + "%"} s={`historical ${(d.kpis.historical_alert_rate * 100).toFixed(2)}%`} />
          <Kpi l="Baseline alerts / bucket" v={fmt(d.kpis.baseline_alerts_per_bucket, 1)} s={`current ${fmt(d.kpis.current_alerts_per_bucket)} · peak ${fmt(d.kpis.peak_alerts_per_bucket)}`} />
          <Kpi l="P(alert activity next 60 min)" v={d.kpis.current_p_alert_60m == null ? "—" : (d.kpis.current_p_alert_60m * 100).toFixed(0) + "%"}
            s={`anomaly score ${fmt(d.kpis.current_anomaly_score, 2)} (≥1 = anomalous)`} />
        </div>

        <Card title="Why the system considers this abnormal">
          <Explain>{d.explanation}</Explain>
        </Card>

        <Card title="Alert frequency, EWMA and control limit" sub="Bars: alert records per bucket. The EWMA is the smoothed level; the dashed line is the EWMA upper control limit built from the trailing baseline. Shaded buckets = significant detection.">
          <Legend items={[{ c: C.s1, l: "Alert records / bucket" }, { c: C.s2, l: "EWMA" }, { c: C.s3, l: "Baseline median" }, { c: C.ink2, l: "EWMA upper control limit", dash: true }]} />
          <ResponsiveContainer width="100%" height={270}>
            <ComposedChart data={s} margin={{ left: 0, right: 12, top: 8 }}>
              <CartesianGrid {...gridProps} />
              <XAxis dataKey="t" tickFormatter={tShort} {...axisProps} minTickGap={40} />
              <YAxis {...axisProps} width={56} />
              <Tooltip labelFormatter={tFull} />
              {s.filter((r: any) => r.significant).map((r: any) => <ReferenceArea key={r.t} x1={r.t} x2={r.t} fill={C.critical} fillOpacity={0.12} />)}
              <Bar dataKey="alerts" name="Alert records" fill={C.s1} radius={[3, 3, 0, 0]} />
              <Line dataKey="ewma" name="EWMA" stroke={C.s2} dot={false} strokeWidth={2} />
              <Line dataKey="baseline_median" name="Baseline median" stroke={C.s3} dot={false} strokeWidth={2} />
              <Line dataKey="ewma_ucl" name="EWMA UCL" stroke={C.ink2} dot={false} strokeDasharray="5 4" strokeWidth={1.5} />
              <Markers m={markers} />
            </ComposedChart>
          </ResponsiveContainer>
        </Card>

        <div className="grid g2">
          <Card title="Robust z-score (MAD) — sudden increase" sub={`Sudden increase when z ≥ ${d.parameters.z_threshold}.`}>
            <Small data={s} k="robust_z" color={C.s1} thr={d.parameters.z_threshold} m={markers} />
          </Card>
          <Card title="CUSUM statistic — change point" sub={`A change point is declared when the statistic exceeds h = ${d.parameters.cusum_h}; it then resets.`}>
            <Small data={s} k="cusum" color={C.s7} thr={d.parameters.cusum_h} m={markers} />
          </Card>
          <Card title="Rate of change (EWMA, log scale per bucket)" sub="Positive = accelerating alert growth; acceleration flag needs rising rate above the control limit.">
            <Small data={s} k="rate_of_change" color={C.s2} thr={0} m={markers} />
          </Card>
          <Card title="Predicted P(alert activity in next 60 min)" sub={`${d.forecast_model.selected_model}, selected on validation data; uses only observations at or before each point.`}>
            <Small data={s} k="p_alert_60m" color={C.s3} m={markers} domain={[0, 1]} />
          </Card>
        </div>

        <div className="grid g2">
          <Card title="Detections" sub="Significant = ≥2 detectors agree, or a sustained increase.">
            <div style={{ maxHeight: 300, overflow: "auto" }}>
              <table><thead><tr><th>Time (UTC)</th><th>Detectors</th><th className="num">Observed</th><th className="num">Expected</th><th className="num">z</th></tr></thead>
                <tbody>{d.detections.length === 0 && <tr><td colSpan={5}>No significant detection.</td></tr>}
                  {d.detections.map((x: any) => (
                    <tr key={x.t}><td className="mono">{tShort(x.t)}</td><td>{x.kinds.join(", ")}</td><td className="num">{fmt(x.observed_alerts)}</td>
                      <td className="num">{fmt(x.expected_alerts, 1)}</td><td className="num">{x.robust_z}</td></tr>))}</tbody></table>
            </div>
          </Card>
          <Card title="Alert category distribution" sub="Repeated = present in ≥3 separate buckets.">
            <table><thead><tr><th>Category</th><th>Meaning</th><th className="num">Records</th><th className="num">Buckets</th><th /></tr></thead>
              <tbody>{d.categories.slice(0, 10).map((c: any) => (
                <tr key={c.category}><td className="mono">{c.category}</td><td>{c.title}</td><td className="num">{fmt(c.records)}</td><td className="num">{c.buckets}</td>
                  <td>{c.buckets >= 3 && <span className="badge st-warning">! repeated</span>}</td></tr>))}</tbody></table>
          </Card>
        </div>

        <Card title="Contributing event patterns" sub="Templates whose rate rose most at the earliest warning, compared with the preceding baseline window.">
          <table><thead><tr><th>Event</th><th>Template</th><th className="num">Count</th><th className="num">Baseline /h</th><th className="num">Focus /h</th><th className="num">Lift</th><th>Type</th></tr></thead>
            <tbody>{d.contributing_patterns.map((p: any) => (
              <tr key={p.event_id}><td className="mono">{p.event_id}</td><td className="mono">{p.template}</td><td className="num">{fmt(p.focus_count)}</td>
                <td className="num">{p.baseline_rate_per_h}</td><td className="num">{p.focus_rate_per_h}</td><td className="num"><b>{p.lift}×</b></td>
                <td>{p.alert_template ? <span className="badge st-critical">alert · {p.category}</span> : "non-alert"}</td></tr>))}</tbody></table>
        </Card>

        <div className="grid g2">
          <Card title="Confidence & uncertainty">
            <p><b>Forecast.</b> {d.confidence.forecast.statement}</p>
            <p className="hint">Selected model PR-AUC {d.confidence.forecast.model_pr_auc.toFixed(3)} (ROC {d.confidence.forecast.model_roc_auc.toFixed(3)}) vs persistence {d.confidence.forecast.persistence_pr_auc.toFixed(3)}; base rate {(d.confidence.forecast.prevalence * 100).toFixed(1)}%. {d.confidence.forecast.out_of_sample ? "This point is out-of-sample." : "This point lies in the fitting period (in-sample)."}</p>
            <p><b>Detection.</b> {d.confidence.detection.statement}</p>
            <ul className="hint">{d.confidence.limitations.map((l: string) => <li key={l}>{l}</li>)}</ul>
          </Card>
          <Card title="Forecast model validation (evaluation half, never seen in fitting)">
            <table><thead><tr><th>System</th><th className="num">PR-AUC</th><th className="num">ROC-AUC</th><th className="num">Precision</th><th className="num">Recall</th></tr></thead>
              <tbody>{Object.entries(d.forecast_model.systems).map(([k, v]: any) => (
                <tr key={k}><td>{k}{v.selected && <span className="badge ok" style={{ marginLeft: 6 }}>selected</span>}</td><td className="num">{v.pr_auc.toFixed(3)}</td>
                  <td className="num">{v.roc_auc.toFixed(3)}</td><td className="num">{v.precision.toFixed(3)}</td><td className="num">{v.recall.toFixed(3)}</td></tr>))}</tbody></table>
            <p className="hint">{d.forecast_model.protocol}. Base rate {(Object.values(d.forecast_model.systems as any)[0] as any).prevalence.toFixed(3)}. Gradient Boosting was evaluated but did not win on validation data.</p>
            <details><summary>Calibration table</summary>
              <table><thead><tr><th>Predicted</th><th className="num">Windows</th><th className="num">Mean predicted</th><th className="num">Observed rate</th></tr></thead>
                <tbody>{d.forecast_model.calibration.map((c: any) => (
                  <tr key={c.bin}><td>{c.bin}</td><td className="num">{fmt(c.n)}</td><td className="num">{c.mean_predicted.toFixed(2)}</td><td className="num">{c.observed_rate.toFixed(2)}</td></tr>))}</tbody></table></details>
          </Card>
        </div>

        <Card title="Recommendations"><Recs recs={d.recommendations} /></Card>
        <Card title="Evidence records — earliest warning bucket"><EvidenceTable rows={d.evidence} /></Card>
      </>}
    </>
  );
}

function Markers({ m }: { m: any }) {
  return <>
    {m.warn && <ReferenceLine x={m.warn} stroke={C.critical} strokeWidth={2} label={{ value: "earliest warning", fill: C.critical, fontSize: 11, position: "insideTopLeft" }} />}
    {m.onset && <ReferenceLine x={m.onset} stroke={C.ink2} strokeWidth={1.5} label={{ value: "incident onset", fill: C.ink2, fontSize: 11, position: "insideTopRight" }} />}
    {m.peak && <ReferenceLine x={m.peak} stroke={C.s7} strokeWidth={1.5} label={{ value: "peak", fill: C.s7, fontSize: 11, position: "insideTop" }} />}
  </>;
}

function Small({ data, k, color, thr, m, domain }: { data: any[]; k: string; color: string; thr?: number; m: any; domain?: [number, number] }) {
  return (
    <ResponsiveContainer width="100%" height={180}>
      <LineChart data={data} margin={{ left: 0, right: 12, top: 8 }}>
        <CartesianGrid {...gridProps} />
        <XAxis dataKey="t" tickFormatter={tShort} {...axisProps} minTickGap={40} />
        <YAxis {...axisProps} width={46} domain={domain ?? ["auto", "auto"]} />
        <Tooltip labelFormatter={tFull} />
        {thr != null && <ReferenceLine y={thr} stroke={C.ink2} strokeDasharray="5 4" />}
        <Line dataKey={k} stroke={color} dot={false} strokeWidth={2} isAnimationActive={false} />
        <Markers m={m} />
      </LineChart>
    </ResponsiveContainer>
  );
}
