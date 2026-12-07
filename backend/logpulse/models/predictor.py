"""Major-incident risk forecaster with walk-forward (expanding window) evaluation.

Task: at the end of each 5-minute window t, estimate P(a MAJOR incident starts in (t, t+H]).
A major incident spans >= 8 midplanes or >= 1000 alert records (see config).

Protocol
  * Discovery period = first half of the timeline (fit only).
  * Evaluation period = second half, split into monthly folds. For each fold:
      fit on [0, fold_start - V - H)            (purged: labels must not reach validation)
      threshold chosen on [fold_start - V, fold_start - H)   (max F1, out-of-sample)
      scored on [fold_start, fold_end)          (never seen before)
  * Systems compared under the identical protocol: GBM (primary), logistic regression,
    unsupervised precursor-anomaly score, recency-of-last-alert, non-INFO volume rule, random.
  * Ablation: GBM without any alert-derived feature (tests whether the model only
    re-uses alert history).
"""
from __future__ import annotations

import time

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.inspection import permutation_importance
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (average_precision_score, f1_score, precision_recall_curve, precision_score,
                             recall_score, roc_auc_score, roc_curve)
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from ..config import CONFIG


def make_gbm():
    return HistGradientBoostingClassifier(max_iter=200, learning_rate=0.04, max_leaf_nodes=15, min_samples_leaf=100,
                                          l2_regularization=5.0, class_weight="balanced", early_stopping=False,
                                          random_state=CONFIG.random_seed)


def make_lr():
    return make_pipeline(StandardScaler(), LogisticRegression(C=0.02, class_weight="balanced", max_iter=600))


def best_threshold(y, s) -> float:
    if y.sum() == 0:
        return float(np.quantile(s, 0.99))
    p, r, t = precision_recall_curve(y, s)
    f = 2 * p * r / np.maximum(p + r, 1e-12)
    return float(t[int(np.nanargmax(f[:-1]))])


def folds(n: int, H: int, fold_windows: int, eval_start: int, val_windows: int):
    out = []
    s0 = eval_start
    while s0 < n - H:
        e0 = min(n - H, s0 + fold_windows)
        out.append({"fit": np.arange(0, s0 - val_windows - H), "val": np.arange(s0 - val_windows, s0 - H),
                    "test": np.arange(s0, e0)})
        s0 = e0
    return out


def lead_times(score, alarm, onset_idx, H, window_minutes):
    res = []
    for o in onset_idx:
        lo = max(0, o - H)
        hit = np.where(alarm[lo:o])[0]
        res.append((o - (lo + hit[0])) * window_minutes if len(hit) else None)
    got = [r for r in res if r is not None]
    return {
        "onsets": len(res), "warned": len(got),
        "warned_fraction": len(got) / len(res) if res else None,
        "median_lead_min": float(np.median(got)) if got else None,
        "lead_hist": np.histogram(got, bins=range(0, H * window_minutes + window_minutes + 1, window_minutes))[0].tolist() if got else [],
    }


def _curves(y, s, n=60):
    p, r, _ = precision_recall_curve(y, s)
    fpr, tpr, _ = roc_curve(y, s)
    pick = lambda arr: np.unique(np.linspace(0, len(arr) - 1, min(n, len(arr))).astype(int))
    ip, ir = pick(p), pick(fpr)
    return ({"precision": p[ip].round(4).tolist(), "recall": r[ip].round(4).tolist()},
            {"fpr": fpr[ir].round(4).tolist(), "tpr": tpr[ir].round(4).tolist()})


def summarize(y, s, alarm, onset, idx, H, window_minutes) -> dict:
    yt, st, at = y[idx], s[idx], alarm[idx].astype(int)
    days = len(idx) * window_minutes / 1440
    fa = (at == 1) & (yt == 0)
    fa_runs = int(((fa[1:]) & (~fa[:-1])).sum() + fa[0]) if len(fa) else 0
    pr, roc = _curves(yt, st)
    onset_idx = idx[onset[idx] == 1]
    return {
        "n": int(len(idx)), "positives": int(yt.sum()), "prevalence": float(yt.mean()),
        "pr_auc": float(average_precision_score(yt, st)), "roc_auc": float(roc_auc_score(yt, st)),
        "pr_lift": float(average_precision_score(yt, st) / max(yt.mean(), 1e-9)),
        "precision": float(precision_score(yt, at, zero_division=0)),
        "recall": float(recall_score(yt, at, zero_division=0)),
        "f1": float(f1_score(yt, at, zero_division=0)),
        "precision_lift": float(precision_score(yt, at, zero_division=0) / max(yt.mean(), 1e-9)),
        "alarm_rate": float(at.mean()),
        "tp": int(((at == 1) & (yt == 1)).sum()), "fp": int(fa.sum()),
        "fn": int(((at == 0) & (yt == 1)).sum()), "tn": int(((at == 0) & (yt == 0)).sum()),
        "false_alarm_episodes_per_day": fa_runs / days if days else None,
        "lead": lead_times(s, alarm, onset_idx, H, window_minutes),
        "pr_curve": pr, "roc_curve": roc,
    }


