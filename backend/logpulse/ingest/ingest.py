"""Streaming ingestion of BGL.log -> parquet record store + manifest + parser statistics.

* The original file is never modified (opened read-only, binary).
* SHA-256 is computed over the exact bytes while streaming.
* Parsing runs in a process pool over line chunks; template mining (Drain3) runs
  sequentially in the parent over the masked messages so ids are deterministic.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

import pyarrow as pa
import pyarrow.parquet as pq

from ..config import CONFIG, PARSER_VERSION, PIPELINE_VERSION, PROCESSED_DIR, MODEL_DIR, ensure_dirs
from ..templates.drain3_miner import Drain3Miner
from .parser import (
    PARSE_STANDARD,
    mask_message,
    parse_line,
    parse_location,
)

ProgressCB = Callable[[float, str], None]

SCHEMA = pa.schema([
    ("line_no", pa.int64()),
    ("label", pa.string()),
    ("alert_category", pa.string()),
    ("is_alert", pa.bool_()),
    ("epoch", pa.int64()),
    ("date", pa.string()),
    ("node", pa.string()),
    ("node_raw", pa.string()),
    ("rack", pa.string()),
    ("midplane", pa.string()),
    ("node_card", pa.string()),
    ("location_kind", pa.string()),
    ("timestamp_raw", pa.string()),
    ("event_time", pa.timestamp("us")),
    ("ts_us", pa.int64()),
    ("ts_consistent", pa.bool_()),
    ("event_type", pa.string()),
    ("component", pa.string()),
    ("level", pa.string()),
    ("message", pa.string()),
    ("corrupt_prefix", pa.string()),
    ("parse_status", pa.string()),
    ("parse_confidence", pa.float32()),
    ("raw", pa.string()),
    ("template_id", pa.int32()),
    ("event_id", pa.string()),
])
_PARSED_FIELDS = [f.name for f in SCHEMA if f.name not in ("template_id", "event_id")]
_NULLABLE_CHECK = ["label", "epoch", "node", "event_time", "event_type", "component", "level", "message"]
MAX_EXAMPLES = 25


def _parse_chunk(args: tuple[int, list[bytes]]) -> tuple[pa.Table, list[str], dict]:
    """Worker: parse a chunk of raw lines. Returns (table without template cols, masked msgs, stats)."""
    start, lines = args
    cols: dict[str, list] = {k: [] for k in _PARSED_FIELDS}
    masked: list[str] = []
    st = {
        "status": Counter(), "label": Counter(), "level": Counter(), "component": Counter(),
        "location_kind": Counter(), "nulls": Counter(), "decode_errors": 0, "ts_inconsistent": 0,
        "min_ts": None, "max_ts": None, "examples": {}, "midplanes": Counter(),
    }
    loc_cache: dict = {}
    for i, b in enumerate(lines):
        ln = start + i
        try:
            line = b.decode("utf-8")
        except UnicodeDecodeError:
            line = b.decode("utf-8", errors="replace")
            st["decode_errors"] += 1
        r = parse_line(line, ln)
        loc = loc_cache.get(r["node"])
        if loc is None:
            loc = parse_location(r["node"])
            loc_cache[r["node"]] = loc
        r.update(loc)
        for k in _PARSED_FIELDS:
            cols[k].append(r[k])
        masked.append(mask_message(r["message"]))
        s = r["parse_status"]
        st["status"][s] += 1
        st["label"][r["label"]] += 1
        st["level"][r["level"]] += 1
        st["component"][r["component"]] += 1
        st["location_kind"][r["location_kind"]] += 1
        if r["midplane"]:
            st["midplanes"][r["midplane"]] += 1
        for k in _NULLABLE_CHECK:
            if r[k] is None:
                st["nulls"][k] += 1
        if r["ts_consistent"] is False:
            st["ts_inconsistent"] += 1
        if r["ts_us"] is not None:
            if st["min_ts"] is None or r["ts_us"] < st["min_ts"][0]:
                st["min_ts"] = (r["ts_us"], r["timestamp_raw"], ln)
            if st["max_ts"] is None or r["ts_us"] > st["max_ts"][0]:
                st["max_ts"] = (r["ts_us"], r["timestamp_raw"], ln)
        if s != PARSE_STANDARD:
            ex = st["examples"].setdefault(s, [])
            if len(ex) < MAX_EXAMPLES:
                ex.append({"line_no": ln, "raw": r["raw"][:400], "corrupt_prefix": r["corrupt_prefix"]})
    table = pa.table(cols, schema=pa.schema([SCHEMA.field(k) for k in _PARSED_FIELDS]))
    return table, masked, st


def _merge_stats(acc: dict, st: dict) -> None:
    for k in ("status", "label", "level", "component", "location_kind", "nulls", "midplanes"):
        acc[k].update(st[k])
    acc["decode_errors"] += st["decode_errors"]
    acc["ts_inconsistent"] += st["ts_inconsistent"]
    if st["min_ts"] and (acc["min_ts"] is None or st["min_ts"][0] < acc["min_ts"][0]):
        acc["min_ts"] = st["min_ts"]
    if st["max_ts"] and (acc["max_ts"] is None or st["max_ts"][0] > acc["max_ts"][0]):
        acc["max_ts"] = st["max_ts"]
    for s, ex in st["examples"].items():
        cur = acc["examples"].setdefault(s, [])
        cur.extend(ex[: max(0, MAX_EXAMPLES - len(cur))])


def _chunks(path: Path, n: int, hasher, progress: Optional[ProgressCB], total: int):
    start = 1
    done = 0
    with open(path, "rb") as f:
        while True:
            buf = []
            for _ in range(n):
                b = f.readline()
                if not b:
                    break
                hasher.update(b)
                done += len(b)
                buf.append(b)
            if not buf:
                return
            yield start, buf
            start += len(buf)
            if progress:
                progress(done / total, f"Parsed {start - 1:,} lines")


def file_sha256(path: Path, bufsize: int = 8 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(bufsize):
            h.update(chunk)
    return h.hexdigest()


def ingest(source: Path, progress: Optional[ProgressCB] = None, workers: Optional[int] = None) -> dict:
    """Parse `source` into PROCESSED_DIR/records.parquet and write manifest + parser stats."""
    ensure_dirs()
    source = Path(source)
    total = source.stat().st_size
    t0 = time.time()
    workers = workers or max(1, min(8, (os.cpu_count() or 2) - 2))
    hasher = hashlib.sha256()
    drain = Drain3Miner(CONFIG.drain_depth, CONFIG.drain_similarity, CONFIG.drain_max_children)
    tpl_first: dict[int, tuple[int, int]] = {}   # cid -> (ts_us, line_no) of first occurrence
    tpl_last: dict[int, tuple[int, int]] = {}
    stats = {
        "status": Counter(), "label": Counter(), "level": Counter(), "component": Counter(),
        "location_kind": Counter(), "nulls": Counter(), "decode_errors": 0, "ts_inconsistent": 0,
        "min_ts": None, "max_ts": None, "examples": {}, "midplanes": Counter(),
    }
    tmp_path = PROCESSED_DIR / "records.parquet.tmp"
    out_path = PROCESSED_DIR / "records.parquet"
    tpl_alert = Counter()          # (cid, category) -> count
    writer = None
    n_lines = 0
    try:
        gen = _chunks(source, CONFIG.chunk_lines, hasher, progress, total)
        with ProcessPoolExecutor(max_workers=workers) as ex:
            # Bounded in-flight submission keeps memory flat.
            pending = []
            def drain_one(fut):
                nonlocal writer, n_lines
                table, masked, st = fut.result()
                cids = [drain.add(m) for m in masked]
                cats = table.column("alert_category").to_pylist()
                tss = table.column("ts_us").to_pylist()
                lns = table.column("line_no").to_pylist()
                for c, cat, ts, ln in zip(cids, cats, tss, lns):
                    tpl_alert[(c, cat)] += 1
                    if ts is None:
                        continue
                    f = tpl_first.get(c)
                    if f is None or (ts, ln) < f:
                        tpl_first[c] = (ts, ln)
                    l = tpl_last.get(c)
                    if l is None or (ts, ln) > l:
                        tpl_last[c] = (ts, ln)
                table = table.append_column("template_id", pa.array(cids, pa.int32()))
                table = table.append_column("event_id", pa.array([f"E{c + 1}" for c in cids], pa.string()))
                if writer is None:
                    writer = pq.ParquetWriter(tmp_path, SCHEMA, compression="zstd")
                writer.write_table(table, row_group_size=50_000)
                n_lines += table.num_rows
                _merge_stats(stats, st)
            for item in gen:
                pending.append(ex.submit(_parse_chunk, item))
                if len(pending) >= workers + 1:
                    drain_one(pending.pop(0))
            while pending:
                drain_one(pending.pop(0))
    finally:
        if writer is not None:
            writer.close()
    os.replace(tmp_path, out_path)
    sha = hasher.hexdigest()

    # Template table with alert association
    tpl_rows = []
    by_cid: dict[int, Counter] = {}
    for (c, cat), n in tpl_alert.items():
        by_cid.setdefault(c, Counter())[cat] += n
    for c in drain.clusters:
        cc = by_cid.get(c.cid, Counter())
        total_c = sum(cc.values())
        alert_c = total_c - cc.get(None, 0)
        top_cat = max(((k, v) for k, v in cc.items() if k is not None), key=lambda kv: kv[1], default=(None, 0))
        tpl_rows.append({
            "template_id": c.cid, "event_id": f"E{c.cid + 1}", "template": c.template,
            "count": total_c, "alert_count": alert_c,
            "alert_ratio": (alert_c / total_c) if total_c else 0.0,
            "top_category": top_cat[0],
            "categories": json.dumps({k: v for k, v in cc.items() if k is not None}),
            "drain3_cluster_id": c.cluster_id, "drain3_distinct_messages": c.size,
            "first_seen_us": tpl_first.get(c.cid, (None, None))[0], "first_line": tpl_first.get(c.cid, (None, None))[1],
            "last_seen_us": tpl_last.get(c.cid, (None, None))[0], "last_line": tpl_last.get(c.cid, (None, None))[1],
        })
    pq.write_table(pa.Table.from_pylist(tpl_rows), PROCESSED_DIR / "templates.parquet")
    with open(MODEL_DIR / "drain3_state.json", "w", encoding="utf-8") as f:
        json.dump(drain.state(), f)

    status = stats["status"]
    valid = sum(v for k, v in status.items() if k not in ("malformed", "partial"))
    labels = stats["label"]
    normal = labels.get("-", 0)
    alert = sum(v for k, v in labels.items() if k not in ("-", None))
    fmt_ts = lambda t: None if t is None else {
        "utc": datetime.fromtimestamp(t[0] / 1e6, tz=timezone.utc).isoformat(),
        "local_raw": t[1], "line_no": t[2]}
    parser_stats = {
        "parser_version": PARSER_VERSION,
        "status_counts": dict(status),
        "parse_confidence_levels": {"standard": 1.0, "missing_node": 0.95, "recovered": 0.7, "partial": 0.3, "malformed": 0.0},
        "level_counts": {str(k): v for k, v in stats["level"].items()},
        "component_counts": {str(k): v for k, v in stats["component"].items()},
        "location_kind_counts": {str(k): v for k, v in stats["location_kind"].items()},
        "null_field_counts": dict(stats["nulls"]),
        "decode_errors": stats["decode_errors"],
        "timestamp_inconsistent": stats["ts_inconsistent"],
        "template_engine": drain.parameters(),
        "n_templates": len(drain.clusters),
        "n_unique_masked_messages": len(drain._cache),
        "n_midplanes": len(stats["midplanes"]),
        "examples": stats["examples"],
    }
    manifest = {
        "dataset": "BGL (BlueGene/L, LLNL) — Loghub",
        "data_origin": "REAL",
        "original_filename": source.name,
        "source_path": str(source.resolve()),
        "file_size_bytes": total,
        "sha256": sha,
        "ingested_at": datetime.now(timezone.utc).isoformat(),
        "parser_version": PARSER_VERSION,
        "pipeline_version": PIPELINE_VERSION,
        "processing_config": CONFIG.to_dict(),
        "ingest_seconds": round(time.time() - t0, 1),
        "workers": workers,
        "counts": {
            "lines": n_lines,
            "valid_records": valid,
            "malformed_records": status.get("malformed", 0),
            "partial_records": status.get("partial", 0),
            "normal_records": normal,
            "alert_records": alert,
            "unlabelled_records": labels.get(None, 0),
        },
        "first_timestamp": fmt_ts(stats["min_ts"]),
        "last_timestamp": fmt_ts(stats["max_ts"]),
        "alert_category_distribution": dict(sorted(((k, v) for k, v in labels.items() if k not in ("-", None)), key=lambda kv: -kv[1])),
        "outputs": {
            "records": str(out_path), "templates": str(PROCESSED_DIR / "templates.parquet"),
            "drain3_state": str(MODEL_DIR / "drain3_state.json"),
        },
    }
    manifest["template_engine"] = drain.parameters()
    with open(PROCESSED_DIR / "manifest.json", "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
    with open(PROCESSED_DIR / "parser_stats.json", "w", encoding="utf-8") as f:
        json.dump(parser_stats, f, indent=2)
    if progress:
        progress(1.0, f"Ingested {n_lines:,} lines in {manifest['ingest_seconds']}s")
    return manifest
