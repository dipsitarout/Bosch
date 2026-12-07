"""Predictive engine — alert probability and expected alert count at 5 / 15 / 30 / 60-minute horizons.

TARGET DEFINITION
  Predictions are issued at the END of each 5-minute bucket i (issue time t = bucket end).
  For horizon h (H = h / 5 buckets):
      count_h(t)  = number of BGL alert records (label ≠ '-') with timestamp in (t, t + h]
      any_h(t)    = 1 if count_h(t) ≥ 1
      category_c  = 1 if ≥ 1 alert record of category c in (t, t + h]
  An alert record is a log line tagged by BGL's experts as an alert. It is NOT an outage or a confirmed failure.

FEATURES (all computed from records with timestamp ≤ t — see engine/features.py)
  trailing alert / severe / event sums, distinct nodes and templates, new templates, template entropy,
  minutes since last alert, length of the current empty-bucket run, hour of day (sin/cos).

CHRONOLOGICAL SPLITS AND LEAKAGE CONTROL
  fit = first 40 % of buckets · validation = 40–50 % · test = 50–100 % (never used for fitting or selection).
  Rows whose target window (t, t + h] crosses into the next split are PURGED.
  Validation is split in two halves: calibrators fitted on the first half, model selected on the second half
  (Brier score), then the selected model's calibrator is refitted on the whole validation period.

MODELS (each produces an expected count μ; probability = calibrated P(N ≥ 1))
  ewma      : EWMA (α = 0.3) of the per-bucket alert count × H; P = 1 − e^(−μ)
  ar        : direct autoregression — OLS of log1p(count_h) on 12 lags of log1p(alerts) and 6 h / 24 h sums
  poisson   : Poisson GLM (log link) on standardised features
  negbin    : Negative-binomial (NB2) GLM; dispersion α estimated by moments from the Poisson fit
  Count intervals (80 % / 95 %): split-conformal quantiles of log1p residuals on the validation period.
"""
from __future__ import annotations

import json
import math
from functools import lru_cache

import duckdb
import joblib
import numpy as np
import pandas as pd
import statsmodels.api as sm
from scipy.stats import beta as beta_dist
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression, PoissonRegressor
from sklearn.metrics import average_precision_score, brier_score_loss, log_loss, roc_auc_score

from ..config import MODEL_DIR, REPORT_DIR
from ..store import iso
from . import ENGINE_VERSION, HORIZONS
from . import features as F

BUCKET_MIN = 5
FIT_END, VAL_END = 0.40, 0.50
N_CATEGORIES = 8
MODELS = ["ewma", "ar", "poisson", "negbin"]
MODEL_LABEL = {"ewma": "EWMA rate", "ar": "Autoregressive (direct, OLS)", "poisson": "Poisson GLM", "negbin": "Negative-binomial GLM"}
RISK_BANDS = [(0.2, "LOW"), (0.5, "MEDIUM"), (0.8, "HIGH"), (1.01, "CRITICAL")]
LIMITATIONS = [
    "Predicts BGL alert-labelled log records, not outages: BGL contains no service-availability ground truth.",
    "BGL alerts are bursty; most predictive signal is 'alerts are already happening' (persistence). Predicting the first alert of a new incident from a quiet state is much harder (see Part 3 UC1).",
    "Trained on one machine (BlueGene/L, 2005–06); the relationship may not transfer to other systems without retraining.",
    "Calibration is fitted on a 10 % validation slice of the timeline; regimes not seen there (e.g. long logging gaps) may be mis-calibrated.",
    "Hour-of-day features use UTC; LLNL local time is UTC−7/−8.",
]


# --------------------------------------------------------------------------------------- design
def _cat_counts(store, t0: int, n: int, cats: list[str]) -> pd.DataFrame:
    bu = BUCKET_MIN * 60_000_000
    con = duckdb.connect()
    try:
        q = con.execute(f"select (ts_us - {t0}) // {bu} as b, alert_category as c, count(*) as k from read_parquet('{store.records_path}') "
                        f"where is_alert and ts_us is not null group by b, c").fetchdf()
    finally:
        con.close()
    q = q[q.c.isin(cats)]
    w = q.pivot_table(index="b", columns="c", values="k", aggfunc="sum").reindex(np.arange(n)).fillna(0)
    return w.reindex(columns=cats, fill_value=0)


