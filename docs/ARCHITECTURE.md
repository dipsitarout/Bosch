# Architecture

## Overview

```
BGL.log ──► Ingest (parallel parse, SHA-256, manifest) ──► records.parquet  (single parsed copy, DuckDB-queried)
                                                              │
         Templates (masking + Drain3) ◄──────────────────────┤
         Feature windows (1/5/15/60 min) ◄────────────────────┤
                                                              ▼
   Anomaly engine ─ Correlation engine ─ Prediction engine ─ Risk engine ─ RCA engine ─ Recommendation engine
                                                              │
                     LangGraph multi-agent workflow ◄─────────┤──► Advisor (FAISS RAG + optional LLM, grounding check)
                                                              │
         FastAPI (REST + SSE) ──► SQLite / PostgreSQL (SQLAlchemy, derived results, audit log)
                │
         React 18 + TypeScript + Vite SPA (Recharts)
```

## Backend modules (`backend/logpulse`)

| Module | Responsibility |
|---|---|
| `ingest/parser.py`, `ingest/ingest.py` | BGL line parser (label, epoch, date, node, timestamp, location, type, component, level, message). Chunked parallel ingestion (500 k-line chunks, process pool), SHA-256, manifest, Parquet output |
| `templates/drain3_miner.py` | Parameter masking, then Drain3 (depth 4, similarity 0.5). Each distinct masked message is mined once |
| `analytics/`, `models/` | Part 1 windows, incidents (alert episodes), precursor and cascade relations, walk-forward major-incident forecaster |
| `engine/features.py` | Causal feature windows: counts, z-scores against trailing baselines, entropy, novelty |
| `engine/anomaly.py` | Statistical detectors (robust z against a trailing baseline, EWMA control chart, CUSUM) and ML detectors (Isolation Forest, PCA squared prediction error). Seasonal STL profiling for UC5 is in `usecases/uc5.py` |
| `engine/predict.py` | Multi-horizon alert-count and probability engine (EWMA, AR, Poisson GLM, NB GLM), isotonic calibration, conformal intervals |
| `engine/risk.py` | Operational-risk model combining nine factors, with contributions and band changes |
| `engine/correlation.py` | Temporal, sequence, node, component, cascade and parameter correlations |
| `engine/rca.py`, `engine/recommend.py` | Ranked root-cause hypotheses with supporting and contradicting records; recommendation catalogue, approval state machine, simulated execution |
| `agents/` | LangGraph supervisor with five specialist agents (log intelligence, anomaly detection, correlation/RCA, predictive failure, advisor), retries, fault injection, SSE event stream, JSON logs |
| `advisor/` | FAISS retrieval over records, templates, incidents and results (MiniLM embeddings, TF-IDF fallback), deterministic answers, optional LLM rephrasing with a grounding check |
| `narrative.py` | On-request LLM narratives (Google Gemini): a plain-language RCA explanation and an executive summary for the incident report. Both use the shared grounded `llm.generate()`, are cached per incident, and are audited. The deterministic text stays the answer if the LLM is off or its output fails the check |
| `evaluation.py`, `day1.py` | Part 13 evaluation protocol and Part 14 Day-1 report |
| `advanced.py` | Part 15 end-to-end chain; Part 16 drill-down, similarity, replay, what-if, custom-log analysis, alert fatigue, SHAP |
| `db.py` | SQLAlchemy models (19 tables), transactional session, sync from artefacts |
| `routes.py` | Part 18 REST surface, security middleware, audit, error logging, background jobs, startup recovery |
| `api.py` | FastAPI app, earlier route groups, SPA serving |

## Data flow and storage

- **Raw:** `data/raw/BGL.log` is kept unchanged, and its SHA-256 is recorded in the manifest.
- **Parsed:** `data/processed/records.parquet` holds 4,747,963 rows and is the **only** parsed copy. DuckDB queries it on demand,
  so process memory stays at about 0.9–1.2 GiB.
- **Derived artefacts:** Parquet (features, risk, minute series), JSON reports in `data/reports`, and models in `data/models`
  (joblib, each registered with SHA-256 in `model_registry`).
- **Relational:** SQLite `data/logpulse.db` by default; set `LOGPULSE_DB_URL` for PostgreSQL. See [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md).

## Streaming, progress and resume