class Forecaster:
    """Container for walk-forward fold models + the deployed (all-data) model."""

    def __init__(self, names):
        self.names = names
        self.fold_models = []      # list of (test_start, test_end, gbm, threshold)
        self.deployed = None
        self.deployed_threshold = 0.5
        self.baseline = None

    def model_for(self, w: int):
        for a, b, m, thr in self.fold_models:
            if a <= w < b:
                return m, thr
        return self.deployed, self.deployed_threshold

    def explain(self, x: np.ndarray, w: int | None = None, top: int = 10) -> list[dict]:
        """Occlusion attribution: drop in risk when a feature group is reset to its
        normal-operation median. 'now' and '1h' features of a template are occluded together."""
        model = self.model_for(w)[0] if w is not None else self.deployed
        groups: dict[str, list[int]] = {}
        for i, nm in enumerate(self.names):
            key = nm.split(":", 1)[1] if nm.startswith("tpl_") else nm
            groups.setdefault(key, []).append(i)
        keys = list(groups)
        M = np.repeat(x[None, :], len(keys) + 1, axis=0)
        for r, k in enumerate(keys, start=1):
            M[r, groups[k]] = self.baseline[groups[k]]
        s = model.predict_proba(M)[:, 1]
        contrib = s[0] - s[1:]
        order = np.argsort(-np.abs(contrib))[:top]
        return [{"feature": keys[i], "contribution": float(contrib[i]), "value": float(x[groups[keys[i]][-1]]),
                 "baseline": float(self.baseline[groups[keys[i]][-1]])} for i in order if abs(contrib[i]) > 1e-4]


def walk_forward(X, y, onset, names, H, window_minutes, extra_systems: dict, alert_feature_idx: list[int]):
    t0 = time.time()
    n = len(y)
    eval_start = n // 2
    month = 30 * 24 * 60 // window_minutes
    # 30-day folds and validation on the full BGL timeline; shorter datasets (e.g. a slice in tests or a custom
    # deployment with little history) get proportionally shorter windows so the fit set is never empty.
    fw = min(month, max(1, (n - eval_start) // 2))
    vw = min(month, max(2 * H + 1, eval_start // 3))
    if eval_start - vw - H < 10 * H:
        raise ValueError(f"insufficient history for walk-forward evaluation: {n} windows")
    F = folds(n, H, fw, eval_start, vw)
    eval_idx = np.arange(eval_start, F[-1]["test"][-1] + 1)
    keep = [i for i in range(X.shape[1]) if i not in set(alert_feature_idx)]

    fc = Forecaster(names)
    scores = {k: np.full(n, np.nan) for k in ("gbm", "lr", "ablation")}
    alarms = {k: np.zeros(n, bool) for k in list(scores) + list(extra_systems)}
    fold_info = []
    for f in F:
        g = make_gbm().fit(X[f["fit"]], y[f["fit"]])
        l = make_lr().fit(X[f["fit"]], y[f["fit"]])
        a = make_gbm().fit(X[f["fit"]][:, keep], y[f["fit"]])
        per = {"gbm": (g, X), "lr": (l, X), "ablation": (a, X[:, keep])}
        thr_g = None
        for k, (m, XX) in per.items():
            sv = m.predict_proba(XX[f["val"]])[:, 1]
            thr = best_threshold(y[f["val"]], sv)
            st = m.predict_proba(XX[f["test"]])[:, 1]
            scores[k][f["test"]] = st
            alarms[k][f["test"]] = st >= thr
            if k == "gbm":
                thr_g = thr
        for k, s in extra_systems.items():
            thr = best_threshold(y[f["val"]], s[f["val"]])
            alarms[k][f["test"]] = s[f["test"]] >= thr
        fc.fold_models.append((int(f["test"][0]), int(f["test"][-1]) + 1, g, thr_g))
        fold_info.append({"fit_windows": int(len(f["fit"])), "val_windows": int(len(f["val"])),
                          "test_start_w": int(f["test"][0]), "test_end_w": int(f["test"][-1]) + 1,
                          "test_positives": int(y[f["test"]].sum()), "threshold": thr_g})

    systems = {
        "LogPulse GBM (primary)": ("gbm", scores["gbm"]),
        "Logistic regression": ("lr", scores["lr"]),
        **{k: (k, v) for k, v in extra_systems.items()},
        "Ablation: GBM without alert-derived features": ("ablation", scores["ablation"]),
    }
    results = {}
    for name, (key, s) in systems.items():
        results[name] = summarize(y, s, alarms[key], onset, eval_idx, H, window_minutes)

    # Deployed model: all data except the last H windows (labels incomplete there)
    fit_all = np.arange(0, n - H)
    fc.deployed = make_gbm().fit(X[fit_all], y[fit_all])
    sv = fc.deployed.predict_proba(X[F[-1]["val"]])[:, 1]
    fc.deployed_threshold = fc.fold_models[-1][3]
    fc.baseline = np.median(X[fit_all][y[fit_all] == 0], axis=0)

    # Global importance: permutation on the last fold's test month
    last = F[-1]["test"]
    rs = np.random.default_rng(0)
    vi = last if len(last) <= 4000 else np.sort(rs.choice(last, 4000, replace=False))
    m_last = fc.fold_models[-1][2]
    pi = permutation_importance(m_last, X[vi], y[vi], scoring="roc_auc", n_repeats=2, random_state=0, n_jobs=1)
    order = np.argsort(-pi.importances_mean)[:25]
    importance = [{"feature": names[i], "importance": float(pi.importances_mean[i]),
                   "std": float(pi.importances_std[i])} for i in order]

    risk = fc.deployed.predict_proba(X)[:, 1]
    oos = ~np.isnan(scores["gbm"])
    risk[oos] = scores["gbm"][oos]
    alarm = np.zeros(n, bool)
    for a, b, _, thr in fc.fold_models:
        alarm[a:b] = risk[a:b] >= thr
    alarm[~oos] = risk[~oos] >= fc.deployed_threshold

    report = {
        "protocol": "walk-forward, expanding window, monthly folds, purged, thresholds from preceding out-of-sample month",
        "eval_start_window": int(eval_start), "eval_windows": int(len(eval_idx)),
        "folds": fold_info, "n_features": int(X.shape[1]), "n_features_ablation": len(keep),
        "seconds": round(time.time() - t0, 1),
        "systems": results, "importance": importance,
    }
    return fc, risk, oos, alarm, report
