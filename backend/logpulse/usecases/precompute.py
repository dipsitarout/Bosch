"""Precomputation for the use-case modules (run after ingestion + analytics).



  minute_counts.parquet   per-minute totals on the real BGL timeline

  minute_cats.parquet     per-minute alert counts by category (long format)

  uc1_forecast.parquet    per 5-min window: calibrated P(alert activity in next 60 min)

  reports/uc1_forecast.json   forecaster evaluation vs baselines + calibration table

"""

from __future__ import annotations



import json



import duckdb

import joblib

import numpy as np

import pandas as pd

from sklearn.ensemble import HistGradientBoostingClassifier

from sklearn.isotonic import IsotonicRegression

from sklearn.metrics import average_precision_score, brier_score_loss, precision_score, recall_score, roc_auc_score, f1_score



from ..analytics.windows import W_US, future_label

from ..config import CONFIG, MODEL_DIR, PROCESSED_DIR, REPORT_DIR



MIN_US = 60_000_000





def build_minute_series() -> None:

    src = (PROCESSED_DIR / "records.parquet").as_posix()

    con = duckdb.connect()

    con.execute(f"""copy (

        select (ts_us // {MIN_US}) as minute, count(*) as total,

               sum(case when is_alert then 1 else 0 end) as alerts,

               sum(case when not is_alert and level in ('WARNING','SEVERE','ERROR','FATAL','FAILURE') then 1 else 0 end) as nonalert_err,

               count(distinct alert_category) as categories

        from read_parquet('{src}') where ts_us is not null group by 1 order by 1)

        to '{(PROCESSED_DIR / 'minute_counts.parquet').as_posix()}' (format parquet)""")

    con.execute(f"""copy (

        select (ts_us // {MIN_US}) as minute, alert_category as category, count(*) as n

        from read_parquet('{src}') where is_alert group by 1, 2 order by 1)

        to '{(PROCESSED_DIR / 'minute_cats.parquet').as_posix()}' (format parquet)""")

    con.close()





def _best_thr(y, s):

    from sklearn.metrics import precision_recall_curve

    p, r, t = precision_recall_curve(y, s)

    f = 2 * p * r / np.maximum(p + r, 1e-12)

    return float(t[int(np.nanargmax(f[:-1]))])





def _metrics(y, s, thr):

    yh = (s >= thr).astype(int)

    return {"pr_auc": float(average_precision_score(y, s)), "roc_auc": float(roc_auc_score(y, s)),

            "precision": float(precision_score(y, yh, zero_division=0)), "recall": float(recall_score(y, yh, zero_division=0)),

            "f1": float(f1_score(y, yh, zero_division=0)), "threshold": float(thr), "prevalence": float(y.mean())}





def compact_features(wd) -> tuple[np.ndarray, list[str]]:

    """Features built only from observations at or before window t ("preceding observations")."""

    from ..analytics.windows import _rolling_sum, _since_last

    a = wd.alerts.astype(np.float32)

    v = wd.volume.astype(np.float32)

    err = wd.LV[:, 1:4].sum(1).astype(np.float32)          # WARNING + SEVERE + ERROR

    rs = lambda x, L: _rolling_sum(x[:, None], L)[:, 0]

    t = pd.to_datetime(wd.start_us(np.arange(wd.n)), unit="us") - pd.Timedelta(hours=7)

    cols = {}

    for L, nm in ((1, "5m"), (3, "15m"), (12, "1h"), (72, "6h"), (288, "24h")):

        cols[f"alerts_{nm}"] = np.log1p(rs(a, L))

    for L, nm in ((1, "5m"), (12, "1h"), (72, "6h")):

        cols[f"events_{nm}"] = np.log1p(rs(v, L))

        cols[f"warn_err_{nm}"] = np.log1p(rs(err, L))

    cols["since_last_alert"] = np.log1p(_since_last(a, 2016))

    cols["since_last_event"] = np.log1p(_since_last(v, 2016))

    cols["ewma_alerts_fast"] = pd.Series(np.log1p(a)).ewm(alpha=0.3, adjust=False).mean().values

    cols["ewma_alerts_slow"] = pd.Series(np.log1p(a)).ewm(alpha=0.05, adjust=False).mean().values

    cols["hour_sin"] = np.sin(2 * np.pi * t.hour / 24)

    cols["hour_cos"] = np.cos(2 * np.pi * t.hour / 24)

    cols["weekend"] = (t.dayofweek >= 5).astype(float)

    return np.column_stack(list(cols.values())).astype(np.float32), list(cols)





