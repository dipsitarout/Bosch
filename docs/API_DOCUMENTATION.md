# API documentation

Base URL: `http://127.0.0.1:8000` (local) or `http://localhost:8080` (Docker, through nginx).
The interactive OpenAPI schema with request and response models is at **`/docs`**; the raw schema is at `/openapi.json`.

## Conventions

- **Lists** return `{items, total, page, page_size, pages}`. `page` ≥ 1 and 1 ≤ `page_size` ≤ 500 (otherwise 422).
- **Times** are ISO-8601 in UTC (for example `2005-12-04T18:16:00Z`).
- **Errors:**
  - 400 invalid value (bad time, unknown parameter value)
  - 404 unknown resource
  - 409 conflict (job already running, approval required, data not processed yet)
  - 413 body or upload too large
  - 422 schema validation
  - 500 returns `{detail, error_id}`; the traceback goes only to `data/logs/api_errors.log`
- **Origin:** every analytical response carries `data_origin`: `REAL`, `SYNTHETIC`, `SIMULATED (...)` or `CUSTOM INPUT`.
- **Audit:** every state-changing call (POST/PUT/PATCH/DELETE) is written to `audit_logs`.

## Required routes (Part 18)

### Dataset
| Method | Path | Notes |
|---|---|---|
| POST | `/api/dataset/upload?start=true` | multipart `file`. `.log` only; name `[A-Za-z0-9._-]`; streamed with SHA-256; ≤ `LOGPULSE_MAX_UPLOAD_MB` (default 2,048); NUL bytes rejected |
| GET | `/api/dataset/status` | files in `data/raw`, ingestion state, job progress |
| POST | `/api/dataset/ingest` | `{"filename":"BGL.log","analytics":true}`; file must be directly inside `data/raw` |
| GET | `/api/dataset/manifest` | SHA-256, counts, time range, parser version, category distribution |
| GET | `/api/dataset/statistics` | levels, components, categories, templates, midplanes, parse status, incidents |

### Logs
| Method | Path | Notes |
|---|---|---|
| GET | `/api/logs` | filters `levels`, `categories` (comma lists), `node`, `component`, `event_id` (`E\d+`), `start`, `end`, `alerts_only`, `parse_status`, `order` |
| GET | `/api/logs/search?q=` | substring search (1–200 characters) plus the same filters |
| GET | `/api/logs/{line_no}` | one record with raw line, template, context and anomaly status |

### Events
| Method | Path | Notes |
|---|---|---|
| GET | `/api/events` | event types; `sort=count|alert_ratio|event_id|first_seen`, `category` |
| GET | `/api/events/templates` | Drain3 templates; `q` filters template text |
| GET | `/api/events/statistics` | per event per UTC day (from the DB), plus frequent, rare, new and transition summaries |

### Anomalies
| Method | Path | Notes |
|---|---|---|
| GET | `/api/anomalies` | persisted results; `algorithm`, `severity`, `start`, `end` |
| GET | `/api/anomalies/{anomaly_id}` | result, detector detail and up to 20 alert records inside it |
| POST | `/api/anomalies/run` | `{"detector":"ewma|robust_z|cusum|isolation_forest|pca_spe","metric":"severe","resolution":5,"start":…,"end":…}`; results are persisted |

### Predictions
| Method | Path | Notes |
|---|---|---|
| POST | `/api/predictions/run` | `{"time":"…","horizon":5|15|30|60}`; result is persisted with suffix `-api` |
| GET | `/api/predictions` | `horizon`, `start`, `end`, `min_probability`, `source=batch|api` |
| GET | `/api/predictions/{prediction_id}` | one stored prediction |

### Incidents (alert episodes)
| Method | Path | Notes |
|---|---|---|
| GET | `/api/incidents` | `major`, `category`, `period=discovery|evaluation` |
| GET | `/api/incidents/{id}` | details and the first alert records |
| GET | `/api/incidents/{id}/timeline` | per-minute records and alerts, plus the abnormal event sequence |
| GET | `/api/incidents/{id}/evidence` | cited original lines (supporting and contradicting), paginated |
| GET | `/api/incidents/{id}/root-causes` | ranked HYPOTHESES (persisted on access) |

### Recommendations
| Method | Path | Notes |
|---|---|---|
| GET | `/api/recommendations` | `incident_id`, `status`, plus counts per status |
| POST | `/api/recommendations/{id}/approve` | body `{"actor":"name","note":"…"}` (actor `[\w .@-]{1,80}`) |
| POST | `/api/recommendations/{id}/reject` | same body |
| POST | `/api/recommendations/{id}/simulate` | **409 unless Approved**. Simulated execution only; `simulate_failure: true` exercises the failure path |

