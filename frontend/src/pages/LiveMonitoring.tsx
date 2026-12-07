import { useEffect, useRef, useState } from "react";
import { api, fmt } from "../api";
import { EMPTY, FilterBar, Filters, LogRows, Pager, qs, useFacets } from "../components/Logs";
import { Card, Kpi, OriginBanner, PageHead } from "../components/ui";

const MIN = 60_000;
const isoMin = (ms: number) => new Date(ms).toISOString().slice(0, 16);

/* BGL is a historical dataset — there is no live feed. "Live" here = newest-first view of the log stream, plus a REPLAY
   mode that advances a clock through the real timeline and shows records as they arrived. */
export default function LiveMonitoring() {
  const facets = useFacets();
  const [f, setF] = useState<Filters>(EMPTY);
  const [page, setPage] = useState(1);
  const [size, setSize] = useState(50);
  const [res, setRes] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [replay, setReplay] = useState(false);
  const [clock, setClock] = useState<number | null>(null);
  const [speed, setSpeed] = useState(5);
  const [winCount, setWinCount] = useState<{ all: number; alerts: number } | null>(null);
  const timer = useRef<number | null>(null);
  const endMs = facets ? Date.parse(facets.time_range[1]) : null;

  const eff: Filters = clock != null ? { ...f, end: isoMin(clock) } : f;
  useEffect(() => {
    setErr(null);
    api(`/api/dash/logs?${qs(eff, { page, page_size: size, order: "desc" })}`).then(setRes).catch((e) => setErr(e.message));
    if (clock != null) {
      const w = { ...f, start: isoMin(clock - speed * MIN), end: isoMin(clock) };
      Promise.all([api(`/api/dash/logs?${qs(w, { page_size: 1 })}`), api(`/api/dash/logs?${qs({ ...w, alerts_only: true }, { page_size: 1 })}`)])
        .then(([a, b]) => setWinCount({ all: a.total, alerts: b.total })).catch(() => setWinCount(null));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [JSON.stringify(eff), page, size]);

  useEffect(() => {
    if (!replay) { if (timer.current) window.clearInterval(timer.current); return; }
    timer.current = window.setInterval(() => setClock((c) => (c == null || !endMs ? c : Math.min(endMs, c + speed * MIN))), 2500);
    return () => { if (timer.current) window.clearInterval(timer.current); };
  }, [replay, speed, endMs]);

  const startReplay = () => {
    if (!endMs) return;
    setClock(f.start ? Date.parse(f.start + ":00Z") : endMs - 24 * 60 * MIN);
    setPage(1); setReplay(true);
  };

  return (
    <>
      <PageHead title="Live Monitoring" sub="Newest records first, with filters and anomaly status. BGL is a historical dataset — use Replay to step through the real timeline as if it were live." />
      <OriginBanner origin="REAL" />
      <Card>
        <FilterBar f={f} set={(x) => { setF(x); setPage(1); }} facets={facets} />
      </Card>
      <div className="grid g4 kpis">
        <Kpi l="Mode" v={clock != null ? <span className="badge st-warning">{replay ? "▶ REPLAY" : "❚❚ PAUSED"}</span> : <span className="badge st-idle">● LATEST</span>}
          s={clock != null ? "replaying historical BGL records" : "newest records in the dataset"} />
        <Kpi l={clock != null ? "Replay clock (UTC)" : "Dataset ends (UTC)"} v={<span className="mono" style={{ fontSize: 15 }}>{clock != null ? isoMin(clock).replace("T", " ") : facets?.time_range[1].slice(0, 16).replace("T", " ")}</span>} />
        <Kpi l={`Records in last ${speed} min`} v={winCount && clock != null ? fmt(winCount.all) : "—"} s={winCount && clock != null ? `${fmt(winCount.alerts)} alert records` : "available in replay"} />
        <div className="kpi">
          <div className="l">Replay controls</div>
          <div className="controls" style={{ marginTop: 6, gap: 8 }}>
            {!replay ? <button className="btn sm" onClick={clock == null ? startReplay : () => setReplay(true)}>▶ {clock == null ? "Start replay" : "Resume"}</button>
              : <button className="btn sm" onClick={() => setReplay(false)}>❚❚ Pause</button>}
            {clock != null && <button className="btn ghost sm" onClick={() => { setReplay(false); setClock(null); setWinCount(null); }}>■ Stop</button>}
            <select value={speed} onChange={(e) => setSpeed(Number(e.target.value))} title="Dataset minutes per 2.5 s tick">
              {[1, 5, 15, 60].map((s) => <option key={s} value={s}>{s} min / tick</option>)}
            </select>
          </div>
        </div>
      </div>
      <Card title="Log stream" right={
        <label className="ctl" style={{ flexDirection: "row", alignItems: "center", gap: 6 }}>Rows
          <select value={size} onChange={(e) => { setSize(Number(e.target.value)); setPage(1); }}>{[25, 50, 100, 200].map((n) => <option key={n}>{n}</option>)}</select></label>}>
        {err && <p className="err">{err}</p>}
        {res && <>
          <Pager page={res.page} pages={res.pages} total={res.total} set={setPage} />
          <LogRows rows={res.rows} />
          <p className="hint">Anomaly status: {res.anomaly_status_basis}. Click a row to expand the original line.</p>
        </>}
      </Card>
    </>
  );
}
