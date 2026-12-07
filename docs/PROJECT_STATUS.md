# Project status

**Data:** BGL.log only (Loghub). 743,185,031 bytes, 4,747,963 lines, SHA-256 `666130b1…76a5d2`.
**Synthetic data:** used only where BGL has no such measurement: CPU/memory (UC2), response time (UC4), and resource/latency
growth in what-if. Every synthetic output is labelled SYNTHETIC or SIMULATED, is reproducible from a seed, and is never mixed into
BGL results.

The Part 24 gates were applied to the system built in Parts 1–22. Each gate was re-checked against the running code, and the
checks were executed, not assumed. There is no version control in this folder, so per-gate "files modified" history before this
pass cannot be reconstructed. Each gate therefore lists the files that implement it, and **§ Gate 8** lists exactly what changed
in the final validation pass.

---

## Gate 1 — Inspection and foundations ✅

| | |
|---|---|
| Completed | Repository inspection; dependency inventory (`backend/requirements.txt`, pinned); machine resources; BGL documentation and format confirmed on the real file ([BGL_FORMAT.md](BGL_FORMAT.md)); architecture ([ARCHITECTURE.md](ARCHITECTURE.md)); database (19 tables); backend (FastAPI); frontend (React + Vite); Docker files |
| Machine | 12 logical cores, 15.3 GiB RAM, 121 GiB free disk, Windows 11; Python 3.12.6, Node 24.21 |
| Files | `backend/logpulse/{config,store,api,routes,db}.py`, `frontend/src/{App,main,api}.tsx/ts`, `frontend/src/components/*`, `backend/Dockerfile`, `frontend/Dockerfile`, `frontend/nginx.conf`, `docker-compose.yml`, `.env.example` |
| Tests | Database schema, indexes, rollback and recovery (`test_part15_21.py`); route envelopes and validation |
| Limitation | **Docker images not built or run.** Root cause: WSL 2 is not installed, and Docker Desktop requires it. Fix: `wsl --install` as administrator, reboot, then `docker compose up --build`. This needs admin rights and a reboot, so it was not done without the owner's consent. `docker compose config` validates. |
| Deviation | Plain CSS, SVG and Unicode icons instead of Tailwind, React Flow and Lucide (documented in ARCHITECTURE.md) |

## Gate 2 — Real data engine ✅

| | |
|---|---|
| Completed | Streaming ingestion with SHA-256 manifest; BGL format detection and per-line parse status (standard / missing_node / recovered / malformed); Drain3 templates (403 event types); event statistics; multi-resolution causal features (1/5/15/30/60 min); statistical (robust z, EWMA, CUSUM) and ML (Isolation Forest, PCA-SPE) anomaly detection; detector evaluation |
| Files | `ingest/{ingest,parser}.py`, `templates/{drain3_miner,drain}.py`, `engine/{templates,features,anomaly}.py`, `analytics/{windows,relations}.py`, `models/anomaly.py`, `pipeline.py`, `day1.py`, `export.py` |
| Tests | `test_parser.py` (36), and the causality, template and anomaly tests in `test_engine.py` |
| Performance | Full ingestion (parse + SHA-256 + Parquet) 121.6 s ≈ 39,000 records/s; analytics 173.9 s |

## Gate 3 — Predictive intelligence ✅

| | |
|---|---|
| Completed | Targets (≥ 1 alert record in (t, t+H], H = 5/15/30/60 min; alert counts; major-incident activity); chronological 70/15/15 split with embargo (never random); baselines (majority, historical rate, threshold rule); candidate models (logistic regression, random forest, gradient boosting); calibration (Platt / isotonic, chosen on validation); risk scoring (9 factors); count forecasting with conformal intervals; walk-forward forecaster |
| Files | `evaluation.py`, `engine/{predict,risk}.py`, `models/predictor.py` |
| Tests | `test_evaluation.py` (6): split with embargo, causal baseline, metric definitions, no future data; prediction, risk and causality tests in `test_engine.py` |
| Results (test set) | Selected random forest: PR-AUC 0.088 (base rate 0.024), ROC-AUC 0.651, Brier skill 0.057. Early warning: **2 of 53** fresh episodes warned (3.8 %), 0.68 false warnings per day. All 110 headline numbers in EVALUATION_REPORT.md were re-checked against `evaluation.json` by script (one rounding error found and fixed). |
| Performance | RF inference 138 ms per row (median), 19,400 rows/s batched |

