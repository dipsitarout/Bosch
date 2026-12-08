import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";

/* Project status — operator view. Only what is needed: is it healthy, which checks pass, where to watch.
   Values come from /api/project-status (RECORDED runs only) and /api/early-warning/watchlist.
   Model metrics and the early-warning study live on the Model Evaluation page. */

type S = "ok" | "bad" | "none";
const ICON: Record<S, string> = { ok: "✓", bad: "✕", none: "–" };
const when = (s?: string) => (s ? s.slice(0, 16).replace("T", " ") : "not recorded");
const secs = (s?: number) => (s == null ? "" : s >= 120 ? `${(s / 60).toFixed(0)} min` : `${s.toFixed(0)} s`);
const state = (c: any): S => (!c ? "none" : c.ok ? "ok" : "bad");

function Check({ s, label, sub, open, onClick }: { s: S; label: string; sub: string; open: boolean; onClick: () => void }) {
  return (
    <button className={`st-check ${s} ${open ? "open" : ""}`} onClick={onClick} aria-expanded={open}>
      <span className="st-ico" aria-hidden>{ICON[s]}</span>
      <div><b>{label}</b><small>{sub}</small></div>
    </button>
  );
}

export default function ControlRoom() {
  const [d, setD] = useState<any>(null);
  const [wl, setWl] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  useEffect(() => {
    api("/api/project-status").then(setD).catch((e) => setErr(e.message));
    api("/api/early-warning/watchlist?k=5").then(setWl).catch(() => setWl(null));
  }, []);

  if (!d) return <div className="st"><p className="st-quiet">{err ? `Could not load status: ${err}` : "Loading…"}</p></div>;
  const rec = d.recorded || {};
  const py = rec.pytest;
  const ck = rec.checks || {};
  const pyS: S = !py ? "none" : py.failed + py.errors === 0 ? "ok" : "bad";
  // a check recorded well before the latest test run ran on older code: say so rather than imply it is current
  const stale = (c: any) => py && c && Date.parse(py.ran_at) - Date.parse(c.ran_at) > 3600_000;
  const n = (c: any) => (c ? `${c.passed}/${c.passed + c.failed}${stale(c) ? " · earlier run" : ""}` : "not run");
  const items = (c: any) => (c?.items ?? []).map((i: any) => ({ name: i.name, ok: i.ok, extra: i.seconds != null ? secs(i.seconds) : "" }));
  const cards = [
    { key: "tests", s: pyS, label: "Tests", sub: py ? `${py.passed}/${py.passed + py.failed + py.errors + py.skipped}` : "not run", ran: py?.ran_at,
      items: (py?.files ?? []).map((f: any) => ({ name: `${f.file} · ${f.passed} passed`, ok: f.failed + f.errors === 0, extra: secs(f.seconds) })) },
    { key: "e2e", s: state(ck.e2e_full), label: "Full BGL.log run", sub: n(ck.e2e_full), ran: ck.e2e_full?.ran_at, items: items(ck.e2e_full) },
    { key: "offline", s: state(ck.offline), label: "Works offline", sub: n(ck.offline), ran: ck.offline?.ran_at, items: items(ck.offline) },
    { key: "ui", s: state(ck.ui), label: "UI", sub: n(ck.ui), ran: ck.ui?.ran_at, items: items(ck.ui) },
    { key: "docker", s: state(ck.docker), label: "Docker", sub: n(ck.docker), ran: ck.docker?.ran_at, items: items(ck.docker) },
  ];
  const verdict: S = cards.some((c) => c.s === "bad") ? "bad" : cards.some((c) => c.s === "none") ? "none" : "ok";
  const openCard = cards.find((c) => c.key === open);

  return (
    <div className="st">
      <header className="st-head">
        <div>
          <h1>Project status</h1>
          <p className="st-quiet">Last recorded run {when(rec.updated_at)}</p>
        </div>
        <div className={`st-verdict ${verdict}`}>
          <span aria-hidden>{ICON[verdict]}</span>
          {verdict === "ok" ? "All checks passing" : verdict === "bad" ? "Some checks failing" : "Not all checks recorded"}
        </div>
      </header>

      <section className="st-checks">
        {cards.map((c) => (
          <Check key={c.key} s={c.s} label={c.label} sub={c.sub} open={open === c.key} onClick={() => setOpen(open === c.key ? null : c.key)} />
        ))}
      </section>
      {openCard && (
        <section className="st-block st-drawer">
          <div className="st-row">
            <h2>{openCard.label} <span className="st-quiet">{openCard.ran ? `ran ${when(openCard.ran)}` : "not recorded"}</span></h2>
            <button className="btn ghost" onClick={() => setOpen(null)}>Close</button>
          </div>
          {openCard.items.length ? (
            <ul className="st-items">
              {openCard.items.map((i: any, k: number) => (
                <li key={k} className={i.ok ? "ok" : "bad"}><span aria-hidden>{i.ok ? "✓" : "✕"}</span>{i.name}{i.extra && <small>{i.extra}</small>}</li>
              ))}
            </ul>
          ) : <p className="st-quiet">Nothing recorded yet. Run <code>python tests/record_results.py</code>.</p>}
        </section>
      )}

      {wl && wl.midplanes.length > 0 && (
        <section className="st-block">
          <h2>Watch now <span className="st-quiet">most alert activity in the last {wl.window_days} days · as of {when(wl.as_of)}</span></h2>
          <ol className="st-watch">
            {wl.midplanes.map((m: any) => (
              <li key={m.midplane}><b>{m.midplane}</b><small>last alert {when(m.last_alert)}</small></li>
            ))}
          </ol>
          <p className="st-quiet">A place to look first, not a failure forecast.</p>
        </section>
      )}

      <p className="st-quiet st-foot">Model accuracy and the early-warning study: <Link to="/evaluation?tab=early">Model Evaluation</Link></p>
    </div>
  );
}
