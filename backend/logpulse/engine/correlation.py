"""PART 6 — Event correlation engine (REAL BGL data).

EVENTS AND ENTITIES
  T:E<n>   template (Drain3 event)          C:<cat>  alert category        M:<midplane>  midplane (node level)
  K:<comp> component                        P:<id>   repeated pattern

METHODS (all mined on the DISCOVERY period = first half of the timeline; each result is re-tested on the
EVALUATION period and stored with `replicated` = true/false)
  1 temporal     templates present in the same 5-min window more often than chance — phi coefficient,
                 one-sided Fisher exact test, Benjamini–Hochberg q < 0.01, ≥ 10 shared windows, phi ≥ 0.3
  2 sequence     an episode start of A is followed by an episode start of B within 5 min — binomial test against
                 B's rate in active 5-min windows, BH q < 0.01, ≥ 5 hits, lift ≥ 3, P(B | A) ≥ 0.1
                 (an "episode start" = first record of a template after ≥ 5 min of silence; collapses bursts)
  3 category     the same sequence test on alert categories with a 60-min window
  4 node         midplanes that emit alert records in the same 5-min window — phi, Fisher, BH, ≥ 5 shared, phi ≥ 0.3
  5 component    lagged Pearson correlation (lags −30…+30 min) of log(1 + records) per component on 5-min buckets;
                 |r| ≥ 0.3 at the best lag
  6 parameter    templates whose messages carry the SAME parameter value (IP address, file path, hardware location,
                 job id) — Jaccard overlap of value sets ≥ 0.1 and ≥ 3 shared values; generic values used by > 25
                 templates are ignored
  7 pattern      repeated n-grams (n = 2, 3) of distinct episode starts spanning ≤ 10 min, seen ≥ 5 times on ≥ 3 days
  8 window       common abnormal windows: 5-min buckets where ≥ 3 abnormal sources coincide (5 anomaly detectors +
                 10 components with robust z ≥ 4); sources that are abnormal together are linked (Jaccard ≥ 0.2)

EVERY CORRELATION STORES: source event, related event, time difference (median, seconds; positive = related comes
after source), method, score (+ score name), supporting evidence (counts, test statistics, example instances),
relationship type, replicated flag.

Correlation is association. Nothing in this module establishes that one event causes another.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from functools import lru_cache

import duckdb
import networkx as nx
import numpy as np
import pandas as pd
from scipy.stats import binom, hypergeom

from ..analytics.relations import bh
from ..analytics.windows import COMPONENTS
from ..config import PROCESSED_DIR, REPORT_DIR
from ..store import iso
from . import ENGINE_VERSION
from . import anomaly as A
from . import features as F

MIN_US, BU = 60_000_000, 300_000_000
CAP = 4000                    # max stored correlations per method (strongest first); total significant count is reported
CAUSAL_NOTE = "Association only — this does not show that one event causes the other."
REL = {
    "temporal": "co-occurs in the same 5-min window",
    "sequence": "tends to be followed by (within 5 min)",
    "category": "alert category tends to be followed by (within 60 min)",
    "node": "midplanes alert in the same 5-min window",
    "component": "component activity moves together",
    "parameter": "shares parameter values",
    "pattern": "consecutive members of a repeated pattern",
    "window": "abnormal in the same windows",
}


def _con():
    return duckdb.connect()


def _phi(n, na, nb, nab):
    den = np.sqrt(na * nb * (n - na) * (n - nb))
    return np.divide(n * nab - na * nb, den, out=np.zeros_like(den, dtype=float), where=den > 0)


# ---------------------------------------------------------------------------- 1 & 4: co-occurrence
def _cooccur(pairs_df: pd.DataFrame, key: str, lo: int, hi: int, min_shared: int, min_phi: float, q_max=0.01,
             keep: pd.DataFrame | None = None) -> pd.DataFrame:
    """pairs_df: rows (b, key, first_us) of presence; returns pair stats in period [lo, hi)."""
    d = pairs_df[(pairs_df.first_us >= lo) & (pairs_df.first_us < hi)]
    buckets = d.b.unique()
    n = len(buckets)
    items = d[key].value_counts()
    items = items[items >= max(3, min_shared)].index
    d = d[d[key].isin(items)]
    bi = {b: i for i, b in enumerate(np.sort(buckets))}
    ii = {t: i for i, t in enumerate(items)}
    import scipy.sparse as sp
    X = sp.csr_matrix((np.ones(len(d)), (d.b.map(bi), d[key].map(ii))), shape=(n, len(items)))
    co = (X.T @ X).toarray()
    na = np.diag(co).copy()
    iu = np.triu_indices(len(items), 1)
    nab = co[iu]
    m = nab >= (1 if keep is not None else min_shared)
    a_idx, b_idx, nab = iu[0][m], iu[1][m], nab[m]
    phi = _phi(n, na[a_idx], na[b_idx], nab)
    p = hypergeom.sf(nab - 1, n, na[a_idx], na[b_idx])
    out = pd.DataFrame({"a": np.asarray(items)[a_idx], "b": np.asarray(items)[b_idx], "n_a": na[a_idx], "n_b": na[b_idx],
                        "shared": nab, "phi": phi, "p": p, "windows": n})
    if keep is not None:
        return out
    out["q"] = bh(out.p.to_numpy()) if len(out) else []
    return out[(out.phi >= min_phi) & (out.q < q_max)]


def _cooccur_dt(pairs_df, sel: pd.DataFrame, key: str, lo: int, hi: int, n_inst: int = 5):
    d = pairs_df[(pairs_df.first_us >= lo) & (pairs_df.first_us < hi)].set_index(["b", key]).first_us
    by_item = defaultdict(dict)
    for (b, t), f in d.items():
        by_item[t][b] = f
    dts, inst = [], []
    for a, b in zip(sel.a, sel.b):
        A_, B_ = by_item[a], by_item[b]
        common = sorted(set(A_) & set(B_))
        diffs = [B_[c] - A_[c] for c in common]
        dts.append(float(np.median(diffs)) / 1e6 if diffs else 0.0)
        idx = np.linspace(0, len(common) - 1, min(n_inst, len(common))).astype(int) if common else []
        inst.append([{"a_us": int(A_[common[k]]), "b_us": int(B_[common[k]])} for k in idx])
    return dts, inst


# ---------------------------------------------------------------------------- 2 & 3: sequences
def _seq(starts: dict, active_units: dict, lo: int, hi: int, window_us: int, min_ep: int, min_hits: int,
         min_lift: float, min_cond: float, q_max=0.01, only_pairs=None) -> pd.DataFrame:
    """starts: key -> sorted np.array of episode-start times. active_units: key -> share of active windows containing a start."""
    S = {k: v[(v >= lo) & (v < hi)] for k, v in starts.items()}
    keys = [k for k, v in S.items() if len(v) >= (1 if only_pairs is not None else min_ep)]
    rows = []
    pairs = only_pairs if only_pairs is not None else [(a, b) for a in keys for b in keys if a != b]
    for a, b in pairs:
        ta, tb = S.get(a, np.array([])), S.get(b, np.array([]))
        if not len(ta) or not len(tb):
            rows.append((a, b, len(ta), 0, np.nan, 1.0, np.nan))
            continue
        j = np.searchsorted(tb, ta, side="right")
        ok = j < len(tb)
        lag = np.full(len(ta), np.inf)
        lag[ok] = tb[j[ok]] - ta[ok]
        hit = lag <= window_us
        k = int(hit.sum())
        q = active_units.get(b, 0.0)
        p = binom.sf(k - 1, len(ta), q) if q > 0 and k > 0 else 1.0
        rows.append((a, b, len(ta), k, float(np.median(lag[hit])) / 1e6 if k else np.nan, p, q))
    out = pd.DataFrame(rows, columns=["a", "b", "n_a", "hits", "lag_s", "p", "base"])
    out["cond"] = out.hits / out.n_a.clip(lower=1)
    out["lift"] = np.divide(out.cond, out.base, out=np.zeros(len(out)), where=out.base.to_numpy() > 0)
    if only_pairs is not None:
        return out
    out["q"] = bh(out.p.to_numpy()) if len(out) else []
    return out[(out.hits >= min_hits) & (out.lift >= min_lift) & (out.cond >= min_cond) & (out.q < q_max)]


def _seq_instances(starts, a, b, lo, hi, window_us, n=5):
    ta = starts[a][(starts[a] >= lo) & (starts[a] < hi)]
    tb = starts[b]
    j = np.searchsorted(tb, ta, side="right")
    ok = j < len(tb)
    res = [(int(t), int(tb[jj])) for t, jj, o in zip(ta, j, ok) if o and tb[jj] - t <= window_us]
    idx = np.linspace(0, len(res) - 1, min(n, len(res))).astype(int) if res else []
    return [{"a_us": res[i][0], "b_us": res[i][1]} for i in idx]


# ---------------------------------------------------------------------------- build
def build(store) -> dict:
    rp = store.records_path
    disc = int(store.summary["discovery_end_us"])
    t_end = int(store.summary["t_end_us"]) + BU
    t_min = int(store.summary["t0_us"])
    con = _con()
    tpl = store.templates
    eid = lambda t: f"T:{tpl.loc[int(t)].event_id}"
    corr: list[dict] = []

    def add(method, src, rel, dt_s, score, score_name, evidence, replicated, instances, extra=None):
        corr.append({"method": method, "source": src, "related": rel, "delta_t_s": None if dt_s is None or dt_s != dt_s else round(float(dt_s), 1),
                     "score": round(float(score), 4), "score_name": score_name, "relationship_type": REL[method],
                     "evidence": evidence, "instances": instances, "replicated": replicated, **(extra or {})})

    # ---------------- presence tables
    tp = con.execute(f"select (ts_us - {t_min}) // {BU} b, template_id t, min(ts_us) first_us from read_parquet('{rp}') "
                     f"where ts_us is not null group by b, t").fetchdf()
    mp = con.execute(f"select (ts_us - {t_min}) // {BU} b, midplane m, min(ts_us) first_us from read_parquet('{rp}') "
                     f"where is_alert and midplane is not null group by b, m").fetchdf()
    # ---------------- 1 temporal
    sel = _cooccur(tp, "t", t_min, disc, 10, 0.3)
    n_sig_temporal = int(len(sel))
    sel = sel.sort_values("phi", ascending=False).head(CAP)
    ev = _cooccur(tp, "t", disc, t_end, 10, 0.3, keep=sel).set_index(["a", "b"])
    dts, inst = _cooccur_dt(tp, sel, "t", t_min, disc)
    for (r, dt, ins) in zip(sel.itertuples(), dts, inst):
        e = ev.loc[(r.a, r.b)] if (r.a, r.b) in ev.index else None
        rep = bool(e is not None and e.phi >= 0.2 and e.shared >= 3)
        s_, r_ = (eid(r.a), eid(r.b)) if dt >= 0 else (eid(r.b), eid(r.a))
        add("temporal", s_, r_, abs(dt), r.phi, "phi coefficient",
            {"shared_windows": int(r.shared), "windows_with_source": int(r.n_a if dt >= 0 else r.n_b), "windows_with_related": int(r.n_b if dt >= 0 else r.n_a),
             "active_windows": int(r.windows), "fisher_p": float(r.p), "bh_q": float(r.q),
             "evaluation": None if e is None else {"phi": round(float(e.phi), 3), "shared_windows": int(e.shared)}},
            rep, [{"a_us": i["a_us"], "b_us": i["b_us"]} if dt >= 0 else {"a_us": i["b_us"], "b_us": i["a_us"]} for i in ins])
    # ---------------- 2 sequence (templates)
    ep = con.execute(f"""with x as (select template_id t, ts_us, lag(ts_us) over (partition by template_id order by ts_us, line_no) p
                         from read_parquet('{rp}') where ts_us is not null)
                         select t, ts_us from x where p is null or ts_us - p > {BU} order by ts_us""").fetchdf()
    starts = {int(t): g.ts_us.to_numpy("int64") for t, g in ep.groupby("t")}

    def active_share(st: dict, unit_us: int, lo: int, hi: int, act_units: np.ndarray):
        act = set(act_units)
        out = {}
        for k, v in st.items():
            u = set(((v[(v >= lo) & (v < hi)] - t_min) // unit_us).tolist()) & act
            out[k] = len(u) / max(1, len(act))
        return out

    act5 = tp[(tp.first_us >= t_min) & (tp.first_us < disc)].b.unique()
    act5e = tp[tp.first_us >= disc].b.unique()
    base_d = active_share(starts, BU, t_min, disc, act5)
    base_e = active_share(starts, BU, disc, t_end, act5e)
    s = _seq(starts, base_d, t_min, disc, BU, 10, 5, 3.0, 0.1)
    n_sig_sequence = int(len(s))
    s = s.sort_values("lift", ascending=False).head(CAP)
    se = _seq(starts, base_e, disc, t_end, BU, 10, 5, 3.0, 0.1, only_pairs=list(zip(s.a, s.b))).set_index(["a", "b"])
    for r in s.itertuples():
        e = se.loc[(r.a, r.b)]
        rep = bool(e.hits >= 3 and e.lift >= 2)
        add("sequence", eid(r.a), eid(r.b), r.lag_s, r.lift, "lift over base rate",
            {"source_episodes": int(r.n_a), "followed_within_5min": int(r.hits), "p_related_given_source": round(float(r.cond), 3),
             "base_rate": round(float(r.base), 4), "binomial_p": float(r.p), "bh_q": float(r.q),
             "evaluation": {"source_episodes": int(e.n_a), "followed": int(e.hits), "lift": round(float(e.lift), 2)}},
            rep, _seq_instances(starts, r.a, r.b, t_min, disc, BU))
    # ---------------- 3 category
    cep = con.execute(f"""with x as (select alert_category c, ts_us, lag(ts_us) over (partition by alert_category order by ts_us, line_no) p
                          from read_parquet('{rp}') where is_alert and ts_us is not null)
                          select c, ts_us from x where p is null or ts_us - p > {BU} order by ts_us""").fetchdf()
    cst = {c: g.ts_us.to_numpy("int64") for c, g in cep.groupby("c")}
    HU = 60 * MIN_US
    acth = np.unique((tp[(tp.first_us < disc)].first_us - t_min) // HU)
    acthe = np.unique((tp[(tp.first_us >= disc)].first_us - t_min) // HU)
    cb_d, cb_e = active_share(cst, HU, t_min, disc, acth), active_share(cst, HU, disc, t_end, acthe)
    cs = _seq(cst, cb_d, t_min, disc, HU, 5, 3, 2.0, 0.1)
    cse = _seq(cst, cb_e, disc, t_end, HU, 5, 3, 2.0, 0.1, only_pairs=list(zip(cs.a, cs.b))).set_index(["a", "b"])
    for r in cs.itertuples():
        e = cse.loc[(r.a, r.b)]
        add("category", f"C:{r.a}", f"C:{r.b}", r.lag_s, r.lift, "lift over base rate",
            {"source_episodes": int(r.n_a), "followed_within_60min": int(r.hits), "p_related_given_source": round(float(r.cond), 3),
             "base_rate": round(float(r.base), 4), "binomial_p": float(r.p), "bh_q": float(r.q),
             "evaluation": {"source_episodes": int(e.n_a), "followed": int(e.hits), "lift": round(float(e.lift), 2)}},
            bool(e.hits >= 2 and e.lift >= 1.5), _seq_instances(cst, r.a, r.b, t_min, disc, HU))
    # ---------------- 4 node (midplanes)
    ns = _cooccur(mp, "m", t_min, disc, 5, 0.3).sort_values("phi", ascending=False).head(800)
    ne = _cooccur(mp, "m", disc, t_end, 5, 0.3, keep=ns).set_index(["a", "b"])
    dts, inst = _cooccur_dt(mp, ns, "m", t_min, disc)
    for r, dt, ins in zip(ns.itertuples(), dts, inst):
        e = ne.loc[(r.a, r.b)] if (r.a, r.b) in ne.index else None
        same_rack = r.a.split("-")[0] == r.b.split("-")[0]
        s_, r_ = (r.a, r.b) if dt >= 0 else (r.b, r.a)
        add("node", f"M:{s_}", f"M:{r_}", abs(dt), r.phi, "phi coefficient",
            {"shared_alert_windows": int(r.shared), "alert_windows": int(r.windows), "fisher_p": float(r.p), "bh_q": float(r.q),
             "same_rack": same_rack, "evaluation": None if e is None else {"phi": round(float(e.phi), 3), "shared_windows": int(e.shared)}},
            bool(e is not None and e.phi >= 0.2 and e.shared >= 3),
            [{"a_us": i["a_us"], "b_us": i["b_us"]} if dt >= 0 else {"a_us": i["b_us"], "b_us": i["a_us"]} for i in ins])
    # ---------------- 5 component (lagged correlation)
    f5 = F.load(5)
    lags = range(-6, 7)
    for period, (lo, hi) in (("d", (t_min, disc)), ):
        pass
    D = f5[f5.start_us < disc]
    E = f5[f5.start_us >= disc]
    comps = [c for c in COMPONENTS if D[f"comp_{c.lower()}"].sum() >= 50]

    def lagcorr(X, a, b):
        xa, xb = np.log1p(X[f"comp_{a.lower()}"].to_numpy("float64")), np.log1p(X[f"comp_{b.lower()}"].to_numpy("float64"))
        best = (0.0, 0)
        for L in lags:
            if L >= 0:
                u, v = xa[: len(xa) - L], xb[L:]
            else:
                u, v = xa[-L:], xb[: len(xb) + L]
            if u.std() == 0 or v.std() == 0:
                continue
            r = float(np.corrcoef(u, v)[0, 1])
            if abs(r) > abs(best[0]):
                best = (r, L)
        return best
    for i_, a in enumerate(comps):
        for b in comps[i_ + 1:]:
            r, L = lagcorr(D, a, b)
            if abs(r) < 0.3:
                continue
            re, Le = lagcorr(E, a, b)
            s_, r_ = (a, b) if L >= 0 else (b, a)
            xa = np.log1p(D[f"comp_{s_.lower()}"].to_numpy()) + np.log1p(D[f"comp_{r_.lower()}"].to_numpy())
            top = np.argsort(-xa)[:5]
            add("component", f"K:{s_}", f"K:{r_}", abs(L) * 300, abs(r), "|Pearson r| at best lag",
                {"pearson_r": round(r, 3), "best_lag_buckets": L, "lag_minutes": abs(L) * 5, "buckets": int(len(D)),
                 "evaluation": {"pearson_r": round(re, 3), "best_lag_buckets": Le}},
                bool(abs(re) >= 0.2 and np.sign(re) == np.sign(r)),
                [{"a_us": int(D.start_us.iat[k]), "b_us": int(D.start_us.iat[k]) + abs(L) * BU} for k in sorted(top)])
    # ---------------- 6 shared parameter
    rx = r"(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})|(/[A-Za-z0-9_.\-]{2,}(?:/[A-Za-z0-9_.\-]+)+)|(R[0-9A-F]{2}-M[0-9](?:-[A-Z0-9:]+)+)|(job [0-9]+)"
    pv = con.execute(f"""select template_id t, v, min(ts_us) first_us, count(*) n,
                         case when v like 'job %' then 'job id' when v like 'R%' then 'hardware location'
                              when v like '/%' then 'file path' else 'IP address' end vtype
                         from (select template_id, ts_us, unnest(regexp_extract_all(message, '{rx}')) v
                               from read_parquet('{rp}') where ts_us is not null and message is not null)
                         group by t, v""").fetchdf()
    gen = pv.groupby("v").t.nunique()
    pv = pv[pv.v.map(gen) <= 25]

    def param_pairs(lo, hi):
        d = pv[(pv.first_us >= lo) & (pv.first_us < hi)]
        sets = d.groupby("t").v.apply(set)
        firsts = d.set_index(["t", "v"]).first_us
        out = {}
        ts = [t for t in sets.index if len(sets[t]) >= 3]
        for i_, a in enumerate(ts):
            for b in ts[i_ + 1:]:
                sh = sets[a] & sets[b]
                if len(sh) < 3:
                    continue
                out[(a, b)] = (len(sh) / len(sets[a] | sets[b]), sh, len(sets[a]), len(sets[b]))
        return out, firsts
    pdisc, fd = param_pairs(t_min, disc)
    peval, _ = param_pairs(disc, t_end)
    vtype = dict(zip(pv.v, pv.vtype))
    for (a, b), (jac, sh, na, nb) in pdisc.items():
        if jac < 0.1:
            continue
        diffs = [fd[(b, v)] - fd[(a, v)] for v in sh]
        dt = float(np.median(diffs)) / 1e6
        s_, r_ = (a, b) if dt >= 0 else (b, a)
        ex = sorted(sh, key=lambda v: fd[(s_, v)])[:5]
        e = peval.get((a, b)) or peval.get((b, a))
        add("parameter", eid(s_), eid(r_), abs(dt), jac, "Jaccard overlap of parameter values",
            {"shared_values": len(sh), "values_source": na if s_ == a else nb, "values_related": nb if s_ == a else na,
             "value_types": dict(Counter(vtype[v] for v in sh)), "example_values": ex,
             "evaluation": None if not e else {"jaccard": round(e[0], 3), "shared_values": len(e[1])}},
            bool(e and e[0] >= 0.05), [{"a_us": int(fd[(s_, v)]), "b_us": int(fd[(r_, v)]), "value": v} for v in ex])
    # ---------------- 7 repeated patterns
    stream = ep[ep.t.map(lambda t: len(starts[t]) >= 10)].sort_values("ts_us")
    tt, ts_ = stream.t.to_numpy(), stream.ts_us.to_numpy("int64")
    grams = defaultdict(list)
    for nlen in (2, 3):
        for i_ in range(len(tt) - nlen + 1):
            seg = tt[i_: i_ + nlen]
            if len(set(seg)) < nlen or ts_[i_ + nlen - 1] - ts_[i_] > 10 * MIN_US:
                continue
            grams[tuple(int(x) for x in seg)].append(ts_[i_: i_ + nlen].copy())
    patterns = []
    for g, occ_t in grams.items():
        occ_t = np.array(occ_t)
        occ = occ_t[:, 0]
        gaps = np.median(np.diff(occ_t, axis=1), axis=0) / 1e6
        dd, ee = occ[occ < disc], occ[occ >= disc]
        days = len(set((dd // 86_400_000_000).tolist()))
        if len(dd) >= 5 and days >= 3:
            patterns.append({"members": [eid(x) for x in g], "occurrences_discovery": int(len(dd)), "days": days,
                             "occurrences_evaluation": int(len(ee)), "first": iso(int(occ[0])), "last": iso(int(occ[-1])),
                             "median_gaps_s": [round(float(x), 1) for x in gaps],
                             "examples_us": [int(x) for x in dd[np.linspace(0, len(dd) - 1, min(5, len(dd))).astype(int)]]})
    patterns.sort(key=lambda p: (-len(p["members"]), -p["occurrences_discovery"]))
    patterns = [p for p in patterns if not any(len(q["members"]) > len(p["members"]) and
                                                " ".join(p["members"]) in " ".join(q["members"]) and q["occurrences_discovery"] >= 0.8 * p["occurrences_discovery"]
                                                for q in patterns)][:60]
    for k, p in enumerate(patterns):
        p["id"] = f"P{k + 1}"
        for (x, y), gap in zip(zip(p["members"][:-1], p["members"][1:]), p["median_gaps_s"]):
            add("pattern", x, y, gap, p["occurrences_discovery"], "pattern occurrences (discovery)",
                {"pattern": p["id"], "pattern_members": p["members"], "days": p["days"], "occurrences_evaluation": p["occurrences_evaluation"]},
                p["occurrences_evaluation"] >= 2, [{"a_us": u, "b_us": u} for u in p["examples_us"]], {"pattern_id": p["id"]})
    # ---------------- 8 common abnormal windows
    store_sum = store.summary
    flags = {}
    for name in A.DETECTORS:
        out = A.run(store, 5, name, "severe")
        f = np.zeros(len(f5), bool)
        for r in out["anomalies"]:
            a0, b0 = int((r["start_us"] - f5.start_us.iat[0]) // BU), int((r["end_us"] - f5.start_us.iat[0]) // BU)
            f[a0:b0] = True
        flags[f"D:{name}"] = f
    for c in COMPONENTS:
        _, _, z = F._robust(f5[f"comp_{c.lower()}"].astype("float64"), 288)
        flags[f"K:{c}"] = np.nan_to_num(z.to_numpy(), nan=0) >= 4
    Fl = pd.DataFrame(flags)
    cnt = Fl.sum(1).to_numpy()
    common = cnt >= 3
    windows = []
    for a0, b0 in A._segments(common, bridge=0):
        seg = Fl.iloc[a0: b0 + 1]
        src = [k for k in Fl.columns if seg[k].any()]
        s_us, e_us = int(f5.start_us.iat[a0]), int(f5.start_us.iat[b0]) + BU
        windows.append({"start": iso(s_us), "end": iso(e_us), "start_us": s_us, "end_us": e_us, "buckets": int(b0 - a0 + 1),
                        "sources": src, "max_simultaneous": int(cnt[a0: b0 + 1].max()),
                        "records": int(f5.events.iloc[a0: b0 + 1].sum()), "alert_records_validation": int(f5.alerts.iloc[a0: b0 + 1].sum()),
                        "period": "discovery" if s_us < disc else "evaluation"})
    dm, em = (f5.start_us < disc).to_numpy(), (f5.start_us >= disc).to_numpy()
    cols = list(Fl.columns)
    for i_, a in enumerate(cols):
        for b in cols[i_ + 1:]:
            if a.startswith("D:") and b.startswith("D:"):
                continue                    # detectors on the same metric agree by construction
            fa, fb = Fl[a].to_numpy(), Fl[b].to_numpy()
            inter, union = (fa & fb & dm).sum(), ((fa | fb) & dm).sum()
            if union == 0 or inter < 5:
                continue
            jac = inter / union
            if jac < 0.2:
                continue
            ie, ue = (fa & fb & em).sum(), ((fa | fb) & em).sum()
            both = np.flatnonzero(fa & fb & dm)
            add("window", a, b, 0.0, jac, "Jaccard of abnormal buckets",
                {"buckets_both": int(inter), "buckets_either": int(union),
                 "evaluation": {"jaccard": round(float(ie / ue), 3) if ue else None, "buckets_both": int(ie)}},
                bool(ue and ie / ue >= 0.1), [{"a_us": int(f5.start_us.iat[k]), "b_us": int(f5.start_us.iat[k])} for k in both[np.linspace(0, len(both) - 1, min(5, len(both))).astype(int)]])
    con.close()

    # ---------------- assemble
    C = pd.DataFrame(corr)
    prefix = {"temporal": "TMP", "sequence": "SEQ", "category": "CAT", "node": "NOD", "component": "CMP", "parameter": "PRM", "pattern": "PAT", "window": "WIN"}
    C.insert(0, "correlation_id", [f"COR-{prefix[m]}-{i + 1:04d}" for i, m in enumerate(C.method)])
    C["evidence"] = C.evidence.map(lambda e: json.dumps(e, default=float))
    C["instances"] = C.instances.map(json.dumps)
    C["note"] = CAUSAL_NOTE
    # flag pairs that are almost certainly lines of ONE multi-line report (register dumps etc.)
    ev_ = C.evidence.map(json.loads)
    cond = ev_.map(lambda e: e.get("p_related_given_source", 0) or 0)
    C["likely_same_report"] = (C.method.isin(["temporal", "sequence"]) & (C.delta_t_s.fillna(99) < 10) &
                               (((C.method == "temporal") & (C.score >= 0.9)) | ((C.method == "sequence") & (cond >= 0.9))))
    C.to_parquet(PROCESSED_DIR / "correlations.parquet", index=False)
    json.dump({"patterns": patterns, "windows": windows}, open(PROCESSED_DIR / "correlation_extras.json", "w", encoding="utf-8"))
    G = graph(C)
    summary = {"engine_version": ENGINE_VERSION, "methodology": __doc__.strip(),
               "counts": C.method.value_counts().to_dict(),
               "significant_before_cap": {"temporal": n_sig_temporal, "sequence": n_sig_sequence, "cap_per_method": CAP},
               "likely_same_report": int(C.likely_same_report.sum()),
               "replication_rate": C.groupby("method").replicated.mean().round(3).to_dict(),
               "graph": {"nodes": G.number_of_nodes(), "edges": G.number_of_edges(),
                         "components": nx.number_weakly_connected_components(G)},
               "patterns": len(patterns), "common_abnormal_windows": {"total": len(windows), "evaluation": sum(w["period"] == "evaluation" for w in windows)},
               "discovery_end": iso(disc), "dataset_sha256": store.manifest["sha256"], "data_origin": "REAL", "note": CAUSAL_NOTE}
    json.dump(summary, open(REPORT_DIR / "correlation.json", "w", encoding="utf-8"), indent=1, default=float)
    load.cache_clear()
    return summary


def graph(C: pd.DataFrame) -> nx.MultiDiGraph:
    G = nx.MultiDiGraph()
    for r in C.itertuples():
        for n_ in (r.source, r.related):
            G.add_node(n_, kind=n_.split(":")[0])
        G.add_edge(r.source, r.related, key=r.correlation_id, method=r.method, score=r.score, delta_t_s=r.delta_t_s,
                   relationship_type=r.relationship_type, replicated=bool(r.replicated))
    return G


# ---------------------------------------------------------------------------- serve
@lru_cache(maxsize=1)
def load():
    C = pd.read_parquet(PROCESSED_DIR / "correlations.parquet")
    extras = json.load(open(PROCESSED_DIR / "correlation_extras.json", encoding="utf-8"))
    return C, extras, graph(C)


def summary() -> dict:
    return json.load(open(REPORT_DIR / "correlation.json", encoding="utf-8"))


KIND_LABEL = {"T": "template", "C": "alert category", "M": "midplane", "K": "component", "D": "anomaly detector", "P": "pattern"}


def node_info(store, node: str) -> dict:
    kind, name = node.split(":", 1)
    info = {"id": node, "kind": KIND_LABEL.get(kind, kind), "name": name}
    if kind == "T":
        t = store.tpl_by_event(name)
        info.update({"label": t["template"], "count": t["count"], "alert_ratio": t["alert_ratio"], "top_category": t["top_category"]})
    elif kind == "C":
        from ..agent.knowledge import lookup
        kb = lookup(name) or {}
        info.update({"label": kb.get("title") or name, "subsystem": kb.get("subsystem")})
    else:
        info["label"] = name
    return info


def _row(r) -> dict:
    d = {k: (v.item() if hasattr(v, "item") else v) for k, v in r._asdict().items() if k != "Index"}
    d["evidence"] = json.loads(d["evidence"])
    d["instances"] = json.loads(d["instances"])
    return d


def table(method: str | None, q: str | None, replicated: bool | None, limit: int, node: str | None = None,
          hide_same_report: bool = False) -> dict:
    C, _, _ = load()
    d = C[~C.likely_same_report] if hide_same_report else C
    if method:
        d = d[d.method == method]
    if replicated is not None:
        d = d[d.replicated == replicated]
    if node:
        d = d[(d.source == node) | (d.related == node)]
    if q:
        ql = q.lower()
        d = d[d.source.str.lower().str.contains(ql, regex=False) | d.related.str.lower().str.contains(ql, regex=False)]
    d = d.sort_values("score", ascending=False)
    return {"total": int(len(d)), "rows": [_row(r) for r in d.head(limit).itertuples()]}


def overview(methods: list[str] | None, max_edges: int = 220, replicated_only: bool = False, hide_same_report: bool = True) -> dict:
    C, _, _ = load()
    d = C[~C.likely_same_report] if hide_same_report else C
    d = d if not methods else d[d.method.isin(methods)]
    if replicated_only:
        d = d[d.replicated]
    d = d.sort_values("score", ascending=False).groupby("method", group_keys=False).head(max(10, max_edges // max(1, d.method.nunique())))
    G = nx.Graph()
    for r in d.itertuples():
        G.add_edge(r.source, r.related)
    pos = nx.spring_layout(G, seed=42, k=1.6 / np.sqrt(max(1, G.number_of_nodes())))
    deg = dict(G.degree())
    return {"nodes": [{"id": n, "kind": n.split(":")[0], "x": float(p[0]), "y": float(p[1]), "degree": deg[n]} for n, p in pos.items()],
            "edges": [{"id": r.correlation_id, "source": r.source, "target": r.related, "method": r.method, "score": float(r.score),
                       "replicated": bool(r.replicated)} for r in d.itertuples()]}


def ego(store, node: str, hide_same_report: bool = False) -> dict:
    C, extras, G = load()
    if node not in G:
        raise KeyError(f"{node} has no stored correlations")
    rel = table(None, None, None, 500, node, hide_same_report)["rows"]
    nbrs = sorted({r["related"] if r["source"] == node else r["source"] for r in rel})
    pats = [p for p in extras["patterns"] if node in p["members"]]
    wins = [w for w in extras["windows"] if node in w["sources"]][:30]
    return {"node": node_info(store, node), "related": [dict(node_info(store, n)) for n in nbrs], "correlations": rel,
            "patterns": pats, "abnormal_windows": wins, "note": CAUSAL_NOTE}


def _entity_where(node: str) -> tuple[str, list]:
    kind, name = node.split(":", 1)
    if kind == "T":
        return "template_id = ?", [int(name[1:]) - 1]
    if kind == "C":
        return "alert_category = ?", [name]
    if kind == "M":
        return "midplane = ? and is_alert", [name]
    if kind == "K":
        return "component = ?", [name]
    return "level in ('SEVERE','ERROR','FATAL','FAILURE')", []


def evidence(store, corr_id: str) -> dict:
    C, _, _ = load()
    m = C[C.correlation_id == corr_id]
    if m.empty:
        raise KeyError(corr_id)
    r = _row(next(m.itertuples()))
    out = []
    for ins in r["instances"][:4]:
        recs = []
        for node, t in ((r["source"], ins["a_us"]), (r["related"], ins["b_us"])):
            w, p = _entity_where(node)
            if "value" in ins:
                w += " and message like ?"
                p = p + [f"%{ins['value']}%"]
            lo, hi = (t - 30 * MIN_US, t + 30 * MIN_US) if r["method"] == "window" else (t - 1, t + 5 * MIN_US)
            rs = store.records(f"{w} and ts_us >= ? and ts_us <= ?", p + [lo, hi], limit=3, order="ts_us, line_no")
            for x in rs:
                x["entity"] = node
            recs += rs
        out.append({"source_time": iso(ins["a_us"]), "related_time": iso(ins["b_us"]),
                    "delta_s": round((ins["b_us"] - ins["a_us"]) / 1e6, 1), "value": ins.get("value"), "records": recs})
    return {"correlation": r, "source": node_info(store, r["source"]), "related": node_info(store, r["related"]),
            "instances": out, "note": CAUSAL_NOTE}
