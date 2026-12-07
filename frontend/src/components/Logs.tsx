import { Fragment, ReactNode, useEffect, useState } from "react";
import { api, fmt } from "../api";

export type Filters = {
  q: string; levels: string[]; categories: string[]; node: string; component: string; event_id: string;
  start: string; end: string; alerts_only: boolean; parse_status: string;
};
export const EMPTY: Filters = { q: "", levels: [], categories: [], node: "", component: "", event_id: "", start: "", end: "", alerts_only: false, parse_status: "" };

export function qs(f: Filters, extra: Record<string, string | number> = {}) {
  const p = new URLSearchParams();
  if (f.q) p.set("q", f.q);
  if (f.levels.length) p.set("levels", f.levels.join(","));
  if (f.categories.length) p.set("categories", f.categories.join(","));
  if (f.node) p.set("node", f.node);
  if (f.component) p.set("component", f.component);
  if (f.event_id) p.set("event_id", f.event_id);
  if (f.start) p.set("start", f.start + ":00Z");
  if (f.end) p.set("end", f.end + ":00Z");
  if (f.alerts_only) p.set("alerts_only", "true");
  if (f.parse_status) p.set("parse_status", f.parse_status);
  Object.entries(extra).forEach(([k, v]) => p.set(k, String(v)));
  return p.toString();
}

export function useFacets() {
  const [f, setF] = useState<any>(null);
  useEffect(() => { api("/api/dash/facets").then(setF).catch(() => setF(null)); }, []);
  return f;
}

function Multi({ label, all, value, onChange }: { label: string; all: string[]; value: string[]; onChange: (v: string[]) => void }) {
  const tog = (x: string) => onChange(value.includes(x) ? value.filter((y) => y !== x) : [...value, x]);
  return (
    <div className="ctl"><span>{label}</span>
      <details className="dd">
        <summary>{value.length ? value.slice(0, 2).join(", ") + (value.length > 2 ? ` +${value.length - 2}` : "") : "any"}</summary>
        <div className="ddp">
          {value.length > 0 && <button type="button" className="link" onClick={() => onChange([])}>clear</button>}
          {all.map((x) => <label key={x}><input type="checkbox" checked={value.includes(x)} onChange={() => tog(x)} /> {x}</label>)}
        </div>
      </details>
    </div>
  );
}

export function FilterBar({ f, set, facets, extended, children }:
  { f: Filters; set: (f: Filters) => void; facets: any; extended?: boolean; children?: ReactNode }) {
  const [d, setD] = useState(f);
  useEffect(() => setD(f), [f]);
  const apply = () => set(d);
  const on = (k: keyof Filters) => (e: any) => setD({ ...d, [k]: e.target.type === "checkbox" ? e.target.checked : e.target.value });
  const range = facets?.time_range?.map((t: string) => t.slice(0, 16));
  return (
    <form className="filterbar" onSubmit={(e) => { e.preventDefault(); apply(); }}>
      <label className="ctl grow"><span>Search raw text</span><input value={d.q} onChange={on("q")} placeholder="e.g. lustre mount, ddr error, ciod" /></label>
      <label className="ctl"><span>Node / midplane prefix</span><input value={d.node} onChange={on("node")} placeholder="R71-M0" style={{ width: 140 }} /></label>
      {facets && <Multi label="Severity" all={facets.levels} value={d.levels} onChange={(v) => setD({ ...d, levels: v })} />}
      {facets && <Multi label="Category" all={facets.categories} value={d.categories} onChange={(v) => setD({ ...d, categories: v })} />}
      <label className="ctl"><span>From (UTC)</span><input type="datetime-local" value={d.start} min={range?.[0]} max={range?.[1]} onChange={on("start")} /></label>
      <label className="ctl"><span>To (UTC)</span><input type="datetime-local" value={d.end} min={range?.[0]} max={range?.[1]} onChange={on("end")} /></label>
      {extended && facets && <>
        <label className="ctl"><span>Component</span><select value={d.component} onChange={on("component")}><option value="">all</option>{facets.components.map((c: string) => <option key={c}>{c}</option>)}</select></label>
        <label className="ctl"><span>Event ID</span><input value={d.event_id} onChange={on("event_id")} placeholder="E12" style={{ width: 80 }} /></label>
        <label className="ctl"><span>Parse status</span><select value={d.parse_status} onChange={on("parse_status")}><option value="">all</option>{facets.parse_status.map((c: string) => <option key={c}>{c}</option>)}</select></label>
      </>}
      <label className="ctl chk"><input type="checkbox" checked={d.alerts_only} onChange={on("alerts_only")} /> Alerts only</label>
      <button className="btn" type="submit">Apply</button>
      <button className="btn ghost" type="button" onClick={() => { setD(EMPTY); set(EMPTY); }}>Reset</button>
      {children}
    </form>
  );
}

