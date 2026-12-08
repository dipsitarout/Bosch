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
| Docker | **Built and verified (2026-12-08):** both containers healthy, nginx proxy and security headers, non-root backend, UI check 55/55 through nginx (recorded check 58/58). See § Update 2026-12-08. |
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
| Early-warning study | Why early warning is weak, with an onset model, per-template precursors and a midplane watch list (see § Update 2026-12-08) |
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

## Update 2026-12-08: early-warning study, Project status dashboard, Docker ✅

| | |
|---|---|
| Question | Why is LogPulse not a reliable early-warning system on BGL, and can it be improved? |
| Diagnosis (measured) | 73 % of the 525 fresh alert episodes have **no** non-alert record on their midplane in the hour before. The median hour before an episode is 83 % empty buckets, and 21 % follow a completely empty hour. The most common first alert is KERNMC (machine check, 235 of 525). The current model learns persistence, which is useless for an episode that starts from silence. |
| Tried | (1) A dedicated onset model trained only on quiet issue times, threshold fixed on validation at ≤ 1 false-warning run per day; (2) the same plus 318 per-template precursor features (vocabulary from train only); (3) both at 15 and 60 min. |
| Result | No meaningful gain. 15 min: test PR-AUC 0.027–0.033 against a 0.019 base rate, 1/53 fresh episodes caught. 60 min: best 4/53. **Not promoted**, because promoting it would be overfitting to noise. |
| Improvement kept | A **midplane watch list** (where, not when): ranking by the previous 30 days' alerts, the top 10 contained the next fresh episode's midplane in 8/52 test cases (15.4 %) against 7.8 % by chance. Validation: 20/87 (23.0 %). Modest, small-sample evidence. It is served at `/api/early-warning/watchlist` and shown as a prioritisation aid. |
| What would really help | Data BGL does not contain: hardware telemetry (temperatures, ECC counters), scheduler logs, maintenance windows |
| Dashboard | **Project status · control room** (`/status`, linked from the sidebar footer, so the 14 numbered items are unchanged). Operator view, kept minimal: the verdict, five clickable check cards (tests, full BGL.log run, offline, UI, Docker) that open their item lists, and a "Watch now" list of the five midplanes with the most recent alert activity. Model metrics and the early-warning study (with its working RE-RUN STUDY button) moved to Model Evaluation → Early-warning study. Gates are still derived by the API. Every number comes from `/api/project-status`, which reads recorded files only. |
| Docker | Images built: backend 2.95 GB (embedding model baked in, offline), frontend 74.9 MB. Both containers healthy, backend runs as uid 10001, nginx proxies `/api`. |
| Bugs found and fixed | (1) nginx dropped `X-Frame-Options`, `nosniff` and `Referrer-Policy` on `/`, because `location /` had its own `add_header`; (2) the Drill down and Simulate buttons could be clicked before their default time loaded, which sent an empty time and got a 400 (seen only on the slower containerised backend); (3) the host port is now configurable with `LOGPULSE_PORT`, because an Oracle listener holds 8080 on this machine; (4) watch-list ties are now ordered deterministically. |

**Recorded results (final code, `data/reports/test_results.json`)**

| Check | Result | Time |
|---|---|---|
| pytest, 8 files | **129 passed**, 0 failed, 0 errors, 0 skipped | 445 s |
| Complete BGL.log, 13-step end-to-end | **13/13**, peak memory 8.51 GiB | 633 s |
| Offline (no key, network blocked) | **12/12** | 70 s |
| UI check, local server | **59/59** | 194 s |
| Docker deployment (health, headers, UI through nginx) | **58/58** | 162 s |
| Gates verified from recorded evidence | **8/8** | — |

