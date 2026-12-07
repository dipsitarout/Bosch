import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { EvidenceTable, Loading, OriginBanner, PageHead } from "../components/ui";

type Msg = { role: "user" | "advisor"; text: string; status?: string; meta?: any; done?: any; error?: string; streaming?: boolean };

const CITE_LINK: Record<string, (id: string) => string> = {
  event: (id) => `/logs?event_id=${id}`, incident: (id) => `/rca?id=${id}`, record: (id) => `/logs?line=${id}`,
  anomaly: () => "/anomaly", prediction: () => "/predict?tab=predict", recommendation: () => "/recommendations",
  correlation: () => "/correlation", midplane: (id) => `/logs?node=${id}&alerts_only=1`, category: () => "/events?tab=temporal",
  evaluation: () => "/evaluation", hypothesis: () => "/rca",
};

function Answer({ m }: { m: Msg }) {
  const a = m.done;
  const meta = m.meta ?? a;
  return (
    <div className="bubble adv">
      <div className="who">LOGPULSE ADVISOR {meta && <span className={`badge ${meta.mode?.startsWith("deterministic") ? "st-idle" : "st-good"}`}>{meta.mode}</span>}
        {meta?.intent && <span className="hint mono"> · intent {meta.intent}</span>}
        {meta?.grounded && <span className="badge st-good" title="Every figure comes from LogPulse engine outputs">✓ grounded</span>}</div>
      {m.error && <p className="err">{m.error}</p>}
      {m.status && !m.text && <p className="hint typing">{m.status}…</p>}
      <div className="atext">{m.text}{m.streaming && <span className="caret" />}</div>
      {meta?.llm && meta.llm.reason && <p className="hint">LLM: {meta.llm.reason}</p>}
      {meta?.citations?.length > 0 && (
        <div className="cites"><span className="hint">Evidence:</span>
          {meta.citations.map((c: any, i: number) => {
            const to = CITE_LINK[c.kind]?.(String(c.id));
            return to ? <Link key={i} to={to} className="cite" title={c.kind}>{c.kind}: {c.label}</Link>
              : <span key={i} className="cite" title={c.kind}>{c.kind}: {c.label}</span>;
          })}
        </div>)}
      {meta?.related_events?.length > 0 && (
        <div className="cites"><span className="hint">Related events:</span>
          {meta.related_events.map((e: string) => <Link key={e} to={`/logs?event_id=${e}`} className="cite ev" title={`Open all ${e} records in Log Explorer`}>{e}</Link>)}
        </div>)}
      {a?.records?.length > 0 && (
        <details className="recs"><summary>Original BGL records behind this answer ({a.records.length})</summary><EvidenceTable rows={a.records} max={40} /></details>)}
      {a?.retrieval?.results?.length > 0 && (
        <details className="recs"><summary>Retrieved knowledge documents ({a.retrieval.results.length}, {a.retrieval.retriever})</summary>
          <ul className="retr">{a.retrieval.results.map((r: any) => <li key={r.id}><span className="mono">{r.id}</span> <span className="hint">score {r.score}</span><div>{r.text}</div></li>)}</ul>
        </details>)}
    </div>
  );
}

