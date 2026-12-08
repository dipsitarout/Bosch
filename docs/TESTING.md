# Testing

Every count below comes from a run that was actually executed. Nothing is marked as passed without running it.

```bash
cd backend
PYTHONUTF8=1 python -m pytest -q -p no:warnings          # whole suite
PYTHONUTF8=1 python -m pytest -q tests/test_part15_21.py  # Parts 15–21 only
PYTHONUTF8=1 PYTHONPATH=. python tests/offline_check.py   # offline mode (no key, no network)
PYTHONUTF8=1 python tests/ui_check.py                     # UI interactions; needs the server on :8000 and Chrome
PYTHONUTF8=1 python tests/record_results.py --ui --full   # run and RECORD everything for the Project status page
LOGPULSE_PORT=8088 PYTHONUTF8=1 python tests/record_results.py --only docker   # containers must be up
```

Most tests use the real ingested BGL.log artefacts in `data/`, so ingestion must have run first. The end-to-end test builds its
own isolated data directory and does not touch `data/`.

## Executed results (recorded 2026-12-08 in `data/reports/test_results.json`, 12-core Windows laptop)

All runs below use the final code and were recorded by `tests/record_results.py`; the Project status page (`/status`) reads
only that file.

| Run | Result | Time |
|---|---|---|
| Full pytest suite, 9 files | **134 passed**, 0 failed, 0 errors, 0 skipped | 542 s |
| 13-step end-to-end on the **complete** BGL.log (4,747,963 lines), isolated directory, real API | **13/13 steps passed**; peak memory 8.51 GiB | 633 s |
| `tests/offline_check.py`: no key, network blocked | **12/12 passed**, 0 outbound connection attempts | 93 s |
| `tests/ui_check.py`: headless Chrome against the local server (15 routes incl. `/status`, all tabs, 11 interactions incl. status-card drawers and Re-run study) | **59/59 passed** | 194 s |
| Docker deployment: both containers healthy, nginx security headers, the same UI check through nginx | **58/58 passed** (recorded before the Gemini change; rebuild pending) | 162 s |
| Report cross-check: 110 numbers in EVALUATION_REPORT.md vs `evaluation.json` (2026-12-07) | 110/110 after fixing one rounding error | — |

The end-to-end run was recorded at 00:28. The later code changes were to the status endpoint, two frontend buttons and the
nginx headers; none of them is on the pipeline path that run exercises.

| File | Tests | Covers |
|---|---:|---|
| `test_parser.py` | 36 | BGL line variants (standard, alert, NULL node or event, PST winter time, inconsistent timestamp flagged not fixed, recovered/partial/malformed/empty lines), parser never raises on random input, location parsing, masking, manifest consistency |
| `test_engine.py` | 29 | Drain3 determinism, causal features and baselines, purged chronological splits, anomaly fields and severity, prediction fields and UNAVAILABLE, causal risk factors, phi coefficient, planted sequence order detected (and not its reverse), correlation evidence, RCA steps and HYPOTHESIS labels, recurrence uses only earlier incidents, recommendation workflow and simulated adapter |
| `test_advisor.py` | 9 | Intent routing, grounding check rejects new numbers/IDs/categories, citations, deterministic offline answers, refusing to invent |
| `test_agents.py` | 8 | Supervisor + five agents, retries, fatal errors, abort on failed log intelligence, schema rejection, deterministic numbers |
| `test_dashboard.py` | 6 | KPIs match the manifest, log filters, record inspection, evaluation contents, BGL as the only dataset |
| `test_evaluation.py` | 6 | Chronological split with embargo, causal baselines, metric definitions, no future data in features, report consistency |
| `test_part15_21.py` | 31 | See below (29, plus 2 store-reload regression tests added in Gate 8) |
| `test_llm_narrative.py` | 5 | Gemini path with a fake client: grounded text accepted; new number / event ID / midplane rejected; RCA must say "hypothesis"; an overloaded model falls through to the next; MAX_TOKENS and SAFETY finishes rejected; no key → nothing generated; report summary inserted only when accepted; RCA endpoint cached, 404 for unknown incidents |
| `test_early_warning.py` | 4 | Fresh-onset definition is causal and exact; the study's thresholds are fixed on validation under the false-warning budget and test counts are consistent; the watch list uses only past alerts and is sorted; project-status gates are derived from recorded results (nothing recorded → nothing claimed, a failing file fails its gates) |

## Parts 15–21 tests (`test_part15_21.py`)

- **Unit:** LCS and cosine; custom-log parser on messy input; binary and oversize rejection; BGL line detection.
- **Real data:**
  - similarity scores stay in [0, 1] and use only earlier incidents;
  - what-if with no change returns the original prediction and is monotone in the multiplier;
  - what-if refuses when history is insufficient;
  - replay is deterministic and time-ordered;
  - drill-down links point to real records;
  - fatigue is compared against its defined baseline;
  - SHAP additivity holds and matches the evaluated model's row.
- **Integration (API):**
  - required routes and pagination envelopes;
  - validation errors (422/400/404);
  - body-size and upload limits (413) and upload safety;
  - SPA path traversal blocked, and security headers present;
  - human approval gate (409 before approval) and the audit log;
  - agents SSE stream;
  - advisor chat without an LLM is grounded;
  - LLM output cannot introduce ungrounded facts, and the prompt marks log text as untrusted.
- **Database:** schema, indexes and persistence; transaction rollback; interrupted ingestion jobs recovered at startup.
- **Scenarios:** UC1–UC5 run through `/api/scenarios/{id}/run` (5 parametrised cases), persist to `scenario_runs`, and carry the
  correct origin (REAL or SYNTHETIC).
- **Walk-forward:** the forecaster refuses with "insufficient history" instead of fitting on empty folds.
- **End-to-end (13 steps):** `tests/e2e_driver.py` runs in a subprocess on the first 1,000,000 lines of BGL.log, in an isolated
  data directory, through the real API:
  upload → validate → ingest (chunked, with analytics) → parse → templates → features → anomalies → predictions →
  correlate → RCA → recommendations → advisor (LLM unavailable, so deterministic) → incident report.
  All 13 steps passed (about 3 minutes).

## Stress and manual checks

- Upload limits:
  - JSON body over 1 MiB → 413 (automated test);
  - binary BGL upload → 400, and BGL upload over the limit → 413 with the partial file removed (automated test);
  - custom endpoint, checked live with curl against the running server: a 21.5 MB file → 413 and a file with NUL bytes → 400.
- Full BGL ingestion (4,747,963 lines) → 121.6 s (see EVALUATION_REPORT.md, Operational metrics).
- The end-to-end chain on INC-0485 → 46.4 s in the latest run.
- Frontend: `npm run build` (includes `tsc -b` type checking) succeeds. Pages were checked with headless Chrome screenshots.

## Not tested

- PostgreSQL: only SQLite was exercised.
- Full BGL.log ingestion *inside* Docker: the default WSL VM limit here (about 7.4 GiB) is below the 8.5 GiB peak. The containers were
  verified serving the already-processed data.
