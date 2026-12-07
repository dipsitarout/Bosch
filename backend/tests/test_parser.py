"""Tests for the BGL parser. Every example line below is copied verbatim from the real BGL.log
(line numbers given), except the explicitly constructed edge cases (partial, malformed, empty)."""
import json
import random
from datetime import datetime
from pathlib import Path

import pytest

from logpulse.ingest.parser import (
    PARSE_CONFIDENCE, PARSE_MALFORMED, PARSE_MISSING_NODE, PARSE_PARTIAL, PARSE_RECOVERED, PARSE_STANDARD,
    mask_message, parse_line, parse_location,
)

ROOT = Path(__file__).resolve().parents[2]

# ---- real lines -------------------------------------------------------------------------------
L1 = "- 1117838570 2005.06.03 R02-M1-N0-C:J12-U11 2005-06-03-15.42.50.363779 R02-M1-N0-C:J12-U11 RAS KERNEL INFO instruction cache parity error corrected"
ALERT = ("APPREAD 1117869872 2005.06.04 R23-M1-N8-I:J18-U11 2005-06-04-00.24.32.398284 R23-M1-N8-I:J18-U11 "
         "RAS APP FATAL ciod: failed to read message prefix on control stream (CioStream socket to 172.16.96.116:33399")
NONODE = "- 1119415930 2005.06.21 - 2005-06-21-21.52.10.214285 RAS KERNEL FATAL Kill job 20251 timed out. Block freed."
RECOVERED = ("- 1131064210 2005.11.03 - 2005-11-03-16.30.10.649636 .��1}�D�C`)�pD�CpD�C@D�C@ "
             "RAS KERNEL INFO 2354412 floating point alignment exceptions")
NULLTYPE = "- 1118241709 2005.06.08 R33-M1-ND 2005-06-08-07.41.49.839299 R33-M1-ND NULL HARDWARE WARNING PrepareForService is being done on this card"
NULLNODE = "MASABNORM 1121213733 2005.07.12 NULL 2005-07-12-17.15.33.769604 NULL RAS BGLMASTER FAILURE mmcs_server exited abnormally due to signal: Aborted"
LINKCHIP = "- 1117838840 2005.06.03 R27-M1-L3-U18-C 2005-06-03-15.47.20.852959 R27-M1-L3-U18-C RAS LINKCARD INFO MidplaneSwitchController performing bit sparing on R27-M1-L3-U18-C bit 3"

REQUIRED_FIELDS = {"line_no", "raw", "label", "alert_category", "is_alert", "epoch", "date", "node", "node_raw",
                   "timestamp_raw", "event_time", "ts_us", "ts_consistent", "event_type", "component", "level",
                   "message", "corrupt_prefix", "parse_status", "parse_confidence"}


# ---- standard ---------------------------------------------------------------------------------
def test_standard_line_all_fields():
    r = parse_line(L1 + "\n", 1)
    assert set(r) == REQUIRED_FIELDS
    assert r["line_no"] == 1
    assert r["raw"] == L1                                   # newline stripped, text otherwise untouched
    assert r["label"] == "-" and r["is_alert"] is False and r["alert_category"] is None
    assert r["epoch"] == 1117838570
    assert r["date"] == "2005.06.03"
    assert r["node"] == "R02-M1-N0-C:J12-U11"
    assert r["timestamp_raw"] == "2005-06-03-15.42.50.363779"
    assert r["event_time"] == datetime(2005, 6, 3, 15, 42, 50, 363779)
    assert r["ts_us"] == 1117838570 * 1_000_000 + 363779
    assert r["ts_consistent"] is True                       # local = UTC-7 (PDT)
    assert r["event_type"] == "RAS" and r["component"] == "KERNEL" and r["level"] == "INFO"
    assert r["message"] == "instruction cache parity error corrected"
    assert r["corrupt_prefix"] is None
    assert r["parse_status"] == PARSE_STANDARD and r["parse_confidence"] == 1.0


def test_alert_line():
    r = parse_line(ALERT, 14738)
    assert r["label"] == "APPREAD" and r["is_alert"] is True and r["alert_category"] == "APPREAD"
    assert r["component"] == "APP" and r["level"] == "FATAL"
    assert r["message"].startswith("ciod: failed to read message prefix")
    assert r["parse_status"] == PARSE_STANDARD