## Gate 4 — Correlation and RCA ✅

| | |
|---|---|
| Completed | Temporal (phi), sequence (A → B with lag), node/spatial, component, cascade and parameter correlation; evidence graph (NetworkX); ranked root-cause HYPOTHESES with supporting and contradicting records; evidence drill-down to original lines; recommendations with priority, reason, evidence and approval |
| Files | `engine/{correlation,rca,recommend}.py`, `usecases/uc3.py`, `agent/knowledge.py`, `advanced.py` (drill-down) |
| Tests | Correlation, RCA and recommendation tests in `test_engine.py`; drill-down and approval-gate tests in `test_part15_21.py` |

## Gate 5 — Multi-agent system ✅

| | |
|---|---|
| Completed | Log Intelligence, Anomaly, Correlation & RCA, Predictive and Advisor agents plus a LangGraph Supervisor; shared Pydantic state; retries and fault injection; SSE stream. Every agent task calls a real analytics function; no LLM is needed. |
| Files | `agents/{agents,supervisor,schemas,advisor_answers}.py`, `advisor/{engine,retrieval,llm}.py`, `agent/investigator.py` |
| Tests | `test_agents.py` (8), `test_advisor.py` (9), SSE test in `test_part15_21.py` |
| Performance | Multi-agent workflow median 15.6 s |

## Gate 6 — Frontend ✅

| | |
|---|---|
| Completed | Enterprise layout and all 14 pages: Overview, Live Monitoring, Log Explorer, Event Intelligence, Anomaly Detection, Predictive Intelligence, Incident Correlation, Root Cause Analysis, AI Advisor, Recommendations, Scenario Lab, Model Evaluation, Agent Activity, System Settings |
| Files | `frontend/src/pages/*.tsx` (29 pages and tab views), `frontend/src/styles.css` |
| Tests | `tests/ui_check.py` drives the real UI in headless Chrome: **53/53 passed**, covering 44 page/tab renders with no JS exceptions or error boxes, and 9 interactions (log search, pagination, advisor question, what-if, drill-down, SHAP, e2e stage expansion, replay stepping) |
| Static check | Every `<button>` has a handler or is a form submit; every `href="#"` link has an `onClick` handler. No dead controls. |

## Gate 7 — Advanced features ✅

| | |
|---|---|
| Completed | Five use cases: UC1 rising errors (REAL), UC2 CPU/memory before degradation (SYNTHETIC), UC3 one underlying issue (REAL), UC4 response-time spike (SYNTHETIC), UC5 periodic vs genuine (REAL). Also the synthetic metrics generator, incident replay, what-if simulation, custom-log stress test, similarity, alert fatigue, SHAP, and evidence-linked Markdown incident reports. |
| Files | `usecases/{uc1,uc3,uc5,simulators,detectors,precompute}.py`, `advanced.py`, `dashboard.py` |
| Tests | Five parametrised scenario tests plus the replay, what-if, custom, fatigue and SHAP tests in `test_part15_21.py` |

## Gate 8 — Final validation ✅ (executed 2026-12-07)

