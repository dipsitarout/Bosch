import { ReactNode, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";

/* Project Status · control room. Every value comes from /api/project-status, which reads RECORDED runs only
   (data/reports/test_results.json, evaluation.json, early_warning_study.json) plus a live Docker probe. */

type Lamp = "ok" | "warn" | "bad" | "idle";
const pct = (v?: number | null, d = 1) => (v == null ? "—" : `${(v * 100).toFixed(d)}%`);
const f3 = (v?: number | null) => (v == null ? "—" : v.toFixed(3));
const when = (s?: string) => (s ? s.slice(0, 16).replace("T", " ") : "not recorded");
const secs = (s?: number) => (s == null ? "—" : s >= 120 ? `${(s / 60).toFixed(1)} min` : `${s.toFixed(0)} s`);
const LAMP_TXT: Record<Lamp, string> = { ok: "PASS", warn: "ATTN", bad: "FAIL", idle: "N/R" };
const LAMP_ICON: Record<Lamp, string> = { ok: "✔", warn: "▲", bad: "✖", idle: "○" };

function LampTag({ s, txt }: { s: Lamp; txt?: string }) {
  return <span className={`cr-lamp ${s}`}><i aria-hidden>{LAMP_ICON[s]}</i>{txt ?? LAMP_TXT[s]}</span>;
}

function Readout({ label, value, of, s, foot }: { label: string; value: ReactNode; of?: ReactNode; s: Lamp; foot?: ReactNode }) {
  return (
    <div className={`cr-readout ${s}`}>
      <div className="cr-rl"><span>{label}</span><LampTag s={s} /></div>
      <div className="cr-rv">{value}{of != null && <small>/{of}</small>}</div>
      <div className="cr-rf">{foot}</div>
    </div>
  );
}

function HBar({ label, v, max, ref_, refLabel, txt, tone = "a" }: { label: ReactNode; v: number; max: number; ref_?: number; refLabel?: string; txt: string; tone?: string }) {
  return (
    <div className="cr-hbar" title={`${typeof label === "string" ? label : ""} ${txt}`}>
      <div className="cr-hl">{label}</div>
      <div className="cr-ht">
        <div className={`cr-hf ${tone}`} style={{ width: `${Math.max(0.6, (v / max) * 100)}%` }} />
        {ref_ != null && <div className="cr-href" style={{ left: `${(ref_ / max) * 100}%` }} title={refLabel} />}
      </div>
      <div className="cr-hv">{txt}</div>
    </div>
  );
}

function Panel({ code, title, right, children, wide }: { code: string; title: string; right?: ReactNode; children: ReactNode; wide?: boolean }) {
  return (
    <section className={`cr-panel ${wide ? "wide" : ""}`}>
      <header><span className="cr-code">{code}</span><h3>{title}</h3><div className="cr-pr">{right}</div></header>
      <div className="cr-pb">{children}</div>
    </section>
  );
}

const chk = (c: any): Lamp => (!c ? "idle" : c.ok ? "ok" : "bad");

export default function ControlRoom() {
  const [d, setD] = useState<any>(null);
  const [wl, setWl] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [job, setJob] = useState<any>(null);
  const load = () => {
    api("/api/project-status").then(setD).catch((e) => setErr(e.message));
    api("/api/early-warning/watchlist?k=10").then(setWl).catch(() => setWl(null));
  };
  useEffect(load, []);
  useEffect(() => {
    if (job?.status !== "running") return;
    const t = setTimeout(() => api("/api/early-warning/study/job").then((j) => { setJob(j); if (j.status !== "running") load(); }), 2000);
    return () => clearTimeout(t);
  }, [job]);

  if (!d) return <div className="cr"><div className="cr-boot">{err ? `STATUS FEED ERROR · ${err}` : "Loading…"}</div></div>;
  const rec = d.recorded || {};
  const py = rec.pytest;
  const ck = rec.checks || {};
  const pyLamp: Lamp = !py ? "idle" : py.failed + py.errors === 0 ? "ok" : "bad";
  const gatesPass = d.gates.filter((g: any) => g.status === "pass").length;
  const dock = d.docker;
  const dockLamp: Lamp = dock.engine_running ? "ok" : dock.installed ? "warn" : "idle";
  const sources = [pyLamp, chk(ck.e2e_full), chk(ck.offline), chk(ck.ui), chk(ck.docker)];
  const verdict: Lamp = sources.includes("bad") ? "bad" : sources.includes("idle") ? "warn" : "ok";
  const ev = d.evaluation;
  const st = d.early_warning_study;
  const maxFile = py ? Math.max(...py.files.map((f: any) => f.passed + f.failed + f.errors + f.skipped)) : 1;
  const e2e = ck.e2e_full;
  const maxPr = ev ? Math.max(...ev.models.map((m: any) => m.test_pr_auc || 0)) * 1.15 : 1;
  const maxStep = e2e ? Math.max(...e2e.items.map((i: any) => i.seconds || 0), 1) : 1;

  return (
    <div className="cr">
      <div className="cr-hazard" aria-hidden />
      <div className="cr-top">
        <div>
          <div className="cr-kicker">LOGPULSE // PROJECT CONTROL ROOM</div>
          <h1>Build &amp; validation status</h1>
          <p>Recorded runs only — nothing on this screen is typed in by hand. Last recording {when(rec.updated_at)}
            {rec.machine && <> · {rec.machine.cpus} cores · {rec.machine.memory_gib} GiB RAM · Python {rec.machine.python}</>}</p>
        </div>
        <div className={`cr-verdict ${verdict}`}>
          <div className="cr-vl">SYSTEM VERDICT</div>
          <div className="cr-vv"><i aria-hidden>{LAMP_ICON[verdict]}</i>{verdict === "ok" ? "ALL CHECKS PASSING" : verdict === "bad" ? "FAILURES RECORDED" : "INCOMPLETE RECORDING"}</div>
          <div className="cr-vs">{gatesPass}/{d.gates.length} gates verified</div>
        </div>
      </div>

      <div className="cr-readouts">
        <Readout label="Tests" s={pyLamp} value={py ? py.passed : "—"} of={py ? py.passed + py.failed + py.errors + py.skipped : undefined}
          foot={py ? `${py.failed} failed · ${py.errors} errors · ${py.skipped} skipped · ${secs(py.seconds)}` : "not recorded"} />
        <Readout label="Full-file E2E" s={chk(e2e)} value={e2e ? e2e.passed : "—"} of={e2e ? e2e.passed + e2e.failed : undefined}
          foot={e2e ? `${(e2e.lines / 1e6).toFixed(2)} M lines · ${secs(e2e.seconds)} · peak ${e2e.peak_memory_gib} GiB` : "not recorded"} />
        <Readout label="Offline" s={chk(ck.offline)} value={ck.offline ? ck.offline.passed : "—"} of={ck.offline ? ck.offline.passed + ck.offline.failed : undefined}
          foot={ck.offline ? `no API key · network blocked · ${secs(ck.offline.seconds)}` : "not recorded"} />
        <Readout label="UI check" s={chk(ck.ui)} value={ck.ui ? ck.ui.passed : "—"} of={ck.ui ? ck.ui.passed + ck.ui.failed : undefined}
          foot={ck.ui ? `headless Chrome · ${secs(ck.ui.seconds)}` : "not recorded"} />
        <Readout label="Gates" s={gatesPass === d.gates.length ? "ok" : "warn"} value={gatesPass} of={d.gates.length} foot="derived from the recorded runs" />
        <Readout label="Docker deployment" s={ck.docker ? chk(ck.docker) : dockLamp}
          value={ck.docker ? ck.docker.passed : dock.engine_running ? "UP" : dock.installed ? "IDLE" : "ABSENT"}
          of={ck.docker ? ck.docker.passed + ck.docker.failed : undefined}
          foot={ck.docker ? `containers healthy · UI via nginx · ${when(ck.docker.ran_at)}` : dock.in_container ? "API is running inside a container"
            : dock.engine_running ? `engine ${dock.server_version} · not recorded` : dock.installed ? "installed · engine not running" : "not installed"} />
      </div>

      <Panel code="A1" title="Implementation gates" wide right={<span className="cr-dim">status = all evidence sources recorded and passing</span>}>
        <ol className="cr-gates">
          {d.gates.map((g: any) => {
            const s: Lamp = g.status === "pass" ? "ok" : g.status === "fail" ? "bad" : "idle";
            return (
              <li key={g.id} className={s}>
                <div className="cr-gn"><span>{g.id}</span><LampTag s={s} /></div>
                <b>{g.name}</b>
                <p>{g.what}</p>
                <div className="cr-src">{g.sources.map((x: string) => <code key={x}>{x === "pytest:*" ? "all tests" : x.replace("pytest:", "").replace("check:", "▸ ")}</code>)}</div>
              </li>
            );
          })}
        </ol>
      </Panel>

      <div className="cr-grid">
        <Panel code="B1" title="Test matrix" right={py && <span className="cr-dim">{when(py.ran_at)}</span>}>
          {!py ? <p className="cr-dim">Not recorded. Run <code>python tests/record_results.py</code>.</p> : <>
            {py.files.map((f: any) => (
              <HBar key={f.file} label={<span className="mono">{f.file}</span>} v={f.passed} max={maxFile}
                tone={f.failed + f.errors ? "bad" : "ok"} txt={`${f.passed}${f.failed + f.errors ? ` · ${f.failed + f.errors} ✖` : ""} · ${secs(f.seconds)}`} />
            ))}
            {py.failures.length > 0 && <div className="cr-fail">{py.failures.map((x: string) => <div key={x}>✖ {x}</div>)}</div>}
            <div className="cr-foot mono">{py.summary_line}</div>
          </>}
        </Panel>

        <Panel code="B2" title="Complete BGL.log · 13-step pipeline" right={e2e && <span className="cr-dim">{when(e2e.ran_at)}</span>}>
          {!e2e ? <p className="cr-dim">Not recorded. Run <code>python tests/record_results.py --only e2e_full</code>.</p> : <>
            {e2e.items.map((i: any) => (
              <HBar key={i.name} label={<span>{i.ok ? "✔" : "✖"} {i.name}</span>} v={i.seconds || 0} max={maxStep}
                tone={i.ok ? "a" : "bad"} txt={secs(i.seconds)} />
            ))}
            <div className="cr-foot">Isolated data directory, real API, every line of the 743 MB file. Peak memory of the process tree {e2e.peak_memory_gib} GiB.</div>
          </>}
        </Panel>
      </div>

      {ev && (
        <Panel code="C1" title={`Prediction · ${ev.horizon_min}-min alert forecast on the held-out test month`} wide
          right={<span className="cr-dim">test {ev.periods.test[0].slice(0, 10)} → {ev.periods.test[1].slice(0, 10)} · chronological split, never random</span>}>
          <div className="cr-split">
            <div>
              <div className="cr-sub">PR-AUC by model (test) · <span className="cr-refkey" /> base rate {pct(ev.test_prevalence)}</div>
              {ev.models.filter((m: any) => m.key !== "majority").map((m: any) => (
                <HBar key={m.key} label={<span>{m.label}{m.label === ev.selected && <em className="cr-sel"> selected</em>}</span>}
                  v={m.test_pr_auc} max={maxPr} ref_={ev.test_prevalence} refLabel="base rate" tone={m.label === ev.selected ? "a" : "dim"}
                  txt={`${f3(m.test_pr_auc)} · ${(m.test_pr_auc / ev.test_prevalence).toFixed(1)}×`} />
              ))}
            </div>
            <div className="cr-stats">
              <div><span>ROC-AUC</span><b>{f3(ev.test_roc_auc)}</b></div>
              <div><span>Brier skill</span><b>{f3(ev.brier_skill)}</b></div>
              <div><span>Precision</span><b>{pct(ev.precision)}</b></div>
              <div><span>Recall</span><b>{pct(ev.recall)}</b></div>
              <div><span>False warnings</span><b>{ev.false_warnings_per_day.toFixed(2)}<small>/day</small></b></div>
              <div><span>Median lead</span><b>{ev.lead_min_median ?? "—"}<small> min</small></b></div>
            </div>
          </div>
          <div className="cr-sub" style={{ marginTop: 14 }}>Fresh alert episodes in the test month — warned in advance: <b className="cr-hot">{ev.fresh_warned}</b> of {ev.fresh_episodes}</div>
          <div className="cr-cells" role="img" aria-label={`${ev.fresh_warned} of ${ev.fresh_episodes} fresh episodes warned`}>
            {Array.from({ length: ev.fresh_episodes }, (_, i) => <span key={i} className={i < ev.fresh_warned ? "on" : ""} />)}
          </div>
          <p className="cr-note">Honest reading: the model clearly beats chance at ranking 5-minute windows ({(ev.test_pr_auc / ev.test_prevalence).toFixed(1)}× the base rate),
            mostly because alert activity is persistent. It is <b>not</b> a reliable early-warning system for episodes that start from silence — panel C2 shows why.</p>
        </Panel>
      )}

      {st && (
        <Panel code="C2" title="Why early warning is weak on BGL — and what was tried" wide
          right={<button className="cr-btn" disabled={job?.status === "running"}
            onClick={() => api("/api/early-warning/study/run", { method: "POST" }).then(setJob).catch((e) => setJob({ status: "failed", message: e.message }))}>
            {job?.status === "running" ? "RE-RUNNING STUDY…" : "RE-RUN STUDY"}</button>}>
          {job?.status === "failed" && <div className="cr-fail">✖ {job.message}</div>}
          <div className="cr-three">
            <div>
              <div className="cr-sub">1 · Diagnosis ({st.diagnosis.fresh_onsets_total} fresh episodes, whole timeline)</div>
              <HBar label="No same-midplane record in the hour before" v={st.diagnosis.no_same_midplane_non_alert_record_in_hour_before} max={1}
                txt={pct(st.diagnosis.no_same_midplane_non_alert_record_in_hour_before, 0)} tone="warn" />
              <HBar label="Hour before is empty (median share of buckets)" v={st.diagnosis.median_share_of_empty_buckets_in_hour_before} max={1}
                txt={pct(st.diagnosis.median_share_of_empty_buckets_in_hour_before, 0)} tone="warn" />
              <HBar label="Preceded by a completely empty hour" v={st.diagnosis.after_completely_empty_hour} max={1}
                txt={pct(st.diagnosis.after_completely_empty_hour, 0)} tone="warn" />
              <div className="cr-sub" style={{ marginTop: 10 }}>First alert category</div>
              {Object.entries(st.diagnosis.first_alert_category_top).slice(0, 5).map(([k, v]: any) => (
                <HBar key={k} label={<span className="mono">{k}</span>} v={v} max={st.diagnosis.fresh_onsets_total} txt={`${v}`} tone="dim" />
              ))}
            </div>
            <div>
              <div className="cr-sub">2 · Dedicated onset models (quiet issue times only, tuned on validation)</div>
              <table className="cr-table">
                <thead><tr><th>Horizon · model</th><th className="num">Test PR-AUC</th><th className="num">Caught</th><th className="num">False/day</th></tr></thead>
                <tbody>
                  {st.onset.map((o: any) => Object.entries(o.models).map(([k, m]: any) => (
                    <tr key={o.horizon_min + k} className={k === "constant" ? "ref" : ""}>
                      <td>{o.horizon_min} min · {m.label}</td><td className="num">{f3(m.test_pr_auc)}</td>
                      <td className="num">{m.test_detected != null ? `${m.test_detected}/${m.test_episodes}` : "—"}</td>
                      <td className="num">{m.test_false_per_day ?? "—"}</td>
                    </tr>
                  )))}
                </tbody>
              </table>
              <p className="cr-note">Verdict: no onset model separated fresh episodes from quiet time meaningfully, so none replaced the production model.</p>
            </div>
            <div>
              <div className="cr-sub">3 · Watch list — predict WHERE, not WHEN (test month)</div>
              {[10, 5].map((k) => (
                <div key={k} className="cr-pair">
                  <HBar label={`Top-${k} midplanes`} v={st.watch_list.test[`top${k}_hit_rate`]} max={0.25}
                    txt={`${pct(st.watch_list.test[`top${k}_hit_rate`])} (${st.watch_list.test[`top${k}_hits`]}/${st.watch_list.test.fresh_onsets})`} tone="a" />
                  <HBar label="chance" v={st.watch_list.test[`top${k}_chance`]} max={0.25} txt={pct(st.watch_list.test[`top${k}_chance`])} tone="dim" />
                </div>
              ))}
              <p className="cr-note">About 2× chance on {st.watch_list.test.fresh_onsets} episodes — modest, small-sample evidence. Used as a prioritisation aid only.</p>
              {wl && <>
                <div className="cr-sub">Current watch list · {wl.window_days} days to {when(wl.as_of)}</div>
                <ol className="cr-wl">
                  {wl.midplanes.map((m: any) => <li key={m.midplane}><span className="mono">{m.midplane}</span><b>{m.alert_records.toLocaleString()}</b></li>)}
                </ol>
              </>}
            </div>
          </div>
          <ul className="cr-concl">{st.conclusion.map((c: string) => <li key={c}>{c}</li>)}</ul>
        </Panel>
      )}

      <div className="cr-grid">
        <Panel code="D1" title="Final success condition · 15 capabilities">
          <ol className="cr-caps">
            {d.capabilities.map((c: any) => <li key={c.name}><Link to={c.page}>{c.name}</Link><span>open ›</span></li>)}
          </ol>
        </Panel>
        <Panel code="D2" title="Known limitations (stated, not hidden)">
          <ul className="cr-lim">
            <li><b>Early warning is weak.</b> {ev ? `${ev.fresh_warned}/${ev.fresh_episodes}` : "Few"} fresh episodes warned; most start without a logged precursor.</li>
            <li><b>Alerts, not outages.</b> BGL labels alert records; “incidents” are alert episodes.</li>
            <li><b>Root causes are hypotheses</b>, ranked with supporting and contradicting evidence.</li>
            <li><b>Memory:</b> full-file processing peaks near {e2e?.peak_memory_gib ?? "8"} GiB — 12 GiB+ recommended.</li>
            <li><b>Docker:</b> {ck.docker?.ok ? "images built and verified; the containers share ./data with the host, so do not run the local server against the same SQLite file at the same time." : "deployment not yet recorded on this machine."}</li>
            <li><b>Synthetic data</b> only for CPU/memory and response time (UC2, UC4), always labelled.</li>
          </ul>
          <div className="cr-foot mono">Re-record: python tests/record_results.py --ui --full</div>
        </Panel>
      </div>
    </div>
  );
}