def _trail(x: np.ndarray, k: int) -> np.ndarray:
    c = np.concatenate([[0.0], np.cumsum(x)])
    i = np.arange(len(x))
    return c[i + 1] - c[np.maximum(0, i + 1 - k)]


def _forward(x: np.ndarray, H: int) -> np.ndarray:
    c = np.concatenate([[0.0], np.cumsum(x)])
    i = np.arange(len(x))
    out = c[np.minimum(len(x), i + 1 + H)] - c[i + 1]
    out[i + H >= len(x)] = np.nan
    return out


def design(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    a, s, e = (df[c].to_numpy("float64") for c in ("alerts", "severe", "events"))
    X = {}
    for k, lab in ((1, "5m"), (3, "15m"), (12, "1h"), (72, "6h"), (288, "24h")):
        X[f"alerts_{lab}"] = np.log1p(_trail(a, k))
    for k, lab in ((1, "5m"), (12, "1h"), (72, "6h")):
        X[f"severe_{lab}"] = np.log1p(_trail(s, k))
    for k, lab in ((1, "5m"), (12, "1h")):
        X[f"events_{lab}"] = np.log1p(_trail(e, k))
    X["nodes_5m"] = np.log1p(df.nodes.to_numpy("float64"))
    X["templates_5m"] = np.log1p(df.templates.to_numpy("float64"))
    X["new_templates_1h"] = np.log1p(_trail(df.new_templates.to_numpy("float64"), 12))
    X["template_entropy"] = df.template_entropy.to_numpy("float64")
    X["minutes_since_alert"] = np.log1p(df.minutes_since_alert.to_numpy("float64"))
    empty = df["empty"].to_numpy()
    run = np.zeros(len(empty))
    for i in range(len(empty)):
        run[i] = run[i - 1] + 1 if (empty[i] and i) else float(empty[i])
    X["empty_run"] = np.log1p(run)
    h = df.hour_utc.to_numpy("float64")
    X["hour_sin"], X["hour_cos"] = np.sin(2 * np.pi * h / 24), np.cos(2 * np.pi * h / 24)
    lags = {f"lag{k}": np.log1p(np.concatenate([np.zeros(k - 1), a[: len(a) - k + 1]])) for k in range(1, 13)}
    lags["sum6h"], lags["sum24h"] = X["alerts_6h"], X["alerts_24h"]
    return pd.DataFrame(X), pd.DataFrame(lags)


# --------------------------------------------------------------------------------------- models
def _p_from_mu(mu, alpha=None):
    mu = np.maximum(mu, 0)
    if alpha:
        return 1 - (1 / (1 + alpha * mu)) ** (1 / alpha)
    return 1 - np.exp(-mu)


class CountModel:
    def __init__(self, kind: str, H: int):
        self.kind, self.H, self.alpha = kind, H, None

    def fit(self, X: pd.DataFrame, L: pd.DataFrame, ewma: np.ndarray, y: np.ndarray):
        if self.kind == "ewma":
            return self
        if self.kind == "ar":
            A = np.column_stack([np.ones(len(L)), L.to_numpy()])
            self.w, *_ = np.linalg.lstsq(A, np.log1p(y), rcond=None)
            self.names = ["intercept", *L.columns]
            return self
        self.mu_, self.sd_ = X.mean().to_numpy(), X.std().replace(0, 1).to_numpy()
        Z = (X.to_numpy() - self.mu_) / self.sd_
        self.names = list(X.columns)
        pr = PoissonRegressor(alpha=1e-6, max_iter=3000).fit(Z, y)
        self.b0, self.w = float(pr.intercept_), pr.coef_.copy()
        if self.kind == "negbin":
            m = np.exp(self.b0 + Z @ self.w)
            a = float(np.sum((y - m) ** 2 - y) / np.sum(m ** 2))
            self.alpha = float(np.clip(a, 0.01, 50))
            try:
                res = sm.GLM(y, sm.add_constant(Z), family=sm.families.NegativeBinomial(alpha=self.alpha)).fit(
                    start_params=np.r_[self.b0, self.w], maxiter=200)
                if np.all(np.isfinite(res.params)):
                    self.b0, self.w = float(res.params[0]), np.asarray(res.params[1:])
                    self.fit_note = "statsmodels GLM NB2 (IRLS)"
            except Exception as ex:          # pragma: no cover
                self.fit_note = f"NB IRLS failed ({type(ex).__name__}); Poisson mean with NB dispersion"
        return self

    def mu(self, X, L, ewma):
        if self.kind == "ewma":
            return ewma * self.H
        if self.kind == "ar":
            A = np.column_stack([np.ones(len(L)), L.to_numpy()])
            return np.clip(np.expm1(A @ self.w), 0, None)
        Z = (X.to_numpy() - self.mu_) / self.sd_
        return np.exp(np.clip(self.b0 + Z @ self.w, -30, 30))

    def p_raw(self, mu):
        return _p_from_mu(mu, self.alpha)

    def contributions(self, X: pd.DataFrame, L: pd.DataFrame, ewma: float, i: int, k: int = 6) -> list[dict]:
        if self.kind == "ewma":
            return [{"feature": "alert_ewma_rate", "value": round(float(ewma), 3), "effect": "expected count = EWMA rate × H",
                     "log_rate_contribution": None}]
        if self.kind == "ar":
            v = L.iloc[i].to_numpy()
            c = self.w[1:] * v
            names, vals = list(L.columns), v
        else:
            v = X.iloc[i].to_numpy()
            z = (v - self.mu_) / self.sd_
            c = self.w * z
            names, vals = self.names, v
        order = np.argsort(-np.abs(c))[:k]
        return [{"feature": names[j], "value": round(float(vals[j]), 3), "log_rate_contribution": round(float(c[j]), 3),
                 "multiplier": round(float(math.exp(np.clip(c[j], -30, 30))), 3),
                 "effect": "no effect at this value" if abs(c[j]) < 1e-3 else "raises expected count" if c[j] > 0 else "lowers expected count"}
                for j in order]


def _ece(y, p, bins=10):
    e = np.clip((p * bins).astype(int), 0, bins - 1)
    out = 0.0
    for b in range(bins):
        m = e == b
        if m.any():
            out += m.mean() * abs(y[m].mean() - p[m].mean())
    return float(out)


def _reliability(y, p, bins=10):
    e = np.clip((p * bins).astype(int), 0, bins - 1)
    return [{"bin": f"{b / bins:.1f}–{(b + 1) / bins:.1f}", "predicted": round(float(p[e == b].mean()), 3),
             "observed": round(float(y[e == b].mean()), 3), "n": int((e == b).sum())} for b in range(bins) if (e == b).any()]


def _metrics(y, p):
    if y.min() == y.max():
        return {"prevalence": float(y.mean()), "note": "single class in this period — not evaluable"}
    prev = float(y.mean())
    br, clim = float(brier_score_loss(y, p)), prev * (1 - prev)
    ap = float(average_precision_score(y, p))
    return {"prevalence": round(prev, 4), "pr_auc": round(ap, 4), "pr_lift": round(ap / prev, 2),
            "roc_auc": round(float(roc_auc_score(y, p)), 4), "brier": round(br, 4),
            "brier_climatology": round(clim, 4), "brier_skill_score": round(1 - br / clim, 4),
            "log_loss": round(float(log_loss(y, np.clip(p, 1e-6, 1 - 1e-6))), 4), "ece": round(_ece(y, p), 4)}


def _skill_statement(m: dict) -> str:
    bss, lift = m.get("brier_skill_score"), m.get("pr_lift")
    if bss is None:
        return "Not evaluable on the test period."
    if bss <= 0:
        return (f"NO PROBABILISTIC SKILL on the test period: Brier skill score {bss:+.3f} vs. always predicting the base rate "
                f"({m['prevalence']:.1%}). Ranking carries some signal (PR lift {lift:.2f}×), so treat the probability as "
                f"'above / below usual' rather than as a reliable percentage.")
    return f"Brier skill score {bss:+.3f} vs. the base rate ({m['prevalence']:.1%}); PR lift {lift:.2f}×."


def _iso():
    return IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0)