**Files created:** `backend/logpulse/early_warning_study.py`, `backend/logpulse/project_status.py`, `backend/tests/test_early_warning.py`,
`backend/tests/record_results.py`, `frontend/src/pages/ControlRoom.tsx`.
**Files modified:**
- backend: `logpulse/routes.py` (5 routes), `tests/ui_check.py` (`/status`, RE-RUN STUDY check, waits for enabled buttons);
- frontend: `App.tsx`, `styles.css` (styles scoped to `.cr`), `pages/Advanced.tsx`, `nginx.conf`;
- deployment: `docker-compose.yml`, `.gitignore`;
- docs: `README.md`, `ARCHITECTURE.md`, `EVALUATION_REPORT.md`, `TESTING.md`, `PROJECT_STATUS.md`.

**Repository:** pushed to GitHub (`main`). `data/` (BGL.log, Parquet, models, reports, database) and `.env` are excluded.

---

## Update 2026-12-08 (2): Gemini LLM, correlation-graph fix, simpler status page ✅

| | |
|---|---|
| LLM | **Google Gemini only** (Anthropic removed everywhere). `GEMINI_API_KEY` in `.env`. Models are tried in order (`gemini-3.5-flash` → `gemini-3.5-flash-lite`), so an overloaded (503), rate-limited (429) or retired (404) model falls through to the next. It is used in three places: advisor rephrasing; the RCA "Explain with Gemini" button; and the "Write summary with Gemini" button, whose summary goes at the top of the downloaded incident report. Every output passes the grounding check (no new number, ID or category), and the RCA text must call the candidates hypotheses. The two buttons are on demand, and their results are cached and audited. |
| Verified live | With the real key: the RCA explanation, advisor answers and report summary were all accepted by the grounding check. One summary claim ("881 KERNMNTF alert records") was checked by hand against the report, which says "KERNMNTF (881)". |
| `.env` | The local server now reads `.env` (it never did before; only Docker did). Values already set in the environment take precedence. The test suite switches the LLM off (`tests/conftest.py`), so tests stay offline and free. |
| Correlation graph | Fixed: every node was drawn in one corner, because the raw layout coordinates overwrote the scaled ones. The UI check now asserts the nodes are spread over the canvas. |
| Status page | Simplified: one verdict, five check marks, the gates, two sentences on prediction and three on early warning. All details are behind "Show details". A check recorded on older code is marked "earlier run". |
| Machine note | The Windows system proxy points to `127.0.0.1:52955`, where nothing is listening. Python (pip, the LLM client) and Docker (image pulls) fail through it. For now the server is started with `NO_PROXY=*`. Fix the proxy setting, or start the proxy app, to rebuild the Docker images. |

**Recorded (final code):** pytest **134 passed** (0 failed, 542 s) · offline **12/12** · UI see TESTING.md · complete-file end-to-end 13/13
(recorded earlier the same day; the pipeline code has not changed since) · Docker 58/58 recorded *before* the Gemini change: the image must be
rebuilt to include `google-genai`.

## Known limitations

- **Prediction skill is weak.** BGL alert episodes mostly start without a precursor visible in the log. LogPulse is a nowcast
  and evidence tool, not a reliable early-warning system on this dataset.
- **BGL records alerts, not outages.** "Incidents" are alert episodes defined from BGL's labels.
- **Root causes are hypotheses**, never proven causes.
- **Template identities** were mined over the whole file; template counts are causal, identities are not.
- **PostgreSQL** is supported through `LOGPULSE_DB_URL` but only SQLite was run.
- **Memory:** processing the full file peaks at 8.51 GiB (parallel parsing), so ≥ 12 GiB of RAM is recommended. Inside Docker, raise the WSL VM limit before ingesting.
- **Remediation** is simulated only and requires human approval. The **LLM** is optional and off by default.

## Outstanding tasks

- Rebuild the Docker images (adds `google-genai`) once the system proxy is fixed, then `python tests/record_results.py --only docker`.
- Optional: run against PostgreSQL.
- Optional: ingest the complete file inside Docker after raising the WSL memory limit to 12 GiB or more.

## Attribution

BGL.log is from Loghub (Zhu et al., ISSRE 2023), originally collected by Oliner and Stearley (DSN 2007). This is an independent
hackathon project and is not affiliated with or endorsed by any company.
