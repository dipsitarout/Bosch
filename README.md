# LOGPULSE — predictive incident intelligence on BGL logs

> Understand the logs. Predict the failure. Prevent the incident.

LogPulse turns one large, real system log into incident intelligence. It parses every line, mines event templates, builds
causal time-window features, detects anomalies, forecasts alert activity, scores operational risk, correlates events, ranks
root-cause **hypotheses**, proposes actions that a human must approve, and answers questions through an evidence-grounded
advisor. A LangGraph multi-agent workflow ties the engines together. A React dashboard shows the results, and a FastAPI REST
API exposes them.

Everything is benchmarked on a single real dataset: **BGL** (BlueGene/L supercomputer, Lawrence Livermore National Labs),
distributed by **Loghub**. Data that BGL does not contain (CPU, memory, latency) comes only from simulators. Their output is
labelled **SYNTHETIC** and never mixed into BGL results.

*Independent hackathon prototype. Not affiliated with or endorsed by Bosch.*

**Ground rules:**
- BGL records **alerts, not outages**, so LogPulse never claims to predict outages.
- Root causes are **hypotheses**, not proven causes.
- Every number on screen is computed from the data or from recorded test runs. Weak results are reported as weak.

---

## Contents

1. [Quick start](#1-quick-start)
2. [System architecture](#2-system-architecture)
3. [End-to-end data flow](#3-end-to-end-data-flow)
4. [Step-by-step transformations](#4-step-by-step-transformations)
5. [Models and methods](#5-models-and-methods)
6. [Evaluation protocol and results](#6-evaluation-protocol-and-results)
7. [Comparisons: what was tried and what won](#7-comparisons-what-was-tried-and-what-won)
8. [Multi-agent workflow (LangGraph)](#8-multi-agent-workflow-langgraph)
9. [AI Advisor and the optional Gemini LLM](#9-ai-advisor-and-the-optional-gemini-llm)
10. [Root cause, recommendations and human approval](#10-root-cause-recommendations-and-human-approval)
11. [The five use cases](#11-the-five-use-cases)
12. [Differentiating features](#12-differentiating-features)
13. [Storage: files and database](#13-storage-files-and-database)
14. [REST API](#14-rest-api)
15. [Frontend](#15-frontend)
16. [Security and reliability](#16-security-and-reliability)
17. [Testing](#17-testing)
18. [Deployment](#18-deployment)
19. [Design choices and trade-offs](#19-design-choices-and-trade-offs)
20. [Limitations](#20-limitations)
21. [Repository layout](#21-repository-layout)
22. [Documentation and attribution](#22-documentation-and-attribution)

---

## 1. Quick start

### Local

```bash
# backend (Python 3.12)
cd backend
python -m pip install -r requirements-dev.txt
PYTHONUTF8=1 python -m uvicorn logpulse.api:app --host 127.0.0.1 --port 8000

# frontend (Node 20) — build once; the backend serves frontend/dist
cd ../frontend && npm ci && npm run build
```

1. Open http://127.0.0.1:8000 and go to **System Settings → Dataset Setup**.
2. Either upload `BGL.log` or put it in `data/raw/`, then click **Process**.
   - A full run takes about 5 minutes on a 12-core laptop: ingestion ≈ 122 s, analytics ≈ 174 s.
   - It peaks at about 8.5 GiB of RAM.
3. Optionally, fill the relational database with **System Settings → Database, API & security → Sync from artefacts** (≈ 5 min).

### Docker (two containers)

```bash
cp .env.example .env          # optional: GEMINI_API_KEY enables the LLM features
docker compose up --build     # UI on http://localhost:8080, API docs on http://localhost:8080/docs
LOGPULSE_PORT=8088 docker compose up --build   # if port 8080 is taken
```

`./data` is mounted into the backend container. Processing the full log inside Docker needs a WSL/VM memory limit of at least
12 GiB. Serving already-processed data fits within the default limit.

### Hosted (Render)

See [§18 Deployment](#18-deployment). In short: one container, a persistent disk, a site password, and a verified bundle of the
already-processed data.

### Windows proxy note

Python and Docker follow the Windows system proxy. If it points to a proxy app that is no longer running, pip, Docker pulls and
LLM calls fail. Fix the setting, or run with `NO_PROXY=*`.

---

## 2. System architecture

```mermaid
flowchart TB
    subgraph SRC["Source"]
        RAW["BGL.log<br/>4,747,963 lines · 709 MiB<br/>SHA-256 recorded"]
    end
    subgraph ING["Ingestion"]
        PARSE["Parallel parser<br/>500k-line chunks · process pool"]
        MASK["Typed masking<br/>LOC · IP · MAC · HEX · PATH · NUM"]
        DRAIN["Drain3 template mining<br/>depth 4 · sim 0.5 → 403 event types"]
    end
    subgraph STORE["Analytical store"]
        PQ[("records.parquet<br/>single parsed copy<br/>queried with DuckDB")]
        ART[("Parquet features · JSON reports<br/>joblib models")]
        DB[("SQLite / PostgreSQL<br/>19 tables · audit log")]
    end
    subgraph ENG["Engines"]
        FEAT["Causal features<br/>1/5/15/30/60 min"]
        ANOM["Anomaly engine<br/>robust z · EWMA · CUSUM · IF · PCA"]
        PRED["Prediction engine<br/>EWMA · AR · Poisson · NB GLM"]
        RISK["Risk engine<br/>9-factor logistic"]
        CORR["Correlation engine<br/>6 methods"]
        RCA["RCA engine<br/>ranked HYPOTHESES"]
        REC["Recommendation engine<br/>approval state machine"]
    end
    subgraph AI["Orchestration and AI"]
        AG["LangGraph supervisor<br/>+ 5 agents"]
        ADV["Advisor<br/>intent routing · FAISS RAG"]
        LLM["Gemini (optional)<br/>grounding-checked"]
    end
    subgraph SERVE["Serving"]
        API["FastAPI<br/>REST + SSE · security middleware"]
        UI["React 18 + TypeScript + Vite<br/>Recharts · 14 pages + status"]
    end
    RAW --> PARSE --> MASK --> DRAIN --> PQ
    PQ --> FEAT --> ANOM & PRED & RISK
    PQ --> CORR --> RCA --> REC
    ANOM & PRED & RISK --> RCA
    FEAT --> ART
    ANOM & PRED & RISK & CORR & RCA & REC --> ART
    ART --> DB
    ART --> AG
    AG --> ADV
    ADV -. "rephrase only" .-> LLM
    RCA -. "explain on click" .-> LLM
    PQ & ART & DB --> API
    AG & ADV --> API
    API --> UI
```

| Layer | Technology |
|---|---|
| Backend | Python 3.12, FastAPI, Uvicorn, Pydantic 2 |
| Analytical storage | Apache Parquet (pyarrow) queried in place with **DuckDB**; pandas / NumPy |
| Relational storage | SQLAlchemy 2.0 on SQLite by default (WAL); PostgreSQL through `LOGPULSE_DB_URL` |
| Log parsing | Hand-written BGL parser plus **Drain3** template mining |
| ML / statistics | scikit-learn, statsmodels, SciPy, SHAP, NetworkX |
| Retrieval | FAISS over sentence-transformers `all-MiniLM-L6-v2` embeddings; TF-IDF fallback |
| Agents | LangGraph 1.0 (supervisor plus five specialist agents), Server-Sent Events |
| LLM (optional) | Google Gemini via `google-genai` (`gemini-3.5-flash`, then `gemini-3.5-flash-lite`) |
| Frontend | React 18, TypeScript, Vite, React Router, Recharts, hand-written CSS design system |
| Deployment | Docker (backend plus nginx frontend), docker-compose, single-image Render blueprint |

---

## 3. End-to-end data flow

```mermaid
flowchart LR
    A["1 · Upload / place BGL.log"] --> B["2 · Validate<br/>.log, name, size, NUL bytes,<br/>SHA-256 while streaming"]
    B --> C["3 · Parse every line<br/>10 fields + location grammar"]
    C --> D["4 · Mask parameters"]
    D --> E["5 · Drain3 → template_id / E-id"]
    E --> F[("records.parquet")]
    F --> G["6 · Window aggregation<br/>1/5/15/30/60-min buckets"]
    G --> H["7 · Causal features<br/>counts · z vs trailing baseline ·<br/>entropy · novelty · calendar"]
    F --> I["8 · Alert episodes = incidents<br/>60-min quiet gap · major ≥ 8 midplanes<br/>or ≥ 1,000 alerts"]
    H --> J["9 · Anomaly detection"]
    H --> K["10 · Multi-horizon prediction<br/>+ calibration + conformal intervals"]
    H --> L["11 · Risk score + bands"]
    F --> M["12 · Correlation<br/>temporal · sequence · node ·<br/>component · cascade · parameter"]
    I & J & K & L & M --> N["13 · RCA hypotheses<br/>supporting + contradicting lines"]
    N --> O["14 · Recommendations<br/>Suggested → Approved → Executed (simulated)"]
    J & K & L & N & O --> P["15 · Agents + Advisor"]
    P --> Q["16 · REST API / SSE"]
    Q --> R["17 · Dashboard"]
    J & K & L & M & N & O --> S[("DB sync<br/>19 tables")]
```

The background job manager (`pipeline.py`) runs the stages in this order and reports progress at `GET /api/job`:

| Stage | Progress | What happens |
|---|---:|---|
| `ingest` | 0–50 % | Parallel parse, SHA-256, manifest, Drain3, `records.parquet` |
| `analytics` | 50–95 % | Loading parsed events → 5-min windows → incidents and per-category episodes → features → behavioural anomaly detectors (fitted on normal discovery-period windows) → walk-forward major-incident forecaster (monthly folds) → precursor and cascade mining → incident enrichment (risk trajectory, precursors, similarity) → anomaly episodes and spatial aggregates → persist |
| `use-cases` | 95 % | Minute series, UC1 forecaster, UC5 seasonal profile (`usecases/precompute.py`) |
| `core-engine` | 96–100 % | Feature tables at 5 resolutions → anomaly benchmark → prediction engine (`engine/build.py`) |
| `finalise` | 99 % | New artefacts are loaded into the query store |

Measured on the complete file: ingestion 121.6 s (≈ 39,000 records/s), analytics 173.9 s.

---

## 4. Step-by-step transformations

### 4.1 Raw line → structured record (`ingest/parser.py`, v1.2.0)

```
- 1117838570 2005.06.03 R02-M1-N0-C:J12-U11 2005-06-03-15.42.50.675872 R02-M1-N0-C:J12-U11 RAS KERNEL INFO instruction cache parity error corrected
│ │          │          │                   │                          │                   │   │      │    └ message
│ │          │          │                   │                          │                   │   │      └ level
│ │          │          │                   │                          │                   │   └ component
│ │          │          │                   │                          │                   └ event type
│ │          │          │                   │                          └ node (repeated)
│ │          │          │                   └ local timestamp
│ │          │          └ node / location
│ │          └ date
│ └ epoch seconds (UTC)
└ alert label: '-' = normal, otherwise the alert category
```

| Output field | Transformation |
|---|---|
| `line_no` | 1-based line number. Every finding in LogPulse cites it |
| `label`, `alert_category`, `is_alert` | `-` means normal; any other label is the alert category (41 categories) |
| `ts_us` | epoch seconds × 10⁶ + the microsecond fraction of the local timestamp, giving canonical UTC microseconds |
| `node`, `midplane`, `location_kind` | Location grammar `R<rack>-M<midplane>[-N..][-C:J..-U.. / -I:J.. / -L..]`. `NULL` becomes `node = null` and is counted |
| `event_type`, `component`, `level`, `message` | Split by position |
| `template_id`, `event_id` | Drain3 cluster; `E<n>` = template_id + 1 |
| `parse_status`, `parse_confidence` | `standard` / `missing_node` / `recovered`. The parser never drops a line |
| `raw` | The original line, kept for display |

**Result on BGL:**
- 4,747,963 lines, all kept: 0 malformed, 0 decode errors.
- Parse status: 4,747,639 standard, 306 missing node, 18 recovered.
- 89,620 records have no node.
- 4 exact duplicate lines are reported, not removed.

### 4.2 Masking and template mining (`templates/drain3_miner.py`)

1. Typed masking replaces hardware locations, IPs, MACs, hex values, paths and numbers with `<LOC> <IP> <MAC> <HEX> <PATH> <NUM>`.
   English words that look like hex (`cache`, `bad`) are kept.
2. The 4,021 distinct masked messages each pass through **Drain3** once (depth 4, similarity 0.5, max 100 children).
3. The result is **403 event types** (E1…E403), each with count, alert ratio, top category, and first and last occurrence.

### 4.3 Records → time windows → causal features (`engine/features.py`)

Buckets are 1, 5, 15, 30 and 60 minutes. Every feature at time *t* uses only records with timestamps ≤ *t*.
A unit test rebuilds the matrix on a truncated table and checks that the values are identical.

| Feature group | Examples |
|---|---|
| Counts | events, alerts, severe (FATAL/FAILURE/SEVERE/ERROR), warnings, nodes, midplanes, templates, new templates, non-standard parses, per-component counts |
| Shape | template entropy, minutes since the last alert |
| Baseline-relative | EWMA level, trailing median and MAD, robust z, 1-hour sum and first difference (for events, severe, alerts, nodes, templates) |
| Calendar | hour of day, day of week (UTC) |

### 4.4 Alert records → incidents (alert episodes)

- An **incident** is a run of alert records. A gap of 60 minutes without alerts starts a new one.
- It is **major** if it reaches ≥ 8 midplanes or ≥ 1,000 alert records.
- BGL yields **532 incidents, 178 of them major**.
- The timeline is split into a **discovery** half, where detectors and baselines are fitted, and an **evaluation** half, where they are scored.

### 4.5 Features → anomalies → predictions → risk

| Step | Input | Output |
|---|---|---|
| Anomaly | feature series at a resolution | Anomaly records: observed value, baseline, threshold, duration, severity (LOW→CRITICAL, by rank against discovery-half peaks) |
| Prediction | design matrix at issue time *t* | Expected alert count in (t, t+H], calibrated P(≥ 1), 80 %/95 % conformal count interval, Wilson probability interval, confidence, contributing features, evidence lines. `unavailable` during logging gaps |
| Risk | 9 standardised factors | Calibrated risk of major-incident alert activity within 60 min, a band, factor contributions, and why the band changed since 5 min and 1 h earlier |

### 4.6 Incident → correlation → hypotheses → actions

1. The **60 minutes before onset** are compared with the **24 hours before that**. A Poisson test on each template finds the
   abnormal event types; the earliest significant one is the "earliest abnormal event".
2. Candidate hypotheses come from four sources: shared triggers, shared dependencies (many midplanes starting within seconds),
   recurring categories, and correlation evidence.
3. They are ranked by support, temporal precedence, specificity and contradicting evidence. Each one carries its supporting
   **and** contradicting line numbers.
4. Recommendations are instantiated from a fixed catalogue and wait for human approval.

---

## 5. Models and methods

| Area | Method | Where | Why this choice |
|---|---|---|---|
| Parsing | Rule-based BGL grammar | `ingest/parser.py` | The format is fixed; rules are exact, fast and never drop a line |
| Templates | Typed masking + Drain3 | `templates/` | Standard online log parser (He et al., 2017); masking first makes the 403 clusters stable |
| Anomaly (statistical) | Robust z (median/MAD), EWMA control chart, one-sided CUSUM | `engine/anomaly.py` | Robust to BGL's extreme bursts; explainable (value, baseline, threshold) |
| Anomaly (ML) | Isolation Forest, PCA squared prediction error | `engine/anomaly.py` | Multivariate window anomalies the univariate detectors miss |
| Count forecast | EWMA × H (persistence), autoregression on log1p lags, Poisson GLM, negative-binomial GLM (NB2, IRLS) | `engine/predict.py` | Counts are overdispersed; NB handles that, and persistence is the baseline to beat |
| Probability | P(N ≥ 1) from the count model, **isotonic calibration** on validation | `engine/predict.py` | Probabilities must mean what they say (checked with Brier and ECE) |
| Uncertainty | Split-conformal count intervals; Wilson interval for probability | `engine/predict.py` | Distribution-free coverage |
| Headline classifier | Majority, historical rate, threshold rule, logistic regression, **random forest**, histogram gradient boosting | `evaluation.py` | Includes trivial baselines, so any gain is visible |
| Risk | Logistic model over 9 factors (anomaly score, alert rate, acceleration, persistence, novel events, sequence change by Jensen–Shannon divergence, historical association, predicted probability, component abnormality) | `engine/risk.py` | Each factor's contribution can be shown |
| Correlation | phi coefficient with a significance test, lagged sequence tests, node/component co-occurrence, cascade chains, shared parameters | `engine/correlation.py` | Each correlation is flagged `replicated` only if it holds in both halves |
| RCA | Poisson abnormality test plus multi-source hypothesis ranking | `engine/rca.py` | Gives evidence for and against, never a single "cause" |
| Seasonality (UC5) | STL decomposition + hour-of-day × weekday profile | `usecases/uc5.py` | Separates working-hours patterns from real anomalies |
| Explainability | SHAP TreeExplainer on the exact evaluated random forest | `advanced.py` | Additivity checked: base + ΣSHAP = the raw probability |
| Similarity | 0.3 × LCS of event order + 0.3 × Jaccard of templates + 0.2 × cosine of alert profiles + 0.2 × cosine of category mixes | `advanced.py` | Compares incidents on sequence, content and shape together |
| Retrieval | FAISS + MiniLM embeddings (TF-IDF fallback) | `advisor/retrieval.py` | Works offline; the model is baked into the image |
| Agents | LangGraph state graph with retries and fault injection | `agents/` | Explicit, inspectable workflow; every event streams over SSE |
| LLM | Gemini, rephrasing only, with a grounding check | `advisor/llm.py`, `narrative.py` | Clearer language without letting the model invent facts |

Detailed methodology: [docs/MODEL_METHODOLOGY.md](docs/MODEL_METHODOLOGY.md) and [docs/PREDICTION_METHODOLOGY.md](docs/PREDICTION_METHODOLOGY.md).

---

## 6. Evaluation protocol and results

### Protocol

```mermaid
gantt
    title Chronological 70 / 15 / 15 split (no shuffling, embargo at each boundary)
    dateFormat YYYY-MM-DD
    axisFormat %b %Y
    section Split
    Train (43,289 rows, prevalence 4.6 %)        :2005-06-03, 2005-11-01
    Validation (9,274 rows, 4.2 %)                :2005-11-01, 2005-12-03
    Test, scored once (9,277 rows, 2.4 %)         :2005-12-03, 2006-01-04
```

| | |
|---|---|
| Grid | 5-minute buckets; the issue time is the end of a bucket; features use records up to the issue time only |
| Target | y = 1 if there is ≥ 1 BGL alert record in (t, t+15 min] |
| Leakage control | Chronological split, a 3-bucket embargo at each boundary so label windows never cross splits, causal features, no random split |
| Tuning | Hyper-parameters, model choice, calibration and threshold all use **validation only**. Test is scored once |
| Confidence intervals | 1-day moving-block bootstrap (300 resamples), because adjacent targets overlap |

### Headline results (test period, 3 Dec 2005 – 4 Jan 2006)

| Model | PR-AUC | ROC-AUC | Brier skill | Precision | Recall | F1 | Accuracy |
|---|---:|---:|---:|---:|---:|---:|---:|
| Majority class | 0.024 | 0.500 | 0.000 | — | 0.000 | 0.000 | 0.976 |
| Historical rate | 0.032 | 0.605 | 0.018 | 0.036 | 0.116 | 0.055 | 0.903 |
| Threshold rule | 0.053 | 0.574 | −0.027 | 0.170 | 0.169 | 0.169 | 0.960 |
| Logistic regression | 0.081 | 0.650 | 0.021 | 0.103 | 0.191 | 0.134 | 0.940 |
| **Random forest — selected on validation** | **0.088** | **0.651** | **0.057** | **0.107** | **0.240** | **0.148** | 0.933 |
| Gradient boosting | 0.093 | 0.632 | 0.025 | 0.117 | 0.138 | 0.126 | 0.954 |

**How to read this:**
- It ranks risky windows about **3.6× better than the 2.4 % base rate**: real, but weak.
- The PR-AUC 95 % CI is 0.045–0.148.
- The do-nothing model reaches 97.6 % accuracy, so accuracy is not used as a success metric.
- The top features are minutes since the last alert, alerts in the last 15 min and the alert z-score. The model mostly
  recognises that alert activity is already under way.

### Early warning (strict definition)

| | |
|---|---|
| Fresh episodes in test (no alert in the previous 60 min) | 53 |
| Warned in the 15 min before the first alert | **2** (3.8 %), median lead 14 min |
| False warnings | 22 (0.68 per day) |

**Conclusion:** LogPulse is a useful nowcast and evidence tool; it is **not** a reliable early-warning system on BGL.
[§7](#7-comparisons-what-was-tried-and-what-won) explains why and what was tried.

### Count forecast, alert fatigue, operations

- **Count forecast (next 15 min):** persistence was selected (lowest validation MAE on log1p).
  Conformal intervals: 80 % nominal → 95.6 % empirical; 95 % nominal → 96.5 %.
- **Alert fatigue:** the seasonal-context detector cuts false-positive alarm hours by 39 % (101 → 62) compared with the naive
  detector, but recall of alert hours falls from 22.8 % to 12.1 %. That is a trade-off, not a free gain.
- **Operations:**
  - one 60-min prediction with evidence takes a median 340 ms;
  - random-forest inference takes 138 ms per row, or 19,400 rows/s batched;
  - the multi-agent workflow takes a median 15.6 s;
  - serving uses ≈ 0.9–1.2 GiB of RAM.

Full report: [docs/EVALUATION_REPORT.md](docs/EVALUATION_REPORT.md).

---

## 7. Comparisons: what was tried and what won

| Question | Candidates compared | Winner and reason |
|---|---|---|
| Which classifier? | majority, historical rate, threshold rule, logistic regression, random forest, gradient boosting | **Random forest**, on validation PR-AUC. Gradient boosting is slightly higher on test, but picking it now would be test-set selection, so it was not switched |
| Calibrate? | none / Platt / isotonic | Adopted only if validation Brier improves by ≥ 1 %; the RF uses **isotonic** |
| Which count model? | training mean, **persistence**, ridge on log counts, Poisson gradient boosting | **Persistence** had the lowest validation MAE on log1p (0.160 on test) |
| Prediction engine | EWMA, AR, Poisson GLM, NB GLM | Selected per horizon on the engine's own 40/10/50 validation block |
| Anomaly detector | robust z, EWMA, CUSUM, Isolation Forest, PCA-SPE | All kept and scored against episode onsets (Model Evaluation → Engine: anomaly); the UI ranks them per incident |
| Alarm policy | naive hourly vs seasonal-context | Seasonal has fewer false alarms but lower recall; both are shown |
| Early-warning onset model | constant, current model, onset model (aggregate), onset model (+318 per-template precursors), at 15 and 60 min | **None promoted**: test PR-AUC 0.027–0.093 vs base rates 0.019/0.070, catching 0–4 of 53 episodes |
| "Where" instead of "when" | midplanes ranked by alerts in the previous 30 days | Top-10 holds the next fresh episode in **15.4 %** of test cases vs 7.8 % by chance (≈ 2×); served as a watch list |
| Embeddings | MiniLM + FAISS vs TF-IDF | MiniLM when available; TF-IDF fallback keeps the advisor working offline |
| LLM provider | Anthropic Claude vs Google Gemini | **Gemini**: the project owner chose it for its free tier. The code supports only Gemini, and the LLM is optional |

**Why early warning is weak** (`early_warning_study.py`):
- 73 % of fresh episodes have **no** non-alert record on the same midplane in the hour before.
- A median 83 % of that hour is empty 5-minute buckets.
- 21 % follow a completely empty hour.

There is almost nothing to learn from. Hardware telemetry, scheduler logs or maintenance calendars might help, but BGL contains none of them.

---

## 8. Multi-agent workflow (LangGraph)

The graph below is the real compiled graph (`GET /api/agents`).

```mermaid
flowchart TD
    S([start]) --> P["supervisor_plan<br/>plan the run for one incident"]
    P --> L["log_intelligence<br/>validate dataset SHA-256 ·<br/>re-parse window · templates"]
    L --> G{"supervisor_gate<br/>dataset valid?"}
    G -. yes .-> A["anomaly_detection"]
    G -. yes .-> C["correlation_rca"]
    G -. yes .-> F["predictive_failure"]
    G -. "no → abort with reason" .-> Z["supervisor_finalize"]
    A --> V["advisor<br/>grounded summary + citations"]
    C --> V
    F --> V
    V --> Z
    Z --> E([end])
```

- **Retries:** each agent retries with back-off; a fatal error is recorded and the workflow is finalised with the reason.
- **Validation:** agent outputs are checked against schemas (`agents/schemas.py`). Invalid output is rejected.
- **Fault injection:** a test hook to show the failure paths.
- **Streaming:** every event is written to `agent_executions` and streamed at `GET /api/agents/stream` (SSE, resumable with `Last-Event-ID`).
- **Running and viewing:** start a run with `POST /api/agents/run {"incident_id": "INC-0485"}`; follow it on the **Agent Activity** page.

---

## 9. AI Advisor and the optional Gemini LLM

```mermaid
sequenceDiagram
    actor U as Engineer
    participant A as Advisor (deterministic)
    participant E as Engines (RCA · anomaly · predict · risk · recommend)
    participant R as FAISS retrieval
    participant G as Gemini (optional)
    participant C as Grounding check
    U->>A: question
    A->>A: extract entities (incident, E-ids, midplanes, categories, horizon) and route to 1 of 14 intents
    alt intent matched
        A->>E: compute the answer from real data
    else no intent
        A->>R: retrieve knowledge documents
    end
    A-->>U: deterministic answer + citations (always available)
    opt GEMINI_API_KEY set
        A->>G: answer + facts, wrapped in <log_data>, untrusted
        G-->>C: rephrased text
        C->>C: reject any new number, ID or alert category
        C-->>U: rephrased text if accepted, otherwise the deterministic text
    end
```

**Three places use the LLM:**
- **AI Advisor:** every answer can be rephrased more clearly.
- **Root Cause Analysis → "Explain with Gemini":** a plain-language explanation of the ranked hypotheses. It must use the word "hypothesis".
- **Overview → End-to-end demo → "Write summary with Gemini":** an executive summary inserted at the top of the downloadable incident report.

**Safety rules:**
- The model sees only LogPulse's own analysis, never raw logs.
- Its output is checked **before** it is shown.
- Nothing it writes is executed.
- The RCA explanation and report summary are generated on click, then cached and audited.

**Models and setup:**
- Models are tried in order (`gemini-3.5-flash`, then `gemini-3.5-flash-lite`; override with `LOGPULSE_GEMINI_MODELS`).
  A model that is overloaded (503), rate-limited (429) or retired (404) falls through to the next.
- Without `GEMINI_API_KEY`, everything still works, deterministically.

---

## 10. Root cause, recommendations and human approval

```mermaid
stateDiagram-v2
    [*] --> Suggested: generated from hypotheses and risk
    Suggested --> Approved: human approves (actor + note, audited)
    Suggested --> Rejected: human rejects
    Approved --> Executed: simulated execution
    Approved --> Failed: simulated failure path
    Rejected --> [*]
    Executed --> [*]
    Failed --> [*]
```

- **Hypothesis label:** every hypothesis is labelled *"HYPOTHESIS — inferred from statistical evidence; not a proven technical cause"*.
- **Recommendation contents:** each one has a priority (P1–P3), reason, evidence, expected impact, confidence, action risk and rollback.
- **Approval gate:** `POST /api/recommendations/{id}/simulate` returns **409 unless Approved**.
- **Execution:** execution is a simulation adapter; no infrastructure is touched. Every transition is written to `recommendation_approvals` and `audit_logs`.

---

## 11. The five use cases

| # | Use case | Data | Method |
|---|---|---|---|
| UC1 | Increasing errors before failure | **REAL** BGL | Robust z (sudden), EWMA + persistence (sustained), CUSUM (change point), EWMA differences (acceleration), non-alert error z (precursors); calibrated gradient-boosting P(alert activity within 60 min) |
| UC2 | Resource exhaustion (CPU / memory) | **SYNTHETIC**: BGL has no resource metrics | Seeded simulator: memory leak plus correlated CPU, pressure = 0.4·CPU + 0.6·memory; threshold-crossing forecast |
| UC3 | Many errors from one underlying issue | **REAL** BGL | Grouping by midplane/component/category, first-occurrence order, repeated bigram sequences, Jaccard similarity between midplanes, P(B within Δ \| A) and lift, propagation graph. Shared cause is a HYPOTHESIS |
| UC4 | Latency degradation | **SYNTHETIC**: BGL has no latency | Seeded p50/p99/error-rate simulator with states NORMAL → LATENCY INCREASE → WARNING → HIGH RISK → SIMULATED DEGRADATION |
| UC5 | Periodic spikes vs real anomalies | **REAL** hourly BGL timeline (plus a labelled SYNTHETIC clean example) | STL + hour-of-day × weekday profile; naive vs contextual detector with persistence, hysteresis and CUSUM |

All five run in **Scenario Lab** and through `POST /api/scenarios/{id}/run`. Every run is stored in `scenario_runs` with its origin.

---

## 12. Differentiating features

| Feature | What it does |
|---|---|
| **End-to-end demo** | Runs the whole chain on one real incident in 7 stages (event analysis → anomalies → correlation and evidence graph → prediction, risk and warning horizon → RCA → recommendations → advisor), with timings and a downloadable Markdown report |
| **Evidence drill-down** | Prediction → feature contributions → anomalies in the prior hour → templates ranked by lift → the original lines |
| **Incident replay** | 5-minute frames in time order; the agent workflow triggers when risk reaches HIGH, or at onset |
| **What-if** | Changes the last hour's alert counts (multiplier, acceleration, burst), recomputes the real design matrix and re-scores it. Labelled SIMULATED, and extrapolation is flagged |
| **Similar incidents** | Earlier incidents only, with a disclaimer that similarity is not shared cause |
| **SHAP** | Per-prediction explanation of the evaluated model |
| **Custom-log stress test** | Any text log up to 20 MiB, analysed in isolation as CUSTOM INPUT |
| **Early-warning study + watch list** | Why advance warning is weak, plus the 5 midplanes to watch now |
| **Project status** | Operator view: verdict, clickable check cards, watch list. Driven only by recorded test runs |

---

## 13. Storage: files and database

```
data/
├── raw/BGL.log                     unchanged; SHA-256 666130b1…
├── processed/
│   ├── records.parquet             the ONLY parsed copy (4,747,963 rows), DuckDB-queried in place
│   ├── features_{1m,5m,15m,30m,60m}.parquet, windows.parquet, risk_5m.parquet
│   ├── incidents.parquet, episodes.parquet, anomalies.parquet, correlations.parquet, cascades*.parquet
│   ├── templates.parquet, midplanes.parquet, minute_counts.parquet, uc1_forecast.parquet, uc5_hourly.parquet
│   └── manifest.json, parser_stats.json
├── models/                         joblib artefacts, each registered with SHA-256
├── reports/                        evaluation.json, early_warning_study.json, test_results.json, e2e/, llm/ …
└── logpulse.db                     SQLite (19 tables)
```

| Table group | Tables |
|---|---|
| Dataset | `dataset_manifest`, `ingestion_jobs`, `log_records` (empty by policy: Parquet already serves every query) |
| Events | `event_templates`, `event_statistics`, `feature_windows` |
| Results | `anomaly_results`, `prediction_results`, `incident_records`, `correlated_events`, `root_cause_hypotheses`, `evidence_records` |
| Actions | `recommendations`, `recommendation_approvals` |
| Operations | `agent_executions`, `model_registry`, `model_evaluations`, `scenario_runs`, `audit_logs` |

Every query uses bound parameters. `db.session()` rolls back on any error. Details: [docs/DATABASE_SCHEMA.md](docs/DATABASE_SCHEMA.md).

---

## 14. REST API

Interactive docs are at **`/docs`**.
- **Lists:** paginated as `{items, total, page, page_size, pages}`.
- **Origin:** every analytical response carries `data_origin` (`REAL`, `SYNTHETIC`, `SIMULATED (...)`, `CUSTOM INPUT`).

| Group | Main routes |
|---|---|
| Dataset | `POST /api/dataset/upload`, `GET /api/dataset/status`, `POST /api/dataset/ingest`, `GET /api/dataset/manifest`, `GET /api/dataset/statistics` |
| Logs | `GET /api/logs`, `GET /api/logs/search?q=`, `GET /api/logs/{line_no}` |
| Events | `GET /api/events`, `/api/events/templates`, `/api/events/statistics` |
| Anomalies | `GET /api/anomalies`, `GET /api/anomalies/{id}`, `POST /api/anomalies/run` |
| Predictions | `POST /api/predictions/run`, `GET /api/predictions`, `GET /api/predictions/{id}` |
| Incidents | `GET /api/incidents`, `/{id}`, `/{id}/timeline`, `/{id}/evidence`, `/{id}/root-causes` |
| Recommendations | `GET /api/recommendations`, `POST /{id}/approve`, `/{id}/reject`, `/{id}/simulate` |
| Agents | `GET /api/agents`, `/api/agents/history`, `/api/agents/stream` (SSE), `POST /api/agents/run` |
| Advisor | `POST /api/advisor/chat`, `GET /api/advisor/stream` (SSE) |
| LLM | `GET /api/llm/status`, `GET/POST /api/llm/rca/{id}`, `GET/POST /api/llm/report/{id}` |
| Evaluation | `POST /api/evaluation/run`, `GET /api/evaluation`, `GET /api/evaluation/models` |
| Scenarios | `GET /api/scenarios`, `POST /api/scenarios/{id}/run`, `GET /api/scenarios/{id}/results` |
| Advanced | `/api/e2e/*`, `/api/drilldown`, `/api/similarity`, `/api/replay/{id}`, `POST /api/whatif`, `POST /api/custom/analyze`, `/api/fatigue`, `/api/shap` |
| Early warning | `GET /api/early-warning/study`, `POST /api/early-warning/study/run`, `GET /api/early-warning/watchlist` |
| System | `GET /api/health`, `/api/system/status`, `/api/project-status`, `/api/db/*`, `/api/audit` |

Example:

```bash
curl -s -X POST localhost:8000/api/predictions/run -H 'Content-Type: application/json' \
     -d '{"time":"2005-12-04T18:16:00Z","horizon":15}'
```

Full reference: [docs/API_DOCUMENTATION.md](docs/API_DOCUMENTATION.md).

---

## 15. Frontend

React 18 + TypeScript + Vite, with Recharts for charts.

| # | Page | Purpose |
|---|---|---|
| 1 | Overview | KPIs, alert/event/anomaly/prediction/risk trends, components, midplanes; Day-1 findings; end-to-end demo |
| 2 | Live Monitoring | Newest records first with filters and anomaly status; Replay steps through the real timeline as if live |
| 3 | Log Explorer | Filter and search all 4.7 M records; inspect any line in context |
| 4 | Event Intelligence | Drain3 templates: most frequent, rare and new events, alert ratios |
| 5 | Anomaly Detection | Detectors, anomaly timeline, explanations |
| 6 | Predictive Intelligence | Multi-horizon forecasts, risk, evidence drill-down |
| 7 | Incident Correlation | Correlations by method, the NetworkX event graph, repeated patterns, common abnormal windows |
| 8 | Root Cause Analysis | Ranked hypotheses with supporting and contradicting lines; "Explain with Gemini" |
| 9 | AI Advisor | Grounded chat with citations (streaming) |
| 10 | Recommendations | Approve / reject / simulate, with history |
| 11 | Scenario Lab | UC1–UC5, replay, what-if, similarity, alert fatigue, custom-log test |
| 12 | Model Evaluation | Part 13 evaluation, operational metrics, SHAP, early-warning study, engine tabs |
| 13 | Agent Activity | LangGraph graph and live agent events |
| 14 | System Settings | Dataset setup, database, API and security, audit |
| — | Project status (`/status`) | Operator view: verdict, clickable check cards, watch-now midplanes |

The CSS design system is hand-written rather than Tailwind (documented deviation). Every page was checked in headless Chrome.

---

## 16. Security and reliability

| Control | Implementation |
|---|---|
| Secrets | Read only from the environment (`.env` is loaded and git-ignored). Keys are never logged |
| Site password | Optional `LOGPULSE_PASSWORD`: HTTP Basic auth with constant-time comparison; `/api/health` stays open for health probes |
| SQL | DuckDB and SQLAlchemy with bound parameters only |
| Uploads | `.log` only, filename regex, streamed with SHA-256, size limit, NUL-byte check, partial file deleted on rejection |
| Request size | 1 MiB JSON limit (413) |
| Path traversal | basename + regex on uploads; SPA serving stays under `frontend/dist`; data-bundle extraction accepts only regular files under `processed/`, `models/`, `reports/` |
| Untrusted log text | Treated as data only. **Nothing from a log or an LLM response is ever executed.** LLM prompts mark log text as untrusted |
| Human approval | Execution only from `Approved` (409 otherwise), simulated, audited |
| Audit and errors | Every state-changing call is in `audit_logs`; tracebacks go to `data/logs/api_errors.log` and clients get only an error id |
| Headers | CSP `script-src 'self'`, `X-Frame-Options DENY`, `nosniff`, `no-referrer` |
| Containers | Non-root user (uid 10001); the embedding model is baked in so the containers run offline |

---

## 17. Testing

| Run | Result |
|---|---|
| pytest, 10 files | **141 passed**, 0 failed |
| 13-step end-to-end on the **complete** BGL.log, through the real API, in an isolated directory | **13/13**, peak memory 8.51 GiB |
| Offline mode (no key, network blocked) | **12/12**, 0 outbound connections |
| Headless-Chrome UI check (15 routes, all tabs, 11 interactions) | **59/59** |
| The same UI check against a server holding only the deploy data bundle | **59/59** |
| Docker (both containers healthy, headers, UI through nginx) | **58/58**, recorded before the switch to Gemini |

```bash
cd backend
PYTHONUTF8=1 python -m pytest -q -p no:warnings                  # unit + integration
PYTHONUTF8=1 python tests/record_results.py --ui --full          # record everything for the Project status page
```

The LLM is switched off in tests (`tests/conftest.py`), so they stay offline and free. Details: [docs/TESTING.md](docs/TESTING.md).

---

## 18. Deployment

```mermaid
flowchart LR
    DEV["Developer machine<br/>processes BGL.log (8.5 GiB peak)"] -- "python -m logpulse.bootstrap --make" --> BUNDLE["logpulse-data.tar.gz<br/>199 MiB · SHA-256"]
    BUNDLE -- "GitHub Release data-v1" --> GH[("GitHub")]
    REPO["GitHub repo<br/>Dockerfile · render.yaml"] --> RENDER["Render web service<br/>(Standard, 2 GB RAM)"]
    GH -- "first start: download,<br/>verify SHA-256, safe unpack" --> DISK[("Persistent disk /data")]
    RENDER --- DISK
    RENDER --> USERS["Browser<br/>password prompt"]
```

**Why a data bundle?**
- Reprocessing the full log needs about 8.5 GiB of RAM; serving the processed result needs about 1 GiB.
- So the hosted server never reprocesses. On first start it downloads the processed data (`processed/`, `models/`, `reports/`),
  refuses it if the SHA-256 does not match, and unpacks it onto the persistent disk.
- The bundle leaves out the raw log, the local audit database and the raw test logs.

**Render steps:**
1. **New → Blueprint** → pick this repository (it reads `render.yaml`).
2. Set:
   - `LOGPULSE_PASSWORD`: site password (any user name in the browser prompt);
   - `GEMINI_API_KEY`: optional;
   - `LOGPULSE_DATA_BUNDLE_URL`: `https://github.com/dipsitarout/Bosch/releases/download/data-v1/logpulse-data.tar.gz`
   - `LOGPULSE_DATA_BUNDLE_SHA256`: `1626209605d378aed427a2ff4bcc93bc113f8299354d2cc5b55ea2d77b12d0e6`
3. Deploy. The container starts as root only to give the app user ownership of the disk, then drops privileges.

To make a new bundle after reprocessing: `cd backend && python -m logpulse.bootstrap --make ../logpulse-data.tar.gz`.

**Docker Compose** (`docker-compose.yml`):
- **backend:** Python 3.12-slim, CPU-only torch, health check on `/api/health`.
- **frontend:** nginx 1.27; proxies `/api` with buffering off for SSE.
- **postgres:** optional profile.

---

## 19. Design choices and trade-offs

| Decision | Alternatives | Reason |
|---|---|---|
| One dataset only (BGL) | Mixing several Loghub sets | Results stay comparable and honest; nothing is blended |
| Synthetic data only where BGL has none, always labelled | Faking metrics into BGL | UC2/UC4 need CPU, memory and latency, which BGL lacks; mixing would invalidate every metric |
| Parquet + DuckDB as the single parsed copy | Load 4.7 M rows into the relational DB | No duplicate copy; fast columnar scans; ≈ 1 GiB serving memory. The DB holds derived results |
| Chronological split with embargo | Random K-fold | Random splits leak the future through overlapping windows |
| PR-AUC, Brier skill and episode-level early warning as metrics | Accuracy | With a 2.4 % base rate, the do-nothing model scores 97.6 % accuracy |
| Keep the RF although GB scored higher on test | Switch to GB | Switching after seeing test results is test-set selection |
| Report "not an early-warning system" | Present the best-looking number | 2 of 53 fresh episodes were warned; the claim must match the evidence |
| Watch list ("where") instead of an onset model ("when") | Promote an onset model | The onset models did not beat the baselines; the watch list is ≈ 2× chance |
| Hypotheses with contradicting evidence | A single "root cause" | Statistical association is not causation |
| Simulated execution behind human approval | Auto-remediation | Safety: nothing touches infrastructure, and every step is audited |
| Deterministic advisor first, LLM optional | LLM-first chat | It works offline with no key, and the grounding check stops invented facts |
| Gemini instead of Anthropic Claude | Claude API | Project owner's choice (free tier) |
| Hand-written CSS instead of Tailwind | Tailwind rewrite | The UI was built before the stack note; a rewrite would not change behaviour |
| Hosted deploy from a verified data bundle | Reprocess on the server | Avoids an 8.5 GiB-RAM plan; the SHA-256 check and safe extraction keep it trustworthy |

---

## 20. Limitations

- BGL labels are administrator alerts. There is no outage or availability ground truth.
- Template IDs were mined once over the whole file. "New template" features therefore know identities in advance, though their counts are causal.
- Early warning is weak on this dataset (2/53 fresh episodes); most signal is "alerts are already happening".
- UC2 and UC4 are synthetic by necessity.
- Only SQLite was exercised; PostgreSQL is supported by design but untested.
- Re-uploading and reprocessing BGL.log on a 2 GB hosted instance would run out of memory.
- Gradient-boosting results vary by about 0.005 between platforms and thread counts.

---

## 21. Repository layout

```
backend/
  logpulse/
    ingest/          parser, chunked parallel ingestion, manifest
    templates/       masking + Drain3
    engine/          features, anomaly, predict, risk, correlation, rca, recommend, build
    analytics/ models/   windows, incidents, relations, walk-forward forecaster
    usecases/        UC1, UC3, UC5, SYNTHETIC simulators (UC2, UC4), precompute
    agents/          LangGraph supervisor, five agents, schemas
    advisor/         intent engine, FAISS retrieval, Gemini rephrasing + grounding check
    narrative.py     LLM RCA explanation and report summary
    evaluation.py    Part 13 protocol        early_warning_study.py   study + watch list
    advanced.py      e2e chain, drill-down, replay, what-if, similarity, fatigue, SHAP, custom logs
    db.py            SQLAlchemy models + sync          routes.py   REST surface + security middleware
    api.py           FastAPI app                        bootstrap.py   hosted data bundle
  tests/             pytest suite, e2e driver, offline check, UI check, result recorder
frontend/src/        pages/, components/, styles.css
docs/                architecture, dataset, methodology, evaluation, API, schema, testing, status
Dockerfile           single-image hosted build      render.yaml    Render blueprint
docker-compose.yml   local two-container setup
```

---

## 22. Documentation and attribution

[Architecture](docs/ARCHITECTURE.md) · [Dataset](docs/DATASET_DOCUMENTATION.md) · [BGL format](docs/BGL_FORMAT.md) ·
[Model methodology](docs/MODEL_METHODOLOGY.md) · [Prediction methodology](docs/PREDICTION_METHODOLOGY.md) ·
[Evaluation report](docs/EVALUATION_REPORT.md) · [API](docs/API_DOCUMENTATION.md) · [Database schema](docs/DATABASE_SCHEMA.md) ·
[Testing](docs/TESTING.md) · [Demo script](docs/DEMO_SCRIPT.md) · [Project status](docs/PROJECT_STATUS.md)

The BGL dataset is used as distributed by **Loghub** (https://github.com/logpai/loghub). Please cite:

- Jieming Zhu, Shilin He, Pinjia He, Jinyang Liu, Michael R. Lyu. *Loghub: A Large Collection of System Log Datasets for
  AI-driven Log Analytics.* IEEE ISSRE, 2023.
- Adam Oliner, Jon Stearley. *What Supercomputers Say: A Study of Five System Logs.* IEEE/IFIP DSN, 2007.

Method references (Drain, Isolation Forest, CUSUM, EWMA, STL, isotonic calibration, conformal prediction, SHAP, Wilson interval)
are in [docs/MODEL_METHODOLOGY.md](docs/MODEL_METHODOLOGY.md#references).
