# Database schema

- **Engine:** SQLAlchemy 2.0 declarative models in `backend/logpulse/db.py`.
- **Default:** SQLite at `data/logpulse.db` (WAL, foreign keys on).
- **PostgreSQL:** set `LOGPULSE_DB_URL=postgresql+psycopg://user:pass@host/db` and install `psycopg`. Only portable column types are used
  (Integer, BigInteger, Float, String, Text, Boolean, DateTime(tz), JSON), and every query goes through SQLAlchemy with bound
  parameters, so no SQL changes are needed. Tables are created on first connection (`create_all`).
- **Transactions:** `db.session()` commits on success and rolls back on any exception (covered by a test). `sync()` replaces
  each table inside its own transaction, so a failure never leaves a half-written table.

## Raw-data policy (no unnecessary duplicates)

`BGL.log` is stored once, unchanged, in `data/raw`. Its parsed form is stored once, in `data/processed/records.parquet`,
which DuckDB queries directly.

`log_records` is part of the schema and can be filled in chunks with `db.load_log_records(store, limit=None, chunk=100_000)`.
The loader resumes from the highest line already loaded. It is **empty by default**, because a second copy of 4.7 M rows
brings no benefit while Parquet serves every query.

## Tables

| Table | Key | Contents | Indexes |
|---|---|---|---|
| `dataset_manifest` | id | file name, SHA-256 (unique), size, line/valid/alert counts, time range, parser version, source, full manifest JSON | sha256 unique |
| `ingestion_jobs` | id, `job_key` unique | dataset SHA, status, stage, progress, records processed, start/finish, error, detail | dataset_sha256, status |
| `log_records` | `line_no` | ts_us, alert_category, is_alert, node, midplane, component, level, template_id, message, parse_status | **ts_us, alert_category, node, template_id (event), level** |
| `event_templates` | template_id | event_id (unique), template, count, alert_count, alert_ratio, top_category, first/last seen, first line | event_id, top_category |
| `event_statistics` | id | event_id, UTC day, records, alerts, distinct nodes | event_id, day |
| `feature_windows` | id | resolution, start_us, events, alerts, severe, nodes, templates, new templates, entropy, alerts_z, events_z | start_us |
| `anomaly_results` | id, `anomaly_id` unique | algorithm, metric, resolution, start/end, **severity**, score, threshold, observed, baseline, explanation, model version | algorithm, start_us, severity |
| `prediction_results` | id, `prediction_id` unique | **issued_us**, horizon, probability, expected count, interval, risk category, observed, status, model version, source, detail JSON | issued_us, horizon, (horizon, issued_us) |
| `incident_records` | `incident_id` | category, start/end, major, alert records, midplanes, category mix, period, definition | category, start_us, major |
| `correlated_events` | id | correlation id, **incident_id** (FK, nullable), method, source/related event, Δt, score, relationship, instances, evidence | correlation_id, incident_id, method, source, related |
| `root_cause_hypotheses` | id | **incident_id** (FK), hypothesis id, rank, text, score, confidence, label, detail JSON, engine version | incident_id |
| `evidence_records` | id | incident_id, subject type/id, role (supporting/contradicting), **line_no**, ts_us, event_id, node, note | incident_id, subject_id, line_no |
| `recommendations` | `rec_id` | incident_id, priority, title, action, status, confidence, detail JSON | incident_id, priority, status |
| `recommendation_approvals` | id | rec_id, from → to status, actor, note, time, simulated | rec_id |
| `agent_executions` | id | workflow_id, incident_id, agent, status, start/end, duration, summary, error | workflow_id, incident_id |
| `model_registry` | id | name, version (`name@sha12`), artefact, SHA-256, size, trained-on dataset SHA, purpose | name |
| `model_evaluations` | id | evaluation version, model, horizon, split, selected, PR-AUC, ROC-AUC, Brier, F1, precision, recall, metrics JSON | model |
| `scenario_runs` | id, `run_id` unique | scenario id, data origin, parameters, summary, duration | scenario_id, created_at |
| `audit_logs` | id | time, actor, action, method, path, status code, client, detail | at, action |

## Current contents (after `POST /api/db/sync`)

| Table | Rows |
|---|---:|
| prediction_results | 123,699 (61,849 per horizon × 2, plus API predictions) |
| feature_windows | 61,849 |
| event_statistics | 11,118 |
| correlated_events | 6,898 |
| evidence_records | 4,461 |
| anomaly_results | 1,704 |
| incident_records | 532 |
| root_cause_hypotheses | 459 (88 major evaluation-period incidents, plus incidents analysed through the API) |
| event_templates | 403 |
| recommendations | 21 |
| model_registry / model_evaluations | 6 / 12 |
| dataset_manifest / ingestion_jobs | 1 / 1 |
| log_records | 0 (by policy) |

The sync takes about 315 s. Run it from System Settings → Database, API & security, or with `POST /api/db/sync`.
