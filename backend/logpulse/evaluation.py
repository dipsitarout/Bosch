"""Part 13 — scientifically controlled evaluation of future-alert prediction on BGL.

PROTOCOL (fixed before looking at test results)
  Grid           5-minute buckets over the whole BGL timeline (61,849 buckets).
  Issue time t   end of bucket i. Features use only records with timestamp <= t (trailing windows, shift(1) baselines).
  Target         y_i = 1 if at least one BGL alert record occurs in (t, t + H]; primary H = 15 min. Count target = number of
                 alert records in (t, t + H].
  Split          chronological: train = first 70 %, validation = next 15 %, test = final 15 % of buckets.
                 An EMBARGO of H/5 buckets is removed at each boundary so no training label window overlaps validation time
                 (and none of validation overlaps test).
  Preprocessing  median imputation and standardisation are fitted on TRAIN only.
  Tuning         hyper-parameters, model selection (validation PR-AUC, tie-break Brier), probability calibration
                 (Platt / isotonic only if it improves Brier on a held-out half of validation) and the decision threshold
                 (max F1) all use VALIDATION only.
  Test           used once, for final reporting.
  Overlap        consecutive targets overlap (H = 15 min at 5-min steps => 3 overlapping windows). Confidence intervals use a
                 moving-block bootstrap with 1-day blocks; metrics are also reported on a non-overlapping subsample.
  Outages        BGL records alerts, not outages. Early-warning evaluation uses future alert activity, never an invented
                 outage time.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone

import numpy as np
import pandas as pd
from sklearn.isotonic import IsotonicRegression
from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor, RandomForestClassifier
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.metrics import average_precision_score, brier_score_loss, log_loss, precision_recall_curve, roc_auc_score, roc_curve

from .config import REPORT_DIR
from .store import iso

VERSION = "1.0.0"
BUCKET_MIN = 5
SPLIT = (0.70, 0.15, 0.15)
PRIMARY_H = 15
HORIZONS = [5, 15, 30, 60]
SEED = 20260
EVAL_PATH = REPORT_DIR / "evaluation.json"
OPS_PATH = REPORT_DIR / "operational.json"
MODEL_LABEL = {"majority": "Majority-class baseline", "hist_rate": "Historical alert-rate baseline", "threshold": "Simple threshold detector",
               "logreg": "Logistic Regression", "rf": "Random Forest", "gb": "Gradient Boosting"}
MODEL_DESC = {
    "majority": "Always predicts the majority class (no alert). Probability = training base rate (constant).",
    "hist_rate": "P = share of the buckets in the previous 24 h whose (already fully observed) H-window contained an alert.",
    "threshold": "Warn when alert records in the last 15 min ≥ k; k tuned on validation. Probability = empirical training rate for each count level.",
    "logreg": "L2 logistic regression on standardised features; C tuned on validation.",
    "rf": "Random forest (300 trees); max depth tuned on validation.",
    "gb": "Histogram gradient boosting (no internal random early-stopping split); iterations tuned on validation.",
}


# ------------------------------------------------------------------------------------------------ data
def _design():
    from .engine import features as F
    from .engine import predict as P
    df = F.load(BUCKET_MIN).reset_index(drop=True)
    X, L = P.design(df)
    X = pd.concat([X, L[[f"lag{k}" for k in (2, 3, 6, 12)]]], axis=1)
    for m in ("events", "severe", "alerts", "nodes", "templates"):
        X[f"{m}_z"] = df[f"{m}_z"].astype("float64").clip(-50, 50)
    X["nonstandard_parse_1h"] = np.log1p(P._trail(df.nonstandard_parse.to_numpy("float64"), 12))
    a = df.alerts.to_numpy("float64")
    return df, X, a


def _splits(n_valid: int, emb: int):
    a, b = int(SPLIT[0] * n_valid), int((SPLIT[0] + SPLIT[1]) * n_valid)
    return np.arange(0, a - emb), np.arange(a, b - emb), np.arange(b, n_valid)


def _hist_rate(y: np.ndarray, H: int, win: int = 288) -> np.ndarray:
    """Causal: at row i only labels of rows j <= i - H are fully observed."""
    yy = np.nan_to_num(y, nan=0.0)
    c = np.concatenate([[0.0], np.cumsum(yy)])
    i = np.arange(len(y))
    hi = np.maximum(0, i - H + 1)                 # rows [lo, hi) with j <= i-H
    lo = np.maximum(0, hi - win)
    k = hi - lo
    r = (c[hi] - c[lo]) / np.maximum(k, 1)
    return np.where(k > 0, r, np.nan)


# ------------------------------------------------------------------------------------------------ metrics
def _cls(y, yhat) -> dict:
    tp = int(((yhat == 1) & (y == 1)).sum()); fp = int(((yhat == 1) & (y == 0)).sum())
    tn = int(((yhat == 0) & (y == 0)).sum()); fn = int(((yhat == 0) & (y == 1)).sum())
    d = lambda a, b: a / b if b else None
    prec, rec = d(tp, tp + fp), d(tp, tp + fn)
    return {"confusion": {"tp": tp, "fp": fp, "tn": tn, "fn": fn}, "accuracy": d(tp + tn, len(y)), "precision": prec, "recall": rec,
            "f1": d(2 * prec * rec, prec + rec) if prec is not None and rec is not None and prec + rec > 0 else 0.0,
            "specificity": d(tn, tn + fp), "fpr": d(fp, fp + tn), "fnr": d(fn, fn + tp), "warnings": tp + fp}


def _prob(y, p, base) -> dict:
    p = np.clip(p, 1e-6, 1 - 1e-6)
    b = brier_score_loss(y, p)
    bc = brier_score_loss(y, np.full(len(y), base))
    out = {"prevalence": float(y.mean()), "pr_auc": float(average_precision_score(y, p)) if y.any() else None,
           "roc_auc": float(roc_auc_score(y, p)) if 0 < y.mean() < 1 else None, "brier": float(b), "brier_reference": float(bc),
           "brier_skill": float(1 - b / bc) if bc > 0 else None, "log_loss": float(log_loss(y, p, labels=[0, 1])), "ece": _ece(y, p)}
    out["pr_lift"] = out["pr_auc"] / out["prevalence"] if out["pr_auc"] and out["prevalence"] else None
    return out


def _ece(y, p, bins=10):
    e = np.linspace(0, 1, bins + 1)
    idx = np.clip(np.digitize(p, e) - 1, 0, bins - 1)
    return float(sum(abs(p[idx == k].mean() - y[idx == k].mean()) * (idx == k).mean() for k in range(bins) if (idx == k).any()))


def _calib_curve(y, p, bins=10):
    e = np.linspace(0, 1, bins + 1)
    idx = np.clip(np.digitize(p, e) - 1, 0, bins - 1)
    out = []
    for k in range(bins):
        m = idx == k
        if m.sum():
            n = int(m.sum()); o = float(y[m].mean())
            se = np.sqrt(max(o * (1 - o), 1e-9) / n)
            out.append({"bin": f"{e[k]:.1f}–{e[k + 1]:.1f}", "predicted": float(p[m].mean()), "observed": o, "n": n,
                        "lo": max(0.0, o - 1.96 * se), "hi": min(1.0, o + 1.96 * se)})
    return out


def _hist(y, p, bins=20):
    e = np.linspace(0, 1, bins + 1)
    h0, _ = np.histogram(p[y == 0], e); h1, _ = np.histogram(p[y == 1], e)
    return [{"bin": f"{e[k]:.2f}", "negatives": int(h0[k]), "positives": int(h1[k])} for k in range(bins)]


def _thin(x, y, n=150):
    if len(x) <= n:
        return x, y
    i = np.unique(np.linspace(0, len(x) - 1, n).astype(int))
    return x[i], y[i]


def _curves(y, p):
    if not (0 < y.mean() < 1):
        return None
    f, t, _ = roc_curve(y, p); pr, rc, _ = precision_recall_curve(y, p)
    f, t = _thin(f, t); rc, pr = _thin(rc[::-1], pr[::-1])
    return {"roc": [{"fpr": float(a), "tpr": float(b)} for a, b in zip(f, t)], "pr": [{"recall": float(a), "precision": float(b)} for a, b in zip(rc, pr)]}


def _block_boot(y, p, yhat, base, n_boot=300, block=288, seed=SEED):
    rng = np.random.default_rng(seed)
    n = len(y); nb = int(np.ceil(n / block))
    keys = {"pr_auc": [], "roc_auc": [], "brier_skill": [], "f1": [], "precision": [], "recall": []}
    for _ in range(n_boot):
        st = rng.integers(0, max(1, n - block), nb)
        idx = (st[:, None] + np.arange(block)[None, :]).ravel()[:n]
        yy, pp, hh = y[idx], p[idx], yhat[idx]
        if not (0 < yy.mean() < 1):
            continue
        keys["pr_auc"].append(average_precision_score(yy, pp)); keys["roc_auc"].append(roc_auc_score(yy, pp))
        b = brier_score_loss(yy, pp); bc = brier_score_loss(yy, np.full(len(yy), base)); keys["brier_skill"].append(1 - b / bc)
        c = _cls(yy, hh); keys["f1"].append(c["f1"]); keys["precision"].append(c["precision"] or 0.0); keys["recall"].append(c["recall"] or 0.0)
    return {k: {"lo": float(np.percentile(v, 2.5)), "hi": float(np.percentile(v, 97.5)), "n": len(v)} for k, v in keys.items() if v}


def _best_threshold(y, p):
    pr, rc, th = precision_recall_curve(y, p)
    f1 = np.where(pr[:-1] + rc[:-1] > 0, 2 * pr[:-1] * rc[:-1] / np.maximum(pr[:-1] + rc[:-1], 1e-12), 0)
    k = int(np.argmax(f1)) if len(f1) else 0
    return float(th[k]) if len(th) else 0.5, float(f1[k]) if len(f1) else 0.0


# ------------------------------------------------------------------------------------------------ models
class _Majority:
    def fit(self, X, y): self.p = float(y.mean()); return self
    def proba(self, X, ctx): return np.full(len(X), self.p)


class _HistRate:
    def fit(self, X, y): return self
    def proba(self, X, ctx): return np.nan_to_num(ctx["hist_rate"], nan=ctx["base"])


class _Threshold:
    """Score = alert records in the last 15 min. Probability = empirical training rate per (capped) count level."""
    def fit(self, X, y):
        c = self._c(X)
        self.levels = {int(k): float(y[c == k].mean()) for k in np.unique(c)}
        self.base = float(y.mean()); return self
    def _c(self, X): return np.minimum(np.round(np.expm1(X["alerts_15m"].to_numpy())), 20).astype(int)
    def proba(self, X, ctx): return np.array([self.levels.get(int(k), self.base) for k in self._c(X)])


class _Sk:
    def __init__(self, est, scale): self.est, self.scale = est, scale
    def fit(self, X, y):
        self.med = X.median(); Z = X.fillna(self.med)
        if self.scale:
            self.mu, self.sd = Z.mean(), Z.std().replace(0, 1); Z = (Z - self.mu) / self.sd
        self.est.fit(Z.to_numpy(), y); return self
    def proba(self, X, ctx):
        Z = X.fillna(self.med)
        if self.scale:
            Z = (Z - self.mu) / self.sd
        return self.est.predict_proba(Z.to_numpy())[:, 1]


GRIDS = {
    "majority": [{}], "hist_rate": [{}], "threshold": [{}],
    "logreg": [{"C": c} for c in (0.01, 0.1, 1.0)],
    "rf": [{"max_depth": d} for d in (8, 16)],
    "gb": [{"max_iter": m} for m in (100, 300)],
}


def _make(name, hp):
    if name == "majority": return _Majority()
    if name == "hist_rate": return _HistRate()
    if name == "threshold": return _Threshold()
    if name == "logreg": return _Sk(LogisticRegression(C=hp["C"], max_iter=2000), True)
    if name == "rf": return _Sk(RandomForestClassifier(n_estimators=300, max_depth=hp["max_depth"], min_samples_leaf=20, n_jobs=-1, random_state=SEED), False)
    if name == "gb": return _Sk(HistGradientBoostingClassifier(learning_rate=0.05, max_iter=hp["max_iter"], max_leaf_nodes=31, min_samples_leaf=40,
                                                              l2_regularization=1.0, early_stopping=False, random_state=SEED), False)
    raise KeyError(name)


def _calibrate(pv, yv):
    """Choose none / Platt / isotonic on validation: fit on the first half, compare Brier on the second half."""
    h = len(pv) // 2
    a, b = slice(0, h), slice(h, None)
    res = {"none": brier_score_loss(yv[b], pv[b])}
    lr = LogisticRegression(C=1e6).fit(_logit(pv[a])[:, None], yv[a]); res["platt"] = brier_score_loss(yv[b], lr.predict_proba(_logit(pv[b])[:, None])[:, 1])
    iso_ = IsotonicRegression(out_of_bounds="clip", y_min=1e-4, y_max=1 - 1e-4).fit(pv[a], yv[a]); res["isotonic"] = brier_score_loss(yv[b], iso_.predict(pv[b]))
    best = min(res, key=res.get)
    if best != "none" and res[best] > res["none"] * 0.99:          # require >= 1 % improvement
        best = "none"
    if best == "platt":
        f = LogisticRegression(C=1e6).fit(_logit(pv)[:, None], yv); fn = lambda p: f.predict_proba(_logit(p)[:, None])[:, 1]
    elif best == "isotonic":
        f = IsotonicRegression(out_of_bounds="clip", y_min=1e-4, y_max=1 - 1e-4).fit(pv, yv); fn = f.predict
    else:
        fn = lambda p: p
    return best, {k: float(v) for k, v in res.items()}, fn


def _logit(p):
    p = np.clip(p, 1e-5, 1 - 1e-5)
    return np.log(p / (1 - p))


# ------------------------------------------------------------------------------------------------ one horizon
def evaluate_horizon(df, X, a, H_min: int, detail: bool) -> dict:
    from .engine import predict as P
    H = H_min // BUCKET_MIN
    cnt = P._forward(a, H)
    valid = ~np.isnan(cnt)
    n_valid = int(valid.sum())
    y_all = (np.nan_to_num(cnt) > 0).astype(int)
    tr, va, te = _splits(n_valid, H)
    base = float(y_all[tr].mean())
    ctx_all = {"hist_rate": _hist_rate(np.where(valid, y_all, np.nan), H), "base": base}
    sl = lambda idx: {"hist_rate": ctx_all["hist_rate"][idx], "base": base}
    res, fitted = {}, {}
    for name, grid in GRIDS.items():
        best = None
        for hp in grid:
            m = _make(name, hp).fit(X.iloc[tr], y_all[tr])
            pv = m.proba(X.iloc[va], sl(va))
            ap = average_precision_score(y_all[va], pv)
            br = brier_score_loss(y_all[va], np.clip(pv, 0, 1))
            if best is None or (ap, -br) > (best[0], -best[1]):
                best = (ap, br, hp, m, pv)
        ap, br, hp, m, pv = best
        cal_name, cal_scores, cal = _calibrate(pv, y_all[va]) if name not in ("majority",) else ("none", {}, lambda p: p)
        pvc = cal(pv)
        if name == "majority":
            thr, f1v = 1.01, 0.0                                     # never warns
        elif name == "threshold":
            c = m._c(X.iloc[va]); cands = sorted(set(c.tolist()) - {0}) or [1]
            sc = [(_cls(y_all[va], (c >= k).astype(int))["f1"], k) for k in cands]
            f1v, k = max(sc); thr = float(k)
        else:
            thr, f1v = _best_threshold(y_all[va], pvc)
        pt = np.clip(cal(m.proba(X.iloc[te], sl(te))), 0, 1)
        yt = y_all[te]
        yhat = ((m._c(X.iloc[te]) >= thr) if name == "threshold" else (pt >= thr)).astype(int)
        r = {"label": MODEL_LABEL[name], "description": MODEL_DESC[name], "hyperparameters": hp, "calibration": cal_name, "calibration_val_brier": cal_scores,
             "threshold": thr, "threshold_rule": "alert count in last 15 min ≥ k" if name == "threshold" else "probability ≥ threshold (max F1 on validation)",
             "validation": {**_prob(y_all[va], np.clip(pvc, 0, 1), base), **_cls(y_all[va], ((m._c(X.iloc[va]) >= thr) if name == "threshold" else (pvc >= thr)).astype(int))},
             "test": {**_prob(yt, pt, base), **_cls(yt, yhat)}}
        if name == "majority":
            r["test"]["roc_auc"] = r["validation"]["roc_auc"] = 0.5
        res[name] = r
        fitted[name] = (m, cal, thr, pt, yhat)
    sel = max((k for k in res if k != "majority"), key=lambda k: (res[k]["validation"]["pr_auc"] or 0, -(res[k]["validation"]["brier"])))
    out = {"horizon_min": H_min, "embargo_buckets": H, "rows": {"train": len(tr), "validation": len(va), "test": len(te)},
           "periods": {k: [iso(int(df.start_us.iat[v[0]])), iso(int(df.start_us.iat[v[-1]] + BUCKET_MIN * 60_000_000))] for k, v in (("train", tr), ("validation", va), ("test", te))},
           "prevalence": {"train": base, "validation": float(y_all[va].mean()), "test": float(y_all[te].mean())},
           "models": res, "selected": sel, "selection_rule": "highest validation PR-AUC (tie-break: lower validation Brier); majority baseline excluded"}
    if not detail:
        return out
    m, cal, thr, pt, yhat = fitted[sel]
    yt = y_all[te]
    out["curves"] = {k: _curves(yt, fitted[k][3]) for k in res if k != "majority"}
    out["calibration_curve"] = {k: _calib_curve(yt, fitted[k][3]) for k in res if k != "majority"}
    out["probability_histogram"] = _hist(yt, pt)
    out["bootstrap_ci"] = _block_boot(yt, pt, yhat, base)
    step = np.arange(0, len(te), H)
    out["non_overlapping"] = {"rows": len(step), **_prob(yt[step], pt[step], base), **_cls(yt[step], yhat[step])}
    out["feature_importance"] = _importance(m, X.columns)
    Xt, one = X.iloc[te], []
    for i in range(50):
        r = Xt.iloc[[i * 37 % len(Xt)]]
        t1 = time.perf_counter(); m.proba(r, sl(te[:1])); one.append((time.perf_counter() - t1) * 1000)
    t1 = time.perf_counter(); m.proba(Xt, sl(te)); bt = time.perf_counter() - t1
    out["inference_latency"] = {"model": MODEL_LABEL[sel], "single_median_ms": round(float(np.median(one)), 2), "single_p95_ms": round(float(np.percentile(one, 95)), 2),
                                "batch_rows": len(te), "batch_seconds": round(bt, 3), "batch_rows_per_second": round(len(te) / bt)}
    out["_ctx"] = {"te": te, "pt": pt, "yhat": yhat, "yt": yt, "cnt": cnt, "thr": thr, "model": m, "label": MODEL_LABEL[sel], "cal_name": res[sel]["calibration"],
                   "X_test": X.iloc[te], "t_issue": df.start_us.to_numpy("int64")[te] + BUCKET_MIN * 60_000_000,
                   "test_pr_auc": res[sel]["test"]["pr_auc"], "prevalence": float(y_all[te].mean())}
    return out


def _importance(m, cols):
    est = getattr(m, "est", None)
    if est is None:
        return None
    if hasattr(est, "feature_importances_"):
        v = est.feature_importances_
        kind = "impurity importance (training)"
    elif hasattr(est, "coef_"):
        v = np.abs(est.coef_[0]); kind = "|standardised coefficient|"
    else:
        return None
    o = np.argsort(-v)[:15]
    return {"kind": kind, "features": [{"feature": cols[i], "value": float(v[i])} for i in o]}


# ------------------------------------------------------------------------------------------------ count forecasting
def forecast_counts(df, X, a, H_min: int) -> dict:
    from .engine import predict as P
    H = H_min // BUCKET_MIN
    cnt = P._forward(a, H)
    n_valid = int((~np.isnan(cnt)).sum())
    tr, va, te = _splits(n_valid, H)
    med = X.iloc[tr].median()
    Z = X.fillna(med)
    mu, sd = Z.iloc[tr].mean(), Z.iloc[tr].std().replace(0, 1)
    Zs = (Z - mu) / sd
    persist = np.expm1(X["alerts_15m"].to_numpy()) * (H / 3)
    cands = {
        "train_mean": ("Training mean", lambda idx: np.full(len(idx), cnt[tr].mean())),
        "persistence": ("Persistence (last 15 min rate × H)", lambda idx: persist[idx]),
    }
    ridge = Ridge(alpha=1.0).fit(Zs.iloc[tr], np.log1p(cnt[tr]))
    cands["ridge_log"] = ("Ridge regression on log(1+count)", lambda idx: np.expm1(ridge.predict(Zs.iloc[idx])).clip(0))
    gbr = HistGradientBoostingRegressor(loss="poisson", learning_rate=0.05, max_iter=300, early_stopping=False, random_state=SEED).fit(Z.iloc[tr], cnt[tr])
    cands["gb_poisson"] = ("Gradient boosting (Poisson loss)", lambda idx: gbr.predict(Z.iloc[idx]).clip(0))

    def m(y, f):
        e = f - y
        nz = y > 0
        return {"mae": float(np.abs(e).mean()), "rmse": float(np.sqrt((e ** 2).mean())), "mae_log1p": float(np.abs(np.log1p(f) - np.log1p(y)).mean()),
                "mae_nonzero": float(np.abs(e[nz]).mean()) if nz.any() else None,
                "mape_nonzero": float((np.abs(e[nz]) / y[nz]).mean()) if nz.any() else None}
    rows = {k: {"label": lab, "validation": m(cnt[va], f(va)), "test": m(cnt[te], f(te))} for k, (lab, f) in cands.items()}
    sel = min(rows, key=lambda k: rows[k]["validation"]["mae_log1p"])
    f = cands[sel][1]
    rv = np.log1p(cnt[va]) - np.log1p(f(va))
    cover = {}
    for lev in (0.8, 0.95):
        lo, hi = np.quantile(rv, [(1 - lev) / 2, 1 - (1 - lev) / 2])
        ft = np.log1p(f(te))
        inside = (np.log1p(cnt[te]) >= ft + lo) & (np.log1p(cnt[te]) <= ft + hi)
        cover[f"{int(lev * 100)}"] = {"nominal": lev, "empirical_test": float(inside.mean()),
                                      "median_width_records": float(np.median(np.expm1(ft + hi) - np.expm1(ft + lo).clip(0)))}
    zero = float((cnt[te] == 0).mean())
    return {"horizon_min": H_min, "target": f"number of alert records in (t, t+{H_min} min]", "models": rows, "selected": sel,
            "selection_rule": "lowest validation MAE on log(1+count) (counts are extremely heavy-tailed)",
            "interval": {"method": "split-conformal: empirical quantiles of validation residuals on log(1+count)", "coverage": cover},
            "test_zero_share": zero,
            "mape_note": f"MAPE over all windows is undefined: {zero:.1%} of test targets are 0 (division by zero). MAPE is reported only on windows with ≥1 alert, labelled mape_nonzero."}


# ------------------------------------------------------------------------------------------------ early warning
def early_warning(store, df, ctx, H_min: int, lookback_min: int = 60, quiet_min: int = 60, gap_min: int = 30) -> dict:
    te, pt, yhat, cnt = ctx["te"], ctx["pt"], ctx["yhat"], ctx["cnt"]
    a = df.alerts.to_numpy("float64")
    B = BUCKET_MIN
    W, Q, G = lookback_min // B, quiet_min // B, gap_min // B
    t0, t1 = te[0], te[-1]
    warn = np.zeros(len(a), bool); warn[te] = yhat.astype(bool)
    prob = np.full(len(a), np.nan); prob[te] = pt
    act = np.where(a > 0)[0]
    act = act[(act > t0 + W) & (act <= t1)]
    eps = []
    for b in act:
        if eps and b - eps[-1]["last"] <= G:
            eps[-1]["last"] = b; continue
        eps.append({"start": b, "last": b})
    bu = B * 60_000_000
    rows = []
    for e in eps:
        s = e["start"]
        fresh = a[max(0, s - Q):s].sum() == 0
        first_alert = store.query(f"select min(ts_us) t, count(*) n from read_parquet('{store.records_path}') where is_alert and ts_us >= ? and ts_us < ?",
                                  [int(df.start_us.iat[s]), int(df.start_us.iat[s] + bu)]).iloc[0]
        win = np.arange(s - W, s)
        Hb = H_min // B
        valid = np.arange(s - Hb, s)            # issue times whose (t, t+H] target window contains the episode's first alert
        w = valid[warn[valid]]
        r = {"episode_start": iso(int(first_alert.t)), "alerts_in_episode": int(a[s:e["last"] + 1].sum()),
             "duration_min": int((e["last"] - s + 1) * B), "fresh": bool(fresh), "warned": bool(len(w)),
             "max_probability_before": float(np.nanmax(prob[valid])) if np.isfinite(prob[valid]).any() else None}
        if len(w):
            i0 = int(w[-1])
            while i0 - 1 >= s - W and warn[i0 - 1]:      # walk back along the continuous warning run (max lookback)
                i0 -= 1
            issue = int(df.start_us.iat[i0] + bu)
            r.update({"first_warning": iso(issue), "lead_min": round((int(first_alert.t) - issue) / 60_000_000, 1),
                      "persistence": float(warn[valid].mean())})
        rows.append(r)
    # false warnings: warning runs that start in a quiet bucket and are not followed by any alert within the run + H
    H = H_min // B
    runs, i = [], t0
    while i <= t1:
        if warn[i]:
            j = i
            while j + 1 <= t1 and warn[j + 1]:
                j += 1
            runs.append((i, j)); i = j + 1
        else:
            i += 1
    quiet_runs = [(i, j) for i, j in runs if a[i] == 0]
    false = [(i, j) for i, j in quiet_runs if a[i + 1: min(len(a), j + 1 + H)].sum() == 0]
    days = (t1 - t0 + 1) * B / 1440
    fr = [r for r in rows if r["fresh"]]
    leads = [r["lead_min"] for r in fr if r["warned"]]
    return {
        "definitions": {
            "episode": f"maximal run of 5-min buckets with ≥1 alert record, merging gaps ≤ {gap_min} min (alert activity, not an outage)",
            "fresh_episode": f"no alert records in the {quiet_min} min before the episode starts — the only case where a warning can be early",
            "warning": "the selected model's prediction (issued every 5 min) is at or above its validation-tuned threshold",
            "warned": f"at least one warning issued in the {H_min} min before the episode's first alert, i.e. a prediction whose (t, t+{H_min} min] target window contains that alert",
            "first_warning": f"start of the continuous warning run that reaches into that final {H_min}-min window (looking back at most {lookback_min} min)",
            "lead_time": "first alert record time − first warning issue time (the subsequent alert time is the episode's first alert record)",
            "missed": f"fresh episode with no warning in the {H_min} min before its first alert",
            "false_warning": f"a warning run that starts in a quiet bucket and is followed by no alert record within the run + {H_min} min",
            "persistence": f"share of the {H_min // B} issue times in the final {H_min} min before the episode that were warned",
        },
        "test_days": round(days, 1), "episodes": len(rows), "fresh_episodes": len(fr),
        "fresh_warned": len(leads), "fresh_missed": len(fr) - len(leads),
        "detection_rate_fresh": len(leads) / len(fr) if fr else None,
        "lead_min": {"median": float(np.median(leads)) if leads else None, "p25": float(np.percentile(leads, 25)) if leads else None,
                     "p75": float(np.percentile(leads, 75)) if leads else None},
        "mean_persistence": float(np.mean([r["persistence"] for r in fr if r["warned"]])) if leads else None,
        "warning_runs": len(runs), "warning_runs_starting_quiet": len(quiet_runs), "false_warnings": len(false),
        "false_warnings_per_day": len(false) / days if days else None,
        "episodes_table": rows[:300],
    }


# ------------------------------------------------------------------------------------------------ examples
def examples(store, df, X, ctx, H_min: int, k: int = 5) -> dict:
    te, pt, yhat, yt, cnt = ctx["te"], ctx["pt"], ctx["yhat"], ctx["yt"], ctx["cnt"]
    bu = BUCKET_MIN * 60_000_000
    a = df.alerts.to_numpy("float64")

    def ex(j, kind):
        i = te[j]
        t = int(df.start_us.iat[i] + bu)
        fwd = store.evidence(t, t + H_min * 60_000_000, alerts_only=True, limit=5) if cnt[i] > 0 else []
        back = store.evidence(t - 60 * 60_000_000, t, alerts_only=False, limit=5)
        return {"kind": kind, "issued_at": iso(t), "probability": float(pt[j]), "warned": bool(yhat[j]), "observed_alerts_next_h": int(cnt[i]),
                "alerts_last_15m": int(a[max(0, i - 2):i + 1].sum()), "alerts_last_1h": int(a[max(0, i - 11):i + 1].sum()),
                "minutes_since_alert": float(df.minutes_since_alert.iat[i]),
                "records_in_target_window": fwd, "records_before_issue": back}
    tp = np.where((yhat == 1) & (yt == 1))[0]; fp = np.where((yhat == 1) & (yt == 0))[0]; fn = np.where((yhat == 0) & (yt == 1))[0]
    # pick diverse examples: spread over the test period, highest probability first for TP/FP, lowest for FN
    pick = lambda idx, key: [int(x) for x in sorted(idx, key=key)[:: max(1, len(idx) // (k * 4))][:k]] if len(idx) else []
    return {"true_positive": [ex(j, "TP") for j in pick(tp, lambda j: -pt[j])],
            "false_positive": [ex(j, "FP") for j in pick(fp, lambda j: -pt[j])],
            "false_negative": [ex(j, "FN") for j in pick(fn, lambda j: pt[j])],
            "note": "Examples are spread over the test period (every n-th case after sorting by probability), not hand-picked."}


# ------------------------------------------------------------------------------------------------ operational
def operational(store) -> dict:
    import psutil
    from .config import DATA_DIR
    from .engine import anomaly as A
    from .engine import predict as P
    from .engine import rca
    from .ingest.parser import mask_message, parse_line
    from .templates.drain3_miner import Drain3Miner
    proc = psutil.Process()
    m = store.manifest
    raw = next((p for p in (DATA_DIR / "raw" / "BGL.log", DATA_DIR / "BGL.log") if p.exists()), None)
    out = {"measured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "machine": {"cpu_count": os.cpu_count(),
           "total_memory_gib": round(psutil.virtual_memory().total / 2 ** 30, 1)}}
    out["recorded_full_run"] = {"ingest_seconds": m.get("ingest_seconds"), "lines": m["counts"]["lines"],
                                "ingest_records_per_second": round(m["counts"]["lines"] / m["ingest_seconds"]) if m.get("ingest_seconds") else None,
                                "ingest_mb_per_second": round(m["file_size_bytes"] / 2 ** 20 / m["ingest_seconds"], 1) if m.get("ingest_seconds") else None,
                                "analytics_seconds": store.summary.get("analytics_seconds"),
                                "note": "Full pipeline run (parallel parse + SHA-256 + Parquet write), recorded in the manifest at ingestion time."}
    if raw:
        import hashlib
        N = 200_000
        with open(raw, "rb") as f:
            t = time.perf_counter(); blob = f.read(256 * 2 ** 20); h = hashlib.sha256(blob).hexdigest(); dt = time.perf_counter() - t
        out["ingestion_read_hash"] = {"bytes": len(blob), "seconds": round(dt, 3), "mb_per_second": round(len(blob) / 2 ** 20 / dt, 1)}
        del blob
        # random sample over the WHOLE file: the first lines of BGL.log repeat one message and would flatter the benchmark
        txt = store.query(f"select raw from read_parquet('{store.records_path}') using sample reservoir({N} rows) repeatable (7)").raw.tolist()
        t = time.perf_counter(); parsed = [parse_line(s, i + 1) for i, s in enumerate(txt)]; dt = time.perf_counter() - t
        out["parsing"] = {"lines": N, "seconds": round(dt, 2), "records_per_second": round(N / dt), "mode": "single process, parse_line(), random sample of the whole file"}
        t = time.perf_counter(); msgs = [mask_message(p.get("message")) for p in parsed]; dmask = time.perf_counter() - t
        dm = Drain3Miner(depth=4, sim_th=0.4, max_children=100)
        t = time.perf_counter()
        for s in msgs:
            dm.add(s)
        dt = time.perf_counter() - t
        nd = len(dm._cache)
        out["template_mining"] = {"lines": len(msgs), "masking_seconds": round(dmask, 2), "masking_records_per_second": round(len(msgs) / dmask),
                                  "drain3_seconds": round(dt, 2), "distinct_masked_messages": nd, "drain3_calls_per_second": round(nd / dt) if dt else None,
                                  "records_per_second": round(len(msgs) / (dmask + dt)),
                                  "mode": "masking + Drain3 from an empty tree on the same random sample. As in the pipeline, each distinct masked message "
                                          "is sent to Drain3 once; repeats reuse its cluster (cache hit)."}
    else:
        out["parsing"] = out["ingestion_read_hash"] = None
        out["parsing_note"] = "BGL.log not found on disk; only the recorded full-run throughput is available."
    t_end = int(store.summary["t_end_us"])

    def timed(fn, n):
        ts = []
        for _ in range(n):
            t = time.perf_counter(); fn(); ts.append((time.perf_counter() - t) * 1000)
        return {"median_ms": round(float(np.median(ts)), 1), "p95_ms": round(float(np.percentile(ts, 95)), 1), "runs": n}
    out["detection_latency"] = {**timed(lambda: A.run(store, 5, "ewma", "severe", start_us=t_end - 86_400_000_000, end_us=t_end), 5),
                                "what": "EWMA detector over the last 24 h of 5-min features (fitted detector cached)"}
    out["engine_prediction_latency"] = {**timed(lambda: P.predict(store, t_end, 60), 10), "what": "one 60-min prediction incl. evidence lookup"}
    inc = store.incidents[store.incidents.major].index[-1]
    t = time.perf_counter(); rca.analyze(store, inc, 60); P.predict(store, int(store.incidents.loc[inc].start_us), 60)
    A.run(store, 5, "ewma", "severe", start_us=int(store.incidents.loc[inc].start_us) - 86_400_000_000, end_us=int(store.incidents.loc[inc].end_us))
    out["end_to_end_incident_analysis"] = {"seconds": round(time.perf_counter() - t, 2), "incident": inc,
                                           "what": "RCA (uncached) + 60-min prediction + anomaly detection around one major incident"}
    runs = sorted((DATA_DIR / "workflow" / "runs").glob("WF-*.json")) if (DATA_DIR / "workflow" / "runs").exists() else []
    durs = []
    for p in runs[-20:]:
        w = json.loads(p.read_text(encoding="utf-8"))
        if w.get("created_at") and w.get("completed_at"):
            durs.append((datetime.fromisoformat(w["completed_at"]) - datetime.fromisoformat(w["created_at"])).total_seconds())
    out["agent_workflow"] = {"runs": len(durs), "median_seconds": round(float(np.median(durs)), 2) if durs else None,
                             "what": "multi-agent workflow (Part 9), from recorded runs"}
    mi = proc.memory_info()
    out["memory"] = {"rss_mib": round(mi.rss / 2 ** 20), "peak_mib": round(getattr(mi, "peak_wset", mi.rss) / 2 ** 20),
                     "what": "resident memory of the analysis process (records stay on disk in Parquet; DuckDB reads them on demand)"}
    return out


# ------------------------------------------------------------------------------------------------ run
def run(store, progress=None) -> dict:
    pr = progress or (lambda f, m: None)
    t0 = time.time()
    df, X, a = _design()
    pr(0.05, "design matrix built")
    main = evaluate_horizon(df, X, a, PRIMARY_H, True)
    pr(0.45, f"{PRIMARY_H}-min classification evaluated")
    ctx = main.pop("_ctx")
    import joblib
    from .config import MODEL_DIR
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    joblib.dump({"est": getattr(ctx["model"], "est", None), "med": getattr(ctx["model"], "med", None), "label": ctx["label"], "horizon": PRIMARY_H, "X_test": ctx["X_test"], "t_issue": ctx["t_issue"],
                 "p_test": ctx["pt"], "y_test": ctx["yt"], "calibration": ctx["cal_name"], "threshold": ctx["thr"],
                 "test_pr_auc": ctx["test_pr_auc"], "prevalence": ctx["prevalence"], "version": VERSION}, MODEL_DIR / "eval_selected.joblib")
    ew = early_warning(store, df, ctx, PRIMARY_H)
    ex = examples(store, df, X, ctx, PRIMARY_H)
    pr(0.6, "early-warning analysis and examples done")
    others = []
    for h in HORIZONS:
        if h != PRIMARY_H:
            o = evaluate_horizon(df, X, a, h, False)
            others.append({"horizon_min": h, "selected": o["selected"], "prevalence_test": o["prevalence"]["test"],
                           "models": {k: {"label": v["label"], "val_pr_auc": v["validation"]["pr_auc"], **{f"test_{m}": v["test"][m] for m in ("pr_auc", "roc_auc", "brier_skill", "f1", "precision", "recall")}}
                                      for k, v in o["models"].items()}})
    pr(0.8, "other horizons evaluated")
    fc = forecast_counts(df, X, a, PRIMARY_H)
    rep = {"version": VERSION, "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "data_origin": "REAL",
           "dataset_sha256": store.manifest["sha256"],
           "protocol": {"grid": "5-min buckets", "issue_time": "end of each bucket; features use only records up to that time",
                        "target": f"y = 1 if at least one BGL alert record occurs in (t, t+{PRIMARY_H} min]", "split": {"train": SPLIT[0], "validation": SPLIT[1], "test": SPLIT[2]},
                        "split_note": "The suggested 70/15/15 configuration was kept. (The Part 4 engine uses 40/10/50; this Part 13 evaluation is independent and re-fits every model.)",
                        "embargo": f"{PRIMARY_H // BUCKET_MIN} buckets removed at each split boundary (= horizon) so label windows never cross a boundary",
                        "preprocessing": "median imputation + standardisation fitted on training rows only",
                        "tuning": "hyper-parameters, model selection, calibration choice and decision threshold use validation rows only",
                        "test_use": "test rows are scored once, after all choices were fixed",
                        "overlap": "adjacent targets overlap; CIs use a 1-day moving-block bootstrap (300 resamples); a non-overlapping subsample is also reported",
                        "labels": "BGL alert labels define the target; they are never used as features beyond past alert counts, which are known at issue time",
                        "known_limitation": "Drain3 template IDs were mined once over the whole file, so 'new template' features know template identities in advance (counts themselves are causal)."},
           "features": list(X.columns), "classification": main, "other_horizons": others, "early_warning": ew, "examples": ex, "count_forecast": fc,
           "runtime_seconds": round(time.time() - t0, 1)}
    EVAL_PATH.write_text(json.dumps(rep, default=_js), encoding="utf-8")
    pr(0.9, "measuring operational metrics")
    ops = operational(store)
    OPS_PATH.write_text(json.dumps(ops, default=_js), encoding="utf-8")
    pr(1.0, f"evaluation complete in {rep['runtime_seconds']} s")
    return rep


def _js(o):
    if isinstance(o, (np.integer,)): return int(o)
    if isinstance(o, (np.floating,)): return None if np.isnan(o) else float(o)
    if isinstance(o, np.ndarray): return o.tolist()
    if isinstance(o, (np.bool_,)): return bool(o)
    return str(o)


def load() -> dict | None:
    return json.loads(EVAL_PATH.read_text(encoding="utf-8")) if EVAL_PATH.exists() else None


def load_ops() -> dict | None:
    return json.loads(OPS_PATH.read_text(encoding="utf-8")) if OPS_PATH.exists() else None


if __name__ == "__main__":
    from .store import STORE
    STORE.load()
    r = run(STORE, lambda f, m: print(f"[{f:.0%}] {m}", flush=True))
    c = r["classification"]
    print(json.dumps({k: {"val_pr_auc": v["validation"]["pr_auc"], "test_pr_auc": v["test"]["pr_auc"], "test_f1": v["test"]["f1"], "bss": v["test"]["brier_skill"]}
                      for k, v in c["models"].items()}, indent=1, default=_js))
    print("selected", c["selected"])
