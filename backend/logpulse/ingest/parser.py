"""Dedicated parser for the BlueGene/L (BGL) RAS log format.

Layout observed by inspecting the real BGL.log (4,747,963 lines):

  STANDARD (4,747,639 lines)
    <label> <epoch> <yyyy.mm.dd> <node> <yyyy-mm-dd-hh.mm.ss.ffffff> <node> <type> <component> <level> <message>
    - 1117838570 2005.06.03 R02-M1-N0-C:J12-U11 2005-06-03-15.42.50.363779 R02-M1-N0-C:J12-U11 RAS KERNEL INFO instruction cache parity error corrected

  MISSING_NODE (306 lines) – location is "-" and the repeated location field is absent
    - 1119415930 2005.06.21 - 2005-06-21-21.52.10.214285 RAS KERNEL FATAL Kill job 20251 timed out. Block freed.

  RECOVERED (18 lines) – a fragment of a message is spliced in where the repeated
  location should be; the record is recovered by anchoring on "<type> <component> <level>"
    - 1133447861 2005.12.01 - 2005-12-01-06.37.41.417709 time for a single ... ddr. RAS KERNEL INFO 0 microseconds ...

  Anything else is PARTIAL (header readable, body not) or MALFORMED (nothing reliable).

Conventions
  * label "-" means non-alert; any other label is the alert category tag.
  * epoch is UTC seconds; the textual timestamp is LLNL local time (PDT/PST) with
    microseconds. Canonical ordering time = epoch seconds + the microsecond fraction.
  * Missing values ("-", "NULL") are stored as null – never invented. The raw
    token is retained in *_raw fields and the full raw line is always kept.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Optional

PARSE_STANDARD = "standard"
PARSE_MISSING_NODE = "missing_node"
PARSE_RECOVERED = "recovered"
PARSE_PARTIAL = "partial"
PARSE_MALFORMED = "malformed"

PARSE_CONFIDENCE = {
    PARSE_STANDARD: 1.0,
    PARSE_MISSING_NODE: 0.95,
    PARSE_RECOVERED: 0.7,
    PARSE_PARTIAL: 0.3,
    PARSE_MALFORMED: 0.0,
}

LEVELS = ("INFO", "WARNING", "SEVERE", "ERROR", "FATAL", "FAILURE")
LEVEL_RANK = {lv: i for i, lv in enumerate(LEVELS)}
_LEVEL_ALT = "|".join(LEVELS)

_HEADER = re.compile(
    r"^(?P<label>\S+) +(?P<epoch>\d{9,11}) +(?P<date>\d{4}\.\d{2}\.\d{2}) +(?P<node>\S+) +"
    r"(?P<ts>\d{4}-\d{2}-\d{2}-\d{2}\.\d{2}\.\d{2}\.\d{1,6}) +(?P<rest>.*)$"
)
_BODY_STD = re.compile(
    rf"^(?P<node2>\S+) +(?P<type>RAS|NULL) +(?P<comp>[A-Z][A-Z_]*) +(?P<level>{_LEVEL_ALT})(?: +(?P<msg>.*))?$"
)
_BODY_NONODE = re.compile(
    rf"^(?P<type>RAS|NULL) +(?P<comp>[A-Z][A-Z_]*) +(?P<level>{_LEVEL_ALT})(?: +(?P<msg>.*))?$"
)
_BODY_ANCHOR = re.compile(
    rf"(?:^| )(?P<type>RAS|NULL) +(?P<comp>[A-Z][A-Z_]*) +(?P<level>{_LEVEL_ALT})(?: +(?P<msg>.*))?$"
)

# BG/L hardware location grammar
#   R<rack:2>-M<midplane>-N<nodecard hex>-<C|I>:J<jack>-U<unit>   compute / IO card
#   R<rack>-M<mp>-N<nc>                                           node card
#   R<rack>-M<mp>-L<lc>[-U<unit>-C]                               link card / chip
#   R<rack>-M<mp>-S, R<rack>-M<mp>, R<rack>                        service card / midplane / rack
_LOC = re.compile(
    r"^R(?P<rack>[0-9A-F]{2})(?:-M(?P<mp>[0-9]))?"
    r"(?:-(?:N(?P<nc>[0-9A-F])(?:-(?P<card>[CI]):J(?P<jack>\d{2})-U(?P<unit>\d{2}))?"
    r"|L(?P<lc>[0-9A-F])(?:-U(?P<lunit>\d{2})-[A-F])?|(?P<svc>S)))?$"
)


def parse_location(node: Optional[str]) -> dict[str, Optional[str]]:
    """Decompose a BG/L location code into its hierarchy. Unknown formats -> kind 'other'."""
    out: dict[str, Optional[str]] = {"rack": None, "midplane": None, "node_card": None, "location_kind": None}
    if node is None:
        return out
    m = _LOC.match(node)
    if not m:
        out["location_kind"] = "other"
        return out
    rack = f"R{m['rack']}"
    out["rack"] = rack
    if m["mp"] is not None:
        out["midplane"] = f"{rack}-M{m['mp']}"
    if m["nc"] is not None:
        out["node_card"] = f"{rack}-M{m['mp']}-N{m['nc']}"
        if m["card"] == "C":
            out["location_kind"] = "compute_card"
        elif m["card"] == "I":
            out["location_kind"] = "io_card"
        else:
            out["location_kind"] = "node_card"
    elif m["lc"] is not None:
        out["location_kind"] = "link_chip" if m["lunit"] else "link_card"
    elif m["svc"]:
        out["location_kind"] = "service_card"
    elif m["mp"] is not None:
        out["location_kind"] = "midplane"
    else:
        out["location_kind"] = "rack"
    return out


def _norm_missing(tok: Optional[str]) -> Optional[str]:
    if tok is None or tok in ("-", "NULL", ""):
        return None
    return tok


def _parse_local_ts(ts: str) -> Optional[datetime]:
    try:
        return datetime.strptime(ts, "%Y-%m-%d-%H.%M.%S.%f")
    except ValueError:
        return None


def parse_line(line: str, line_no: int) -> dict[str, Any]:
    """Parse one BGL line. Never raises; unparseable content is preserved with status flags."""
    raw = line.rstrip("\n")
    rec: dict[str, Any] = {
        "line_no": line_no,
        "raw": raw,
        "label": None,
        "alert_category": None,
        "is_alert": None,
        "epoch": None,
        "date": None,
        "node": None,
        "node_raw": None,
        "timestamp_raw": None,
        "event_time": None,
        "ts_us": None,
        "ts_consistent": None,
        "event_type": None,
        "component": None,
        "level": None,
        "message": None,
        "corrupt_prefix": None,
        "parse_status": PARSE_MALFORMED,
        "parse_confidence": 0.0,
    }
    # Label is the first whitespace-delimited token even when the rest is unreadable.
    stripped = raw.strip()
    if not stripped:
        return rec
    first = stripped.split(None, 1)[0]
    h = _HEADER.match(stripped)
    if not h:
        # Keep the label only if it looks like a label token (alnum tag or "-").
        if first == "-" or re.fullmatch(r"[A-Z_]{2,20}", first):
            rec["label"] = first
            rec["is_alert"] = first != "-"
            rec["alert_category"] = None if first == "-" else first
        return rec

    label = h["label"]
    rec["label"] = label
    rec["is_alert"] = label != "-"
    rec["alert_category"] = None if label == "-" else label
    rec["epoch"] = int(h["epoch"])
    rec["date"] = h["date"]
    rec["node_raw"] = h["node"]
    rec["node"] = _norm_missing(h["node"])
    rec["timestamp_raw"] = h["ts"]
    local = _parse_local_ts(h["ts"])
    rec["event_time"] = local
    if local is not None:
        rec["ts_us"] = rec["epoch"] * 1_000_000 + local.microsecond
        # LLNL local time must be UTC-7 (PDT) or UTC-8 (PST) relative to epoch.
        offset_h = round((local.replace(microsecond=0) - datetime(1970, 1, 1)).total_seconds() - rec["epoch"]) / 3600
        rec["ts_consistent"] = offset_h in (-7.0, -8.0)
    else:
        rec["ts_us"] = rec["epoch"] * 1_000_000

    rest = h["rest"]
    b = _BODY_STD.match(rest)
    status = None
    if b and b["type"] in ("RAS", "NULL") and (b["node2"] == h["node"] or h["node"] != "-"):
        status = PARSE_STANDARD
    else:
        b = _BODY_NONODE.match(rest)
        if b:
            status = PARSE_MISSING_NODE
        else:
            b = _BODY_ANCHOR.search(rest)
            if b:
                status = PARSE_RECOVERED
                prefix = rest[: b.start()].strip()
                rec["corrupt_prefix"] = prefix or None
    if status is None:
        rec["message"] = rest or None
        rec["parse_status"] = PARSE_PARTIAL
        rec["parse_confidence"] = PARSE_CONFIDENCE[PARSE_PARTIAL]
        return rec

    rec["event_type"] = _norm_missing(b["type"])
    rec["component"] = b["comp"]
    rec["level"] = b["level"]
    msg = b["msg"]
    rec["message"] = msg if msg else None
    rec["parse_status"] = status
    rec["parse_confidence"] = PARSE_CONFIDENCE[status]
    return rec


# ---------------------------------------------------------------------------
# Variable masking used before template mining. Order matters.
# ---------------------------------------------------------------------------
_MASKS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\bR[0-9A-F]{2}(?:-M\d)?(?:-[A-Z0-9]+(?::J\d+-U\d+)?)*(?:-[A-Z0-9]+)*"), "<LOC>"),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b"), "<IP>"),
    (re.compile(r"\b(?:[0-9A-Fa-f]{2}:){3,}[0-9A-Fa-f]{2}\b"), "<MAC>"),
    (re.compile(r"0x[0-9a-fA-F]+"), "<HEX>"),
    (re.compile(r"(?<![\w/])/[\w.\-/]+"), "<PATH>"),
    (re.compile(r"(?<![A-Za-z0-9])(?=[0-9a-fA-F]*\d)[0-9a-fA-F]{8,}(?![A-Za-z0-9])"), "<HEX>"),
]
_NUM = re.compile(r"(?<![A-Za-z0-9<_])[-+]?\d+(?:\.\d+)?(?![A-Za-z0-9>_])")
_HEXWORD = re.compile(r"^[0-9a-fA-F]+$")


def mask_message(msg: Optional[str]) -> str:
    """Replace variable fields (locations, IPs, hex, paths, numbers) with typed placeholders."""
    if not msg:
        return ""
    s = msg
    for pat, rep in _MASKS:
        s = pat.sub(rep, s)
    # Hex words (e.g. 'dc8a3f10'): only mask tokens mixing digits and a-f letters,
    # so plain English words such as 'cache' or 'bad' are never masked.
    toks = s.split()
    for i, t in enumerate(toks):
        core = t.strip(",.;:()[]{}")
        if len(core) >= 4 and _HEXWORD.match(core) and any(c.isdigit() for c in core) and any(c.isalpha() for c in core):
            toks[i] = t.replace(core, "<HEX>")
    s = " ".join(toks)
    s = _NUM.sub("<NUM>", s)
    return s
