"""Unsupervised behavioural anomaly detection over window template-count vectors.

Two complementary detectors, both fitted ONLY on train-period windows that
contain no alert records (i.e. on observed normal operation):

  * PCA subspace method (Xu et al., SOSP 2009): squared prediction error (SPE)
    of the residual after projecting onto the principal (normal) subspace.
    SPE decomposes exactly into per-template contributions -> explanations.
  * Isolation Forest (Liu et al., 2008).

Two views are evaluated separately:
  * FULL       – all templates.
  * PRECURSOR  – only templates that never carry an alert label. Anomalies here are
                 abnormal *non-alert* behaviour, which is what makes early warning possible.
Labels are only used for evaluation (window contains >=1 alert record).
"""
from __future__ import annotations

import numpy as np
from sklearn.decomposition import PCA
from sklearn.ensemble import IsolationForest
from sklearn.metrics import average_precision_score, f1_score, precision_score, recall_score, roc_auc_score

from ..config import CONFIG


class WindowAnomalyDetector:
    def __init__(self, cols: list[int], var_keep: float = 0.95, q: float = 0.995):
        self.cols = list(cols)
        self.var_keep = var_keep
        self.q = q

    def _prep(self, T: np.ndarray) -> np.ndarray:
        return (np.log1p(T[:, self.cols]) - self.mu) / self.sd

    def fit(self, T: np.ndarray, normal_idx: np.ndarray):
        X = np.log1p(T[normal_idx][:, self.cols])
        self.mu = X.mean(0)
        sd = X.std(0)
        self.sd = np.where(sd < 0.05, 1.0, sd)   # unseen/constant templates: unit scale, still penalised
        Z = (X - self.mu) / self.sd
        self.pca = PCA(n_components=self.var_keep, svd_solver="full", random_state=CONFIG.random_seed).fit(Z)
        spe = self._spe(Z)
        self.spe_thr = float(np.quantile(spe, self.q))
        self.iforest = IsolationForest(n_estimators=200, max_samples=4096, random_state=CONFIG.random_seed,
                                       n_jobs=-1).fit(Z)
        ifs = -self.iforest.score_samples(Z)
        self.if_thr = float(np.quantile(ifs, self.q))
        self.n_components = int(self.pca.n_components_)
        return self

    def _resid(self, Z):
        return Z - self.pca.inverse_transform(self.pca.transform(Z))

    def _spe(self, Z):
        r = self._resid(Z)
        return (r * r).sum(1)

    def score(self, T: np.ndarray) -> dict:
        Z = self._prep(T)
        spe = self._spe(Z)
        ifs = -self.iforest.score_samples(Z)
        # combined: max of threshold-normalised scores (>1 means anomalous under either detector)
        comb = np.maximum(spe / self.spe_thr, ifs / self.if_thr)
        return {"spe": spe, "iforest": ifs, "combined": comb}

    def contributions(self, t_row: np.ndarray, top: int = 8) -> list[dict]:
        Z = self._prep(t_row[None, :])
        r = self._resid(Z)[0]
        c = r * r
        tot = c.sum() or 1.0
        order = np.argsort(-c)[:top]
        raw = t_row[self.cols]
        expected = np.expm1(self.mu)
        return [{"template_id": int(self.cols[i]), "share": float(c[i] / tot), "count": float(raw[i]),
                 "expected": float(expected[i]), "direction": "above" if Z[0, i] > 0 else "below"}
                for i in order if c[i] > 0]


def evaluate_detector(y: np.ndarray, s: np.ndarray, thr: float) -> dict:
    yhat = (s >= thr).astype(int)
    return {
        "n": int(len(y)), "positives": int(y.sum()),
        "roc_auc": float(roc_auc_score(y, s)) if 0 < y.sum() < len(y) else None,
        "pr_auc": float(average_precision_score(y, s)) if y.any() else None,
        "precision": float(precision_score(y, yhat, zero_division=0)),
        "recall": float(recall_score(y, yhat, zero_division=0)),
        "f1": float(f1_score(y, yhat, zero_division=0)),
        "flagged": int(yhat.sum()), "threshold": float(thr),
    }