export function Pager({ page, pages, total, set }: { page: number; pages: number; total: number; set: (p: number) => void }) {
  return (
    <div className="pager">
      <span className="hint">{fmt(total)} matching records · page {fmt(page)} of {fmt(pages)}</span>
      <span>
        <button className="btn ghost sm" disabled={page <= 1} onClick={() => set(1)}>«</button>
        <button className="btn ghost sm" disabled={page <= 1} onClick={() => set(page - 1)}>‹ Prev</button>
        <button className="btn ghost sm" disabled={page >= pages} onClick={() => set(page + 1)}>Next ›</button>
      </span>
    </div>
  );
}

export function SevBadge({ r }: { r: any }) {
  return r.is_alert ? <span className="badge st-critical">■ {r.alert_category}</span> : <span className="badge st-idle">normal</span>;
}

export function AnomBadge({ a }: { a: string | null }) {
  return a ? <span className="badge st-serious" title={a}>▲ in anomaly</span> : <span className="hint">—</span>;
}

/* Expandable log rows: click a row to show the original raw line. */
export function LogRows({ rows, onInspect, view = "raw", sel }: { rows: any[]; onInspect?: (n: number) => void; view?: "raw" | "parsed"; sel?: number | null }) {
  const [open, setOpen] = useState<number | null>(null);
  if (!rows.length) return <p className="hint">No records match these filters.</p>;
  return (
    <div className="tablewrap">
      <table className="logs">
        <thead><tr><th className="num">Line</th><th>Timestamp (UTC)</th><th>Category</th><th>Node</th><th>Component</th><th>Level</th><th>Event</th>
          {view === "parsed" && <th className="num">Parse conf.</th>}<th>Anomaly</th><th>{view === "raw" ? "Raw message" : "Message"}</th></tr></thead>
        <tbody>
          {rows.map((r) => (
            <Fragment key={r.line_no}>
              <tr className={`clickable ${sel === r.line_no ? "sel" : ""}`} onClick={() => { setOpen(open === r.line_no ? null : r.line_no); onInspect?.(r.line_no); }}>
                <td className="num mono">{fmt(r.line_no)}</td><td className="mono nowrap">{(r.utc ?? "").slice(0, 23).replace("T", " ")}</td>
                <td><SevBadge r={r} /></td><td className="mono nowrap">{r.node ?? "—"}</td><td className="mono">{r.component}</td><td>{r.level}</td>
                <td className="mono">{r.event_id ?? "—"}</td>
                {view === "parsed" && <td className="num">{r.parse_confidence}</td>}
                <td className="nowrap"><AnomBadge a={r.anomaly} /></td><td className="msg">{view === "raw" ? <span className="mono clip">{r.raw}</span> : r.message}</td>
              </tr>
              {open === r.line_no && <tr><td colSpan={view === "parsed" ? 10 : 9} className="mono raw">BGL.log line {r.line_no}: {r.raw}</td></tr>}
            </Fragment>
          ))}
        </tbody>
      </table>
    </div>
  );
}
