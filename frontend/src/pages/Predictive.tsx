import { useEffect, useState } from "react";
import { Area, Bar, CartesianGrid, ComposedChart, Line, ResponsiveContainer, Scatter, Tooltip, XAxis, YAxis } from "recharts";
import { api, fmt } from "../api";
import { axisProps, C, Card, gridProps, Kpi, Legend, Loading, OriginBanner, PageHead, Tabs } from "../components/ui";
import EnginePredict from "./EnginePredict";
import Risk from "./Risk";
import { DrillDown } from "./Advanced";

const pct = (v: number) => `${(v * 100).toFixed(1)}%`;

function Forecast() {
  const [h, setH] = useState(60);
  const [range, setRange] = useState<{ start: string; end: string } | null>(null);
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    setErr(null);
    const q = new URLSearchParams({ h: String(h) });
    if (range) { q.set("start", range.start + ":00Z"); q.set("end", range.end + ":00Z"); }
    api(`/api/dash/predict/series?${q}`).then((r) => {
      setD(r);
      if (!range && r.points.length) setRange({ start: r.points[0].t.slice(0, 16), end: r.points.at(-1).t.slice(0, 16) });
    }).catch((e) => setErr(e.message));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [h, range?.start, range?.end]);
  if (!d) return <Loading err={err} />;
  const s = d.summary;
  const pts = d.points.map((p: any) => ({ ...p, band: [p.lo95, p.hi95], hit: p.observed_any ? 1 : null }));
  const rel = d.model.test_reliability ?? [];
  const tick = (t: string) => t.slice(5, 16).replace("T", " ");

  return (
    <>
      <Card>
        <div className="controls">
          <label className="ctl"><span>Prediction horizon</span>
            <select value={h} onChange={(e) => setH(Number(e.target.value))}>{d.model.horizons.map((x: number) => <option key={x} value={x}>{x} min</option>)}</select></label>
          <form className="controls" onSubmit={(e) => { e.preventDefault(); const f = new FormData(e.currentTarget); setRange({ start: String(f.get("s")), end: String(f.get("e")) }); }}>
            <label className="ctl"><span>From (UTC, issue time)</span><input name="s" type="datetime-local" defaultValue={range?.start} key={"s" + range?.start} /></label>
            <label className="ctl"><span>To (UTC)</span><input name="e" type="datetime-local" defaultValue={range?.end} key={"e" + range?.end} /></label>
            <button className="btn">Show</button>
          </form>
          {err && <span className="err">{err}</span>}
        </div>
        <p className="hint">{d.issue_rule}. Max range 14 days. {d.observed_note}.</p>
      </Card>

      <div className="grid g6 kpis">
        <Kpi l="Model version" v={d.model.version} s={`selected: ${d.model.selected} (${h} min)`} />
        <Kpi l="Buckets shown" v={fmt(s?.buckets)} s={`periods: ${[...new Set(d.points.map((p: any) => p.period))].join(", ")}`} />
        <Kpi l="Mean predicted P" v={s ? pct(s.mean_predicted) : "—"} />
        <Kpi l="Observed rate" v={s ? pct(s.observed_rate) : "—"} s="windows that did contain ≥1 alert" />
        <Kpi l="Brier (this range)" v={s ? s.brier.toFixed(4) : "—"} s={s ? `base-rate Brier ${s.brier_base_rate.toFixed(4)}` : undefined} />
        <Kpi l="Skill vs base rate" v={s ? <span className={`badge ${s.brier < s.brier_base_rate ? "st-good" : "st-serious"}`}>{s.brier < s.brier_base_rate ? "✓ better" : "▲ worse"}</span> : "—"}
          s="lower Brier = better" />
      </div>

      <Card title={`Historical vs predicted — probability of ≥1 alert in the next ${h} min`}
        sub="Line: calibrated probability issued at each 5-min step. Red dots at 100 %: the window actually contained alert records (hindsight).">
        <ResponsiveContainer width="100%" height={260}>
          <ComposedChart data={pts}><CartesianGrid {...gridProps} />
            <XAxis dataKey="t" {...axisProps} tickFormatter={tick} minTickGap={60} />
            <YAxis {...axisProps} domain={[0, 1]} tickFormatter={(v) => `${v * 100}%`} width={44} />
            <Tooltip labelFormatter={(l) => `issued ${tick(String(l))} UTC`} formatter={(v: any, n: any) => (n === "Alert occurred" ? "yes" : pct(Number(v)))} />
            <Line dataKey="p" name="Predicted P" stroke={C.s7} dot={false} strokeWidth={2} isAnimationActive={false} />
            <Scatter dataKey="hit" name="Alert occurred" fill={C.critical} shape={(p: any) => p.payload.hit ? <circle cx={p.cx} cy={p.cy} r={3} fill={C.critical} /> : <g />} />
          </ComposedChart>
        </ResponsiveContainer>
        <Legend items={[{ c: C.s7, l: "Predicted probability" }, { c: C.critical, l: "Window actually had ≥1 alert" }]} />
      </Card>

      <Card title={`Expected alert count in the next ${h} min, with 95 % uncertainty interval`}
        sub={`${d.model.interval}. Square-root scale. Bars = alert records actually observed.`}>
        <ResponsiveContainer width="100%" height={260}>
          <ComposedChart data={pts}><CartesianGrid {...gridProps} />
            <XAxis dataKey="t" {...axisProps} tickFormatter={tick} minTickGap={60} />
            <YAxis {...axisProps} scale="sqrt" domain={[0, "auto"]} width={52} tickFormatter={(v) => fmt(v)} />
            <Tooltip labelFormatter={(l) => `issued ${tick(String(l))} UTC`} formatter={(v: any) => (Array.isArray(v) ? `${fmt(v[0], 1)} – ${fmt(v[1], 1)}` : fmt(Number(v), 2))} />
            <Area dataKey="band" name="95 % interval" stroke="none" fill={C.s1} fillOpacity={0.14} isAnimationActive={false} />
            <Bar dataKey="observed" name="Observed alerts" fill={C.critical} isAnimationActive={false} />
            <Line dataKey="expected" name="Expected count" stroke={C.s1} dot={false} strokeWidth={2} isAnimationActive={false} />
          </ComposedChart>
        </ResponsiveContainer>
        <Legend items={[{ c: C.s1, l: "Expected count" }, { c: "#cfe2f8", l: "95 % interval" }, { c: C.critical, l: "Observed alert records" }]} />
        <p className="hint">The interval is very wide because BGL alert counts are extremely bursty (a burst can produce hundreds of records in minutes). That width is the honest uncertainty, not a display error.</p>
      </Card>

      {rel.length > 0 && <Card title="Calibration status (test period, selected model)" sub="Predicted vs observed frequency per probability bin. Bins where predicted is far above observed = over-confident.">
        <table><thead><tr><th>Bin</th><th className="num">Predicted</th><th className="num">Observed</th><th className="num">Gap</th><th className="num">n</th><th>Status</th></tr></thead>
          <tbody>{rel.map((r: any) => {
            const g = r.predicted - r.observed;
            return <tr key={r.bin}><td className="mono">{r.bin}</td><td className="num">{pct(r.predicted)}</td><td className="num">{pct(r.observed)}</td>
              <td className="num">{g > 0 ? "+" : ""}{(g * 100).toFixed(1)} pp</td><td className="num">{fmt(r.n)}</td>
              <td>{Math.abs(g) < 0.05 ? <span className="badge st-good">✓ calibrated</span> : g > 0 ? <span className="badge st-serious">▲ over-confident</span> : <span className="badge st-warning">! under-confident</span>}</td></tr>;
          })}</tbody></table>
      </Card>}
    </>
  );
}

export default function Predictive() {
  return (
    <>
      <PageHead title="Predictive Intelligence" sub="Probability and expected number of alert records in the next 5–60 minutes, with uncertainty, calibration, contributing features and evidence." />
      <OriginBanner origin="REAL" />
      <div className="explain" style={{ marginBottom: 16 }}>
        <b>Honest status.</b> On the held-out test period the selected models show <b>no Brier skill over the base rate beyond 5 minutes</b>, and risk behaves as a
        nowcast (it rises when alerts are already occurring). Predictions are shown with that limitation, not hidden. See Model Evaluation for the full metrics.
      </div>
      <div className="embedded">
        <Tabs tabs={[
          { id: "forecast", label: "Forecast & historical vs predicted", el: <Forecast /> },
          { id: "predict", label: "Make a prediction · features · evidence", el: <EnginePredict /> },
          { id: "risk", label: "Risk intelligence", el: <Risk /> },
          { id: "drill", label: "Evidence drill-down", el: <DrillDown /> },
        ]} />
      </div>
    </>
  );
}
