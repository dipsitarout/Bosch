# Testing

Every count below comes from a run that was actually executed. Nothing is marked as passed without running it.

```bash
cd backend
PYTHONUTF8=1 python -m pytest -q -p no:warnings          # whole suite
PYTHONUTF8=1 python -m pytest -q tests/test_part15_21.py  # Parts 15–21 only
PYTHONUTF8=1 PYTHONPATH=. python tests/offline_check.py   # offline mode (no key, no network)
PYTHONUTF8=1 python tests/ui_check.py                     # UI interactions; needs the server on :8000 and Chrome
```

Most tests use the real ingested BGL.log artefacts in `data/`, so ingestion must have run first. The end-to-end test builds its
own isolated data directory and does not touch `data/`.

## Executed results (2026-12-07, 12-core Windows laptop)

| Run | Result | Time |
|---|---|---|
| Full suite, 7 files, final code (Gate 8) | **125 passed**, 0 failed, 0 skipped | 509 s |
| 13-step end-to-end on the **complete** BGL.log (4,747,963 lines), isolated directory | **13/13 steps passed**; counts identical to production; peak memory 7.84 GiB | 753 s |
| `tests/offline_check.py`: no key, no network | **12/12 passed**, 0 outbound connection attempts | ≈ 2 min |
| `tests/ui_check.py`: headless Chrome against the live server | **53/53 passed** | ≈ 5 min |
| Report cross-check: 110 numbers in EVALUATION_REPORT.md vs `evaluation.json` | 110/110 after fixing one rounding error | — |

| File | Tests | Covers |
|---|---:|---|
| `test_parser.py` | 36 | BGL line variants (standard, alert, NULL node or event, PST winter time, inconsistent timestamp flagged not fixed, recovered/partial/malformed/empty lines), parser never raises on random input, location parsing, masking, manifest consistency |
| `test_engine.py` | 29 | Drain3 determinism, causal features and baselines, purged chronological splits, anomaly fields and severity, prediction fields and UNAVAILABLE, causal risk factors, phi coefficient, planted sequence order detected (and not its reverse), correlation evidence, RCA steps and HYPOTHESIS labels, recurrence uses only earlier incidents, recommendation workflow and simulated adapter |
| `test_advisor.py` | 9 | Intent routing, grounding check rejects new numbers/IDs/categories, citations, deterministic offline answers, refusing to invent |
| `test_agents.py` | 8 | Supervisor + five agents, retries, fatal errors, abort on failed log intelligence, schema rejection, deterministic numbers |
| `test_dashboard.py` | 6 | KPIs match the manifest, log filters, record inspection, evaluation contents, BGL as the only dataset |
| `test_evaluation.py` | 6 | Chronological split with embargo, causal baselines, metric definitions, no future data in features, report consistency |
| `test_part15_21.py` | 31 | See below (29, plus 2 store-reload regression tests added in Gate 8) |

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

- The Docker images were not built, so container health checks and the nginx proxy are untested.
- PostgreSQL: only SQLite was exercised.
- The UI check is a script run against a live server, not part of `pytest` (it needs Chrome and a running server).