export default function Advisor() {
  const [st, setSt] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [incs, setIncs] = useState<any[]>([]);
  const [inc, setInc] = useState<string>("");
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [q, setQ] = useState("");
  const [sid, setSid] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [useLlm, setUseLlm] = useState(true);
  const end = useRef<HTMLDivElement>(null);
  const es = useRef<EventSource | null>(null);

  useEffect(() => {
    api("/api/advisor/status").then((s) => { setSt(s); setInc(s.default_incident); }).catch((e) => setErr(e.message));
    api("/api/rca/incidents").then((r) => setIncs(r.incidents.filter((i: any) => i.major).reverse())).catch(() => {});
    return () => es.current?.close();
  }, []);
  useEffect(() => { end.current?.scrollIntoView({ behavior: "smooth", block: "end" }); }, [msgs]);

  const ask = (question: string) => {
    if (!question.trim() || busy) return;
    setBusy(true); setQ("");
    setMsgs((m) => [...m, { role: "user", text: question }, { role: "advisor", text: "", status: "retrieving evidence", streaming: true }]);
    const upd = (f: (x: Msg) => Msg) => setMsgs((m) => [...m.slice(0, -1), f(m[m.length - 1])]);
    const p = new URLSearchParams({ question, use_llm: String(useLlm) });
    if (sid) p.set("session_id", sid);
    if (inc) p.set("incident_id", inc);
    const s = new EventSource(`/api/advisor/stream?${p}`);
    es.current = s;
    const fin = () => { s.close(); setBusy(false); };
    s.addEventListener("status", (e: any) => upd((x) => ({ ...x, status: JSON.parse(e.data).stage })));
    s.addEventListener("meta", (e: any) => { const m = JSON.parse(e.data); setSid(m.session_id); upd((x) => ({ ...x, meta: m, status: "writing" })); });
    s.addEventListener("token", (e: any) => { const t = JSON.parse(e.data).t; upd((x) => ({ ...x, text: x.text + t })); });
    s.addEventListener("done", (e: any) => { const a = JSON.parse(e.data); upd((x) => ({ ...x, text: a.text, done: a, streaming: false })); fin(); });
    s.addEventListener("error", (e: any) => {
      let msg = "connection to the advisor stream failed";
      try { if (e.data) msg = JSON.parse(e.data).error; } catch { /* keep default */ }
      upd((x) => (x.done ? x : { ...x, error: msg, streaming: false })); fin();
    });
  };

  if (!st) return <><PageHead title="AI Advisor" /><Loading err={err} /></>;

  return (
    <>
      <PageHead title="AI Advisor" sub="Ask about the BGL system in plain language. Every answer is built from LogPulse engine outputs and cites its evidence; if information is unavailable, the advisor says so." />
      <OriginBanner origin="REAL" />
      <div className="advisor">
        <div className="card chat">
          <div className="chat-head">
            <label className="ctl" style={{ flexDirection: "row", alignItems: "center", gap: 8 }}>Incident context
              <select value={inc} onChange={(e) => { setInc(e.target.value); }}>
                {incs.map((i) => <option key={i.id} value={i.id}>{i.id} · {i.category} · {i.onset.slice(0, 16).replace("T", " ")}</option>)}
              </select></label>
            <span className="hint">
              {st.offline_mode ? <span className="badge st-idle">● Offline deterministic mode</span> : <span className="badge st-good">● LLM rephrasing available</span>}
              {" "}{st.offline_mode ? st.llm.reason : `${st.llm.model} — output verified by grounding check before display`}
            </span>
            {!st.offline_mode && <label className="ctl chk"><input type="checkbox" checked={useLlm} onChange={(e) => setUseLlm(e.target.checked)} /> use LLM</label>}
            {msgs.length > 0 && <button className="btn ghost sm" onClick={() => { setMsgs([]); setSid(null); }}>New conversation</button>}
          </div>
          <div className="msgs">
            {msgs.length === 0 && <div className="empty"><b>Start with a suggested question</b> or type your own. Questions about "this incident" refer to <span className="mono">{inc}</span>.</div>}
            {msgs.map((m, i) => m.role === "user" ? <div key={i} className="bubble me"><div className="who">ENGINEER</div>{m.text}</div> : <Answer key={i} m={m} />)}
            <div ref={end} />
          </div>
          <form className="composer" onSubmit={(e) => { e.preventDefault(); ask(q); }}>
            <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Ask, e.g. “Why was this classified as anomalous?”" disabled={busy} />
            <button className="btn" disabled={busy || !q.trim()}>{busy ? "Answering…" : "Ask"}</button>
          </form>
        </div>
        <div className="card sugg">
          <h2>Suggested questions</h2>
          {st.suggested.map((s: string) => <button key={s} className="sq" disabled={busy} onClick={() => ask(s)}>{s}</button>)}
          <h3>How answers are grounded</h3>
          <p className="hint">Intent routing → LogPulse engines (prediction, anomaly, RCA, recommendations) for the selected incident → structured DuckDB lookup of the original
            log lines → semantic retrieval over {st.retrieval ? st.retrieval.documents.toLocaleString() : "…"} knowledge documents ({st.retrieval?.retriever ?? st.index}).
            Raw log records indexed in the vector store: {st.retrieval?.raw_records_indexed ?? 0}. Root causes are always labelled HYPOTHESIS.</p>
        </div>
      </div>
    </>
  );
}