# --------------------------------------------------------------------------------------- train
def train(store) -> dict:
    df = F.load(BUCKET_MIN).reset_index(drop=True)
    n = len(df)
    X, L = design(df)
    a = df.alerts.to_numpy("float64")
    ewma = pd.Series(a).ewm(alpha=0.3, adjust=False).mean().to_numpy()
    fit_end, val_end = int(FIT_END * n), int(VAL_END * n)
    val_mid = (fit_end + val_end) // 2
    t0 = int(df.start_us.iat[0])
    disc = df[df.index < fit_end]
    cats = (store.query(f"select alert_category c, count(*) k from read_parquet('{store.records_path}') "
                        f"where is_alert and ts_us < ? group by c order by k desc limit {N_CATEGORIES}",
                        [int(df.start_us.iat[fit_end])]).c.tolist())
    CC = _cat_counts(store, t0, n, cats)
    idx = np.arange(n)
    bundle = {"version": ENGINE_VERSION, "t0_us": t0, "n": n, "fit_end": fit_end, "val_end": val_end,
              "feature_names": list(X.columns), "categories": cats, "horizons": {}}
    report = {"engine_version": ENGINE_VERSION, "target_and_protocol": __doc__.strip(),
              "splits": {"fit": [iso(df.start_us.iat[0]), iso(df.start_us.iat[fit_end])],
                         "validation": [iso(df.start_us.iat[fit_end]), iso(df.start_us.iat[val_end])],
                         "test": [iso(df.start_us.iat[val_end]), iso(int(df.start_us.iat[-1]) + BUCKET_MIN * 60_000_000)]},
              "dataset_sha256": store.manifest["sha256"], "horizons": {}, "limitations": LIMITATIONS, "data_origin": "REAL"}
    for h in HORIZONS:
        H = h // BUCKET_MIN
        y = _forward(a, H)
        ok = ~np.isnan(y)
        tr = ok & (idx + H < fit_end)
        va = ok & (idx >= fit_end) & (idx + H < val_end)
        vaA, vaB = va & (idx < val_mid - H), va & (idx >= val_mid)
        te = ok & (idx >= val_end)
        yb = (y > 0).astype(int)
        res, models = {}, {}
        for k in MODELS:
            m = CountModel(k, H).fit(X[tr], L[tr], ewma[tr], y[tr])
            mu = m.mu(X, L, ewma)
            pr = m.p_raw(mu)
            calA = _iso().fit(pr[vaA], yb[vaA])
            brierB = brier_score_loss(yb[vaB], calA.predict(pr[vaB]))
            cal = _iso().fit(pr[va], yb[va])
            pc = cal.predict(pr)
            r = np.log1p(y[va]) - np.log1p(mu[va])
            q = {lv: float(np.quantile(r, lv)) for lv in (0.025, 0.1, 0.9, 0.975)}
            lo80, hi80 = np.expm1(np.log1p(mu[te]) + q[0.1]), np.expm1(np.log1p(mu[te]) + q[0.9])
            lo95, hi95 = np.expm1(np.log1p(mu[te]) + q[0.025]), np.expm1(np.log1p(mu[te]) + q[0.975])
            yt = y[te]
            res[k] = {"model": MODEL_LABEL[k], "selection_brier_val2": round(float(brierB), 5),
                      "test": _metrics(yb[te], pc[te]),
                      "test_count": {"mae_log1p": round(float(np.mean(np.abs(np.log1p(yt) - np.log1p(mu[te])))), 4),
                                     "coverage_80": round(float(np.mean((yt >= np.floor(lo80)) & (yt <= np.ceil(hi80)))), 3),
                                     "coverage_95": round(float(np.mean((yt >= np.floor(lo95)) & (yt <= np.ceil(hi95)))), 3)},
                      **({"nb_alpha": round(m.alpha, 4)} if m.alpha else {})}
            models[k] = {"model": m, "cal": cal, "q": q, "val_p": pc[va], "val_y": yb[va]}
        sel = min(MODELS, key=lambda k: res[k]["selection_brier_val2"])
        res[sel]["selected"] = True
        pc_sel = models[sel]["cal"].predict(models[sel]["model"].p_raw(models[sel]["model"].mu(X, L, ewma)))
        # persistence reference: P(any in next h) from "≥1 alert in last h" (calibrated the same way)
        pers = (_trail(a, H) > 0).astype(float)
        pcal = _iso().fit(pers[va], yb[va])
        ref = {"persistence (≥1 alert in previous h, calibrated)": _metrics(yb[te], pcal.predict(pers[te]))}
        # categories
        cat_res, cat_models = {}, {}
        for c in cats:
            cc = CC[c].to_numpy("float64")
            yc = (_forward(cc, H) > 0).astype(float)
            Xc = X.assign(cat_1h=np.log1p(_trail(cc, 12)), cat_24h=np.log1p(_trail(cc, 288)))
            mu_, sd_ = Xc[tr].mean(), Xc[tr].std().replace(0, 1)
            Zc = ((Xc - mu_) / sd_).to_numpy()
            if yc[tr].sum() < 5:
                cat_res[c] = {"status": "unavailable", "reason": "fewer than 5 positive training rows"}
                continue
            lr = LogisticRegression(C=1.0, max_iter=2000).fit(Zc[tr], yc[tr])
            pr = lr.predict_proba(Zc)[:, 1]
            cal = _iso().fit(pr[va], yc[va])
            cat_res[c] = {"test": _metrics(yc[te].astype(int), cal.predict(pr[te])), "model": "logistic regression (per category), isotonic-calibrated"}
            cat_models[c] = {"lr": lr, "cal": cal, "mu": mu_.to_numpy(), "sd": sd_.to_numpy()}
        bundle["horizons"][h] = {"selected": sel, "models": models, "categories": cat_models,
                                 "test_reliability": _reliability(yb[te], pc_sel[te])}
        report["horizons"][str(h)] = {"rows": {"fit": int(tr.sum()), "validation": int(va.sum()), "test": int(te.sum())},
                                      "selected_model": MODEL_LABEL[sel], "selected_key": sel,
                                      "skill": _skill_statement(res[sel]["test"]), "models": res, "reference": ref,
                                      "categories": cat_res, "test_reliability_selected": _reliability(yb[te], pc_sel[te])}
    joblib.dump(bundle, MODEL_DIR / "predict_engine.joblib")
    report["examples"] = _examples(store, df, val_end)
    json.dump(report, open(REPORT_DIR / "predict_engine.json", "w", encoding="utf-8"), indent=1)
    load.cache_clear()
    return report


