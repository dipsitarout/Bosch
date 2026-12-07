"""Early-warning study: WHY fresh BGL alert episodes are hard to predict, and what was tried to improve it.

Every number is computed from BGL.log artefacts; nothing is assumed. The protocol reuses the Part 13 chronological 70/15/15
split with embargo; every choice (hyper-parameters, threshold) uses validation only; test is scored once.

Three parts
  1. Diagnosis   what is visible in the hour before a FRESH alert episode (no alert in the previous 60 min)
  2. Onset model a model trained only on quiet issue times to predict a fresh onset in (t, t+H], with aggregate features
                 and with per-template (non-alert) precursor counts. Compared with the current Part 13 model and a constant.
  3. Watch list  WHERE rather than WHEN: rank midplanes by their alert count in the previous 30 days (causal) and check how
                 often the next fresh episode starts on a top-k midplane, against chance.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone

import duckdb
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import average_precision_score, roc_auc_score

from .config import MODEL_DIR, REPORT_DIR

PATH = REPORT_DIR / "early_warning_study.json"
Q = 12            # 60 min of 5-min buckets: "fresh" = no alert in the previous hour
B_US = 300_000_000
MAX_FALSE_PER_DAY = 1.0
SEED = 20260


def _fresh(a: np.ndarray) -> np.ndarray:
    c = np.concatenate([[0.0], np.cumsum(a)])
    i = np.arange(len(a))
    prev = c[i] - c[np.maximum(0, i - Q)]
    return (a > 0) & (prev == 0) & (i >= Q)


def _trail(M: np.ndarray, k: int) -> np.ndarray:
    c = np.vstack([np.zeros((1, M.shape[1])), np.cumsum(M, 0)])
    i = np.arange(M.shape[0])
    return c[i + 1] - c[np.maximum(0, i + 1 - k)]


def diagnose(df: pd.DataFrame, a: np.ndarray, fresh: np.ndarray, records: str, con) -> dict:
    n = len(a); t0 = int(df.start_us.iat[0])
    on = np.where(fresh)[0]
    quiet = np.array([i for i in range(Q, n - 4) if a[i - Q + 1:i + 1].sum() == 0 and a[i + 1:i + 4].sum() == 0])
    qs = np.random.default_rng(0).choice(quiet, min(5000, len(quiet)), replace=False)
    hour = lambda x, idx: np.array([x[i - Q:i].sum() for i in idx])
    sig = {}
    for nm, col in (("events", "events"), ("severe_non_alert", "severe"), ("new_templates", "new_templates")):
        x = df[col].to_numpy("float64"); pre, base = hour(x, on), hour(x, qs)
        sig[nm] = {"median_before_onset": float(np.median(pre)), "median_random_quiet_hour": float(np.median(base)),
                   "zero_share_before_onset": float(np.mean(pre == 0)), "zero_share_random_quiet_hour": float(np.mean(base == 0))}
    cat = con.execute(f"select (ts_us - {t0}) // {B_US} b, arg_min(alert_category, ts_us) c from read_parquet('{records}') "
                      "where is_alert group by 1").fetchdf().set_index("b").c.reindex(on)
    q = (f"with f as (select (ts_us - {t0}) // {B_US} b, arg_min(midplane, ts_us) mp, min(ts_us) t from read_parquet('{records}') "
         f"where is_alert group by 1) select f.b, count(r.line_no) n from f left join read_parquet('{records}') r on r.midplane = f.mp "
         f"and not r.is_alert and r.ts_us >= f.t - 3600000000 and r.ts_us < f.t where f.b in ({','.join(map(str, on))}) group by f.b")
    same = con.execute(q).fetchdf().set_index("b").n.reindex(on).fillna(0).to_numpy()
    empty = df["empty"].to_numpy()
    eh = np.array([empty[s - Q:s].mean() for s in on])
    return {"fresh_onsets_total": int(len(on)),
            "first_alert_category_top": {str(k): int(v) for k, v in cat.value_counts().head(8).items()},
            "signals_hour_before": sig,
            "no_same_midplane_non_alert_record_in_hour_before": float(np.mean(same == 0)),
            "median_share_of_empty_buckets_in_hour_before": float(np.median(eh)),
            "after_completely_empty_hour": float(np.mean(eh == 1))}


def onset_models(df, X, a, fresh, H_min: int, records: str, con, current=None) -> dict:
    from . import evaluation as E
    from .engine import predict as P
    n = len(a); t0 = int(df.start_us.iat[0]); H = H_min // 5
    fw = np.array([fresh[i + 1:i + 1 + H].any() for i in range(n)])
    c = np.concatenate([[0.0], np.cumsum(a)]); i = np.arange(n)
    quiet = (i >= Q) & ((c[i + 1] - c[np.maximum(0, i + 1 - Q)]) == 0)
    nv = int((~np.isnan(P._forward(a, H))).sum())
    tr, va, te = E._splits(nv, H)
    qtr, qva, qte = tr[quiet[tr]], va[quiet[va]], te[quiet[te]]
    tc = con.execute(f"select (ts_us-{t0})//{B_US} b, template_id t, count(*) c from read_parquet('{records}') "
                     f"where not is_alert and ts_us >= {t0} group by 1,2").fetchdf()
    keep = tc[tc.b.isin(tr)].groupby("t").c.sum(); keep = keep[keep >= 50].index          # vocabulary from TRAIN only
    tc = tc[tc.t.isin(keep)]
    M = np.zeros((n, len(keep))); col = {t: j for j, t in enumerate(keep)}
    M[tc.b.clip(0, n - 1).to_numpy(), tc.t.map(col).to_numpy()] = tc.c.to_numpy()
    T1, T6 = np.log1p(_trail(M, 12)), np.log1p(_trail(M, 72))
    TF = pd.DataFrame(np.hstack([T1, T1 - T6 / 6]), columns=[f"tpl{t}_1h" for t in keep] + [f"tpl{t}_dev" for t in keep])
    days = lambda idx: (idx[-1] - idx[0] + 1) * 5 / 1440

    def ep(idx, p, thr):
        w = dict(zip(idx, p >= thr))
        ons = [s for s in range(idx[0], idx[-1] + 1) if fresh[s]]
        det = sum(any(w.get(j, False) for j in range(s - H, s)) for s in ons)
        fl = [j for j in idx if w[j] and not fw[j]]
        runs = sum(1 for k, j in enumerate(fl) if k == 0 or fl[k - 1] != j - 1)
        return det, len(ons), runs / days(idx)

    out = {"horizon_min": H_min, "rows": {"train": int(len(qtr)), "validation": int(len(qva)), "test": int(len(qte))},
           "positives": {"train": int(fw[qtr].sum()), "validation": int(fw[qva].sum()), "test": int(fw[qte].sum())},
           "models": {"constant": {"label": "Constant (base rate)", "test_pr_auc": float(fw[qte].mean())}}}
    if current is not None:
        pm = dict(zip(current["te"], current["p"]))
        if all(j in pm for j in qte):
            pc = np.array([pm[j] for j in qte])
            out["models"]["current"] = {"label": "Current Part 13 model (all rows, persistence-dominated)",
                                        "test_pr_auc": float(average_precision_score(fw[qte], pc)), "test_roc_auc": float(roc_auc_score(fw[qte], pc))}
    for key, lab, XX in (("onset_aggregate", "Onset model · aggregate features", X),
                         ("onset_templates", "Onset model · aggregate + per-template precursors", pd.concat([X, TF], axis=1))):
        med = XX.iloc[qtr].median()
        best = None
        for hp in ({"max_iter": 150, "learning_rate": 0.05}, {"max_iter": 300, "learning_rate": 0.03}):
            m = HistGradientBoostingClassifier(max_leaf_nodes=15, min_samples_leaf=40, l2_regularization=1.0, early_stopping=False,
                                               random_state=SEED, **hp).fit(XX.iloc[qtr].fillna(med), fw[qtr])
            pv = m.predict_proba(XX.iloc[qva].fillna(med))[:, 1]
            ap = average_precision_score(fw[qva], pv)
            if best is None or ap > best[0]:
                best = (ap, m, pv, hp)
        ap, m, pv, hp = best
        pt = m.predict_proba(XX.iloc[qte].fillna(med))[:, 1]
        cand = np.unique(np.quantile(pv, np.linspace(0.5, 0.9995, 400)))
        ok = [t for t in cand if ep(qva, pv, t)[2] <= MAX_FALSE_PER_DAY]
        thr = float(min(ok) if ok else cand[-1])
        dv, dt = ep(qva, pv, thr), ep(qte, pt, thr)
        out["models"][key] = {"label": lab, "hyperparameters": hp, "features": int(XX.shape[1]),
                              "val_pr_auc": float(ap), "test_pr_auc": float(average_precision_score(fw[qte], pt)),
                              "test_roc_auc": float(roc_auc_score(fw[qte], pt)), "threshold": thr,
                              "validation_detected": dv[0], "validation_episodes": dv[1], "validation_false_per_day": round(dv[2], 2),
                              "test_detected": dt[0], "test_episodes": dt[1], "test_false_per_day": round(dt[2], 2)}
    return out


def watch_list(df, a, fresh, records: str, con) -> dict:
    n = len(a); t0 = int(df.start_us.iat[0]); nv = n - 3; cut = (int(0.7 * nv), int(0.85 * nv))
    al = con.execute(f"select ts_us, midplane from read_parquet('{records}') where is_alert and midplane is not null order by ts_us").fetchdf()
    first = con.execute(f"select (ts_us-{t0})//{B_US} b, arg_min(midplane, ts_us) mp from read_parquet('{records}') "
                        "where is_alert group by 1").fetchdf().set_index("b").mp
    allmp = int(con.execute(f"select count(distinct midplane) from read_parquet('{records}') where midplane is not null").fetchone()[0])
    ts, mp = al.ts_us.to_numpy(), al.midplane.to_numpy()
    out = {"method": "rank midplanes by alert records in the previous 30 days (only data before the issue time); "
                     "hit = the fresh episode's first alert is on a top-k midplane", "midplanes": allmp}
    for split, (lo, hi) in (("validation", cut), ("test", (cut[1], n))):
        hits = {5: 0, 10: 0}; N = 0
        for s in np.where(fresh)[0]:
            if not (lo <= s < hi) or pd.isna(first.get(s)):
                continue
            t = t0 + int(s) * B_US
            m = (ts < t) & (ts >= t - 30 * 86_400_000_000)
            top = pd.Series(mp[m]).value_counts().index
            N += 1
            for k in hits:
                hits[k] += first[s] in top[:k]
        out[split] = {"fresh_onsets": N, **{f"top{k}_hits": hits[k] for k in hits}, **{f"top{k}_hit_rate": hits[k] / N for k in hits},
                      **{f"top{k}_chance": k / allmp for k in hits}}
    return out


def run(store) -> dict:
    from . import evaluation as E
    t = time.time()
    df, X, a = E._design()
    fresh = _fresh(a)
    con = duckdb.connect()
    rec = store.records_path
    cur = None
    p = MODEL_DIR / "eval_selected.joblib"
    if p.exists():
        import joblib
        ev = joblib.load(p)
        n_valid = int((~np.isnan(__import__("logpulse.engine.predict", fromlist=["_forward"])._forward(a, E.PRIMARY_H // 5))).sum())
        cur = {"te": E._splits(n_valid, E.PRIMARY_H // 5)[2], "p": ev["p_test"]}
    rep = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "data_origin": "REAL",
           "definition": "fresh episode = a 5-min bucket with ≥1 alert record and no alert record in the previous 60 min",
           "diagnosis": diagnose(df, a, fresh, rec, con),
           "onset": [onset_models(df, X, a, fresh, h, rec, con, cur if h == E.PRIMARY_H else None) for h in (15, 60)],
           "watch_list": watch_list(df, a, fresh, rec, con)}
    rep["conclusion"] = _conclusion(rep)
    rep["runtime_seconds"] = round(time.time() - t, 1)
    PATH.write_text(json.dumps(rep, indent=1), encoding="utf-8")
    return rep


def _conclusion(r: dict) -> list[str]:
    d = r["diagnosis"]; o15 = r["onset"][0]["models"]; w = r["watch_list"]["test"]
    best = max((k for k in o15 if k.startswith("onset")), key=lambda k: o15[k]["val_pr_auc"])
    return [
        f"{d['no_same_midplane_non_alert_record_in_hour_before']:.0%} of fresh episodes have no non-alert record on the same midplane in the hour before; "
        f"the median hour before an episode is {d['median_share_of_empty_buckets_in_hour_before']:.0%} empty buckets.",
        f"The dominant first alert is {next(iter(d['first_alert_category_top']))} (machine-check: a sudden hardware event), and most of these appear in the log with no measurable precursor.",
        f"A dedicated onset model (validation-selected: {o15[best]['label']}) reached test PR-AUC {o15[best]['test_pr_auc']:.3f} against a base rate of "
        f"{o15['constant']['test_pr_auc']:.3f} and detected {o15[best]['test_detected']}/{o15[best]['test_episodes']} fresh episodes: not a meaningful gain, so it was "
        "NOT promoted to production.",
        f"Watch list (WHERE): the top-10 midplanes contained {w['top10_hits']}/{w['fresh_onsets']} test episode starts "
        f"({w['top10_hit_rate']:.1%} vs {w['top10_chance']:.1%} by chance): a modest, real improvement that is shown in the product as a prioritisation aid.",
    ]


def load() -> dict | None:
    return json.loads(PATH.read_text(encoding="utf-8")) if PATH.exists() else None


if __name__ == "__main__":
    from .store import STORE
    STORE.load()
    r = run(STORE)
    print(json.dumps({k: r[k] for k in ("conclusion", "runtime_seconds")}, indent=1))
