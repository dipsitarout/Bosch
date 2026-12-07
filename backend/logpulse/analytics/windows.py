"""Event loading, time-window aggregation, incident construction and feature building.

Design
------
* Canonical time is UTC microseconds (epoch + local microsecond fraction).
* The timeline is cut into fixed windows (default 5 min). Each window holds
  per-template / per-level / per-component / per-alert-category counts.
* INCIDENT  = maximal group of alert records where consecutive alerts (any
  category) are < `episode_gap` apart. Its first record is the incident ONSET.
* EPISODE   = same, but computed per alert category (used for relationship mining).
* Prediction target y[t] = 1 iff an incident ONSET occurs in windows (t, t+H].
  Features for window t only use windows <= t, so there is no look-ahead.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import duckdb
import numpy as np
import pandas as pd

from ..config import CONFIG, PROCESSED_DIR
from ..ingest.parser import LEVELS

COMPONENTS = ["KERNEL", "APP", "DISCOVERY", "MMCS", "HARDWARE", "MONITOR", "LINKCARD", "CMCS", "BGLMASTER", "SERV_NET"]
W_US = CONFIG.window_minutes * 60 * 1_000_000


def load_events(path=None) -> pd.DataFrame:
    path = path or PROCESSED_DIR / "records.parquet"
    con = duckdb.connect()
    df = con.sql(
        f"""select line_no, ts_us, template_id, alert_category, level, component, midplane, node, is_alert
            from read_parquet('{path.as_posix()}') where ts_us is not null order by ts_us, line_no"""
    ).fetchdf()
    con.close()
    return df


@dataclass
class WindowData:
    t0_us: int
    n: int
    T: np.ndarray        # (n, n_templates) template counts
    LV: np.ndarray       # (n, 6) level counts
    CP: np.ndarray       # (n, n_components)
    CT: np.ndarray       # (n, n_categories) alert category counts
    nodes: np.ndarray    # distinct nodes per window
    mps: np.ndarray      # distinct midplanes per window
    categories: list
    n_templates: int

    @property
    def volume(self) -> np.ndarray:
        return self.T.sum(1)

    @property
    def alerts(self) -> np.ndarray:
        return self.CT.sum(1)

    def start_us(self, w) -> np.ndarray:
        return self.t0_us + np.asarray(w, dtype=np.int64) * W_US


def build_windows(ev: pd.DataFrame, n_templates: int, categories: list, t0_us: Optional[int] = None,
                  n: Optional[int] = None) -> WindowData:
    t0 = int(t0_us if t0_us is not None else (ev.ts_us.min() // W_US) * W_US)
    w = ((ev.ts_us.values - t0) // W_US).astype(np.int64)
    n = int(n if n is not None else w.max() + 1)
    keep = (w >= 0) & (w < n)
    w = w[keep]
    e = ev[keep]

    def mat(codes: np.ndarray, k: int) -> np.ndarray:
        ok = codes >= 0
        flat = np.bincount(w[ok] * k + codes[ok], minlength=n * k)
        return flat.reshape(n, k).astype(np.float32)

    tid = e.template_id.fillna(-1).astype(np.int64).values
    tid[tid >= n_templates] = -1
    lv = pd.Categorical(e.level, categories=list(LEVELS)).codes.astype(np.int64)
    cp = pd.Categorical(e.component, categories=COMPONENTS).codes.astype(np.int64)
    ct = pd.Categorical(e.alert_category, categories=categories).codes.astype(np.int64)
    nodes = pd.Series(e.node.values).groupby(w).nunique()
    mps = pd.Series(e.midplane.values).groupby(w).nunique()
    nn = np.zeros(n, np.float32); nn[nodes.index.values] = nodes.values
    nm = np.zeros(n, np.float32); nm[mps.index.values] = mps.values
    return WindowData(t0, n, mat(tid, n_templates), mat(lv, len(LEVELS)), mat(cp, len(COMPONENTS)),
                      mat(ct, len(categories)), nn, nm, list(categories), n_templates)


def build_incidents(ev: pd.DataFrame, gap_minutes: int, by_category: bool = False) -> pd.DataFrame:
    """Group alert records into incidents (global) or episodes (per category)."""
    a = ev[ev.is_alert == True]  # noqa: E712
    gap = gap_minutes * 60 * 1_000_000
    groups = []
    iters = a.groupby("alert_category", sort=True) if by_category else [(None, a)]
    for cat, g in iters:
        t = g.ts_us.values
        brk = np.r_[True, np.diff(t) > gap]
        gid = np.cumsum(brk) - 1
        g = g.assign(_gid=gid)
        for k, s in g.groupby("_gid", sort=True):
            cats = s.alert_category.value_counts()
            mpc = s.midplane.dropna().value_counts()
            lv_rank = s.level.map({l: i for i, l in enumerate(LEVELS)}).max()
            groups.append({
                "category": cat if by_category else cats.index[0],
                "start_us": int(s.ts_us.iloc[0]), "end_us": int(s.ts_us.iloc[-1]),
                "n_records": int(len(s)),
                "n_nodes": int(s.node.nunique()),
                "n_midplanes": int(s.midplane.nunique()),
                "categories": {str(k): int(v) for k, v in cats.items()},
                "midplanes": {str(k): int(v) for k, v in mpc.head(12).items()},
                "first_line": int(s.line_no.iloc[0]), "last_line": int(s.line_no.iloc[-1]),
                "max_level": LEVELS[int(lv_rank)] if pd.notna(lv_rank) else None,
                "top_templates": {int(k): int(v) for k, v in s.template_id.value_counts().head(8).items()},
            })
    df = pd.DataFrame(groups).sort_values("start_us").reset_index(drop=True)
    prefix = "EP" if by_category else "INC"
    df.insert(0, "id", [f"{prefix}-{i + 1:04d}" for i in range(len(df))])
    df["duration_s"] = (df.end_us - df.start_us) / 1e6
    return df


def onset_vector(incidents: pd.DataFrame, t0_us: int, n: int) -> np.ndarray:
    o = np.zeros(n, np.int8)
    w = (incidents.start_us.values - t0_us) // W_US
    w = w[(w >= 0) & (w < n)]
    o[w] = 1
    return o


def future_label(onset: np.ndarray, horizon_w: int) -> np.ndarray:
    """y[t] = 1 iff any onset in (t, t+horizon_w]."""
    c = np.r_[0, np.cumsum(onset)]
    n = len(onset)
    idx = np.arange(n)
    hi = np.minimum(idx + horizon_w, n - 1)
    return ((c[hi + 1] - c[idx + 1]) > 0).astype(np.int8)


def _rolling_sum(x: np.ndarray, L: int) -> np.ndarray:
    c = np.cumsum(x, axis=0, dtype=np.float64)
    out = c.copy()
    out[L:] = c[L:] - c[:-L]
    return out.astype(np.float32)


def _since_last(flag: np.ndarray, cap: int) -> np.ndarray:
    """Windows elapsed since the last window (<= t) where flag>0; capped."""
    n = len(flag)
    idx = np.arange(n)
    last = np.where(flag > 0, idx, -1)
    last = np.maximum.accumulate(last)
    d = np.where(last < 0, cap, idx - last)
    return np.minimum(d, cap).astype(np.float32)


class FeatureBuilder:
    """Turns WindowData into a model matrix. Fitted vocabulary is stored with the model."""

    def __init__(self, template_cols: list[int], rare_templates: list[int], template_names: dict[int, str],
                 categories: list[str], lookback: int):
        self.template_cols = list(template_cols)
        self.rare_templates = list(rare_templates)
        self.template_names = template_names
        self.categories = list(categories)
        self.L = lookback

    def names(self) -> list[str]:
        n = []
        n += [f"tpl_now:E{t + 1}" for t in self.template_cols]
        n += [f"tpl_1h:E{t + 1}" for t in self.template_cols]
        n += [f"level_now:{l}" for l in LEVELS] + [f"level_1h:{l}" for l in LEVELS]
        n += [f"comp_1h:{c}" for c in COMPONENTS]
        n += [f"alerts_1h:{c}" for c in self.categories]
        n += ["volume_now", "volume_1h", "volume_ratio", "nodes_now", "midplanes_now", "rare_tpl_1h",
              "entropy_1h", "since_last_alert", "since_last_incident", "incidents_24h", "alerts_24h"]
        return n

    def transform(self, wd: WindowData, onset: Optional[np.ndarray] = None) -> np.ndarray:
        L = self.L
        T = wd.T
        Tl = _rolling_sum(T, L)
        cur = np.log1p(T[:, self.template_cols])
        look = np.log1p(Tl[:, self.template_cols])
        lv_now = np.log1p(wd.LV)
        lv_look = np.log1p(_rolling_sum(wd.LV, L))
        cp_look = np.log1p(_rolling_sum(wd.CP, L))
        # align category columns to the fitted vocabulary
        ct = np.zeros((wd.n, len(self.categories)), np.float32)
        pos = {c: i for i, c in enumerate(wd.categories)}
        for j, c in enumerate(self.categories):
            if c in pos:
                ct[:, j] = wd.CT[:, pos[c]]
        ct_look = np.log1p(_rolling_sum(ct, L))
        vol = T.sum(1)
        vol_look = Tl.sum(1)
        ratio = (vol + 1) / (vol_look / L + 1)
        rare = (Tl[:, self.rare_templates] > 0).sum(1) if self.rare_templates else np.zeros(wd.n)
        p = Tl / np.maximum(vol_look[:, None], 1)
        with np.errstate(divide="ignore", invalid="ignore"):
            ent = -(np.where(p > 0, p * np.log(p), 0)).sum(1)
        alerts = ct.sum(1)
        cap = 7 * 24 * 60 // CONFIG.window_minutes
        since_alert = np.log1p(_since_last(alerts, cap))
        if onset is None:
            onset = np.zeros(wd.n, np.int8)
        since_inc = np.log1p(_since_last(onset, cap))
        day = 24 * 60 // CONFIG.window_minutes
        inc24 = _rolling_sum(onset.astype(np.float32)[:, None], day)[:, 0]
        al24 = np.log1p(_rolling_sum(alerts[:, None], day)[:, 0])
        extra = np.column_stack([np.log1p(vol), np.log1p(vol_look), np.log(ratio), np.log1p(wd.nodes),
                                 np.log1p(wd.mps), rare, ent, since_alert, since_inc, inc24, al24])
        X = np.hstack([cur, look, lv_now, lv_look, cp_look, ct_look, extra]).astype(np.float32)
        return X
