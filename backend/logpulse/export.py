"""Export cleaned / preprocessed BGL data to CSV for inspection.

Outputs (data/exports/):
  bgl_records_clean.csv           every log line, parsed into fields (4,747,963 rows)
  bgl_records_clean_sample.csv    first 20,000 rows (opens easily in Excel)
  bgl_templates.csv               event templates (Drain) with frequency + alert association
  bgl_window_features_5min.csv    one row per 5-minute window: the engineered features + labels
  DATA_DICTIONARY.md              meaning of every column
"""
from __future__ import annotations

import json

import duckdb
import numpy as np
import pandas as pd
import scipy.sparse as sp

from .analytics.windows import COMPONENTS, W_US, _rolling_sum, _since_last
from .config import CONFIG, DATA_DIR, PROCESSED_DIR
from .ingest.parser import LEVELS

OUT = DATA_DIR / "exports"

RECORD_COLS = ["line_no", "label", "is_alert", "alert_category", "epoch", "date", "timestamp_raw", "event_time",
               "ts_us", "ts_consistent", "node", "node_raw", "rack", "midplane", "node_card", "location_kind",
               "event_type", "component", "level", "message", "event_id", "template_id", "parse_status",
               "parse_confidence", "corrupt_prefix", "raw"]


def export_records():
    src = (PROCESSED_DIR / "records.parquet").as_posix()
    tpl = (PROCESSED_DIR / "templates.parquet").as_posix()
    cols = ", ".join(f"r.{c}" for c in RECORD_COLS)
    q = (f"select {cols}, t.template as event_template from read_parquet('{src}') r "
         f"left join read_parquet('{tpl}') t using (template_id) order by r.line_no")
    con = duckdb.connect()
    con.execute(f"copy ({q}) to '{(OUT / 'bgl_records_clean.csv').as_posix()}' (header, delimiter ',')")
    con.execute(f"copy ({q} limit 20000) to '{(OUT / 'bgl_records_clean_sample.csv').as_posix()}' (header, delimiter ',')")
    con.execute(f"""copy (
        select t.event_id, t.template_id, t.template, t.count as occurrences, t.alert_count, t.alert_ratio,
               t.top_category, t.categories as alert_category_counts,
               f.first_line, f.last_line, f.first_seen_utc, f.last_seen_utc
        from read_parquet('{tpl}') t left join (
          select template_id, min(line_no) first_line, max(line_no) last_line,
                 make_timestamp(min(ts_us)) first_seen_utc, make_timestamp(max(ts_us)) last_seen_utc
          from read_parquet('{src}') group by 1) f using (template_id)
        order by t.count desc) to '{(OUT / 'bgl_templates.csv').as_posix()}' (header, delimiter ',')""")
    con.close()


def export_window_features():
    T = sp.load_npz(PROCESSED_DIR / "window_templates.npz").toarray()
    aux = np.load(PROCESSED_DIR / "window_aux.npz")
    win = pd.read_parquet(PROCESSED_DIR / "windows.parquet")
    tpl = pd.read_parquet(PROCESSED_DIR / "templates.parquet")
    cats = list(json.load(open(PROCESSED_DIR / "manifest.json"))["alert_category_distribution"].keys())
    n = T.shape[0]
    L = CONFIG.lookback_windows
    day = 24 * 60 // CONFIG.window_minutes
    vol = T.sum(1)
    alerts = aux["CT"].sum(1)
    vol_1h = _rolling_sum(vol[:, None], L)[:, 0]
    al_1h = _rolling_sum(alerts[:, None], L)[:, 0]
    T1h = _rolling_sum(T, L)
    disc_end = int(n * CONFIG.discovery_fraction)
    share = T[:disc_end].sum(0) / max(T[:disc_end].sum(), 1)
    rare = np.where((share > 0) & (share < 1e-5))[0]
    first_seen = np.where(T.any(0), np.argmax(T > 0, axis=0), n)
    new_1h = np.array([((first_seen > w - L) & (first_seen <= w)).sum() for w in range(n)])
    p = T1h / np.maximum(vol_1h[:, None], 1)
    with np.errstate(divide="ignore", invalid="ignore"):
        ent = -(np.where(p > 0, p * np.log(p), 0)).sum(1)
    start = aux["t0_us"] + np.arange(n) * W_US
    df = pd.DataFrame({
        "window_id": np.arange(n),
        "window_start_utc": pd.to_datetime(start, unit="us"),
        "window_end_utc": pd.to_datetime(start + W_US, unit="us"),
        "period": win.split.values,
        "total_events": vol.astype(int),
        "alert_events": alerts.astype(int),
        "non_alert_events": (vol - alerts).astype(int),
        "alert_ratio": np.where(vol > 0, alerts / np.maximum(vol, 1), np.nan).round(5),
        "distinct_nodes": aux["nodes"].astype(int),
        "distinct_midplanes": aux["mps"].astype(int),
    })
    for i, l in enumerate(LEVELS):
        df[f"level_{l}"] = aux["LV"][:, i].astype(int)
    for i, c in enumerate(COMPONENTS):
        df[f"component_{c}"] = aux["CP"][:, i].astype(int)
    for i, c in enumerate(cats):
        df[f"alerts_{c}"] = aux["CT"][:, i].astype(int)
    df["events_last_1h"] = vol_1h.astype(int)
    df["alerts_last_1h"] = al_1h.astype(int)
    df["alert_ratio_last_1h"] = np.where(vol_1h > 0, al_1h / np.maximum(vol_1h, 1), np.nan).round(5)
    df["volume_vs_1h_avg"] = ((vol + 1) / (vol_1h / L + 1)).round(4)
    df["minutes_since_last_alert"] = (_since_last(alerts, 7 * day) * CONFIG.window_minutes).astype(int)
    df["incidents_last_24h"] = _rolling_sum(aux["onset"].astype(np.float32)[:, None], day)[:, 0].astype(int)
    df["alerts_last_24h"] = _rolling_sum(alerts[:, None], day)[:, 0].astype(int)
    df["new_templates_last_1h"] = new_1h
    df["rare_templates_last_1h"] = (T1h[:, rare] > 0).sum(1)
    df["template_entropy_last_1h"] = ent.round(4)
    top = np.argsort(-T[:disc_end].sum(0))[: CONFIG.top_templates]
    tcols = pd.DataFrame({f"count_E{t + 1}": T[:, t].astype(int) for t in sorted(top)})
    df = pd.concat([df, tcols], axis=1)
    df["label_incident_onset_in_window"] = win.onset.values.astype(int)
    df["label_major_incident_onset_in_window"] = win.onset_major.values.astype(int)
    df["target_major_onset_next_60min"] = win.y.values.astype(int)
    df.to_csv(OUT / "bgl_window_features_5min.csv", index=False)
    return df, tpl, top


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    export_records()
    df, tpl, top = export_window_features()
    print("records + templates + window features exported to", OUT, "window cols:", df.shape)


if __name__ == "__main__":
    main()
