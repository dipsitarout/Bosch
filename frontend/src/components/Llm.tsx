import { useEffect, useState } from "react";
import { api } from "../api";

/* On-request LLM narrative (each call is billed). The server checks every output: if it adds a number, an ID or an alert
   category that is not in the analysis, it is rejected, and the deterministic analysis on this page stays the answer. */
export function LlmNarrative({ path, title, action, intro }: { path: string; title: string; action: string; intro: string }) {
  const [st, setSt] = useState<any>(null);
  const [rec, setRec] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    setRec(null); setErr(null);
    api("/api/llm/status").then(setSt).catch(() => setSt({ available: false, reason: "status unavailable" }));
    api(path).then((r) => setRec(r.cached)).catch(() => setRec(null));
  }, [path]);
  const run = () => {
    setBusy(true); setErr(null);
    api(path, { method: "POST" }).then((r) => setRec(r.cached)).catch((e) => setErr(e.message)).finally(() => setBusy(false));
  };
  const on = !!st?.available;
  const label = st?.label ?? "the LLM";
  return (
    <div className="card llm">
      <div className="card-h">
        <h2>{title} <span className="badge run">{on ? `${label} · ` : ""}LLM · grounding-checked</span></h2>
        <button className="btn" disabled={!on || busy} onClick={run} title={on ? "" : st?.reason}>
          {busy ? `Asking ${label}…` : rec?.accepted ? "Regenerate" : `${action} with ${label}`}</button>
      </div>
      <p className="hint">{intro}</p>
      {st && !on && (
        <div className="notrun">LLM is off: {st.reason}. To enable it, put <code>GEMINI_API_KEY=…</code> in <code>.env</code> and restart
          the server (Docker: <code>docker compose up -d</code>). Everything else on this page works without it.</div>
      )}
      {err && <div className="err">{err}</div>}
      {rec?.accepted && (
        <>
          <p className="llm-text">{rec.text}</p>
          <div className="hint">Written by {rec.model} at {String(rec.generated_at).slice(0, 16).replace("T", " ")} UTC from this analysis only ·
            grounding check passed (no number, ID or category that is not in the analysis).</div>
        </>
      )}
      {rec && !rec.accepted && on && (
        <div className="notrun">Not shown: {rec.reason}. The deterministic analysis on this page stays the answer.</div>
      )}
    </div>
  );
}