def _examples(store, df, val_end) -> list[dict]:
    out = []
    inc = store.incidents
    maj = inc[(inc.major) & (inc.start_us > int(df.start_us.iat[val_end]) + 86_400_000_000)].head(40)
    picked = 0
    for r in maj.itertuples():
        t = int(r.start_us) - 25 * 60_000_000      # 30-min window issued ≤ 30 min before start always contains it
        prior = df[(df.start_us >= t - 6 * 3_600_000_000) & (df.start_us < t)]
        if prior.events.sum() == 0:
            continue
        out.append({"label": f"25 min before {r.id} starts (major incident, test period)", "t": iso(t), "horizon": 30})
        picked += 1
        if picked == 3:
            break
    a = df.alerts.to_numpy()
    quiet = np.flatnonzero((_trail(a, 288) == 0) & (df.events.to_numpy() > 0) & (np.arange(len(df)) > val_end))
    if len(quiet):
        out.append({"label": "Quiet period, no alerts in previous 24 h (test period)", "t": iso(int(df.start_us.iat[quiet[len(quiet) // 2]]) + 300_000_000)})
    gap = np.flatnonzero((_trail(df.events.to_numpy(), 72) == 0) & (np.arange(len(df)) > val_end))
    if len(gap):
        out.append({"label": "Inside a logging gap (expected: unavailable)", "t": iso(int(df.start_us.iat[gap[0]]) + 300_000_000)})
    out.append({"label": "Training period (in-sample, flagged)", "t": iso(int(df.start_us.iat[len(df) // 5]) + 300_000_000)})
    return out


@lru_cache(maxsize=1)
def load():
    return joblib.load(MODEL_DIR / "predict_engine.joblib")


def report() -> dict:
    return json.load(open(REPORT_DIR / "predict_engine.json", encoding="utf-8"))


def _wilson(k, n, z=1.645):
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    w = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - w), min(1.0, c + w))


def _risk(p):
    return next(lbl for thr, lbl in RISK_BANDS if p < thr)


# --------------------------------------------------------------------------------------- predict
def predict(store, t_us: int, horizon: int) -> dict:
    B = load()
    sha = store.manifest["sha256"]
    df = F.load(BUCKET_MIN).reset_index(drop=True)
    bu = BUCKET_MIN * 60_000_000
    i = int((t_us - B["t0_us"]) // bu) - 1           # last complete bucket ending at or before t
    pid = f"PRED-{horizon}m-{i}"
    base = {"prediction_id": pid, "horizon_min": horizon, "dataset_checksum": sha, "data_origin": "REAL",
            "target_definition": f"≥1 BGL alert record in ({iso(B['t0_us'] + (i + 1) * bu) if i >= 0 else '?'}, +{horizon} min]",
            "limitations": LIMITATIONS}

    def unavailable(reason):
        return {**base, "status": "unavailable", "reason": reason, "issued_at": iso(t_us),
                "probability": None, "expected_count": None, "risk_category": None, "confidence": None}

    if horizon not in B["horizons"]:
        return unavailable(f"horizon must be one of {list(B['horizons'])} minutes")
    if i < 288 or i >= B["n"]:
        return unavailable("issue time is outside the data range or has less than 24 h of history before it")
    if df.events.iloc[max(0, i - 71): i + 1].sum() == 0:
        return unavailable("no log records in the preceding 6 h (logging gap); features would describe the gap, not the system")
    hb = B["horizons"][horizon]
    sel = hb["selected"]
    M = hb["models"][sel]
    X, L = design(df.iloc[max(0, i - 400): i + 1].reset_index(drop=True))
    j = len(X) - 1
    a = df.alerts.to_numpy("float64")
    ew = float(pd.Series(a[: i + 1]).ewm(alpha=0.3, adjust=False).mean().iloc[-1])
    m = M["model"]
    mu = float(m.mu(X.iloc[[j]], L.iloc[[j]], np.array([ew]))[0])
    p = float(M["cal"].predict([m.p_raw(np.array([mu]))[0]])[0])
    q = M["q"]
    ci = lambda lo, hi: [max(0, int(math.floor(math.expm1(math.log1p(mu) + q[lo])))), int(math.ceil(math.expm1(math.log1p(mu) + q[hi])))]
    vp, vy = M["val_p"], M["val_y"]
    near = np.abs(vp - p) <= 0.05
    k_, n_ = int(vy[near].sum()), int(near.sum())
    lo, hi = _wilson(k_, n_)
    width = hi - lo
    conf = "LOW" if n_ < 30 else "HIGH" if width < 0.15 else "MEDIUM" if width < 0.3 else "LOW"
    hrep = report()["horizons"][str(horizon)]
    test_m = hrep["models"][sel]["test"]
    no_skill = (test_m.get("brier_skill_score") or 0) <= 0
    if no_skill:
        conf = "LOW"
    rel = next((r for r in hb["test_reliability"] if float(r["bin"].split("–")[0]) <= p < float(r["bin"].split("–")[1]) + (1e-9 if p >= 0.9 else 0)), None)
    cat_probs = _category_probs(store, B, hb, df, i, X.iloc[[j]])
    start_us, end_us = B["t0_us"] + (i + 1) * bu, B["t0_us"] + (i + 1) * bu + horizon * 60_000_000
    period = "fit (in-sample)" if i < B["fit_end"] else "validation (used for calibration/selection)" if i < B["val_end"] else "test (out-of-sample)"
    w = df.iloc[max(0, i - 11): i + 1]
    ev_recs = store.records("ts_us > ? and ts_us <= ? and is_alert", [start_us - 3_600_000_000, start_us], limit=8, order="ts_us desc, line_no desc")
    if not ev_recs:
        sev = ", ".join(f"'{s}'" for s in F.SEVERE)
        ev_recs = store.records(f"ts_us > ? and ts_us <= ? and level in ({sev})", [start_us - 3_600_000_000, start_us], limit=8, order="ts_us desc, line_no desc")
    outcome = None
    if i + horizon // BUCKET_MIN < B["n"]:
        oc = int(a[i + 1: i + 1 + horizon // BUCKET_MIN].sum())
        outcome = {"alert_records": oc, "any": oc > 0, "note": "known only in hindsight — shown for validation, not used by the prediction"}
    return {
        **base, "status": "available", "issued_at": iso(start_us), "window": [iso(start_us), iso(end_us)],
        "period": period,
        "probability": round(p, 4), "expected_count": round(mu, 2),
        "count_interval_80": ci(0.1, 0.9), "count_interval_95": ci(0.025, 0.975),
        "risk_category": _risk(p),
        "risk_note": "provisional mapping of calibrated probability (LOW < 0.2 ≤ MEDIUM < 0.5 ≤ HIGH < 0.8 ≤ CRITICAL); Part 5 adds full risk intelligence",
        "confidence": conf,
        "confidence_basis": (f"{n_} validation predictions within ±0.05 of {p:.2f}; observed frequency {k_}/{n_}; 90 % Wilson interval width {width:.2f}"
                             + ("; capped at LOW because the model shows no probabilistic skill over the base rate on the test period" if no_skill else "")),
        "skill": hrep["skill"],
        "base_rate": test_m.get("prevalence"),
        "uncertainty_interval": {"probability_90": [round(lo, 3), round(hi, 3)], "count_80": ci(0.1, 0.9), "count_95": ci(0.025, 0.975),
                                 "method": "probability: Wilson interval of observed frequency among validation predictions near p; count: split-conformal log1p residual quantiles"},
        "calibration": {"method": "isotonic regression fitted on the validation period", "model": MODEL_LABEL[sel],
                        "test_bin": rel, "test_metrics": test_m},
        "categories": cat_probs,
        "contributing_features": m.contributions(X, L, ew, j),
        "evidence": {"last_hour": {"events": int(w.events.sum()), "severe": int(w.severe.sum()), "alerts": int(w.alerts.sum()),
                                   "new_templates": int(w.new_templates.sum()), "distinct_nodes_last_5m": int(df.nodes.iat[i])},
                     "records": ev_recs},
        "observed_outcome": outcome,
        "model_version": f"predict-engine {ENGINE_VERSION} | {sel} | h={horizon}m | fit {iso(B['t0_us'])}→{iso(B['t0_us'] + B['fit_end'] * bu)} | data {sha[:12]}",
    }


def _category_probs(store, B, hb, df, i, Xrow) -> list[dict]:
    if not hb["categories"]:
        return []
    t0, bu = B["t0_us"], BUCKET_MIN * 60_000_000
    lo = t0 + max(0, i - 287) * bu
    hi = t0 + (i + 1) * bu
    q = store.query(f"select alert_category c, sum((ts_us >= ?)::int) h1, count(*) h24 from read_parquet('{store.records_path}') "
                    f"where is_alert and ts_us >= ? and ts_us < ? group by c", [hi - 12 * bu, lo, hi]).set_index("c")
    rows = []
    for c, cm in hb["categories"].items():
        h1 = float(q.h1.get(c, 0)) if len(q) else 0.0
        h24 = float(q.h24.get(c, 0)) if len(q) else 0.0
        x = np.r_[Xrow.to_numpy()[0], np.log1p(h1), np.log1p(h24)]
        z = (x - cm["mu"]) / cm["sd"]
        p = float(cm["cal"].predict([cm["lr"].predict_proba(z.reshape(1, -1))[0, 1]])[0])
        rows.append({"category": c, "probability": round(p, 4), "alerts_last_1h": int(h1), "alerts_last_24h": int(h24)})
    return sorted(rows, key=lambda r: -r["probability"])