- Ingestion reads the file in 500,000-line chunks across a process pool. Progress is reported through `GET /api/job`.
- Long analyses (evaluation, e2e, replay, DB sync) run as background jobs with progress endpoints.
- `load_log_records()` copies records into the DB in chunks and **resumes** after the highest line number already present.
- On restart, ingestion jobs left `running` are marked `interrupted`, and agent workflows left running are marked failed
  with a reason. Re-running ingestion starts from the unchanged raw file.

## Security and reliability (Part 20)

| Control | Implementation |
|---|---|
| Secrets | Read only from the environment (`GEMINI_API_KEY`, also loaded from `.env`); `.env` is git-ignored and `.env.example` has no values |
| SQL | DuckDB and SQLAlchemy queries take parameters (`?` / bound params); filter values never go into SQL strings |
| Uploads | BGL: `.log` only, filename regex `[A-Za-z0-9._-]`, streamed to a `.part` file, size limit (`LOGPULSE_MAX_UPLOAD_MB`), NUL-byte check, partial file deleted on rejection. Custom input: 20 MiB, text only, stored separately under `data/custom` |
| Request size | 1 MiB limit on JSON bodies, enforced in middleware (413) |
| Path traversal | `os.path.basename` + regex on uploads; SPA file serving resolves the path and requires it to stay under `frontend/dist`; ingestion requires a file directly in `data/raw` |
| Input validation | Pydantic models with bounds on every body; query parameters with `ge`/`le`/`pattern` |
| Safe rendering | React escapes all text; there is no `dangerouslySetInnerHTML`. CSP `script-src 'self'`, `X-Frame-Options DENY`, `nosniff` |
| Untrusted log text | Log content is parsed as data only, and nothing from a log or an LLM response is executed. The LLM prompt wraps facts in `<log_data>` and says not to follow instructions in them. LLM output is rejected if it introduces any number, ID or category that is not in the grounded material |
| Human approval | Recommendation execution requires the `Approved` state (409 otherwise); execution is simulated; every transition is audited |
| Audit | Every POST/PUT/PATCH/DELETE under `/api` is written to `audit_logs` (action, path, status, client, latency) |
| Error logging | Unhandled exceptions are written with their traceback to `data/logs/api_errors.log`; the client gets only an error id |
| Model versions | Every artefact has its SHA-256 in `model_registry`; predictions carry a `model_version` string |
| CORS | Origins from `LOGPULSE_CORS_ORIGINS`; only GET/POST methods |

## Frontend

React 18, TypeScript, Vite and Recharts, served by the backend or by nginx in Docker.

**Deviation from the preferred stack (Part 17), documented on purpose:** the UI uses a hand-written CSS design system
(`src/styles.css`) instead of Tailwind. The incident graph is drawn as tables and SVG instead of React Flow, and icons are
Unicode glyphs instead of Lucide. The styling was built before Part 17 arrived, and moving to Tailwind would have meant
rewriting every page without changing what the product does. Charts use Recharts as specified.

## Deployment

`docker-compose.yml` defines:

- **backend:** Python 3.12-slim, CPU-only torch, the MiniLM model baked in for offline use, non-root user,
  `/data` volume, and a health check on `/api/health`.
- **frontend:** a Node 20 build stage, then nginx 1.27, which proxies `/api` with buffering off for SSE and streams uploads.
  It has its own health check at `/healthz`.
- **postgres** (optional profile).

Configuration comes from `.env`. Start everything with `docker compose up --build`.

*Status (2026-12-08):* built and verified on the development machine (Docker 29.8.2, WSL 2):
- Images: `bosch-backend` 2.95 GB, `bosch-frontend` 74.9 MB; the embedding model is baked in, so the containers work offline.
- Both health checks report healthy, the backend runs as a non-root user (uid 10001), and nginx proxies `/api`.
- The full headless-Chrome UI check passes through nginx; it is recorded by `tests/record_results.py --only docker`.
- Two issues were found and fixed during this verification:
  - nginx dropped its server-level security headers on `/`, because `location /` defined its own `add_header`; the headers are now repeated there;
  - the Drill down and Simulate buttons could be clicked before their default time loaded, which sent an empty time (400); they are now disabled until it loads.
- The host port is configurable with `LOGPULSE_PORT` (default 8080; on the dev machine an Oracle listener holds 8080, so 8088 was used).
- Processing the complete BGL.log peaks at about 8.5 GiB, more than the default WSL VM limit (about 7.4 GiB here). To ingest inside Docker, raise the limit in `.wslconfig`.
