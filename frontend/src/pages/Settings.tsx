import { useEffect, useState } from "react";
import { api, bytes, fmt, Product } from "../api";
import { Card, Loading, PageHead, Tabs } from "../components/ui";
import DatasetSetup from "./DatasetSetup";
import Pipeline from "./Pipeline";
import BuildLog from "./BuildLog";
import { DbApi } from "./Advanced";

function KV({ rows }: { rows: [string, any][] }) {
  return <table className="kv"><tbody>{rows.map(([k, v]) => <tr key={k}><th>{k}</th><td className="mono">{typeof v === "object" && v !== null ? JSON.stringify(v) : String(v ?? "—")}</td></tr>)}</tbody></table>;
}

function System() {
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { api("/api/dash/settings").then(setD).catch((e) => setErr(e.message)); }, []);
  if (!d) return <Loading err={err && `${err} — process the dataset in the Dataset Setup tab first.`} />;
  const b = d.benchmark_source;
  const ms = Object.entries(d.model_status).filter(([k]) => k !== "status") as [string, any][];
  return (
    <>
      <Card title="Benchmark source" right={<span className="badge st-good">✓ single dataset</span>}>
        <KV rows={[["Dataset", b.dataset], ["File", b.file], ["Size", b.size_bytes ? `${bytes(b.size_bytes)} (${fmt(b.size_bytes)} bytes)` : "—"], ["SHA-256", b.sha256],
          ["First record", b.first_timestamp?.utc ?? b.first_timestamp], ["Last record", b.last_timestamp?.utc ?? b.last_timestamp], ["Ingested at", b.ingested_at]]} />
        <p className="hint">LogPulse is benchmarked on BGL only. No other dataset is loaded, mixed in or navigable.</p>
      </Card>
      <div className="grid g2">
        <Card title="Versions"><KV rows={Object.entries(d.versions)} /></Card>
        <Card title="Model artefacts" right={<span className={`badge ${d.model_status.status === "READY" ? "st-good" : "st-warning"}`}>{d.model_status.status}</span>}>
          <table><thead><tr><th>Artefact</th><th>Present</th><th>Updated (UTC)</th></tr></thead>
            <tbody>{ms.map(([k, v]) => <tr key={k}><td className="mono">{k}</td><td>{v.present ? <span className="badge st-good">✓</span> : <span className="badge st-critical">✗</span>}</td><td className="mono">{v.updated?.slice(0, 19).replace("T", " ") ?? "—"}</td></tr>)}</tbody></table>
        </Card>
        <Card title="AI Advisor">
          <KV rows={[["Mode", d.advisor.offline_mode ? "offline deterministic" : "LLM rephrasing enabled (grounding-checked)"], ["LLM status", d.advisor.llm.reason ?? d.advisor.llm.model],
            ["Enable LLM (optional)", d.advisor.how_to_enable]]} />
        </Card>
        <Card title="Safety"><KV rows={[["Remediation", d.safety.remediation], ["Human approval required", d.safety.approval_required ? "yes" : "no"]]} /></Card>
      </div>
      <Card title="Processing configuration"><pre className="mono cfg">{JSON.stringify(d.processing_config, null, 2)}</pre></Card>
      <Card title="Storage"><KV rows={Object.entries(d.storage)} /></Card>
      <p className="hint">{d.disclaimer}</p>
    </>
  );
}

export default function Settings({ product }: { product: Product | null }) {
  return (
    <>
      <PageHead title="System Settings" sub="Benchmark source, dataset processing, versions, model artefacts, advisor mode and the project build log." />
      <div className="embedded">
        <Tabs tabs={[
          { id: "system", label: "System", el: <System /> },
          { id: "dataset", label: "Dataset Setup", el: <DatasetSetup /> },
          { id: "pipeline", label: "Pipeline status", el: <Pipeline product={product} /> },
          { id: "db", label: "Database, API & security", el: <DbApi /> },
          { id: "build", label: "Build Log", el: <BuildLog /> },
        ]} />
      </div>
    </>
  );
}
