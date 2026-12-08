# LOGPULSE — predictive incident intelligence on BGL logs

> Understand the logs. Predict the failure. Prevent the incident.

LogPulse turns a large system log into early-warning intelligence. It parses the log, mines event templates,
detects anomalies, correlates events, forecasts alert activity, ranks root-cause **hypotheses**, recommends
actions that a human must approve, and lets an engineer ask questions through an evidence-grounded advisor.

Everything is benchmarked on a single real dataset: **BGL** (BlueGene/L supercomputer, Lawrence Livermore National Labs),
distributed by **Loghub**. Data that BGL does not contain (CPU, memory, latency) comes only from simulators that are
labelled **SYNTHETIC** and never mixed into BGL results.

*Independent hackathon prototype. Not affiliated with or endorsed by Bosch.*

## Quick start (local)

```bash
# backend (Python 3.12)
cd backend
pip install -r requirements-dev.txt
PYTHONUTF8=1 python -m uvicorn logpulse.api:app --host 127.0.0.1 --port 8000

# frontend (Node 20) — build once; the backend serves frontend/dist
cd ../frontend && npm ci && npm run build
```

Open http://127.0.0.1:8000, then go to **System Settings → Dataset Setup**. Either upload `BGL.log` or place it in
`data/raw/` and click **Process**. A full run takes about 5 minutes: ingestion ≈ 122 s and analytics ≈ 174 s on a 12-core laptop.
After that, **System Settings → Database, API & security → Sync from artefacts** fills the relational database (≈ 5 min).

## Quick start (Docker)

```bash
cp .env.example .env          # optional: GEMINI_API_KEY enables the LLM features (see below)
docker compose up --build     # UI on http://localhost:8080, API docs on http://localhost:8080/docs
```

If port 8080 is taken (for example by an Oracle listener), choose another: `LOGPULSE_PORT=8088 docker compose up --build`.

`./data` is mounted into the backend container, so the raw file, Parquet tables, SQLite database and models all persist.
Do not run the local server and the containers against the same `./data` at the same time, because they share one SQLite file.
Processing the complete BGL.log peaks at about 8.5 GiB, so give Docker's VM at least 12 GiB (`memory=12GB` under `[wsl2]` in
`%UserProfile%\.wslconfig`) if you ingest inside Docker. Serving already-processed data runs within the default limit.
See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#deployment).

## Where to look

| Page | What it shows |
|---|---|
| Overview → *End-to-end demo* | The full chain on one real incident, with timings, evidence and a downloadable report |
| Predictive Intelligence → *Evidence drill-down* | Prediction → features → anomalies → templates → original lines |
| Scenario Lab | The five use cases, plus incident replay, what-if, similar incidents, alert fatigue and custom-log stress test |
| Model Evaluation | Chronological 70/15/15 evaluation, operational metrics and SHAP |
| System Settings → *Database, API & security* | Table counts, audit log, REST route map |
| **Project status** (sidebar footer, `/status`) | Minimal operator view: overall verdict, clickable check cards (tests, full run, offline, UI, Docker), watch-now midplanes. The early-warning study is under Model Evaluation |

## Honest headline results (held-out test period, 3 Dec 2005 – 4 Jan 2006)

- **Target:** at least one BGL alert record in the next 15 minutes. Base rate 2.4 %.
- **Selected model:** random forest (chosen on validation). PR-AUC **0.088** (95 % block-bootstrap CI 0.045–0.148), ROC-AUC 0.65,
  Brier skill +0.057, precision 10.7 %, recall 24 %. Majority-class accuracy is 97.6 %, so accuracy is not a useful metric here.
- **Early warning:** only **2 of 53** fresh alert episodes got a warning in the 15 minutes before they started (median lead 14 min).
  Most predictive signal is "alerts are already happening". The early-warning study (`/status`, EVALUATION_REPORT.md) shows why:
  73 % of fresh episodes have no record on their midplane in the hour before. Dedicated onset models did not help, so none was
  promoted. A midplane watch list does reach about 2× chance (top-10: 15.4 % vs 7.8 %, 52 test episodes).
- **Alert fatigue:** against a naive hourly detector, false-positive alarm hours fall by 39 % (101 → 62), but recall of alert hours
  also falls (23 % → 12 %). That is a trade-off, not a free gain.

BGL records **alerts, not outages**. Root causes are **hypotheses**, not proven causes. Full details are in
[docs/EVALUATION_REPORT.md](docs/EVALUATION_REPORT.md).

## LLM features (optional, Google Gemini)

