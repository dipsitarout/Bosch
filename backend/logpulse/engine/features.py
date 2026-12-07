"""Multi-resolution feature engineering (1 / 5 / 15 / 30 / 60 minutes) on the REAL BGL records.

Every feature at bucket b uses only records with timestamp < end of bucket b (causal; no look-ahead).
Rolling statistics use trailing windows that END at the previous bucket (shift(1)), so a bucket is never
compared with a baseline that contains itself. The grid is dense: buckets without records have zero counts.
Bucket 0 starts at the first record's hour (UTC) so all resolutions nest exactly.
"""
from __future__ import annotations

import json
from functools import lru_cache

import duckdb
import numpy as np
import pandas as pd

from ..analytics.windows import COMPONENTS
from ..config import PROCESSED_DIR, REPORT_DIR
from ..store import iso
from . import ENGINE_VERSION, RESOLUTIONS

HOUR_US = 3_600_000_000
MIN_US = 60_000_000
SEVERE = ("SEVERE", "ERROR", "FATAL", "FAILURE")
BASE_METRICS = ["events", "severe", "alerts", "nodes", "templates"]

CATALOG: list[dict] = [
    {"name": "events", "group": "volume", "definition": "number of log records in the bucket", "unit": "records"},
    {"name": "alerts", "group": "label-derived (past only)", "definition": "records whose BGL label is not '-' (alert category tag). Used as a past-value feature for prediction and as ground truth for evaluation, never as an anomaly-detector input", "unit": "records"},
    {"name": "severe", "group": "severity", "definition": "records with level SEVERE, ERROR, FATAL or FAILURE (from the log text, not the label)", "unit": "records"},
    {"name": "fatal", "group": "severity", "definition": "records with level FATAL or FAILURE", "unit": "records"},
    {"name": "warning", "group": "severity", "definition": "records with level WARNING", "unit": "records"},
    {"name": "info", "group": "severity", "definition": "records with level INFO", "unit": "records"},
    {"name": "nodes", "group": "spread", "definition": "distinct node locations emitting records", "unit": "nodes"},
    {"name": "midplanes", "group": "spread", "definition": "distinct midplanes emitting records", "unit": "midplanes"},
    {"name": "templates", "group": "template", "definition": "distinct Drain3 templates in the bucket", "unit": "templates"},
    {"name": "new_templates", "group": "template / novelty", "definition": "templates whose first-ever occurrence is in this bucket", "unit": "templates"},
    {"name": "template_entropy", "group": "template", "definition": "Shannon entropy (bits) of the template distribution in the bucket; 0 when empty or a single template", "unit": "bits"},
    {"name": "nonstandard_parse", "group": "data quality", "definition": "records not parsed as the standard layout (missing node / recovered / partial)", "unit": "records"},
    *[{"name": f"comp_{c.lower()}", "group": "component", "definition": f"records from component {c}", "unit": "records"} for c in COMPONENTS],
    *[d for m in BASE_METRICS for d in (
        {"name": f"{m}_ewma", "group": "smoothed", "definition": f"EWMA (alpha 0.3) of {m}, up to and including this bucket", "unit": "records"},
        {"name": f"{m}_baseline", "group": "baseline", "definition": f"median of {m} over the trailing 24 h, excluding this bucket", "unit": "records"},
        {"name": f"{m}_scale", "group": "baseline", "definition": f"robust spread of {m} over the trailing 24 h: max(1.4826·MAD, sqrt(max(median,1)))", "unit": "records"},
        {"name": f"{m}_z", "group": "deviation", "definition": f"robust z of {m}: (value − trailing 24 h median) / max(1.4826·MAD, sqrt(max(median,1)))", "unit": "z"},
        {"name": f"{m}_delta", "group": "change", "definition": f"{m} minus previous bucket", "unit": "records"},
        {"name": f"{m}_sum_1h", "group": "trailing window", "definition": f"sum of {m} over the trailing 60 min including this bucket", "unit": "records"},
    )],
    {"name": "minutes_since_alert", "group": "label-derived (past only)", "definition": "minutes since the last alert record up to the end of this bucket (capped at 7 days)", "unit": "minutes"},
    {"name": "empty", "group": "data quality", "definition": "1 if the bucket contains no records (logging gap or quiet period)", "unit": "flag"},
    {"name": "hour_utc", "group": "calendar", "definition": "hour of day (UTC) of the bucket start", "unit": "hour"},
    {"name": "dow_utc", "group": "calendar", "definition": "day of week (UTC, Monday=0)", "unit": "day"},
]