def test_null_event_type_is_stored_as_null():
    r = parse_line(NULLTYPE, 191408)
    assert r["event_type"] is None                          # 'NULL' token -> null, not the string
    assert r["component"] == "HARDWARE" and r["level"] == "WARNING"
    assert r["parse_status"] == PARSE_STANDARD


def test_null_node_is_stored_as_null_and_raw_kept():
    r = parse_line(NULLNODE, 2025184)
    assert r["node"] is None and r["node_raw"] == "NULL"
    assert r["level"] == "FAILURE" and r["component"] == "BGLMASTER"
    assert r["alert_category"] == "MASABNORM"


def test_winter_time_is_pst():
    r = parse_line("- 1136390405 2006.01.04 R00-M0-N0 2006-01-04-08.00.05.233639 R00-M0-N0 RAS KERNEL INFO x", 9)
    assert r["ts_consistent"] is True                       # local = UTC-8 (PST) in January


def test_inconsistent_timestamp_is_flagged_not_fixed():
    r = parse_line("- 1117838570 2005.06.03 R02-M1-N0 2005-06-03-01.00.00.000000 R02-M1-N0 RAS KERNEL INFO x", 5)
    assert r["ts_consistent"] is False
    assert r["ts_us"] == 1117838570 * 1_000_000             # ordering still uses the epoch


# ---- non-standard variants ----------------------------------------------------------------------
def test_missing_node_variant():
    r = parse_line(NONODE, 885024)
    assert r["parse_status"] == PARSE_MISSING_NODE and r["parse_confidence"] == 0.95
    assert r["node"] is None and r["node_raw"] == "-"
    assert r["component"] == "KERNEL" and r["level"] == "FATAL"
    assert r["message"] == "Kill job 20251 timed out. Block freed."


def test_recovered_variant_keeps_corrupt_prefix():
    r = parse_line(RECOVERED, 3865490)
    assert r["parse_status"] == PARSE_RECOVERED and r["parse_confidence"] == 0.7
    assert r["component"] == "KERNEL" and r["level"] == "INFO"
    assert r["message"] == "2354412 floating point alignment exceptions"
    assert r["corrupt_prefix"] and r["corrupt_prefix"].startswith(".")
    assert r["raw"] == RECOVERED


def test_partial_header_ok_body_unreadable():
    line = "- 1117838570 2005.06.03 R02-M1-N0 2005-06-03-15.42.50.363779 something without a type field"
    r = parse_line(line, 7)
    assert r["parse_status"] == PARSE_PARTIAL and r["parse_confidence"] == PARSE_CONFIDENCE[PARSE_PARTIAL]
    assert r["epoch"] == 1117838570
    assert r["component"] is None and r["level"] is None   # not invented
    assert r["node"] == "R02-M1-N0"
    assert r["message"] == "something without a type field"  # unreadable body preserved as-is


@pytest.mark.parametrize("line,label", [("garbage text here", None), ("KERNDTLB this is not a header", "KERNDTLB"),
                                         ("- not a header", "-")])
def test_malformed(line, label):
    r = parse_line(line, 3)
    assert r["parse_status"] == PARSE_MALFORMED and r["parse_confidence"] == 0.0
    assert r["raw"] == line
    assert r["label"] == label
    for k in ("epoch", "node", "component", "level", "message", "ts_us"):
        assert r[k] is None


def test_empty_line():
    r = parse_line("\n", 4)
    assert r["parse_status"] == PARSE_MALFORMED and r["raw"] == "" and r["label"] is None


def test_message_may_be_absent():
    r = parse_line("- 1117838570 2005.06.03 R02-M1-N0 2005-06-03-15.42.50.363779 R02-M1-N0 RAS KERNEL INFO", 8)
    assert r["parse_status"] == PARSE_STANDARD and r["message"] is None


