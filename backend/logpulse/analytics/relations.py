"""Relationship discovery between events.

1. PRECURSOR edges  template A -> alert category C
   X_A(t) = template A observed in window t
   Y_C(t) = an episode ONSET of category C occurs in (t, t+H]
   lift = P(Y|X) / P(Y); one-sided Fisher exact test; Benjamini–Hochberg FDR.
   Edges where A is itself an alert template of C are marked `self_signal`.

2. CASCADE edges  category C1 -> category C2 (C1 != C2)
   For each C1 episode onset, does a C2 onset follow within H? Compared with the
   base rate of C2 onsets in a random H-window -> lift + binomial test + BH. Reports the
   median lag and the share of follow-ups on the same midplane (spatial coupling).
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.stats import binomtest, fisher_exact


def bh(p: np.ndarray) -> np.ndarray:
    p = np.asarray(p, float)
    n = len(p)
    if n == 0:
        return p
    o = np.argsort(p)
    q = p[o] * n / (np.arange(n) + 1)
    q = np.minimum.accumulate(q[::-1])[::-1]
    out = np.empty(n)
    out[o] = np.minimum(q, 1)
    return out


def _future_any(onset: np.ndarray, H: int) -> np.ndarray:
    c = np.r_[0, np.cumsum(onset)]
    idx = np.arange(len(onset))
    hi = np.minimum(idx + H, len(onset) - 1)
    return (c[hi + 1] - c[idx + 1]) > 0


def precursor_edges(T: np.ndarray, episodes: pd.DataFrame, t0_us: int, w_us: int, H: int,
                    templates: pd.DataFrame, min_windows: int = 20, min_episodes: int = 5) -> pd.DataFrame:
    n = T.shape[0]
    present = T > 0
    win_counts = present.sum(0)
    cand = np.where(win_counts >= min_windows)[0]
    tpl_cat = templates.set_index("template_id")
    rows = []
    for cat, g in episodes.groupby("category"):
        if len(g) < min_episodes:
            continue
        on = np.zeros(n, np.int8)
        w = (g.start_us.values - t0_us) // w_us
        on[w[(w >= 0) & (w < n)]] = 1
        Y = _future_any(on, H)
        py = Y.mean()
        Ysum = Y.sum()
        for a in cand:
            X = present[:, a]
            nx = int(X.sum())
            both = int((X & Y).sum())
            if both < 3:
                continue
            pyx = both / nx
            lift = pyx / py if py > 0 else 0
            if lift < 1.5:
                continue
            table = [[both, nx - both], [int(Ysum - both), int(n - nx - Ysum + both)]]
            _, p = fisher_exact(table, alternative="greater")
            info = tpl_cat.loc[a]
            rows.append({"source": f"E{a + 1}", "source_template_id": int(a), "target": cat,
                         "support": both, "source_windows": nx, "p_target_given_source": pyx,
                         "p_target": py, "lift": lift, "p_value": p,
                         "self_signal": bool(info.alert_ratio > 0.5 and info.top_category == cat),
                         "source_is_alert": bool(info.alert_ratio > 0.5)})
    df = pd.DataFrame(rows)
    if len(df):
        df["q_value"] = bh(df.p_value.values)
        df = df.sort_values(["q_value", "lift"], ascending=[True, False]).reset_index(drop=True)
    return df


def cascade_edges(episodes: pd.DataFrame, H_us: int, span_us: int, min_episodes: int = 4) -> pd.DataFrame:
    cats = episodes.category.value_counts()
    cats = cats[cats >= min_episodes].index.tolist()
    by = {c: episodes[episodes.category == c] for c in cats}
    rows = []
    for c1 in cats:
        e1 = by[c1]
        for c2 in cats:
            if c1 == c2:
                continue
            e2 = by[c2]
            s2 = e2.start_us.values
            hits, lags, same_mp = 0, [], 0
            for _, r in e1.iterrows():
                j = np.searchsorted(s2, r.start_us, side="right")
                if j < len(s2) and s2[j] - r.start_us <= H_us:
                    hits += 1
                    lags.append((s2[j] - r.start_us) / 60e6)
                    if set(r.midplanes) & set(e2.iloc[j].midplanes):
                        same_mp += 1
            if hits < 3:
                continue
            n1 = len(e1)
            # base rate: probability a random H-interval contains a c2 onset
            base = min(1.0, len(e2) * H_us / span_us)
            lift = (hits / n1) / base if base > 0 else 0
            # one-sided binomial test: follow-up rate after c1 vs. base rate
            p = binomtest(hits, n1, base, alternative="greater").pvalue if 0 < base < 1 else 1.0
            rows.append({"source": c1, "target": c2, "support": hits, "source_episodes": n1,
                         "p_follow": hits / n1, "p_base": base, "lift": lift, "p_value": p,
                         "median_lag_min": float(np.median(lags)), "same_midplane_share": same_mp / hits})
    df = pd.DataFrame(rows)
    if len(df):
        df["q_value"] = bh(df.p_value.values)
        df = df.sort_values(["q_value", "lift"], ascending=[True, False]).reset_index(drop=True)
    return df


def validate_cascades(rules: pd.DataFrame, episodes: pd.DataFrame, split_us: int, end_us: int, H_us: int,
                      q_max: float = 0.05) -> dict:
    """Out-of-sample test of cascade rules mined on the discovery period.

    For every evaluation-period onset of a rule's source category the rule 'fires' and
    predicts that the target category starts within H. Reports precision vs. the target's
    base rate, recall over target onsets, and realised lead times.
    """
    rules = rules[rules.q_value < q_max] if len(rules) else rules
    ev = episodes[episodes.start_us >= split_us]
    span = max(end_us - split_us, 1)
    per_rule = []
    fired_total = hit_total = 0
    covered_targets: set = set()
    leads = []
    starts = {c: g.start_us.values for c, g in ev.groupby("category")}
    ids = {c: g.id.values for c, g in ev.groupby("category")}
    for _, r in rules.iterrows():
        src = starts.get(r.source, np.array([], dtype=np.int64))
        tgt = starts.get(r.target, np.array([], dtype=np.int64))
        hits, lead = 0, []
        for s in src:
            j = np.searchsorted(tgt, s, side="right")
            if j < len(tgt) and tgt[j] - s <= H_us:
                hits += 1
                lead.append((tgt[j] - s) / 60e6)
                covered_targets.add(ids[r.target][j])
        base = min(1.0, len(tgt) * H_us / span)
        prec = hits / len(src) if len(src) else None
        per_rule.append({"source": r.source, "target": r.target, "fired": int(len(src)), "hits": hits,
                         "precision": prec, "base_rate": base,
                         "lift": (prec / base) if (prec is not None and base > 0) else None,
                         "discovery_lift": float(r.lift), "median_lead_min": float(np.median(lead)) if lead else None})
        fired_total += len(src)
        hit_total += hits
        leads += lead
    targets = set(rules.target) if len(rules) else set()
    n_target_onsets = int(ev.category.isin(targets).sum())
    leads_arr = np.array(leads) if leads else np.array([])
    return {
        "rules_tested": int(len(rules)),
        "fired": int(fired_total), "hits": int(hit_total),
        "precision": hit_total / fired_total if fired_total else None,
        "target_onsets": n_target_onsets,
        "recall": len(covered_targets) / n_target_onsets if n_target_onsets else None,
        "median_lead_min": float(np.median(leads_arr)) if len(leads_arr) else None,
        "lead_over_5min_share": float((leads_arr >= 5).mean()) if len(leads_arr) else None,
        "per_rule": sorted(per_rule, key=lambda d: -(d["fired"] or 0)),
    }