def build_uc1_forecast(store) -> dict:

    """Future alert activity: P(>=1 alert record in (t, t+60 min]).



    Candidates are fitted on 0-40% of the timeline; the production model is the candidate

    with the best PR-AUC on the validation slice (40-50%); its scores are isotonic-calibrated

    on that slice. Evaluation = last 50% (never used for fitting, calibration or selection)."""

    from sklearn.linear_model import LogisticRegression

    from sklearn.pipeline import make_pipeline

    from sklearn.preprocessing import StandardScaler

    H = CONFIG.horizon_minutes // CONFIG.window_minutes

    n = store.wd.n

    alerts = store.wd.alerts

    y = future_label((alerts > 0).astype(np.int8), H)

    X, names = compact_features(store.wd)

    a, b = int(n * 0.4), int(n * CONFIG.discovery_fraction)

    fit, cal, ev = np.arange(0, a - H), np.arange(a, b - H), np.arange(b, n - H)

    gbm = HistGradientBoostingClassifier(max_iter=300, learning_rate=0.03, max_leaf_nodes=15, min_samples_leaf=50,

                                         l2_regularization=5.0, early_stopping=False, random_state=CONFIG.random_seed).fit(X[fit], y[fit])

    lr = make_pipeline(StandardScaler(), LogisticRegression(C=0.1, max_iter=2000)).fit(X[fit], y[fit])

    raw = {

        "Gradient Boosting": gbm.predict_proba(X)[:, 1],

        "Logistic regression": lr.predict_proba(X)[:, 1],

        "EWMA of alert count (alpha 0.3)": X[:, names.index("ewma_alerts_fast")],

        "Persistence (alert in last 60 min)": (X[:, names.index("alerts_1h")] > 0).astype(float),

    }

    res, cal_scores = {}, {}

    for k, s in raw.items():

        iso = IsotonicRegression(out_of_bounds="clip", y_min=0, y_max=1).fit(s[cal], y[cal])

        p = iso.predict(s)

        cal_scores[k] = (p, iso)

        thr = _best_thr(y[cal], p[cal])

        r = _metrics(y[ev], p[ev], thr)

        r["validation_pr_auc"] = float(average_precision_score(y[cal], s[cal]))

        res[k] = r

    best = max((k for k in res if not k.startswith("Persistence")), key=lambda k: res[k]["validation_pr_auc"])

    p, iso = cal_scores[best]

    res[best]["selected"] = True

    bins = np.linspace(0, 1, 11)

    idx = np.clip(np.digitize(p[ev], bins) - 1, 0, 9)

    calib = []

    for i in range(10):

        m = idx == i

        if m.sum():

            calib.append({"bin": f"{bins[i]:.1f}-{bins[i + 1]:.1f}", "lo": float(bins[i]), "hi": float(bins[i + 1]),

                          "n": int(m.sum()), "mean_predicted": float(p[ev][m].mean()), "observed_rate": float(y[ev][m].mean())})

    report = {

        "target": f">=1 alert record in the next {CONFIG.horizon_minutes} minutes (windows t+1 … t+{H}); overlapping targets, one per 5-min window",

        "protocol": "fit 0-40% of timeline; model selection + isotonic calibration + thresholds on 40-50%; evaluation on 50-100% (never seen)",

        "windows": {"fit": int(len(fit)), "validation": int(len(cal)), "evaluation": int(len(ev))},

        "selected_model": best, "systems": res, "calibration": calib, "features": names,

        "brier_evaluation": float(brier_score_loss(y[ev], p[ev])),

        "model_version": "uc1-forecast-1.1", "dataset_sha256": store.manifest["sha256"],

    }

    oos = np.zeros(n, bool)

    oos[b:] = True

    pd.DataFrame({"w": np.arange(n), "p_alert_60m": p.astype(np.float32), "y_alert_60m": y, "out_of_sample": oos})         .to_parquet(PROCESSED_DIR / "uc1_forecast.parquet", index=False)

    joblib.dump({"gbm": gbm, "lr": lr, "selected": best, "calibrator": iso, "features": names}, MODEL_DIR / "uc1_forecaster.joblib")

    with open(REPORT_DIR / "uc1_forecast.json", "w") as f:

        json.dump(report, f, indent=1)

    return report





def run(store=None):

    from ..store import STORE

    store = store or STORE

    if not store.loaded:

        store.load()

    build_minute_series()

    rep = build_uc1_forecast(store)

    from . import uc1, uc5

    uc1.build_presets(store)

    uc5.build_profile(store)

    return rep





if __name__ == "__main__":

    r = run()

    print(json.dumps({k: v for k, v in r["systems"].items()}, indent=1))