Without a key, LogPulse is fully functional and deterministic. Put `GEMINI_API_KEY=…` in `.env` (from Google AI Studio, which has a
free tier). LogPulse tries `gemini-3.5-flash`, then `gemini-3.5-flash-lite`, so an overloaded or retired model falls through to
the next. Override the list with `LOGPULSE_GEMINI_MODELS`.

Three features use the LLM:

- **AI Advisor:** rephrases each grounded answer more clearly.
- **Root Cause Analysis → "Explain with Gemini":** explains the ranked hypotheses for an on-call engineer.
- **Overview → End-to-end demo → "Write summary with Gemini":** writes an executive summary that is added to the downloaded report.

The RCA explanation and the report summary are generated only when you click the button, then cached, so free-tier quota is not wasted.

Every LLM output passes a grounding check: a number, ID or alert category that is not in the analysis gets it rejected, and the
deterministic text is shown instead. The RCA explanation must also call the candidates hypotheses. The model only ever sees
LogPulse's own analysis, never raw logs. Log-derived text is marked as untrusted, and nothing the model writes is executed. The
test suite switches the LLM off (`tests/conftest.py`), so tests stay offline and free.

**Windows proxy note:** Python and Docker follow the Windows system proxy. If it points to a proxy app that is no longer running,
every LLM call fails with "no network connection". Either fix the proxy setting or start the server with `NO_PROXY=*`.

## Deploy (Render)

One web service serves the API and the UI (root `Dockerfile`, `render.yaml`). Processing the full BGL.log needs ~8.5 GiB RAM,
so the server does not reprocess: on first start it downloads the processed data (`processed/`, `models/`, `reports/`, 199 MiB,
release `data-v1`), checks its SHA-256 and unpacks it onto the persistent disk. Serving uses about 1 GiB, so the 2 GB
**Standard** plan is enough.

1. Render → **New → Blueprint** → pick this repository (it reads `render.yaml`).
2. Set the environment variables it asks for:
   - `LOGPULSE_PASSWORD`: site password (browser prompt; any user name). Leave empty only if the site may be public.
   - `GEMINI_API_KEY`: optional; leave empty for deterministic mode.
   - `LOGPULSE_DATA_BUNDLE_URL`: `https://github.com/dipsitarout/Bosch/releases/download/data-v1/logpulse-data.tar.gz`
   - `LOGPULSE_DATA_BUNDLE_SHA256`: `1626209605d378aed427a2ff4bcc93bc113f8299354d2cc5b55ea2d77b12d0e6`
3. Deploy. `/api/health` stays open for Render's health check; everything else needs the password.

New bundle after reprocessing locally: `cd backend && python -m logpulse.bootstrap --make ../logpulse-data.tar.gz`
(prints the SHA-256; raw test logs are left out). Re-uploading BGL.log on the hosted instance is not supported on 2 GB.

## Recording test results

```bash
cd backend
PYTHONUTF8=1 python tests/record_results.py --ui --full            # pytest, offline, UI, complete-file end-to-end
LOGPULSE_PORT=8088 PYTHONUTF8=1 python tests/record_results.py --only docker   # with the containers up
```

Results go to `data/reports/test_results.json`, which is the only source for the Project status dashboard.

## Documentation

[Architecture](docs/ARCHITECTURE.md) · [Dataset](docs/DATASET_DOCUMENTATION.md) · [BGL format](docs/BGL_FORMAT.md) ·
[Model methodology](docs/MODEL_METHODOLOGY.md) · [Prediction methodology](docs/PREDICTION_METHODOLOGY.md) ·
[Evaluation report](docs/EVALUATION_REPORT.md) · [API](docs/API_DOCUMENTATION.md) · [Database schema](docs/DATABASE_SCHEMA.md) ·
[Testing](docs/TESTING.md) · [Demo script](docs/DEMO_SCRIPT.md) · [Project status](docs/PROJECT_STATUS.md)

## Attribution

The BGL dataset is used as distributed by **Loghub** (https://github.com/logpai/loghub). Please cite:

- Jieming Zhu, Shilin He, Pinjia He, Jinyang Liu, Michael R. Lyu. *Loghub: A Large Collection of System Log Datasets for
  AI-driven Log Analytics.* IEEE ISSRE, 2023.
- Adam Oliner, Jon Stearley. *What Supercomputers Say: A Study of Five System Logs.* IEEE/IFIP DSN, 2007 (original source of BGL).

The remaining research citations are listed in [docs/MODEL_METHODOLOGY.md](docs/MODEL_METHODOLOGY.md#references).
