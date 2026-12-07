import { useEffect, useState } from "react";
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api, fmt } from "../api";
import { axisProps, C, Card, gridProps, Legend, Loading, OriginBanner, tFull, tShort } from "../components/ui";

const RES = [1, 5, 15, 30, 60];
const SLOTS = [C.s1, C.s2, C.s3, C.s4];

export default function EngineFeatures() {
  const [res, setRes] = useState(5);
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [cols, setCols] = useState<string[]>(["severe", "severe_baseline"]);
  const [range, setRange] = useState<[string, string]>(["2005-11-01", "2005-11-15"]);
  const [ser, setSer] = useState<any>(null);
  const [group, setGroup] = useState("ALL");

  useEffect(() => { setD(null); api(`/api/engine/features?resolution=${res}`).then(setD).catch((e) => setErr(e.message)); }, [res]);
  useEffect(() => {
    const s = Date.parse(range[0] + "T00:00:00Z") * 1000, e = Date.parse(range[1] + "T00:00:00Z") * 1000;
    if (!cols.length || isNaN(s) || isNaN(e)) return;
    api(`/api/engine/features/series?resolution=${res}&cols=${cols.join(",")}&start_us=${s}&end_us=${e}&max_points=1500`).then(setSer).catch((er) => setErr(er.message));
  }, [res, cols, range]);

  const toggle = (c: string) => setCols(cols.includes(c) ? cols.filter((x) => x !== c) : cols.length >= 4 ? [...cols.slice(1), c] : [...cols, c]);
  if (!d) return <Loading err={err} />;
  const r = d.report.resolutions;
  const groups = ["ALL", ...Array.from(new Set(d.stats.map((s: any) => s.group))) as string[]];
  return (
    <>
      <h1>Core engine · Feature engineering</h1>
      <p className="sub">Features computed from the BGL records at five resolutions. Every value uses only records up to the end of its own bucket; baselines exclude the current bucket.</p>
      <OriginBanner origin="REAL" />
      <Card title="Resolutions" right={<span className="tabs" style={{ margin: 0 }}>{RES.map((x) => <button key={x} className={x === res ? "on" : ""} onClick={() => setRes(x)}>{x} min</button>)}</span>}>
        <table>
          <thead><tr><th>Resolution</th><th className="num">Buckets</th><th className="num">Non-empty</th><th className="num">Feature columns</th><th>File</th></tr></thead>
          <tbody>{RES.map((x) => <tr key={x} className={x === res ? "sel" : ""}><td>{x} min</td><td className="num">{fmt(r[x].rows)}</td>
            <td className="num">{fmt(r[x].non_empty_buckets)} ({(100 * r[x].non_empty_buckets / r[x].rows).toFixed(1)}%)</td><td className="num">{r[x].columns}</td>
            <td className="mono">data/processed/features_{x}m.parquet</td></tr>)}</tbody>
        </table>
        <details style={{ marginTop: 8 }}><summary>Causality rule</summary><pre style={{ whiteSpace: "pre-wrap", fontSize: 12 }}>{d.report.causality}</pre></details>
      </Card>

      <Card title={`Explore features · ${res}-min resolution`} sub="Pick up to 4 features in the table below (click a row). Display keeps the max of each group so spikes stay visible."
        right={<span style={{ display: "flex", gap: 6, alignItems: "center" }}>
          <input type="date" value={range[0]} onChange={(e) => setRange([e.target.value, range[1]])} /> →
          <input type="date" value={range[1]} onChange={(e) => setRange([range[0], e.target.value])} /></span>}>
        <Legend items={cols.map((c, i) => ({ c: SLOTS[i], l: c }))} />
        {ser ? <ResponsiveContainer width="100%" height={280}>
          <LineChart data={ser.points} margin={{ left: 0, right: 12, top: 8 }}>
            <CartesianGrid {...gridProps} /><XAxis dataKey="t" tickFormatter={tShort} {...axisProps} minTickGap={60} /><YAxis {...axisProps} width={56} />
            <Tooltip labelFormatter={tFull} />
            {cols.map((c, i) => <Line key={c} dataKey={c} stroke={SLOTS[i]} dot={false} strokeWidth={c.endsWith("_baseline") ? 1.5 : 2} isAnimationActive={false} />)}
          </LineChart>
        </ResponsiveContainer> : <p className="hint">Loading…</p>}
        {ser && <p className="hint">{ser.points.length} points · display step {ser.display_step} bucket(s) · {ser.display_note}. Features on different scales share one axis here; pick comparable ones (e.g. a metric and its baseline).</p>}
      </Card>

      <Card title={`Feature catalogue (${d.stats.length} features)`} right={
        <select value={group} onChange={(e) => setGroup(e.target.value)}>{groups.map((g) => <option key={g}>{g}</option>)}</select>}>
        <div style={{ maxHeight: 460, overflow: "auto" }}>
          <table>
            <thead><tr><th>Feature</th><th>Group</th><th>Definition</th><th className="num">Mean</th><th className="num">Median</th><th className="num">p99</th><th className="num">Max</th><th className="num">Zero share</th></tr></thead>
            <tbody>{d.stats.filter((s: any) => group === "ALL" || s.group === group).map((s: any) => (
              <tr key={s.name} className={"clickable" + (cols.includes(s.name) ? " sel" : "")} onClick={() => toggle(s.name)}>
                <td className="mono">{s.name}</td><td>{s.group}</td><td style={{ fontSize: 12 }}>{s.definition}</td>
                <td className="num">{fmt(s.mean, 2)}</td><td className="num">{fmt(s.p50, 2)}</td><td className="num">{fmt(s.p99, 2)}</td>
                <td className="num">{fmt(s.max, 1)}</td><td className="num">{(s.zero_share * 100).toFixed(0)}%</td></tr>))}</tbody>
          </table>
        </div>
      </Card>

      <Card title="Raw feature rows (first 30 buckets of the evaluation period)">
        <div style={{ overflow: "auto", maxHeight: 360 }}>
          <table style={{ fontSize: 11.5 }}>
            <thead><tr>{d.preview.columns.map((c: string) => <th key={c} className="mono">{c}</th>)}</tr></thead>
            <tbody>{d.preview.rows.map((r: any) => <tr key={r.b}>{d.preview.columns.map((c: string) =>
              <td key={c} className="num mono">{c === "t" ? tShort(r[c]) : r[c] == null ? "—" : typeof r[c] === "number" ? +r[c].toFixed(3) : String(r[c])}</td>)}</tr>)}</tbody>
          </table>
        </div>
      </Card>
    </>
  );
}
