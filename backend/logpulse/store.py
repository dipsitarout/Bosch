"""Read-side data access layer: loads persisted artefacts and serves queries."""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import duckdb
import joblib
import numpy as np
import pandas as pd
import scipy.sparse as sp

from .analytics.windows import W_US, WindowData
from .config import MODEL_DIR, PROCESSED_DIR, REPORT_DIR

REQUIRED = ["records.parquet", "templates.parquet", "manifest.json", "windows.parquet", "incidents.parquet"]


def iso(us) -> Optional[str]:
    if us is None or (isinstance(us, float) and np.isnan(us)):
        return None
    return datetime.fromtimestamp(int(us) / 1e6, tz=timezone.utc).isoformat().replace("+00:00", "Z")


class Store:
    def __init__(self):
        self._lock = threading.Lock()
        self.loaded = False
        self.error: Optional[str] = None

    # ------------------------------------------------------------------ load
    @staticmethod
    def ingested() -> bool:
        return (PROCESSED_DIR / "records.parquet").exists() and (PROCESSED_DIR / "manifest.json").exists()

    @staticmethod
    def analytics_ready() -> bool:
        return all((PROCESSED_DIR / f).exists() for f in REQUIRED) and (MODEL_DIR / "forecaster.joblib").exists()

    def load(self) -> bool:
        """Load all artefacts into a new namespace, then swap it in at once.

        While loading, the previous data (if any) keeps being served and `loaded` stays True, so a reload never
        makes the API return 409 mid-flight. If the load fails, the previous data is kept and the error is recorded.
        """
        with self._lock:
            if not self.analytics_ready():
                self.loaded = False
                return False
            try:
                P = PROCESSED_DIR
                n: dict = {}
                with open(P / "manifest.json", encoding="utf-8") as f:
                    n["manifest"] = json.load(f)
                with open(P / "parser_stats.json", encoding="utf-8") as f:
                    n["parser_stats"] = json.load(f)
                for key, name in (("summary", "summary.json"), ("pred_report", "prediction.json"), ("anom_report", "anomaly.json")):
                    with open(REPORT_DIR / name, encoding="utf-8") as f:
                        n[key] = json.load(f)
                n["templates"] = pd.read_parquet(P / "templates.parquet").set_index("template_id", drop=False)
                n["windows"] = pd.read_parquet(P / "windows.parquet")
                n["incidents"] = pd.read_parquet(P / "incidents.parquet").set_index("id", drop=False)
                n["episodes"] = pd.read_parquet(P / "episodes.parquet")
                n["anomalies"] = pd.read_parquet(P / "anomalies.parquet").set_index("id", drop=False)
                n["precursors"] = pd.read_parquet(P / "precursors.parquet")
                n["cascades"] = pd.read_parquet(P / "cascades.parquet")
                n["cascades_full"] = pd.read_parquet(P / "cascades_full.parquet")
                n["midplanes"] = pd.read_parquet(P / "midplanes.parquet")
                n["mp_daily"] = pd.read_parquet(P / "midplane_daily.parquet")
                T = sp.load_npz(P / "window_templates.npz").toarray()
                aux = np.load(P / "window_aux.npz")
                n["forecast"] = joblib.load(MODEL_DIR / "forecaster.joblib")
                n["anomaly_models"] = joblib.load(MODEL_DIR / "anomaly.joblib")
                n["wd"] = WindowData(int(aux["t0_us"]), T.shape[0], T, aux["LV"], aux["CP"], aux["CT"], aux["nodes"],
                                     aux["mps"], n["forecast"]["categories"], T.shape[1])
                n["onset"] = aux["onset"]
                n["X"] = n["forecast"]["features"].transform(n["wd"], n["onset"])
                n["records_path"] = (P / "records.parquet").as_posix()
            except Exception as e:  # pragma: no cover - surfaced in /api/status
                self.error = f"{type(e).__name__}: {e}"
                return self.loaded  # keep serving the previous data, if there was any
            self.__dict__.update(n)  # swap: readers see either the old or the new data, never a half-loaded store
            self.loaded = True
            self.error = None
            return True

    # --------------------------------------------------------------- helpers
    def tpl(self, tid: int) -> dict:
        r = self.templates.loc[int(tid)]
        return {"template_id": int(tid), "event_id": r.event_id, "template": r.template, "count": int(r["count"]),
                "alert_ratio": float(r.alert_ratio), "top_category": r.top_category}

    def tpl_by_event(self, eid: str) -> dict:
        return self.tpl(int(eid[1:]) - 1)

    def w_of(self, us: int) -> int:
        return int((us - self.wd.t0_us) // W_US)

    def query(self, sql: str, params: list | None = None) -> pd.DataFrame:
        con = duckdb.connect()
        try:
            return con.execute(sql, params or []).fetchdf()
        finally:
            con.close()

    def records(self, where: str, params: list, limit: int = 200, order: str = "line_no", offset: int = 0) -> list[dict]:
        cols = ("line_no, label, alert_category, is_alert, event_time, ts_us, node, midplane, location_kind, "
                "event_type, component, level, message, event_id, template_id, parse_status, parse_confidence, "
                "corrupt_prefix, raw")
        df = self.query(f"select {cols} from read_parquet('{self.records_path}') where {where} "
                        f"order by {order} limit {int(limit)} offset {int(offset)}", params)
        df["event_time"] = df.event_time.astype(str)
        df["utc"] = df.ts_us.map(iso)
        return json.loads(df.to_json(orient="records"))

    def evidence(self, start_us: int, end_us: int, alerts_only: bool = False, template_ids=None,
                 midplanes=None, limit: int = 50) -> list[dict]:
        where = "ts_us >= ? and ts_us <= ?"
        params: list = [int(start_us), int(end_us)]
        if alerts_only:
            where += " and is_alert"
        if template_ids:
            where += f" and template_id in ({','.join(str(int(t)) for t in template_ids)})"
        if midplanes:
            where += " and midplane in (" + ",".join("?" for _ in midplanes) + ")"
            params += list(midplanes)
        return self.records(where, params, limit=limit, order="ts_us, line_no")

    def window_series(self, w0: int, w1: int) -> list[dict]:
        w0, w1 = max(0, w0), min(len(self.windows) - 1, w1)
        d = self.windows.iloc[w0: w1 + 1]
        out = d[["w", "start_us", "volume", "alerts", "warn", "fatal", "onset", "onset_major", "risk", "risk_oos",
                 "alarm", "anom_full", "anom_pre", "split"]].copy()
        out["t"] = out.start_us.map(iso)
        return json.loads(out.to_json(orient="records"))

    def top_templates_in(self, w0: int, w1: int, k: int = 10) -> list[dict]:
        c = self.wd.T[max(0, w0): w1 + 1].sum(0)
        idx = np.argsort(-c)[:k]
        return [dict(self.tpl(i), window_count=float(c[i])) for i in idx if c[i] > 0]

    def explain_window(self, w: int) -> dict:
        fc = self.forecast["model"]
        x = self.X[w]
        contrib = fc.explain(x, w)
        names = self.forecast["names"]
        for c in contrib:
            f = c["feature"]
            if f.startswith("E") and f[1:].isdigit():
                c["template"] = self.tpl_by_event(f)["template"]
                c["kind"] = "template"
            else:
                c["kind"] = "aggregate"
        a_full = self.anomaly_models["full"].contributions(self.wd.T[w])
        a_pre = self.anomaly_models["precursor"].contributions(self.wd.T[w])
        for lst in (a_full, a_pre):
            for c in lst:
                c.update({k: v for k, v in self.tpl(c["template_id"]).items() if k in ("event_id", "template")})
        row = self.windows.iloc[w]
        model, thr = fc.model_for(w)
        return {
            "window": int(w), "start": iso(row.start_us), "end": iso(row.start_us + W_US),
            "risk": float(row.risk), "risk_out_of_sample": bool(row.risk_oos), "threshold": float(thr),
            "alarm": bool(row.alarm), "anomaly_full": float(row.anom_full), "anomaly_precursor": float(row.anom_pre),
            "risk_drivers": contrib, "anomaly_drivers_full": a_full, "anomaly_drivers_precursor": a_pre,
            "top_templates": self.top_templates_in(w, w),
            "feature_count": len(names),
        }


STORE = Store()