def path(res: int):
    return PROCESSED_DIR / f"features_{res}m.parquet"


def _robust(x: pd.Series, win: int) -> tuple[pd.Series, pd.Series, pd.Series]:
    prev = x.shift(1)
    med = prev.rolling(win, min_periods=max(3, win // 4)).median()
    mad = (prev - med).abs().rolling(win, min_periods=max(3, win // 4)).median()
    scale = np.maximum(1.4826 * mad, np.sqrt(np.maximum(med, 1)))
    return med, scale, (x - med) / scale


def build(records_path: str, templates: pd.DataFrame, res: int) -> pd.DataFrame:
    con = duckdb.connect()
    try:
        t_min, t_max = con.execute(f"select min(ts_us), max(ts_us) from read_parquet('{records_path}')").fetchone()
        t0 = (t_min // HOUR_US) * HOUR_US
        bu = res * MIN_US
        n = int((t_max - t0) // bu) + 1
        comp_cols = ", ".join(f"sum((component = '{c}')::int) as comp_{c.lower()}" for c in COMPONENTS)
        sev = ", ".join(f"'{s}'" for s in SEVERE)
        agg = con.execute(f"""
            select (ts_us - {t0}) // {bu} as b, count(*) as events, sum(is_alert::int) as alerts,
                   sum((level in ({sev}))::int) as severe, sum((level in ('FATAL','FAILURE'))::int) as fatal,
                   sum((level = 'WARNING')::int) as warning, sum((level = 'INFO')::int) as info,
                   count(distinct node) as nodes, count(distinct midplane) as midplanes,
                   count(distinct template_id) as templates,
                   sum((parse_status <> 'standard')::int) as nonstandard_parse, {comp_cols},
                   max(case when is_alert then ts_us end) as last_alert_us
            from read_parquet('{records_path}') where ts_us is not null group by b""").fetchdf()
        tb = con.execute(f"""select (ts_us - {t0}) // {bu} as b, template_id, count(*) as c
                             from read_parquet('{records_path}') where ts_us is not null group by b, template_id""").fetchdf()
    finally:
        con.close()
    df = pd.DataFrame({"b": np.arange(n)})
    df = df.merge(agg, on="b", how="left")
    cnt_cols = [c for c in agg.columns if c not in ("b", "last_alert_us")]
    df[cnt_cols] = df[cnt_cols].fillna(0).astype("float32")
    # template entropy
    tot = tb.groupby("b").c.transform("sum")
    p = tb.c / tot
    ent = (-(p * np.log2(p))).groupby(tb.b).sum()
    df["template_entropy"] = df.b.map(ent).fillna(0).astype("float32")
    # new templates
    fs = templates.first_seen_us.dropna().astype("int64")
    nb = ((fs - t0) // bu).value_counts()
    df["new_templates"] = df.b.map(nb).fillna(0).astype("float32")
    # minutes since last alert (causal: last alert time up to end of bucket)
    last = df.last_alert_us.ffill()
    end_us = t0 + (df.b + 1) * bu
    df["minutes_since_alert"] = ((end_us - last) / MIN_US).clip(upper=7 * 1440).fillna(7 * 1440).astype("float32")
    df = df.drop(columns="last_alert_us")
    win = max(1, int(24 * 60 / res))
    w1h = max(1, int(60 / res))
    for m in BASE_METRICS:
        x = df[m].astype("float64")
        med, scale, z = _robust(x, win)
        df[f"{m}_ewma"] = x.ewm(alpha=0.3, adjust=False).mean().astype("float32")
        df[f"{m}_baseline"] = med.astype("float32")
        df[f"{m}_scale"] = pd.Series(scale).astype("float32")
        df[f"{m}_z"] = z.astype("float32")
        df[f"{m}_delta"] = x.diff().fillna(0).astype("float32")
        df[f"{m}_sum_1h"] = x.rolling(w1h, min_periods=1).sum().astype("float32")
    df["empty"] = (df.events == 0).astype("int8")
    start = pd.to_datetime(t0 + df.b * bu, unit="us", utc=True)
    df["hour_utc"] = start.dt.hour.astype("int8")
    df["dow_utc"] = start.dt.dayofweek.astype("int8")
    df.insert(1, "start_us", (t0 + df.b * bu).astype("int64"))
    return df


def build_all(store) -> dict:
    out = {}
    for res in RESOLUTIONS:
        df = build(store.records_path, store.templates, res)
        df.to_parquet(path(res), index=False)
        out[res] = {"rows": int(len(df)), "columns": int(df.shape[1] - 2), "non_empty_buckets": int((df.events > 0).sum())}
    rep = {"engine_version": ENGINE_VERSION, "resolutions": out, "catalog": CATALOG,
           "causality": __doc__.strip(), "dataset_sha256": store.manifest["sha256"], "data_origin": "REAL"}
    json.dump(rep, open(REPORT_DIR / "features.json", "w", encoding="utf-8"), indent=1)
    load.cache_clear()
    return rep


@lru_cache(maxsize=5)
def load(res: int) -> pd.DataFrame:
    return pd.read_parquet(path(res))


def report() -> dict:
    return json.load(open(REPORT_DIR / "features.json", encoding="utf-8"))


def series(res: int, cols: list[str], start_us: int | None, end_us: int | None, max_points: int = 1500) -> dict:
    df = load(res)
    cols = [c for c in cols if c in df.columns]
    if start_us is not None:
        df = df[df.start_us >= start_us]
    if end_us is not None:
        df = df[df.start_us < end_us]
    step = max(1, int(np.ceil(len(df) / max_points)))
    if step > 1:     # downsample for display: max over each group keeps spikes visible
        g = np.arange(len(df)) // step
        d = df.groupby(g).agg({"start_us": "first", **{c: "max" for c in cols}})
    else:
        d = df[["start_us", *cols]]
    d = d.replace([np.inf, -np.inf], np.nan)
    rows = [{"t": iso(r[0]), **{c: (None if pd.isna(v) else round(float(v), 4)) for c, v in zip(cols, r[1:])}}
            for r in d.itertuples(index=False)]
    return {"resolution": res, "columns": cols, "display_step": step,
            "display_note": "max per display group (spikes preserved)" if step > 1 else "full resolution",
            "points": rows, "data_origin": "REAL"}


def preview(res: int, start_us: int | None = None, n: int = 30) -> dict:
    df = load(res)
    if start_us is not None:
        df = df[df.start_us >= start_us]
    d = df.head(n).replace([np.inf, -np.inf], np.nan)
    d.insert(0, "t", d.start_us.map(iso))
    return {"columns": list(d.columns), "rows": json.loads(d.to_json(orient="records"))}


def stats(res: int) -> list[dict]:
    df = load(res)
    out = []
    for c in CATALOG:
        if c["name"] not in df.columns:
            continue
        x = df[c["name"]].replace([np.inf, -np.inf], np.nan).astype("float64")
        out.append({**c, "non_null": int(x.notna().sum()), "mean": round(float(x.mean()), 4),
                    "p50": round(float(x.median()), 4), "p99": round(float(x.quantile(0.99)), 4), "max": round(float(x.max()), 4),
                    "zero_share": round(float((x == 0).mean()), 4)})
    return out
