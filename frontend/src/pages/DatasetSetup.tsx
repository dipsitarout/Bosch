import { useCallback, useEffect, useRef, useState } from "react";
import { api, bytes, fmt } from "../api";

type Job = { status: string; stage: string | null; progress: number; message: string; error: string | null;
  log: { t: string; stage: string; message: string }[] };
type Status = { data_dir: string; expected_filename: string; files: { name: string; size_bytes: number }[];
  ingested: boolean; analytics_ready: boolean; job: Job; manifest: any };

export default function DatasetSetup() {
  const [st, setSt] = useState<Status | null>(null);
  const [ps, setPs] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [upPct, setUpPct] = useState<number | null>(null);
  const [over, setOver] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);

  const refresh = useCallback(async () => {
    try {
      const s = await api<Status>("/api/dataset/status");
      setSt(s);
      if (s.ingested) setPs(await api("/api/dataset/parser-stats"));
    } catch (e: any) { setErr(e.message); }
  }, []);

  useEffect(() => { refresh(); }, [refresh]);
  useEffect(() => {
    if (st?.job.status !== "running") return;
    const t = setInterval(refresh, 1500);
    return () => clearInterval(t);
  }, [st?.job.status, refresh]);

  const ingestLocal = async (name: string) => {
    setErr(null);
    try { await api("/api/dataset/ingest", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ filename: name, analytics: true }) }); refresh(); }
    catch (e: any) { setErr(e.message); }
  };

  const upload = (f: File) => {
    setErr(null);
    const fd = new FormData(); fd.append("file", f);
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/dataset/upload?start=true");
    xhr.upload.onprogress = (e) => e.lengthComputable && setUpPct(e.loaded / e.total);
    xhr.onload = () => { setUpPct(null); if (xhr.status >= 300) setErr(xhr.responseText); refresh(); };
    xhr.onerror = () => { setUpPct(null); setErr("Upload failed"); };
    xhr.send(fd);
  };

  const job = st?.job;
  const running = job?.status === "running";
  const m = st?.manifest;

  return (
    <>
      <h1>Dataset Setup</h1>
      <p className="sub">LogPulse analyses one dataset only: the official <b>BGL.log</b> (BlueGene/L, LLNL). It is never downloaded automatically.</p>
      {err && <div className="card err">{err}</div>}

      <div className="grid g2">
        <div className="card">
          <h2>Option A — Upload BGL.log</h2>
          <div className={`drop ${over ? "over" : ""}`}
            onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)}
            onDrop={(e) => { e.preventDefault(); setOver(false); const f = e.dataTransfer.files[0]; if (f) upload(f); }}>
            Drag BGL.log here, or{" "}
            <button className="btn ghost" disabled={running || upPct != null} onClick={() => fileRef.current?.click()}>choose file</button>
            <input ref={fileRef} type="file" accept=".log" hidden onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])} />
            {upPct != null && <div style={{ marginTop: 12 }}><div className="bar"><div style={{ width: `${upPct * 100}%` }} /></div>
              <small>Uploading… {(upPct * 100).toFixed(0)}%</small></div>}
          </div>
          <p className="sub" style={{ fontSize: 12, margin: "10px 0 0" }}>The file is stored byte-for-byte unchanged; SHA-256 is computed during upload.</p>
        </div>
        <div className="card">
          <h2>Option B — Local data directory</h2>
          <p style={{ fontSize: 13 }}>Place <b>{st?.expected_filename}</b> in:</p>
          <div className="mono" style={{ background: "#eef1f5", padding: "6px 10px", borderRadius: 4 }}>{st?.data_dir}</div>
          <table style={{ marginTop: 10 }}>
            <thead><tr><th>File found</th><th className="num">Size</th><th /></tr></thead>
            <tbody>
              {st?.files.length === 0 && <tr><td colSpan={3}>No files in the data directory.</td></tr>}
              {st?.files.map((f) => (
                <tr key={f.name}><td className="mono">{f.name}</td><td className="num">{bytes(f.size_bytes)}</td>
                  <td className="num"><button className="btn" disabled={running} onClick={() => ingestLocal(f.name)}>
                    {st.ingested ? "Re-process" : "Process"}</button></td></tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {job && job.status !== "idle" && (
        <div className="card">
          <h2>Processing job <span className={`badge ${job.status === "done" ? "ok" : job.status === "error" ? "err" : "run"}`}>{job.status.toUpperCase()}</span></h2>
          <div className="bar"><div style={{ width: `${job.progress * 100}%` }} /></div>
          <p style={{ fontSize: 13 }}>{(job.progress * 100).toFixed(0)}% · {job.message}</p>
          {job.error && <p className="err">{job.error}</p>}
          <div className="log mono">{job.log.map((l, i) => <div key={i}>[{l.t}] {l.stage}: {l.message}</div>)}</div>
        </div>
      )}

      {m && (
        <>
          <div className="card">
            <h2>Manifest <span className="badge real">REAL DATA</span></h2>
            <div className="grid g4">
              <Kpi l="File size" v={bytes(m.file_size_bytes)} />
              <Kpi l="Lines" v={fmt(m.counts.lines)} />
              <Kpi l="Valid records" v={fmt(m.counts.valid_records)} />
              <Kpi l="Malformed records" v={fmt(m.counts.malformed_records)} />
              <Kpi l="Normal records" v={fmt(m.counts.normal_records)} />
              <Kpi l="Alert records" v={fmt(m.counts.alert_records)} />
              <Kpi l="First timestamp (UTC)" v={m.first_timestamp?.utc.slice(0, 19).replace("T", " ")} />
              <Kpi l="Last timestamp (UTC)" v={m.last_timestamp?.utc.slice(0, 19).replace("T", " ")} />
            </div>
            <table style={{ marginTop: 16 }}><tbody>
              <tr><th>SHA-256</th><td className="mono">{m.sha256}</td></tr>
              <tr><th>Source path</th><td className="mono">{m.source_path}</td></tr>
              <tr><th>Ingested at</th><td>{m.ingested_at}</td></tr>
              <tr><th>Parser / pipeline version</th><td>{m.parser_version} / {m.pipeline_version}</td></tr>
              <tr><th>Processing time</th><td>{m.ingest_seconds}s on {m.workers} workers</td></tr>
              <tr><th>Processing configuration</th><td className="mono">{JSON.stringify(m.processing_config)}</td></tr>
            </tbody></table>
          </div>

          <div className="grid g2">
            <div className="card">
              <h2>Alert category distribution ({Object.keys(m.alert_category_distribution).length} categories)</h2>
              <div style={{ maxHeight: 380, overflow: "auto" }}>
                <table><thead><tr><th>Category</th><th className="num">Records</th><th style={{ width: "40%" }} /></tr></thead>
                  <tbody>{Object.entries(m.alert_category_distribution as Record<string, number>).map(([k, v], _, arr) => (
                    <tr key={k}><td className="mono">{k}</td><td className="num">{fmt(v)}</td>
                      <td><div className="bar"><div style={{ width: `${(Math.log10(v + 1) / Math.log10((arr[0][1] as number) + 1)) * 100}%` }} /></div></td></tr>
                  ))}</tbody></table>
              </div>
              <p className="sub" style={{ fontSize: 11, margin: "6px 0 0" }}>Bar length on log scale.</p>
            </div>
            <div className="card">
              <h2>Parser statistics</h2>
              {ps && <>
                <table><thead><tr><th>Parse status</th><th className="num">Records</th><th className="num">Confidence</th></tr></thead>
                  <tbody>{Object.entries(ps.status_counts as Record<string, number>).map(([k, v]) => (
                    <tr key={k}><td>{k}</td><td className="num">{fmt(v)}</td><td className="num">{ps.parse_confidence_levels[k]}</td></tr>))}</tbody></table>
                <h2 style={{ marginTop: 16 }}>Missing / invalid fields (stored as null)</h2>
                <table><tbody>
                  {Object.entries(ps.null_field_counts as Record<string, number>).map(([k, v]) => (
                    <tr key={k}><td>{k}</td><td className="num">{fmt(v)}</td></tr>))}
                  <tr><td>timestamp inconsistent with epoch</td><td className="num">{fmt(ps.timestamp_inconsistent)}</td></tr>
                  <tr><td>UTF-8 decode errors</td><td className="num">{fmt(ps.decode_errors)}</td></tr>
                </tbody></table>
                <p style={{ fontSize: 13 }}>Event templates: <b>{fmt(ps.n_templates)}</b> · midplanes: <b>{ps.n_midplanes}</b></p>
              </>}
            </div>
          </div>

          {ps && Object.keys(ps.examples).length > 0 && (
            <div className="card">
              <h2>Non-standard records (preserved, examples)</h2>
              <table><thead><tr><th>Status</th><th>Line</th><th>Raw line</th></tr></thead><tbody>
                {Object.entries(ps.examples as Record<string, any[]>).flatMap(([k, ex]) => ex.slice(0, 4).map((e) => (
                  <tr key={k + e.line_no}><td>{k}</td><td className="num">{fmt(e.line_no)}</td><td className="mono" style={{ wordBreak: "break-all" }}>{e.raw}</td></tr>)))}
              </tbody></table>
            </div>
          )}
        </>
      )}
    </>
  );
}

function Kpi({ l, v }: { l: string; v: any }) {
  return <div className="kpi"><div className="l">{l}</div><div className="v" style={{ fontSize: 17 }}>{v}</div></div>;
}
