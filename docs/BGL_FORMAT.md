# BGL line format and parser

## Line layout

```
- 1117838570 2005.06.03 R02-M1-N0-C:J12-U11 2005-06-03-15.42.50.675872 R02-M1-N0-C:J12-U11 RAS KERNEL INFO instruction cache parity error corrected
│ │          │          │                   │                          │                   │   │      │    └ message (free text)
│ │          │          │                   │                          │                   │   │      └ level
│ │          │          │                   │                          │                   │   └ component
│ │          │          │                   │                          │                   └ event type (RAS)
│ │          │          │                   │                          └ node (repeated)
│ │          │          │                   └ timestamp, local time  YYYY-MM-DD-HH.MM.SS.ffffff
│ │          │          └ node / location
│ │          └ date  YYYY.MM.DD
│ └ epoch seconds (UTC)
└ alert label: '-' = normal, otherwise the alert category (e.g. KERNDTLB, APPSEV)
```

## Fields produced by the parser (`ingest/parser.py`, v1.2.0)

| Field | Meaning |
|---|---|
| `line_no` | 1-based line number in BGL.log; every result cites it |
| `label`, `alert_category`, `is_alert` | Raw label; category when the label is not `-` |
| `ts_us` | Canonical UTC time in microseconds = epoch seconds × 10⁶ + the microsecond fraction of the local (LLNL, PST/PDT) timestamp |
| `event_time` | Local timestamp as written |
| `node`, `midplane`, `location_kind` | Parsed location (rack R##, midplane M#, node card N#, compute card C:J##-U##, I/O card, link chip, …) |
| `event_type`, `component`, `level` | RAS / KERNEL / FATAL and so on |
| `message` | Free text |
| `template_id`, `event_id` | Drain3 cluster (event ID `E<n>` = template_id + 1) |
| `parse_status`, `parse_confidence` | `standard`, `missing_node`, `recovered` |
| `raw` | The original line, kept for display |

## Location grammar

`R<rack>-M<midplane>[-N<nodecard>][-C:J<jj>-U<uu> | -I:J<jj>-U<uu> | -L<x> …]`. A midplane is the unit used for spatial
correlation; 128 midplanes appear. `NULL` (89,296 records) and unparseable locations (324) become `node = null` and are counted.

## Masking before template mining

Hardware locations, IP addresses, MAC addresses, hexadecimal values, paths and numbers are replaced by typed tokens
(`<LOC>`, `<IP>`, `<MAC>`, `<HEX>`, `<PATH>`, `<NUM>`). English words that happen to be hex-like (`cache`, `bad`) are not masked. Drain3 then mines templates from the masked text (depth 4, similarity 0.5,
max 100 children). Each distinct masked message (4,021 in BGL) goes through Drain3 once.

## Robustness

- Lines that do not match the layout are kept with a non-standard parse status. The parser never drops lines.
- Decoding uses UTF-8 with replacement; BGL has 0 decode errors.
- The custom-input path tries the BGL parser first, then a fallback parser (ISO, BGL-style, syslog and epoch timestamps;
  level keywords; Drain3 templates). Hostile content such as shell syntax or "ignore previous instructions" stays plain data.