def test_parser_never_raises_on_random_input():
    rng = random.Random(0)
    alphabet = "- RASKERNELINFO0123456789.:\t\x00�abcxyz"
    pieces = L1.split(" ")
    for i in range(3000):
        if i % 2:
            line = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 120)))
        else:  # mutate a real line: drop / duplicate / shuffle tokens
            toks = pieces[:]
            for _ in range(rng.randint(1, 4)):
                op = rng.random()
                j = rng.randrange(len(toks))
                if op < 0.4 and len(toks) > 1:
                    toks.pop(j)
                elif op < 0.7:
                    toks.insert(j, toks[j])
                else:
                    rng.shuffle(toks)
            line = " ".join(toks)
        r = parse_line(line, i)
        assert set(r) == REQUIRED_FIELDS
        assert r["parse_status"] in PARSE_CONFIDENCE
        assert r["parse_confidence"] == PARSE_CONFIDENCE[r["parse_status"]]
        assert r["raw"] == line.rstrip("\n")


# ---- location grammar ---------------------------------------------------------------------------
@pytest.mark.parametrize("node,rack,mp,nc,kind", [
    ("R02-M1-N0-C:J12-U11", "R02", "R02-M1", "R02-M1-N0", "compute_card"),
    ("R23-M1-N8-I:J18-U11", "R23", "R23-M1", "R23-M1-N8", "io_card"),
    ("R33-M1-ND", "R33", "R33-M1", "R33-M1-ND", "node_card"),
    ("R27-M1-L3-U18-C", "R27", "R27-M1", None, "link_chip"),
    ("R27-M1-L3", "R27", "R27-M1", None, "link_card"),
    ("R10-M0-S", "R10", "R10-M0", None, "service_card"),
    ("R10-M0", "R10", "R10-M0", None, "midplane"),
    ("R10", "R10", None, None, "rack"),
    ("UNKNOWN-HOST", None, None, None, "other"),
    (None, None, None, None, None),
])
def test_parse_location(node, rack, mp, nc, kind):
    loc = parse_location(node)
    assert (loc["rack"], loc["midplane"], loc["node_card"], loc["location_kind"]) == (rack, mp, nc, kind)


# ---- masking ------------------------------------------------------------------------------------
@pytest.mark.parametrize("msg,expected", [
    ("instruction cache parity error corrected", "instruction cache parity error corrected"),
    ("Kill job 20251 timed out. Block freed.", "Kill job <NUM> timed out. Block freed."),
    ("ciod: failed to read message prefix on control stream (CioStream socket to 172.16.96.116:33399",
     "ciod: failed to read message prefix on control stream (CioStream socket to <IP>"),
    ("MidplaneSwitchController performing bit sparing on R27-M1-L3-U18-C bit 3",
     "MidplaneSwitchController performing bit sparing on <LOC> bit <NUM>"),
    ("iar 0x00106c90 dear 0x0dd7d1f8", "iar <HEX> dear <HEX>"),
    ("cannot open /bgl/apps/run.sh", "cannot open <PATH>"),
    ("bad cache dead beef", "bad cache dead beef"),        # English words that are valid hex are not masked
    ("", ""),
])
def test_mask_message(msg, expected):
    assert mask_message(msg) == expected


def test_mask_none():
    assert mask_message(None) == ""


# ---- integration with the real ingested dataset (skipped if not ingested) -----------------------
MANIFEST = ROOT / "data" / "processed" / "manifest.json"
RAW = ROOT / "data" / "raw" / "BGL.log"


@pytest.mark.skipif(not RAW.exists(), reason="BGL.log not present")
def test_first_lines_of_real_file_parse_as_standard():
    with RAW.open("r", encoding="utf-8", errors="replace") as f:
        for i, line in zip(range(1, 2001), f):
            r = parse_line(line, i)
            assert r["parse_status"] in (PARSE_STANDARD, PARSE_MISSING_NODE, PARSE_RECOVERED), (i, line)
            assert r["ts_consistent"] is True


@pytest.mark.skipif(not MANIFEST.exists(), reason="dataset not ingested")
def test_manifest_counts_are_consistent():
    m = json.loads(MANIFEST.read_text(encoding="utf-8"))
    c = m["counts"]
    assert c["lines"] == c["valid_records"] + c["malformed_records"]
    assert c["normal_records"] + c["alert_records"] + c["unlabelled_records"] == c["lines"]
    assert sum(m["alert_category_distribution"].values()) == c["alert_records"]
    assert len(m["sha256"]) == 64
