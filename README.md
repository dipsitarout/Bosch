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
cp .env.example .env          # optional: ANTHROPIC_API_KEY for LLM rephrasing of advisor answers
docker compose up --build     # UI on http://localhost:8080, API docs on http://localhost:8080/docs
```

`./data` is mounted into the backend container, so the raw file, Parquet tables, SQLite database and models all persist.
See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#deployment).

## Where to look

| Page | What it shows |
|---|---|
| Overview → *End-to-end demo* | The full chain on one real incident, with timings, evidence and a downloadable report |
| Predictive Intelligence → *Evidence drill-down* | Prediction → features → anomalies → templates → original lines |
| Scenario Lab | The five use cases, plus incident replay, what-if, similar incidents, alert fatigue and custom-log stress test |
| Model Evaluation | Chronological 70/15/15 evaluation, operational metrics and SHAP |
| System Settings → *Database, API & security* | Table counts, audit log, REST route map |

## Honest headline results (held-out test period, 3 Dec 2005 – 4 Jan 2006)

- **Target:** at least one BGL alert record in the next 15 minutes. Base rate 2.4 %.
- **Selected model:** random forest (chosen on validation). PR-AUC **0.088** (95 % block-bootstrap CI 0.045–0.148), ROC-AUC 0.65,
  Brier skill +0.057, precision 10.7 %, recall 24 %. Majority-class accuracy is 97.6 %, so accuracy is not a useful metric here.
- **Early warning:** only **2 of 53** fresh alert episodes got a warning in the 15 minutes before they started (median lead 14 min).
  Most predictive signal is "alerts are already happening".
- **Alert fatigue:** against a naive hourly detector, false-positive alarm hours fall by 39 % (101 → 62), but recall of alert hours
  also falls (23 % → 12 %). That is a trade-off, not a free gain.

BGL records **alerts, not outages**. Root causes are **hypotheses**, not proven causes. Full details are in
[docs/EVALUATION_REPORT.md](docs/EVALUATION_REPORT.md).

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
