"""Template inspection for the Drain3 templates: parameters, first / latest occurrence, novelty."""
from __future__ import annotations

import json
import re
from collections import Counter
from functools import lru_cache

import numpy as np
import pandas as pd

from ..config import MODEL_DIR
from ..store import iso

DAY_US = 86_400_000_000
_PH = re.compile(r"<(?:LOC|IP|MAC|HEX|PATH|NUM|\*)>")


def _discovery_end(store) -> int:
    return int(store.summary["discovery_end_us"])


def drain3_parameters() -> dict:
    st = json.load(open(MODEL_DIR / "drain3_state.json", encoding="utf-8"))
    return {"parameters": st["parameters"], "change_log": st["change_log"],
            "n_distinct_masked_messages": st["n_distinct_masked_messages"], "n_clusters": len(st["clusters"])}


def _novelty(first_us, disc_end, t_end) -> str:
    if first_us is None or pd.isna(first_us):
        return "unknown"
    if first_us >= disc_end:
        return "NOVEL (first seen in evaluation period)"
    if first_us >= disc_end - 7 * DAY_US:
        return "RECENT (first seen in last 7 days of discovery period)"
    return "ESTABLISHED"


@lru_cache(maxsize=1)
def _activity(records_path: str) -> pd.DataFrame:
    import duckdb
    con = duckdb.connect()
    try:
        return con.execute(f"select template_id, count(distinct ts_us // {DAY_US}) as active_days, "
                           f"count(distinct node) as nodes, count(distinct component) as components "
                           f"from read_parquet('{records_path}') group by template_id").fetchdf().set_index("template_id")
    finally:
        con.close()


def table(store) -> list[dict]:
    T = store.templates.copy()
    act = _activity(store.records_path)
    de, te = _discovery_end(store), int(store.summary["t_end_us"])
    rows = []
    for r in T.itertuples():
        a = act.loc[r.template_id] if r.template_id in act.index else None
        rows.append({
            "template_id": int(r.template_id), "event_id": r.event_id, "template": r.template,
            "count": int(r.count), "alert_count": int(r.alert_count), "alert_ratio": round(float(r.alert_ratio), 4),
            "top_category": r.top_category, "n_parameters": len(_PH.findall(r.template)),
            "drain3_cluster_id": int(r.drain3_cluster_id), "drain3_distinct_messages": int(r.drain3_distinct_messages),
            "first_seen": iso(r.first_seen_us), "first_line": None if pd.isna(r.first_line) else int(r.first_line),
            "last_seen": iso(r.last_seen_us), "last_line": None if pd.isna(r.last_line) else int(r.last_line),
            "active_days": int(a.active_days) if a is not None else 0, "nodes": int(a.nodes) if a is not None else 0,
            "novelty": _novelty(r.first_seen_us, de, te),
        })
    return rows


def summary(store) -> dict:
    rows = table(store)
    T = store.templates
    de = _discovery_end(store)
    first = T.first_seen_us.dropna().astype("int64").sort_values().to_numpy()
    t0 = int(store.summary["t0_us"])
    days = np.arange(0, int((store.summary["t_end_us"] - t0) // DAY_US) + 2)
    cum = np.searchsorted(first, t0 + days * DAY_US, side="right")
    nov = Counter(r["novelty"].split(" ")[0] for r in rows)
    return {
        "engine": drain3_parameters(),
        "n_templates": len(rows),
        "novelty_counts": dict(nov),
        "discovery_end": iso(de),
        "discovery_curve": [{"t": iso(t0 + int(d) * DAY_US), "templates_seen": int(c)} for d, c in zip(days, cum)],
        "coverage": {
            "templates_covering_90pct_records": int(np.searchsorted(np.cumsum(np.sort(T["count"].to_numpy())[::-1]) / T["count"].sum(), 0.9) + 1),
            "singleton_templates": int((T["count"] == 1).sum()),
            "templates_with_alerts": int((T.alert_count > 0).sum()),
        },
        "data_origin": "REAL",
    }


def _template_regex(template: str) -> tuple[re.Pattern, list[str]]:
    toks = template.split()
    names, parts = [], []
    for t in toks:
        if _PH.search(t):
            seg, last = "", 0
            for m in _PH.finditer(t):
                seg += re.escape(t[last:m.start()]) + r"(.+?)"
                names.append(m.group(0))
                last = m.end()
            seg += re.escape(t[last:])
            parts.append(seg)
        else:
            parts.append(re.escape(t))
    return re.compile(r"^\s*" + r"\s+".join(parts) + r"\s*$"), names


def detail(store, event_id: str, sample: int = 400) -> dict:
    tid = int(event_id[1:]) - 1
    if tid not in store.templates.index:
        raise KeyError(event_id)
    row = next(r for r in table(store) if r["template_id"] == tid)
    t = store.templates.loc[tid]
    q = store.query(f"select line_no, ts_us, node, component, level, alert_category, message from read_parquet('{store.records_path}') "
                    f"where template_id = ? using sample reservoir({int(sample)} rows) repeatable (42)", [tid])
    rx, names = _template_regex(t.template)
    vals: list[list[str]] = [[] for _ in names]
    matched = 0
    for msg in q.message.fillna(""):
        m = rx.match(msg)
        if m:
            matched += 1
            for i, v in enumerate(m.groups()):
                vals[i].append(v)
    params = []
    for i, (nm, vs) in enumerate(zip(names, vals)):
        c = Counter(vs)
        params.append({"position": i, "type": nm, "distinct_in_sample": len(c),
                       "top_values": [{"value": v, "count": n} for v, n in c.most_common(6)],
                       "constant_in_sample": len(c) == 1})
    daily = store.query(f"select ts_us // {DAY_US} as d, count(*) as n, sum(is_alert::int) as alerts "
                        f"from read_parquet('{store.records_path}') where template_id = ? group by d order by d", [tid])
    first = store.records("template_id = ?", [tid], limit=3, order="ts_us, line_no")
    last = store.records("template_id = ?", [tid], limit=2, order="ts_us desc, line_no desc")
    return {
        **row,
        "categories": json.loads(t.categories) if isinstance(t.categories, str) else {},
        "parameters": params,
        "parameter_sample": {"records_sampled": int(len(q)), "matched_template": matched,
                             "method": "regex built from the template; each placeholder captures one value"},
        "daily": [{"t": iso(int(d) * DAY_US), "count": int(n), "alerts": int(a)} for d, n, a in daily.itertuples(index=False)],
        "first_records": first, "latest_records": last,
        "data_origin": "REAL",
    }