| Check | How | Result |
|---|---|---|
| Every automated test | `pytest -q` (whole suite, final code) | **125 passed**, 0 failed, 0 skipped (509 s) |
| Five scenarios | `/api/scenarios/{UC1…UC5}/run`, in pytest and in the offline check | All 5 run and persist; UC1/UC3/UC5 labelled REAL, UC2/UC4 SYNTHETIC |
| Model results | Script compares 110 numbers in EVALUATION_REPORT.md with `evaluation.json`, plus the fatigue table against `/api/fatigue` | 1 mismatch found (RF ROC-AUC written 0.652, actual 0.6515 → **0.651**); fixed; 110/110 match |
| Entire pipeline, large file | `tests/e2e_driver.py` on the **complete** BGL.log (4,747,963 lines) in an isolated data directory, through the real API | **13/13 steps passed** (753 s): upload 743 MB 62 s → ingest + analytics 604 s → parse (counts identical to production) → templates 403 → features 61,849 rows → anomalies → predictions → correlate → RCA → recommendations → advisor → report. Peak memory (process tree) **7.84 GiB** |
| Pipeline, 1 M-line slice | the same driver, inside pytest | Passed |
| Offline mode | `tests/offline_check.py`: no LLM key, Hugging Face offline, proxies pointed at a closed port, non-local sockets refused | **12/12 passed**: advisor (deterministic, cited), prediction, e2e chain on a second incident (INC-0480, 34 s), multi-agent workflow, 5 scenarios, custom log; **0 outbound connection attempts** |
| Frontend interactions | `tests/ui_check.py` (headless Chrome over DevTools Protocol) against the live server | **53/53 passed** (44 renders + 9 interactions, no JS exceptions) |
| Upload limits | pytest plus live curl | Oversized → 413, binary → 400, unsafe name → 400 |
| Demonstration | [DEMO_SCRIPT.md](DEMO_SCRIPT.md); INC-0485 chain cached | Ready |

**Errors found and fixed in this gate**

1. **Store-reload race (real bug).** It was found only by the full-file run: after ingestion the job reported "done" *before*
   the query store was reloaded, and `Store.load()` set `loaded = False` for the whole reload (several seconds at full scale).
   Requests in that window got 409; with the 1 M-line slice the window was too short to notice.
   - Fix: the pipeline reloads consumers before reporting "done" (`pipeline.py`).
   - Fix: `Store.load()` builds the new data on the side and swaps it in at once; on failure it keeps serving the previous data (`store.py`).
   - Listener failures are now logged instead of silently swallowed.
   - Two regression tests were added.
2. **Wrong ROC-AUC in EVALUATION_REPORT.md** (0.652 → 0.651).
3. **Two flaky UI-check waits.** These were in my own check script, not the product: the log table refetches without a
   placeholder, so the check now waits for the rows themselves.

**Files created in Gate 8:** `backend/tests/ui_check.py`, `backend/tests/offline_check.py`.
**Files modified in Gate 8:**
- code: `backend/logpulse/pipeline.py`, `backend/logpulse/store.py`, `backend/tests/test_part15_21.py` (+2 tests);
- docs: `docs/EVALUATION_REPORT.md`, `docs/ARCHITECTURE.md` (Docker root cause), `docs/TESTING.md`, `docs/PROJECT_STATUS.md`;
- frontend: `frontend/src/pages/BuildLog.tsx`.

**Performance (measured)**

| Metric | Value |
|---|---|
| Full ingestion + analytics, isolated run through the API | 604 s (the production ingestion alone measured 121.6 s plus analytics 173.9 s; the isolated run also rebuilds use-case and engine artefacts) |
| Peak memory during full-file processing | 7.84 GiB (process tree), so ≥ 12 GiB of RAM is recommended |
| End-to-end incident chain | 34–47 s |
| Full test suite | 509 s |

---

## Known limitations

- **Prediction skill is weak.** BGL alert episodes mostly start without a precursor visible in the log. LogPulse is a nowcast
  and evidence tool, not a reliable early-warning system on this dataset.
- **BGL records alerts, not outages.** "Incidents" are alert episodes defined from BGL's labels.
- **Root causes are hypotheses**, never proven causes.
- **Template identities** were mined over the whole file; template counts are causal, identities are not.
- **Docker** is untested (see Gate 1). **PostgreSQL** is supported through `LOGPULSE_DB_URL` but only SQLite was run.
- **Memory:** processing the full file peaks at 7.84 GiB (parallel parsing), so ≥ 12 GiB of RAM is recommended.
- **Remediation** is simulated only and requires human approval. The **LLM** is optional and off by default.

## Outstanding tasks

- Build and run the Docker images once WSL 2 is installed (needs admin rights and a reboot).
- Optional: run against PostgreSQL.

## Attribution

BGL.log is from Loghub (Zhu et al., ISSRE 2023), originally collected by Oliner and Stearley (DSN 2007). This is an independent
hackathon project and is not affiliated with or endorsed by any company.
