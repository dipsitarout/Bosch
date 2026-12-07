import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, Product, Stage } from "../api";

export default function Pipeline({ product }: { product: Product | null }) {
  const [stages, setStages] = useState<Stage[] | null>(null);
  const [origin, setOrigin] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    api<{ stages: Stage[]; data_origin: string | null }>("/api/pipeline")
      .then((r) => { setStages(r.stages); setOrigin(r.data_origin); })
      .catch((e) => setErr(String(e.message)));
  }, []);

  const done = stages?.filter((s) => s.status === "complete").length ?? 0;

  return (
    <>
      <section className="hero">
        <svg className="wave" width="220" height="70" viewBox="0 0 220 70" aria-hidden>
          <polyline points="0,40 50,40 62,40 72,12 84,62 96,22 104,40 150,40 160,30 168,40 220,40"
            fill="none" stroke="#e0303f" strokeWidth="3" strokeLinejoin="round" strokeLinecap="round" />
        </svg>
        <h1>{product?.name ?? "LOGPULSE"}</h1>
        <div className="tagline">{product?.tagline}</div>
        {product?.description.map((p, i) => <p key={i}>{p}</p>)}
        <div className="flow">
          {product?.pipeline.map((s, i) => (
            <span key={s} style={{ display: "contents" }}>
              <span className="s">{s}</span>{i < product.pipeline.length - 1 && <span className="a">→</span>}
            </span>
          ))}
        </div>
      </section>

      <div className="card">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 14 }}>
          <h2 style={{ margin: 0 }}>Pipeline status</h2>
          <span>
            {origin && <span className="badge real" style={{ marginRight: 8 }}>DATA: {origin} · BGL</span>}
            <span className={`badge ${done === 8 ? "ok" : "idle"}`}>{done}/8 stages complete</span>
          </span>
        </div>
        {err && <p className="err">Backend unreachable: {err}</p>}
        <div className="pipe">
          {stages?.map((s, i) => (
            <div key={s.name} className={`stage ${s.status}`}>
              <div className="n">STAGE {i + 1}</div>
              <div className="t">{s.name}</div>
              <div className="d">{s.detail}</div>
              {s.status === "not_run" && <div className="d"><span className="badge idle">NOT RUN</span></div>}
              {s.metrics.map(([k, v]) => <div key={k} className="m"><span>{k}</span><span>{v}</span></div>)}
            </div>
          ))}
        </div>
        {stages && stages[0].status === "not_run" && (
          <p style={{ marginTop: 14 }}>No dataset ingested yet. <Link to="/settings?tab=dataset">Open Dataset Setup →</Link></p>
        )}
        <p className="sub" style={{ margin: "14px 0 0", fontSize: 12 }}>
          Every metric shown is computed from the ingested BGL.log artefacts; a stage with no artefacts shows NOT RUN.
        </p>
      </div>

      <div className="card">
        <h2>Mandatory use cases</h2>
        {product?.use_cases.map((u) => (
          <div key={u.id} className="uc">
            <div className="num">{u.id}</div>
            <div style={{ flex: 1 }}>
              <div style={{ fontWeight: 600 }}>{u.title}</div>
              <div style={{ fontSize: 12, color: "var(--muted)", marginTop: 2 }}>Data: {u.data}</div>
            </div>
            <span className={`badge ${u.data.startsWith("SYNTHETIC") ? "synthetic" : "real"}`}>
              {u.data.startsWith("SYNTHETIC") ? "SYNTHETIC" : "REAL"}
            </span>
          </div>
        ))}
      </div>
    </>
  );
}
