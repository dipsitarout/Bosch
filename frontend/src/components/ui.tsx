import { Fragment, ReactNode, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { fmt } from "../api";

/* Palette (validated reference instance): categorical slots + reserved status colours */
export const C = {
  s1: "#257de0", s2: "#f47230", s3: "#00b894", s4: "#f2a600", s5: "#ee7fac", s6: "#008a17", s7: "#6a4ce2",
  good: "#0aac23", warning: "#fbb315", serious: "#f18a59", critical: "#dc3c3d",
  grid: "#e7e7e7", axis: "#c2c2c2", ink2: "#666666", neutral: "#9aa5b1",
};
export const axisProps = { stroke: C.axis, tick: { fill: C.ink2, fontSize: 11 }, tickLine: false } as const;
export const gridProps = { stroke: C.grid, vertical: false } as const;

export const tShort = (iso?: string | null) => (iso ? iso.slice(5, 16).replace("T", " ") : "");
export const tFull = (iso?: string | null) => (iso ? iso.slice(0, 19).replace("T", " ") + " UTC" : "—");

export function OriginBanner({ origin, label }: { origin: "REAL" | "SYNTHETIC"; label?: string }) {
  return origin === "REAL" ? (
    <div className="origin real">● REAL DATA — computed from the ingested BGL.log (Loghub, BlueGene/L)</div>
  ) : (
    <div className="origin synthetic">◆ {label ?? "SYNTHETIC SCENARIO — NOT OBSERVED IN BGL DATA"}</div>
  );
}

export function Card({ title, children, right, sub }: { title?: ReactNode; children: ReactNode; right?: ReactNode; sub?: ReactNode }) {
  return (
    <div className="card">
      {(title || right) && (
        <div className="card-h"><h2>{title}</h2>{right}</div>
      )}
      {sub && <p className="hint">{sub}</p>}
      {children}
    </div>
  );
}

export function Kpi({ l, v, s }: { l: string; v: ReactNode; s?: ReactNode }) {
  return <div className="kpi"><div className="l">{l}</div><div className="v">{v}</div>{s && <div className="s">{s}</div>}</div>;
}

const RISK_ICON: Record<string, string> = { LOW: "✓", MEDIUM: "!", HIGH: "▲", CRITICAL: "■" };
export function RiskBadge({ level }: { level: string }) {
  const cls = { LOW: "good", MEDIUM: "warning", HIGH: "serious", CRITICAL: "critical" }[level] ?? "idle";
  return <span className={`badge st-${cls}`}>{RISK_ICON[level] ?? "•"} {level}</span>;
}

export function StateBadge({ state }: { state: string }) {
  const m: Record<string, [string, string]> = {
    NORMAL: ["good", "✓"], "LATENCY INCREASE": ["warning", "↗"], WARNING: ["serious", "!"], "HIGH RISK": ["critical", "▲"],
    "SIMULATED DEGRADATION": ["critical", "■"], "GENUINE ANOMALY": ["critical", "!"], "EXPECTED / NORMAL FLUCTUATION": ["good", "✓"],
  };
  const [cls, icon] = m[state] ?? ["idle", "•"];
  return <span className={`badge st-${cls}`}>{icon} {state}</span>;
}

export function Explain({ children }: { children: ReactNode }) {
  return <div className="explain">{children}</div>;
}

export function Recs({ recs }: { recs: any[] }) {
  return (
    <table>
      <thead><tr><th>ID</th><th>Priority</th><th>Action</th><th>Reason / evidence</th></tr></thead>
      <tbody>{recs.map((r, i) => (
        <tr key={r.id ?? i}><td className="mono">{r.id ?? `R${i + 1}`}</td><td><b>{r.priority}</b></td><td>{r.action}{r.label && <div className="hint">{r.label}</div>}</td>
          <td>{r.reason}{r.evidence && <div className="hint">{r.evidence}</div>}</td></tr>))}</tbody>
    </table>
  );
}

export function EvidenceTable({ rows, max = 25 }: { rows: any[]; max?: number }) {
  const [open, setOpen] = useState<number | null>(null);
  if (!rows?.length) return <p className="hint">No records.</p>;
  return (
    <div className="evid">
      <table>
        <thead><tr><th className="num">Line</th><th>Time (UTC)</th><th>Label</th><th>Node</th><th>Level</th><th>Event</th><th>Message</th></tr></thead>
        <tbody>
          {rows.slice(0, max).map((r) => (
            <Fragment key={r.line_no}>
              <tr onClick={() => setOpen(open === r.line_no ? null : r.line_no)} className="clickable">
                <td className="num mono">{fmt(r.line_no)}</td><td className="mono">{(r.utc ?? "").slice(5, 23).replace("T", " ")}</td>
                <td>{r.is_alert ? <span className="badge st-critical">{r.alert_category}</span> : <span className="hint">–</span>}</td>
                <td className="mono">{r.node ?? "—"}</td><td>{r.level}</td><td className="mono">{r.event_id}</td>
                <td className="msg">{r.message}</td>
              </tr>
              {open === r.line_no && <tr><td colSpan={7} className="mono raw">RAW: {r.raw}</td></tr>}
            </Fragment>
          ))}
        </tbody>
      </table>
      <p className="hint">Click a row to show the original raw line. Line numbers refer to BGL.log.</p>
    </div>
  );
}

export function Num({ label, value, onChange, step = 1, min, max, w = 90 }:
  { label: string; value: number; onChange: (v: number) => void; step?: number; min?: number; max?: number; w?: number }) {
  return (
    <label className="ctl"><span>{label}</span>
      <input type="number" value={value} step={step} min={min} max={max} style={{ width: w }}
        onChange={(e) => onChange(Number(e.target.value))} /></label>
  );
}

export function Slider({ label, value, onChange, min, max, step = 1, unit = "" }:
  { label: string; value: number; onChange: (v: number) => void; min: number; max: number; step?: number; unit?: string }) {
  return (
    <label className="ctl slider"><span>{label}: <b>{value}{unit}</b></span>
      <input type="range" value={value} min={min} max={max} step={step} onChange={(e) => onChange(Number(e.target.value))} /></label>
  );
}

export function Legend({ items }: { items: { c: string; l: string; dash?: boolean }[] }) {
  return (
    <div className="legend">{items.map((i) => (
      <span key={i.l}><i style={{ background: i.dash ? "transparent" : i.c, borderTop: i.dash ? `2px dashed ${i.c}` : undefined }} />{i.l}</span>))}</div>
  );
}

export function Loading({ err }: { err?: string | null }) {
  return err ? <div className="card err">{err}</div> : <div className="card hint">Computing…</div>;
}

export function Checklist({ items }: { items: [string, ReactNode][] }) {
  return (
    <div className="checklist">{items.map(([k, v]) => (<div key={k}><b>{k}</b><span>{v}</span></div>))}</div>
  );
}

/* Tabbed sub-views of a page. The active tab is kept in ?tab= so it can be linked to. */
export function Tabs({ tabs }: { tabs: { id: string; label: string; el: ReactNode }[] }) {
  const [sp, setSp] = useSearchParams();
  const cur = tabs.find((t) => t.id === sp.get("tab")) ?? tabs[0];
  return (
    <>
      <div className="tabs" role="tablist">
        {tabs.map((t) => (
          <button key={t.id} role="tab" aria-selected={t.id === cur.id} className={t.id === cur.id ? "on" : ""}
            onClick={() => { const n = new URLSearchParams(sp); n.set("tab", t.id); setSp(n, { replace: true }); }}>{t.label}</button>
        ))}
      </div>
      <div key={cur.id} className="fade">{cur.el}</div>
    </>
  );
}

export function PageHead({ title, sub, right }: { title: string; sub?: ReactNode; right?: ReactNode }) {
  return (
    <div className="pagehead">
      <div><h1>{title}</h1>{sub && <p className="sub">{sub}</p>}</div>{right}
    </div>
  );
}
