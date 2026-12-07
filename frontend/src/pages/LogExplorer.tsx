import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, fmt } from "../api";
import { AnomBadge, EMPTY, FilterBar, Filters, LogRows, Pager, qs, SevBadge, useFacets } from "../components/Logs";
import { Card, OriginBanner, PageHead } from "../components/ui";

function Inspect({ line, onLine }: { line: number; onLine: (n: number) => void }) {
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { setD(null); setErr(null); api(`/api/dash/record/${line}`).then(setD).catch((e) => setErr(e.message)); }, [line]);
  if (err) return <p className="err">{err}</p>;
  if (!d) return <p className="hint">Loading line {fmt(line)}…</p>;
  const p = d.parsed;
  return (
    <div className="inspect">
      <div className="card-h"><h2>Record · line {fmt(line)}</h2><SevBadge r={d.record} /></div>
      <h3>Raw line (BGL.log)</h3>
      <div className="mono raw block">{d.record.raw}</div>
      <h3>Parsed fields</h3>
      <table className="kv"><tbody>
        {[["Label", p.label], ["Alert category", p.alert_category ?? "— (normal)"], ["Timestamp (UTC)", p.timestamp_utc], ["Local time (raw)", p.local_time],
          ["Node", p.node ?? "—"], ["Midplane", p.midplane ?? "—"], ["Location kind", p.location_kind], ["Event type", p.event_type],
          ["Component", p.component], ["Level", p.level], ["Parse status", p.parse_status], ["Parsing confidence", p.parse_confidence],
          ["Corrupt prefix", p.corrupt_prefix || "—"]].map(([k, v]) => <tr key={k}><th>{k}</th><td className="mono">{String(v)}</td></tr>)}
        <tr><th>Anomaly status</th><td><AnomBadge a={d.anomaly} /> {d.anomaly && <span className="mono hint">{d.anomaly}</span>}</td></tr>
        <tr><th>Incident</th><td>{d.incident ? <Link to={`/rca?id=${d.incident}`} className="mono">{d.incident}</Link> : "—"}</td></tr>
      </tbody></table>
      <h3>Template · {d.event_id ?? "—"}</h3>
      <div className="mono block tpl">{d.template ?? "no template (unparsed message)"}</div>
      <h3>Parameters ({d.parameters.length})</h3>
      {d.parameters.length ? <table><thead><tr><th>#</th><th>Type</th><th>Value</th></tr></thead>
        <tbody>{d.parameters.map((x: any) => <tr key={x.position}><td>{x.position}</td><td>{x.type}</td><td className="mono">{x.value}</td></tr>)}</tbody></table>
        : <p className="hint">The template has no variable parts.</p>}
      <h3>Neighbouring lines</h3>
      <table><tbody>{d.neighbours.map((n: any) => (
        <tr key={n.line_no} className={`clickable ${n.line_no === line ? "sel" : ""}`} onClick={() => onLine(n.line_no)}>
          <td className="num mono">{n.line_no}</td><td>{n.is_alert ? <span className="badge st-critical">{n.alert_category}</span> : ""}</td><td className="mono clip">{n.message}</td></tr>))}</tbody></table>
    </div>
  );
}

export default function LogExplorer() {
  const facets = useFacets();
  const [sp] = useSearchParams();
  const [f, setF] = useState<Filters>({ ...EMPTY, node: sp.get("node") ?? "", event_id: sp.get("event_id") ?? "", alerts_only: sp.get("alerts_only") === "1" });
  const [page, setPage] = useState(1);
  const [view, setView] = useState<"raw" | "parsed">("parsed");
  const [res, setRes] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [sel, setSel] = useState<number | null>(sp.get("line") ? Number(sp.get("line")) : null);
  const [goto, setGoto] = useState("");

  useEffect(() => {
    setErr(null);
    api(`/api/dash/logs?${qs(f, { page, page_size: 50 })}`).then(setRes).catch((e) => setErr(e.message));
  }, [f, page]);

  return (
    <>
      <PageHead title="Log Explorer" sub="Search and filter all 4.7 M BGL records; inspect any single record with its parsed fields, Drain3 template and extracted parameters." />
      <OriginBanner origin="REAL" />
      <Card>
        <FilterBar f={f} set={(x) => { setF(x); setPage(1); }} facets={facets} extended>
          <a className="btn ghost" href={`/api/dash/logs/export?${qs(f)}`} download>⇩ Export CSV</a>
        </FilterBar>
        <p className="hint">Export returns the filtered records (max {fmt(facets?.max_export_rows ?? 100000)} rows) with parsed fields and event IDs.</p>
      </Card>
      <div className={sel != null ? "split" : ""}>
        <Card title="Records" right={
          <span className="controls" style={{ gap: 8 }}>
            <form onSubmit={(e) => { e.preventDefault(); if (goto) setSel(Number(goto)); }} style={{ display: "flex", gap: 6 }}>
              <input value={goto} onChange={(e) => setGoto(e.target.value.replace(/\D/g, ""))} placeholder="Go to line #" style={{ width: 110 }} />
            </form>
            <span className="seg">{(["parsed", "raw"] as const).map((v) => <button key={v} className={view === v ? "on" : ""} onClick={() => setView(v)}>{v === "raw" ? "Raw view" : "Parsed view"}</button>)}</span>
          </span>}>
          {err && <p className="err">{err}</p>}
          {res && <><Pager page={res.page} pages={res.pages} total={res.total} set={setPage} />
            <LogRows rows={res.rows} view={view} onInspect={setSel} sel={sel} /></>}
        </Card>
        {sel != null && <div className="card sticky"><button className="close" onClick={() => setSel(null)} aria-label="Close">×</button><Inspect line={sel} onLine={setSel} /></div>}
      </div>
    </>
  );
}