### Agents
| Method | Path | Notes |
|---|---|---|
| GET | `/api/agents` | the LangGraph workflow graph (nodes, edges, agents) |
| GET | `/api/agents/history` | recorded workflow runs; filter `incident_id` |
| GET | `/api/agents/stream?workflow_id=WF-…&after=0` | Server-Sent Events of agent events (resumable with `after` or `Last-Event-ID`) |

Starting a run: `POST /api/agents/run {"incident_id": "INC-0485"}`.

### Advisor
| Method | Path | Notes |
|---|---|---|
| POST | `/api/advisor/chat` | `{"message": "…" (1–2,000 chars), "session_id", "incident_id", "use_llm": true}` → answer, citations, intent, mode |

Streaming variant: `GET /api/advisor/stream?question=…` (SSE events `status`, `meta`, `token`, `done`).

### Evaluation
| Method | Path | Notes |
|---|---|---|
| POST | `/api/evaluation/run` | background job; progress at `/api/evaluation/job` |
| GET | `/api/evaluation` | protocol, all model metrics, early warning, count forecast, operational metrics |
| GET | `/api/evaluation/models` | per-model validation and test metrics (DB), plus the model registry (artefact SHA-256) |

### Scenarios
| Method | Path | Notes |
|---|---|---|
| GET | `/api/scenarios` | UC1–UC5, E2E, REPLAY, WHATIF, SIMILAR, FATIGUE, with run counts |
| POST | `/api/scenarios/{id}/run` | `{"params": {...}}`; for example UC1/UC3 `incident_id`, UC2 `seed`/`growth_rate`, UC4 `seed`/`growth_pct_per_min`, UC5 `example: "A"|"B"` |
| GET | `/api/scenarios/{id}/results` | persisted runs (`scenario_runs`); `CUSTOM` also lists custom-log analyses |

### System
| Method | Path | Notes |
|---|---|---|
| GET | `/api/health` | liveness (used by Docker health checks) |
| GET | `/api/llm/status` | whether the optional LLM is available, and why not |
| GET / POST | `/api/llm/rca/{incident_id}` | GET: cached plain-language RCA explanation. POST: generate it (one Gemini call; grounding-checked; must call candidates hypotheses) |
| GET / POST | `/api/llm/report/{incident_id}` | GET: cached executive summary. POST: generate it from the end-to-end report (409 if not run); once accepted it is inserted at the top of `/api/e2e/report.md` |
| GET | `/api/early-warning/study` · POST `/api/early-warning/study/run` · GET `/api/early-warning/study/job` | early-warning study results, re-run, job status |
| GET | `/api/early-warning/watchlist?k=10&days=30` | midplanes ranked by alerts in the previous `days` (causal), with the measured hit rate |
| GET | `/api/project-status` | recorded test results, gates derived from them, evaluation headline, study, Docker probe |
| GET | `/api/system/status` | store, DB table counts, LLM availability, model files, jobs, memory, disk, limits |

## Additional routes (Parts 15–16 and DB)

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/demo/incidents` | major incidents in the held-out test period (demo candidates) |
| POST/GET | `/api/e2e/run`, `/api/e2e/job`, `/api/e2e?incident_id=`, `/api/e2e/report.md` | end-to-end chain (background job), result, Markdown incident report |
| GET | `/api/drilldown?t=&horizon=` | evidence-first drill-down |
| GET | `/api/similarity?incident_id=&k=&earlier_only=` | historical similarity, with methodology and disclaimer |
| POST/GET | `/api/replay/{incident_id}` | prepare / read a deterministic replay (`pre_min`, `post_min`, `run_agents`) |
| POST | `/api/whatif` | `{"time","horizon","alert_multiplier" 0–20,"acceleration","burst","resource_growth","latency_growth"}` |
| POST | `/api/custom/analyze` | multipart `file` (.log/.txt/.out/.csv, ≤ 20 MiB): CUSTOM INPUT analysis |
| GET | `/api/fatigue` | alert-fatigue comparison |
| GET | `/api/shap?t=` or `?row=` | SHAP for a test-period row of the Part 13 model |
| GET/POST | `/api/db/status`, `/api/db/sync`, `/api/db/job` | database counts and sync from artefacts |
| GET | `/api/audit` | audit log, paginated |

The earlier page-specific route groups (`/api/dash/*`, `/api/engine/*`, `/api/risk/*`, `/api/corr/*`, `/api/rca/*`, `/api/rec/*`,
`/api/uc1…uc5/*`, `/api/eval/*`, `/api/day1/*`) remain available and are listed in `/docs`.

## Example

```bash
curl -s -X POST localhost:8000/api/predictions/run -H 'Content-Type: application/json' \
     -d '{"time":"2005-12-04T18:16:00Z","horizon":15}'
curl -s 'localhost:8000/api/incidents?major=true&period=evaluation&page_size=5'
curl -s -F file=@my_service.log localhost:8000/api/custom/analyze
```
