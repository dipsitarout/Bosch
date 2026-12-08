import { useEffect, useState } from "react";
import { api } from "../api";
import { Card, Loading } from "./ui";

/* Early-warning study (data/reports/early_warning_study.json): why advance warning is weak on BGL, and the re-run action.
   Moved here from the Project status page so the operator view shows only what is needed. */
const pct = (v?: number | null, d = 0) => (v == null ? "—" : `${(v * 100).toFixed(d)}%`);

export default function EarlyWarningStudy() {
  const [st, setSt] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [job, setJob] = useState<any>(null);
  const load = () => api("/api/early-warning/study").then(setSt).catch((e) => setErr(e.message));
  useEffect(() => { load(); }, []);
  useEffect(() => {
    if (job?.status !== "running") return;
    const t = setTimeout(() => api("/api/early-warning/study/job").then((j) => { setJob(j); if (j.status !== "running") load(); }), 2000);
    return () => clearTimeout(t);
  }, [job]);
  if (!st) return <Loading err={err} />;
  const run = () => api("/api/early-warning/study/run", { method: "POST" }).then(setJob).catch((e) => setJob({ status: "failed", message: e.message }));

  return (
    <Card title="Why early warning is hard on BGL" sub={`Study generated ${String(st.generated_at ?? "").slice(0, 16).replace("T", " ")} UTC · chronological split, thresholds set on validation`}>
      <div className="st-row">
        <ul className="st-points">
          <li><b>{pct(st.diagnosis.no_same_midplane_non_alert_record_in_hour_before)}</b> of episodes have no warning sign in the log the hour before.</li>
          <li>A dedicated early-warning model did <b>not</b> help, so it was not used.</li>
          <li>Predicting <i>where</i> works better: the 10 busiest midplanes catch <b>{pct(st.watch_list.test.top10_hit_rate)}</b> of new episodes,
            versus {pct(st.watch_list.test.top10_chance)} by chance.</li>
        </ul>
        <button className="btn ghost" disabled={job?.status === "running"} onClick={run}>
          {job?.status === "running" ? "Re-running…" : "Re-run study"}</button>
      </div>
      {job?.status === "failed" && <p className="err st-fail">{job.message}</p>}
      <details className="st-more"><summary>Show study details</summary><div>
        <ul className="st-small">{st.conclusion.map((c: string) => <li key={c}>{c}</li>)}</ul>
        <table className="st-table">
          <thead><tr><th>Horizon · model</th><th>PR-AUC</th><th>Caught</th><th>False/day</th></tr></thead>
          <tbody>
            {st.onset.map((o: any) => Object.entries(o.models).map(([k, m]: any) => (
              <tr key={o.horizon_min + k}><td>{o.horizon_min} min · {m.label}</td><td>{m.test_pr_auc.toFixed(3)}</td>
                <td>{m.test_detected != null ? `${m.test_detected}/${m.test_episodes}` : "—"}</td><td>{m.test_false_per_day ?? "—"}</td></tr>
            )))}
          </tbody>
        </table>
      </div></details>
    </Card>
  );
}
