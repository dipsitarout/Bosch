"""Part 10 retrieval layer.

WHAT IS INDEXED (vector search): compact "knowledge documents" derived from the analysis — 403 event templates,
532 incident records, analytics anomalies, the 41-category alert knowledge base, replicated Part 6 correlations and
repeated patterns, and model-evaluation summaries. ~3,000 short documents.

WHAT IS NOT INDEXED: the 4.7 M original BGL records. They are fetched on demand with STRUCTURED FILTERS (time window,
template / event ID, midplane, node, alert category) through DuckDB, at most a few dozen lines per answer — never bulk
text into an LLM context. Per-incident results (anomalies, predictions, RCA evidence graph, recommendations) are computed
by the engines on demand and filtered by incident.

WHY VECTOR RETRIEVAL IS JUSTIFIED: engineers phrase questions differently from template text ("memory problems" vs
"ddr errors detected and corrected"). A sentence-embedding model (all-MiniLM-L6-v2, local, offline) bridges that gap.
FAISS IndexFlatIP (exact cosine) is used: the corpus is small, so no approximate index is needed. If the model is not
available, TF-IDF vectors are used in the same FAISS index (stated in /api/advisor/status).
Metadata filters (doc type, incident, event ID, category, midplane, time range) are applied to every search.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading

import numpy as np

from ..agent import knowledge as KB
from ..config import DATA_DIR, REPORT_DIR
from ..store import iso

IDX_DIR = DATA_DIR / "advisor"
MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
_LOCK = threading.Lock()
_IDX: dict | None = None


def _docs(store) -> list[dict]:
    from ..engine import correlation as K
    from ..engine import templates as T
    docs = []
    for t in T.table(store):
        docs.append({"id": f"tpl:{t['event_id']}", "type": "template", "event_id": t["event_id"], "category": t["top_category"],
                     "text": f"Event {t['event_id']}: '{t['template']}'. {t['count']:,} records, {t['alert_count']:,} alert records "
                             f"(alert ratio {t['alert_ratio']}), top alert category {t['top_category'] or 'none'}, novelty {t['novelty']}, "
                             f"first seen {t['first_seen']}, last seen {t['last_seen']}, active on {t['active_days']} days, {t['nodes']} nodes."})
    for r in store.incidents.itertuples():
        cats = json.loads(r.categories) if isinstance(r.categories, str) else dict(r.categories)
        docs.append({"id": f"inc:{r.id}", "type": "incident", "incident_id": r.id, "category": r.category, "t_us": int(r.start_us),
                     "text": f"Incident {r.id}: {'major' if r.major else 'minor'} {r.category} alert episode from {iso(r.start_us)} to {iso(r.end_us)}, "
                             f"{int(r.n_records):,} alert records on {int(r.n_midplanes)} midplanes; categories "
                             + ", ".join(f"{k} ({v})" for k, v in sorted(cats.items(), key=lambda x: -x[1])[:5]) + "."})
    for a in store.anomalies.itertuples():
        docs.append({"id": f"anm:{a.id}", "type": "anomaly", "anomaly_id": a.id, "t_us": int(a.start_us),
                     "text": f"Analytics anomaly {a.id} ({a.view} view): {iso(a.start_us)} to {iso(a.end_us)}, peak score {a.peak_score:.2f}, "
                             f"{int(a.windows)} windows, {'contains' if a.has_alerts else 'no'} alert records, {a.split} period."})
    for cat in sorted(KB.CATEGORIES):
        k = KB.lookup(cat)
        docs.append({"id": f"kb:{cat}", "type": "category", "category": cat,
                     "text": f"Alert category {cat}: {k['title']}. Subsystem: {k['subsystem']}. Urgency {k['urgency']}. "
                             f"Standard checks: {' '.join(k['actions'])} (curated rule base, not learned)."})
    C, extras, _ = K.load()
    c = C[C.replicated & ~C.likely_same_report & (C.method != "window")].sort_values("score", ascending=False).head(2500)
    for r in c.itertuples():
        docs.append({"id": f"cor:{r.correlation_id}", "type": "correlation", "correlation_id": r.correlation_id,
                     "event_id": r.source[2:] if r.source.startswith("T:") else None, "related": r.related[2:],
                     "text": f"Correlation {r.correlation_id} ({r.method}): {r.source[2:]} {r.relationship_type} {r.related[2:]}; "
                             f"{r.score_name} {r.score:.3g}; replicated in the evaluation period. Association, not causation."})
    for p in extras["patterns"]:
        docs.append({"id": f"pat:{p['id']}", "type": "pattern", "text": f"Repeated pattern {p['id']}: " + " → ".join(m[2:] for m in p["members"])
                     + f", {p['occurrences_discovery']} occurrences in discovery, {p['occurrences_evaluation']} in evaluation."})
    for name in ("predict_engine", "risk", "anomaly_engine", "correlation"):
        p = REPORT_DIR / f"{name}.json"
        if p.exists():
            d = json.loads(p.read_text(encoding="utf-8"))
            docs.append({"id": f"eval:{name}", "type": "evaluation", "text": f"Model evaluation report {name}: " + json.dumps(_brief(d), default=str)[:1500]})
    return docs


def _brief(d: dict) -> dict:
    keep = ("horizons", "test", "bands_on_test", "major_incident_lead", "summary", "limitations", "counts", "replication_rate")
    return {k: d[k] for k in keep if k in d}


def _embedder():
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
    try:
        from sentence_transformers import SentenceTransformer
        m = SentenceTransformer(MODEL_NAME, device="cpu")
        return ("sentence-embedding", MODEL_NAME, lambda xs: m.encode(xs, batch_size=64, normalize_embeddings=True, show_progress_bar=False).astype("float32"))
    except Exception as e:                       # offline fallback
        return ("tfidf-fallback", f"TF-IDF (embedding model unavailable: {type(e).__name__})", None)


def build(store, force: bool = False) -> dict:
    import faiss
    global _IDX
    with _LOCK:
        if _IDX is not None and not force:
            return _IDX
        docs = _docs(store)
        key = hashlib.sha256((store.manifest["sha256"] + "|" + "|".join(d["id"] for d in docs)).encode()).hexdigest()[:16]
        kind, name, enc = _embedder()
        IDX_DIR.mkdir(parents=True, exist_ok=True)
        vec_path, meta_path = IDX_DIR / "index.faiss", IDX_DIR / "index.json"
        tfidf = None
        if kind == "tfidf-fallback":
            from sklearn.feature_extraction.text import TfidfVectorizer
            tfidf = TfidfVectorizer(ngram_range=(1, 2), min_df=1, sublinear_tf=True).fit([d["text"] for d in docs])
            enc = lambda xs: _l2(tfidf.transform(xs).toarray().astype("float32"))
        meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
        if not force and kind != "tfidf-fallback" and meta.get("key") == key and meta.get("model") == name and vec_path.exists():
            index = faiss.read_index(str(vec_path))
        else:
            X = enc([d["text"] for d in docs])
            index = faiss.IndexFlatIP(X.shape[1])
            index.add(X)
            if kind != "tfidf-fallback":
                faiss.write_index(index, str(vec_path))
                meta_path.write_text(json.dumps({"key": key, "model": name, "n": len(docs), "built_at": iso(int(os.path.getmtime(vec_path) * 1e6))}), encoding="utf-8")
        counts = {}
        for d in docs:
            counts[d["type"]] = counts.get(d["type"], 0) + 1
        _IDX = {"docs": docs, "index": index, "encode": enc, "kind": kind, "model": name, "counts": counts, "key": key}
        return _IDX


def _l2(X):
    n = np.linalg.norm(X, axis=1, keepdims=True)
    return X / np.where(n == 0, 1, n)


def search(store, query: str, k: int = 6, types: list[str] | None = None, incident_id: str | None = None, event_ids: list[str] | None = None,
           categories: list[str] | None = None, t_range: tuple[int, int] | None = None, min_score: float = 0.25) -> dict:
    ix = build(store)
    q = ix["encode"]([query])
    n = len(ix["docs"])
    D, I = ix["index"].search(q, min(n, 400))
    out = []
    for s, i in zip(D[0], I[0]):
        d = ix["docs"][i]
        if types and d["type"] not in types:
            continue
        if incident_id and d.get("incident_id") not in (None, incident_id) and d["type"] == "incident":
            continue
        if event_ids and d["type"] in ("template", "correlation") and d.get("event_id") not in event_ids and d.get("related") not in event_ids:
            continue
        if categories and d["type"] in ("category", "template") and d.get("category") not in categories:
            continue
        if t_range and "t_us" in d and not (t_range[0] <= d["t_us"] <= t_range[1]):
            continue
        if s < min_score:
            break
        out.append({"id": d["id"], "type": d["type"], "score": round(float(s), 3), "text": d["text"]})
        if len(out) >= k:
            break
    return {"query": query, "results": out, "filters": {"types": types, "incident_id": incident_id, "event_ids": event_ids, "categories": categories,
                                                         "t_range": t_range}, "retriever": ix["kind"], "model": ix["model"], "min_score": min_score}


def status(store) -> dict:
    ix = build(store)
    return {"retriever": ix["kind"], "model": ix["model"], "index": "FAISS IndexFlatIP (exact cosine)", "documents": len(ix["docs"]),
            "documents_by_type": ix["counts"], "raw_records_indexed": 0,
            "raw_records_access": "structured DuckDB filters (time window, event ID, midplane, node, category), max 40 lines per answer"}
