"""Pluggable anomaly engine.

A detector implements `fit(train)` and `score(df) -> DetectorOutput` on a feature frame of one resolution.
Register it in DETECTORS and it is available to the API, UI and evaluation without other changes.

Protocol (no leakage):
  * univariate detectors compare each bucket to a TRAILING 24 h baseline that excludes the bucket itself;
  * multivariate detectors are fitted on the DISCOVERY period (first 50 % of the timeline) only and their
    threshold is a quantile of discovery-period scores;
  * alert labels are never an input to a detector — they are used only to evaluate anomalies afterwards.

Anomaly record = consecutive flagged buckets (a gap of one bucket is bridged).
Severity = where the anomaly's peak score ranks among the anomalies the SAME detector (same resolution, metric and
parameters) raised in the discovery period: at or below the median LOW, 50–80th percentile MEDIUM, 80–95th HIGH, above
the 95th CRITICAL. (With fewer than 10 discovery anomalies it falls back to peak/threshold: < 1.5 LOW, < 2.5 MEDIUM,
< 4 HIGH, ≥ 4 CRITICAL.) Severity describes the size of the deviation only — it is NOT risk (Part 5) and NOT the
probability of an incident.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from functools import lru_cache

import numpy as np
import pandas as pd
from sklearn.decomposition import PCA
from sklearn.ensemble import IsolationForest
from sklearn.preprocessing import StandardScaler

from ..config import CONFIG, PROCESSED_DIR, REPORT_DIR
from ..store import iso
from . import ENGINE_VERSION, RESOLUTIONS
from . import features as F

UNIVARIATE_METRICS = {
    "severe": "records with level SEVERE/ERROR/FATAL/FAILURE",
    "events": "all log records",
    "nodes": "distinct nodes emitting records",
    "templates": "distinct templates",
}
MULTI_COLS = ["events", "severe", "fatal", "warning", "nodes", "midplanes", "templates", "new_templates",
              "template_entropy", "nonstandard_parse"] + [f"comp_{c}" for c in
              ("kernel", "app", "discovery", "mmcs", "hardware", "monitor", "linkcard", "cmcs", "bglmaster")]


@dataclass
class DetectorOutput:
    score: np.ndarray            # higher = more anomalous
    flag: np.ndarray             # bool
    baseline: np.ndarray         # expected value of the observed quantity
    observed: np.ndarray         # observed value (metric units or score units)
    threshold: np.ndarray        # threshold in the same units as `observed`
    score_baseline: float        # score of a "normal" bucket (for severity)
    score_threshold: float       # score at which a bucket is flagged
    unit: str


class Detector:
    name = "base"
    version = "1.0"
    kind = "univariate"
    description = ""

    def __init__(self, **params):
        self.params = {**self.default_params(), **params}

    @classmethod
    def default_params(cls) -> dict:
        return {}

    def fit(self, train: pd.DataFrame) -> "Detector":
        return self

    def score(self, df: pd.DataFrame, metric: str) -> DetectorOutput:
        raise NotImplementedError

    def info(self) -> dict:
        return {"name": self.name, "version": self.version, "kind": self.kind, "description": self.description,
                "default_params": self.default_params()}


class RobustZDetector(Detector):
    name, version, kind = "robust_z", "1.0", "univariate"
    description = "Robust z of the bucket vs. trailing 24 h median / MAD (Poisson floor on the scale). Flags z ≥ threshold (one-sided, increases only)."

    @classmethod
    def default_params(cls):
        return {"z": 4.0}

    def score(self, df, metric):
        x = df[metric].to_numpy("float64")
        med = df[f"{metric}_baseline"].to_numpy("float64")
        z = np.nan_to_num(df[f"{metric}_z"].to_numpy("float64"), nan=0.0, posinf=0.0)
        scale = np.nan_to_num(df[f"{metric}_scale"].to_numpy("float64"), nan=1.0)
        thr = self.params["z"]
        return DetectorOutput(z, z >= thr, np.nan_to_num(med), x, np.nan_to_num(med) + thr * scale, 0.0, thr, "records")


class EWMADetector(Detector):
    name, version, kind = "ewma", "1.0", "univariate"
    description = "EWMA control chart: EWMA of the robust z; flags when it exceeds L·sqrt(λ/(2−λ)) (asymptotic upper control limit)."

    @classmethod
    def default_params(cls):
        return {"lam": 0.3, "L": 3.0}

    def score(self, df, metric):
        lam, L = self.params["lam"], self.params["L"]
        z = np.clip(np.nan_to_num(df[f"{metric}_z"].to_numpy("float64"), nan=0.0, posinf=0.0), -10, 50)
        e = pd.Series(z).ewm(alpha=lam, adjust=False).mean().to_numpy()
        ucl = L * np.sqrt(lam / (2 - lam))
        sc = e / ucl * L                                       # in "L units"
        med = np.nan_to_num(df[f"{metric}_baseline"].to_numpy("float64"))
        return DetectorOutput(sc, e > ucl, med, df[metric].to_numpy("float64"), np.full(len(df), np.nan), 0.0, L, "records")


class CUSUMDetector(Detector):
    name, version, kind = "cusum", "1.0", "univariate"
    description = ("Upper CUSUM (Page) on the robust z, winsorised to [−clip, clip] so one huge burst cannot hold the "
                   "statistic up for days; reference k, flags while the statistic exceeds h. Detects sustained moderate shifts "
                   "(with defaults: ≥ 4 consecutive buckets at z ≥ 3).")

    @classmethod
    def default_params(cls):
        return {"k": 1.0, "h": 8.0, "clip": 3.0}

    def score(self, df, metric):
        k, h, c = self.params["k"], self.params["h"], self.params["clip"]
        z = np.clip(np.nan_to_num(df[f"{metric}_z"].to_numpy("float64"), nan=0.0, posinf=0.0), -c, c)
        s = np.zeros(len(z))
        acc = 0.0
        for i, v in enumerate(z):
            acc = max(0.0, acc + v - k)
            s[i] = acc
        med = np.nan_to_num(df[f"{metric}_baseline"].to_numpy("float64"))
        return DetectorOutput(s, s > h, med, df[metric].to_numpy("float64"), np.full(len(df), np.nan), 0.0, h, "records")


class _Multivariate(Detector):
    kind = "multivariate"

    def _X(self, df):
        return np.log1p(df[MULTI_COLS].to_numpy("float64"))

    def _finish(self, s, df):
        thr = self.thr_
        return DetectorOutput(s, (s > thr) & (df.events.to_numpy() > 0), np.full(len(df), self.base_), s,
                              np.full(len(df), thr), self.base_, thr, "score")


class IsolationForestDetector(_Multivariate):
    name, version = "isolation_forest", "1.0"
    description = "Isolation Forest on log1p of 19 count features; fitted on non-empty discovery-period buckets; threshold = discovery quantile."

    @classmethod
    def default_params(cls):
        return {"quantile": 0.995, "n_estimators": 200}

    def fit(self, train):
        tr = train[train.events > 0]
        self.m_ = IsolationForest(n_estimators=self.params["n_estimators"], random_state=CONFIG.random_seed,
                                  max_samples=min(4096, len(tr))).fit(self._X(tr))
        s = -self.m_.score_samples(self._X(tr))
        self.thr_, self.base_ = float(np.quantile(s, self.params["quantile"])), float(np.median(s))
        return self

    def score(self, df, metric=None):
        return self._finish(-self.m_.score_samples(self._X(df)), df)


class PCADetector(_Multivariate):
    name, version = "pca_spe", "1.0"
    description = "PCA reconstruction error (squared prediction error) on standardised log1p count features; components explain 90 % of discovery variance; threshold = discovery quantile."

    @classmethod
    def default_params(cls):
        return {"quantile": 0.995, "variance": 0.9}

    def fit(self, train):
        tr = train[train.events > 0]
        self.sc_ = StandardScaler().fit(self._X(tr))
        Z = self.sc_.transform(self._X(tr))
        self.p_ = PCA(n_components=self.params["variance"], random_state=CONFIG.random_seed).fit(Z)
        s = self._spe(Z)
        self.thr_, self.base_ = float(np.quantile(s, self.params["quantile"])), float(np.median(s))
        return self

    def _spe(self, Z):
        R = Z - self.p_.inverse_transform(self.p_.transform(Z))
        return (R ** 2).sum(1)

    def score(self, df, metric=None):
        return self._finish(self._spe(self.sc_.transform(self._X(df))), df)


DETECTORS: dict[str, type[Detector]] = {d.name: d for d in
                                        (RobustZDetector, EWMADetector, CUSUMDetector, IsolationForestDetector, PCADetector)}


def severity(r: float) -> str:
    """Fallback rule (peak score / threshold)."""
    return "LOW" if r < 1.5 else "MEDIUM" if r < 2.5 else "HIGH" if r < 4 else "CRITICAL"


def _severity_bands(peaks_disc: list[float]):
    if len(peaks_disc) < 10:
        return None
    return [float(np.quantile(peaks_disc, q)) for q in (0.5, 0.8, 0.95)]


def _sev_from_bands(score: float, bands) -> str:
    return "LOW" if score <= bands[0] else "MEDIUM" if score <= bands[1] else "HIGH" if score <= bands[2] else "CRITICAL"


def _segments(flag: np.ndarray, bridge: int = 1) -> list[tuple[int, int]]:
    idx = np.flatnonzero(flag)
    if not len(idx):
        return []
    segs, s, p = [], idx[0], idx[0]
    for i in idx[1:]:
        if i - p > bridge + 1:
            segs.append((s, p))
            s = i
        p = i
    segs.append((s, p))
    return segs


def _version(det: Detector, res: int, metric: str | None, sha: str) -> str:
    h = hashlib.sha1(json.dumps({"p": det.params, "r": res, "m": metric}, sort_keys=True).encode()).hexdigest()[:8]
    return f"anomaly-engine {ENGINE_VERSION} | {det.name}@{det.version} | cfg {h} | data {sha[:12]}"


def _explain(det: Detector, metric, res, peak_t, obs, base, thr, r, sev, n_b) -> str:
    dur = f"{n_b * res} min" if n_b > 1 else f"one {res}-min bucket"
    if det.kind == "univariate":
        what = UNIVARIATE_METRICS.get(metric, metric)
        t = f" (threshold ≈ {thr:.0f})" if thr == thr else ""
        return (f"{det.name}: {what} reached {obs:.0f} per {res} min at {peak_t} against a trailing-24 h baseline of "
                f"{base:.0f}{t}; peak score is {r:.1f}× the flagging threshold. Severity {sev} = rank of this peak among the "
                f"detector's discovery-period anomalies. Lasted {dur}. "
                f"This is a statistical deviation, not a confirmed failure.")
    return (f"{det.name}: the combination of 19 count features was unusual at {peak_t} — score {obs:.2f} vs. a "
            f"discovery-period median of {base:.2f} and threshold {thr:.2f}. Severity {sev} = rank among the detector's "
            f"discovery-period anomalies. Lasted {dur}. "
            f"See 'drivers' for which features deviated most. A statistical deviation, not a confirmed failure.")


def _drivers(df: pd.DataFrame, i: int, train_stats: pd.DataFrame) -> list[dict]:
    x = np.log1p(df.iloc[i][MULTI_COLS].astype("float64"))
    z = (x - train_stats["mean"]) / train_stats["std"].replace(0, 1)
    top = z.sort_values(ascending=False).head(5)
    return [{"feature": k, "value": float(df.iloc[i][k]), "z_vs_discovery": round(float(v), 2)} for k, v in top.items()]


@lru_cache(maxsize=24)
def _fitted(name: str, res: int, params_json: str, disc_end: int):
    det = DETECTORS[name](**json.loads(params_json))
    df = F.load(res)
    return det.fit(df[df.start_us < disc_end])


def run(store, res: int, detector: str, metric: str = "severe", params: dict | None = None,
        start_us: int | None = None, end_us: int | None = None) -> dict:
    if res not in RESOLUTIONS:
        raise ValueError(f"resolution must be one of {RESOLUTIONS}")
    if detector not in DETECTORS:
        raise ValueError(f"unknown detector {detector}")
    disc_end = int(store.summary["discovery_end_us"])
    sha = store.manifest["sha256"]
    cls = DETECTORS[detector]
    p = {**cls.default_params(), **(params or {})}
    det = _fitted(detector, res, json.dumps(p, sort_keys=True), disc_end)
    df = F.load(res)
    if det.kind == "multivariate":
        metric = None
    out = det.score(df, metric)
    tr = np.log1p(df[df.start_us < disc_end][MULTI_COLS].astype("float64"))
    tstats = pd.DataFrame({"mean": tr.mean(), "std": tr.std()})
    bu = res * 60_000_000
    recs = []
    segs = _segments(out.flag)
    peaks = [a + int(np.argmax(out.score[a: b + 1])) for a, b in segs]
    bands = _severity_bands([float(out.score[i]) for (a, _), i in zip(segs, peaks) if int(df.start_us.iat[a]) < disc_end])
    for k, (a, b) in enumerate(segs):
        seg = slice(a, b + 1)
        i = a + int(np.argmax(out.score[seg]))
        span = out.score_threshold - out.score_baseline
        r = (out.score[i] - out.score_baseline) / span if span > 0 else float("inf")
        sev = _sev_from_bands(float(out.score[i]), bands) if bands else severity(r)
        s_us, e_us = int(df.start_us.iat[a]), int(df.start_us.iat[b]) + bu
        rec = {
            "anomaly_id": f"ANOM-{detector}-{metric or 'multi'}-{res}m-{a}",
            "start": iso(s_us), "end": iso(e_us), "peak": iso(int(df.start_us.iat[i])),
            "start_us": s_us, "end_us": e_us, "buckets": int(b - a + 1),
            "severity": sev, "severity_basis": "discovery-period percentile" if bands else "peak/threshold fallback",
            "score": round(float(out.score[i]), 4), "severity_ratio": round(float(r), 2),
            "algorithm": detector, "algorithm_params": p, "metric": metric, "resolution_min": res,
            "baseline": round(float(out.baseline[i]), 3), "observed": round(float(out.observed[i]), 3),
            "threshold": None if np.isnan(out.threshold[i]) else round(float(out.threshold[i]), 3),
            "score_threshold": round(float(out.score_threshold), 4), "unit": out.unit,
            "records": int(df.events.iloc[seg].sum()), "severe_records": int(df.severe.iloc[seg].sum()),
            "period": "discovery (in-sample)" if s_us < disc_end else "evaluation (out-of-sample)",
            "model_version": _version(det, res, metric, sha),
            "_alerts": int(df.alerts.iloc[seg].sum()),
        }
        rec["explanation"] = _explain(det, metric, res, rec["peak"], rec["observed"], rec["baseline"],
                                      rec["threshold"] if rec["threshold"] is not None else float("nan"), r, sev, rec["buckets"])
        if det.kind == "multivariate":
            rec["drivers"] = _drivers(df, i, tstats)
        recs.append(rec)
    ev = evaluate(store, recs, df, disc_end, res)
    for r_ in recs:
        r_["labels_in_interval"] = {"alert_records": r_.pop("_alerts"), "note": "BGL alert labels — shown for validation only, not used by the detector"}
    shown = [r for r in recs if (start_us is None or r["end_us"] >= start_us) and (end_us is None or r["start_us"] <= end_us)]
    return {"detector": det.info(), "params": p, "metric": metric, "resolution_min": res, "n_anomalies": len(recs),
            "severity_bands": None if not bands else {"MEDIUM_from": round(bands[0], 4), "HIGH_from": round(bands[1], 4), "CRITICAL_from": round(bands[2], 4)},
            "severity_counts": pd.Series([r["severity"] for r in recs]).value_counts().to_dict() if recs else {},
            "evaluation": ev, "anomalies": shown, "data_origin": "REAL",
            "protocol": __doc__.strip().split("\n\n")[1]}


def evaluate(store, recs: list[dict], df: pd.DataFrame, disc_end: int, res: int) -> dict:
    """Evaluation-period only. An anomaly is 'confirmed' if its interval (±1 bucket) contains ≥1 alert record.
    Incident recall = share of evaluation incidents whose interval overlaps an anomaly (±1 bucket)."""
    bu = res * 60_000_000
    ev = [r for r in recs if r["start_us"] >= disc_end]
    alerts = df.set_index("start_us").alerts
    conf = 0
    for r in ev:
        lo, hi = r["start_us"] - bu, r["end_us"] + bu
        conf += int(alerts[(alerts.index >= lo) & (alerts.index < hi)].sum() > 0)
    inc = store.incidents[store.incidents.start_us >= disc_end]
    starts = np.array([r["start_us"] - bu for r in ev], dtype="int64")
    ends = np.array([r["end_us"] + bu for r in ev], dtype="int64")
    hit = maj_hit = 0
    for s, e, mj in zip(inc.start_us, inc.end_us, inc.major):
        h = bool(len(starts) and ((starts <= e) & (ends >= s)).any())
        hit += h
        maj_hit += h and bool(mj)
    days = (int(df.start_us.iat[-1]) - disc_end) / 86_400_000_000
    return {"period": "evaluation (second half of timeline)", "anomalies": len(ev),
            "anomalies_per_day": round(len(ev) / days, 2),
            "confirmed_by_alert_labels": conf, "precision_vs_alert_labels": round(conf / len(ev), 3) if ev else None,
            "incidents": int(len(inc)), "incidents_overlapped": hit, "incident_recall": round(hit / len(inc), 3) if len(inc) else None,
            "major_incidents": int(inc.major.sum()), "major_incidents_overlapped": maj_hit,
            "major_incident_recall": round(maj_hit / max(1, int(inc.major.sum())), 3),
            "definition": evaluate.__doc__.strip()}


def benchmark(store) -> dict:
    """Run every detector at every resolution with default parameters; persist the comparison."""
    rows = []
    for res in RESOLUTIONS:
        for name, cls in DETECTORS.items():
            r = run(store, res, name, "severe")
            rows.append({"resolution_min": res, "detector": name, "kind": cls.kind, "metric": r["metric"],
                         **{k: v for k, v in r["evaluation"].items() if k not in ("definition", "period")}})
    sev = ", ".join(f"'{x}'" for x in F.SEVERE)
    ov = store.query(f"select sum((is_alert and level in ({sev}))::int) both_, sum(is_alert::int) alerts, "
                     f"sum((level in ({sev}))::int) severe from read_parquet('{store.records_path}')").iloc[0]
    overlap = {"alert_records_with_severe_level": round(float(ov.both_ / ov.alerts), 3),
               "severe_level_records_that_are_alerts": round(float(ov.both_ / ov.severe), 3),
               "note": (f"The 'severe' metric is read from the log level, not the label — but {ov.both_ / ov.alerts:.0%} of alert-labelled "
                 f"records carry a severe level, so detectors on 'severe' will overlap incidents by construction. Treat recall "
                 f"here as 'the detector notices incidents', not as independent prediction. Only {ov.both_ / ov.severe:.0%} "
                 f"of severe-level records are alert-labelled.")}
    rep = {"engine_version": ENGINE_VERSION, "rows": rows, "definition": evaluate.__doc__.strip(), "label_overlap": overlap,
           "detectors": [c().info() for c in DETECTORS.values()], "severity_rule": __doc__.strip().split("\n\n")[3],
           "dataset_sha256": store.manifest["sha256"], "data_origin": "REAL"}
    json.dump(rep, open(REPORT_DIR / "anomaly_engine.json", "w", encoding="utf-8"), indent=1)
    return rep


def detail(store, anomaly_id: str, res: int, detector: str, metric: str | None, params: dict | None = None) -> dict:
    r = run(store, res, detector, metric or "severe", params)
    rec = next((a for a in r["anomalies"] if a["anomaly_id"] == anomaly_id), None)
    if rec is None:
        raise KeyError(anomaly_id)
    bu = res * 60_000_000
    ctx = F.series(res, [c for c in (metric, f"{metric}_baseline") if c] + ["events", "severe", "alerts"],
                   rec["start_us"] - 24 * bu, rec["end_us"] + 12 * bu, max_points=400) if metric else \
        F.series(res, ["events", "severe", "alerts", "templates"], rec["start_us"] - 24 * bu, rec["end_us"] + 12 * bu, max_points=400)
    sev_list = ", ".join(f"'{s}'" for s in F.SEVERE)
    evidence = store.records(f"ts_us >= ? and ts_us < ? and level in ({sev_list})", [rec["start_us"], rec["end_us"]], limit=40, order="ts_us, line_no")
    if not evidence:
        evidence = store.records("ts_us >= ? and ts_us < ?", [rec["start_us"], rec["end_us"]], limit=40, order="ts_us, line_no")
    tops = store.query(f"select template_id, count(*) n from read_parquet('{store.records_path}') where ts_us >= ? and ts_us < ? "
                       f"group by template_id order by n desc limit 8", [rec["start_us"], rec["end_us"]])
    return {**rec, "context": ctx, "evidence": evidence,
            "top_templates": [dict(store.tpl(int(t)), interval_count=int(n)) for t, n in tops.itertuples(index=False)]}
