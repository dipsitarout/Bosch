# Dataset documentation — BGL (BlueGene/L)

## Source and licence

| | |
|---|---|
| Dataset | BGL — RAS log of the BlueGene/L supercomputer at Lawrence Livermore National Labs (131,072 processors) |
| Distributed by | Loghub — https://github.com/logpai/loghub |
| Original study | A. Oliner, J. Stearley. *What Supercomputers Say: A Study of Five System Logs.* DSN 2007 |
| Loghub citation | J. Zhu, S. He, P. He, J. Liu, M. R. Lyu. *Loghub: A Large Collection of System Log Datasets for AI-driven Log Analytics.* ISSRE 2023 |
| Terms | Loghub releases the datasets for research and academic use. LogPulse does not redistribute the file; the user supplies `BGL.log` |

BGL is the **only** benchmark dataset. No other dataset is mixed in.

## The file as ingested

| Property | Value |
|---|---|
| File | `BGL.log`, 743,185,031 bytes |
| SHA-256 | `666130b15ef44eb32fd02bd053e6c6e007c37696b5e7e8b9d8e45b729876a5d2` |
| Lines / valid records | 4,747,963 / 4,747,963 (0 malformed, 0 decode errors) |
| Time range (UTC) | 2005-06-03 22:42:50 → 2006-01-04 16:00:05 (about 7 months) |
| Normal records (label `-`) | 4,399,503 |
| Alert records (any other label) | 348,460 (7.34 %) |
| Alert categories | 41 |
| Event templates (Drain3) | 403, from 4,021 distinct masked messages |
| Nodes / midplanes | 69,250 distinct locations / 128 midplanes |
| Alert episodes ("incidents") | 532, of which 178 major (≥ 8 midplanes or ≥ 1,000 alert records) |

Parse status: 4,747,639 standard, 306 missing node, 18 recovered. 89,296 records carry the literal location `NULL` in the
source, and 324 more have a missing or unparseable location, giving 89,620 records with no node. Timestamps are never out of
order in the file, and 4 raw lines are exact duplicates. Both facts are reported, and nothing is removed.

### Severity levels

| Level | Records |
|---|---:|
| INFO | 3,735,823 |
| FATAL | 855,501 |
| ERROR | 112,355 |
| WARNING | 23,357 |
| SEVERE | 19,213 |
| FAILURE | 1,714 |

FATAL does not mean alert: most FATAL records carry the normal label `-`.

### Components

KERNEL 4,324,967 · APP 228,536 · DISCOVERY 97,172 · MMCS 88,930 · HARDWARE 5,148 · MONITOR 1,681 · LINKCARD 1,170 · CMCS 211 ·
BGLMASTER 145 · SERV_NET 3.

### Largest alert categories

KERNDTLB 152,734 · KERNSTOR 63,491 · APPSEV 49,651 · KERNMNTF 31,531 · KERNTERM 23,338 · KERNREC 6,145 · APPREAD 5,983 ·
KERNRTSP 3,983 · APPRES 2,370 · APPUNAV 2,048 · APPTO 1,991 · KERNMICRO 1,503 (41 categories in total).

## What the labels mean, and what they do not

- The first field of each line is an **alert label**, assigned by the system administrators in the original study. `-` means not an alert.
- An alert is a log record an administrator flagged as needing attention. BGL contains **no service-availability ground truth**:
  LogPulse never claims to predict or detect outages.
- "Incidents" in LogPulse are **alert episodes**: alert records grouped in time (60 min without alerts starts a new episode).
  "Major" means at least 8 midplanes or at least 1,000 alert records.
- BGL contains no CPU, memory or response-time metrics. Use cases 2 and 4 therefore run on simulators whose output is
  labelled SYNTHETIC on every screen and in every API response, and is never written into BGL tables or metrics.

## Known quirks

- Alerts are extremely bursty: a single episode can produce over 1,000 identical records in seconds. Window-level models and
  episode-level counting are used for that reason.
- There are long logging gaps, for example hours with no records at all. Predictions in those periods are reported as `unavailable`.
- Template IDs were mined once over the whole file. "New template" features know template identities in advance; their
  counts are still causal. This is listed as a known limitation in the evaluation report.

## Custom input

The custom-log stress test (Scenario Lab) accepts other text logs of up to 20 MiB. They are analysed in isolation, labelled
**CUSTOM INPUT**, and stored in `data/custom`. They never enter the BGL tables, the models or any evaluation.
