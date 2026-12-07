import { Card } from "../components/ui";

type Step = { t: string; d?: string; files?: string[] };
type Section = { id: string; title: string; status: "done" | "partial" | "pending"; intro?: string; steps: Step[] };

const SECTIONS: Section[] = [
  {
    id: "p1", title: "PART 1 · Dataset ingestion, integrity and parser", status: "done",
    intro: "Only BGL.log (BlueGene/L, LLNL, Loghub) is used. The original file is never modified and never auto-downloaded.",
    steps: [
      { t: "Two ingestion options", d: "1) Upload BGL.log from the Dataset Setup page (streamed to disk as .part, renamed when complete). 2) Place BGL.log in data/raw/ and click Ingest.", files: ["backend/logpulse/api.py → POST /api/dataset/upload, POST /api/dataset/ingest"] },
      { t: "Integrity: SHA-256 computed while streaming", d: "SHA-256 666130b15ef44eb32fd02bd053e6c6e007c37696b5e7e8b9d8e45b729876a5d2 · 743,185,031 bytes · original kept unchanged in data/raw/." },
      { t: "Dedicated BGL parser (parser v1.2.0)", d: "Format: label · epoch · date · node · local timestamp · node · RAS · component · level · message. Variants handled: standard 4,747,639 · missing node 306 · recovered (garbage before RAS) 18 · malformed 0. Each variant carries a parse confidence (1.0 / 0.95 / 0.7 / 0.3 / 0).", files: ["backend/logpulse/ingest/parser.py"] },
      { t: "Every record keeps", d: "line number, raw text, label/category, timestamp (UTC from epoch + original local string), node, location parts (rack/midplane/node card), component, level, parsed message, masked template, event ID, parse status, parse confidence. Missing fields are stored as null — nothing is invented." },
      { t: "Template mining — Drain3 (replaced the first in-house Drain in Part 4)", d: "Drain3 0.9.11 (depth 4, similarity 0.5, max children 100) on masked messages → 403 templates (E1…E403) from 4,021 distinct masked messages. Variable parts masked first as <LOC>, <IP>, <MAC>, <HEX>, <PATH>, <NUM>.", files: ["backend/logpulse/templates/drain3_miner.py", "data/models/drain3_state.json"] },
      { t: "Parallel ingestion", d: "8 worker processes, 500,000-line chunks, 122 s total. Output: data/processed/records.parquet (195 MB).", files: ["backend/logpulse/ingest/ingest.py"] },
      { t: "Manifest + parser stats", d: "manifest.json holds file name, size, SHA-256, parser/pipeline version, full config, counts, first/last timestamp, category distribution. parser_stats.json holds variant counts and missing-field counts.", files: ["data/processed/manifest.json", "data/processed/parser_stats.json"] },
      { t: "Dataset Setup screen", d: "Shows size, SHA-256, line count, valid/malformed, first/last timestamp, normal 4,399,503 / alert 348,460, 41 categories distribution, missing fields.", files: ["frontend/src/pages/DatasetSetup.tsx"] },
      { t: "Automated parser tests — 36 tests, all passing", d: "Real BGL lines for every variant (standard, alert, missing node, recovered, NULL type, NULL node), PDT/PST timestamp check, inconsistent timestamp flagged not fixed, partial/malformed/empty lines, 3,000 random and mutated lines (parser never raises), location grammar (10 cases), masking (8 cases), first 2,000 real lines, manifest consistency. Run: cd backend && python -m pytest", files: ["backend/tests/test_parser.py", "backend/pytest.ini"] },
    ],
  },
  {
    id: "csv", title: "Cleaned, preprocessed CSV (your request before Part 2)", status: "done",
    intro: "Written to data/exports/ so you can open the data and see every feature.",
    steps: [
      { t: "bgl_records_clean.csv", d: "All 4,747,963 records, one row per log line, all parsed fields (2.26 GB)." },
      { t: "bgl_records_clean_sample.csv", d: "First 20,000 rows of the same file — opens easily in Excel (9 MB)." },
      { t: "bgl_templates.csv", d: "403 Drain3 templates: event ID, template text, count, alert ratio, first/last seen (UTC). All CSVs were regenerated after the Drain3 switch." },
      { t: "bgl_window_features_5min.csv", d: "61,841 five-minute windows × 230 columns (volume, alerts, nodes, levels, per-component and per-template counts, labels)." },
      { t: "DATA_DICTIONARY.md", d: "Explains every column of every CSV.", files: ["backend/logpulse/export.py", "data/exports/DATA_DICTIONARY.md"] },
    ],
  },
  {
    id: "p2", title: "PART 2 · Product identity", status: "done",
    steps: [
      { t: "Name: LOGPULSE" },
      { t: "Tagline: “Understand the Logs. Predict the Failure. Prevent the Incident.”" },
      { t: "Two-paragraph product description", d: "Served from /api/product and shown on the Overview page." },
      { t: "Pipeline: INGEST → PARSE → UNDERSTAND → DETECT → CORRELATE → PREDICT → EXPLAIN → RECOMMEND", d: "Each stage shows its live status from /api/pipeline.", files: ["frontend/src/pages/Overview.tsx", "frontend/src/components/PulseMark.tsx"] },
      { t: "Five Bosch use cases listed with REAL / SYNTHETIC tags", d: "UC1, UC3, UC5 = REAL BGL. UC2, UC4 = SYNTHETIC (BGL has no CPU, memory or latency data)." },
    ],
  },
  {
    id: "an", title: "Analytics foundation (built to support Part 3)", status: "done",
    intro: "Evaluation rule used everywhere: first 50% of the timeline = discovery/training, last 50% = evaluation, never seen during fitting.",
    steps: [
      { t: "5-minute windows", d: "61,841 windows (only ~23% contain any record).", files: ["backend/logpulse/analytics/windows.py"] },
      { t: "Incidents and episodes", d: "Alerts grouped with a 60-min gap → 532 incidents, 178 major (≥8 midplanes or ≥1000 records); 914 per-category episodes." },
      { t: "Window anomaly detector", d: "PCA reconstruction error (SPE) + Isolation Forest, trained only on alert-free discovery windows. Evaluation: PCA-SPE ROC-AUC 0.917; Isolation Forest precision 0.971.", files: ["backend/logpulse/models/anomaly.py", "data/reports/anomaly.json"] },
      { t: "Incident forecaster (walk-forward)", d: "Monthly folds with purging. Honest result: forecasting the start of a major incident is weak (ROC 0.595).", files: ["backend/logpulse/models/predictor.py", "data/reports/prediction.json"] },
      { t: "Precursor & cascade rules", d: "Fisher test + Benjamini–Hochberg on discovery period; validated on evaluation period. Best: KERNMC → KERNRTSP precision 0.67 vs 0.04 base rate (lift 16×).", files: ["backend/logpulse/analytics/relations.py"] },
      { t: "Knowledge base + investigator", d: "Descriptions and checks for all 41 categories. A 9-step deterministic investigator exists but is not exposed in the UI yet.", files: ["backend/logpulse/agent/knowledge.py", "backend/logpulse/agent/investigator.py"] },
      { t: "Data store", d: "duckdb queries over parquet; evidence lookup by line number.", files: ["backend/logpulse/store.py", "backend/logpulse/pipeline.py"] },
    ],
  },
  {
    id: "p3", title: "PART 3 · Five interactive use cases", status: "done",
    intro: "Shared detectors: rolling baseline, robust z with MAD, EWMA + control limit, CUSUM change point, persistence, hysteresis, rolling slope t-stat, Holt forecast with prediction intervals, P(exceed).",
    steps: [
      { t: "UC1 · Increasing errors before failure — REAL", d: "Pick a real incident; choose resolution 1/5/15/30/60 min; tune baseline, z threshold, EWMA α, persistence, CUSUM. Output: KPIs, earliest warning, contributing patterns, evidence lines, recommendation. Forecaster model chosen on validation data: Logistic regression (PR-AUC 0.180) over GBM (0.150). Result: warnings 20–95 min before the alert PEAK, but only at the incident start — not before it. Never claims an outage.", files: ["backend/logpulse/usecases/uc1.py", "backend/logpulse/usecases/precompute.py", "frontend/src/pages/UC1.tsx"] },
      { t: "UC2 · CPU / memory rising — SYNTHETIC", d: "Step 1 shows BGL inspection (12 keyword-matched templates, none are CPU/memory measurements). Step 2 simulator with sliders: initial CPU/memory, growth rate, growth start, spikes, noise, duration, threshold, seed. Result: warning 199–214 min before simulated degradation across 10 seeds; change-point estimate within ±8 min of true start; no warning with zero growth.", files: ["backend/logpulse/usecases/simulators.py", "frontend/src/pages/UC2.tsx"] },
      { t: "UC3 · Many errors from one issue — REAL", d: "For a real incident: co-occurrence P(B within Δ | A) with lift, first-occurrence order, sequence bigrams, similarity, ranked hypotheses with supporting AND contradicting evidence. Clickable NetworkX graph — click any node to see the original log lines. Labelled as association, not causation; no invented services.", files: ["backend/logpulse/usecases/uc3.py", "frontend/src/pages/UC3.tsx"] },
      { t: "UC4 · Latency before outage — SYNTHETIC", d: "Step 1 shows BGL has no response-time data (E412/E413 are interrupt-handler stats). Simulator: p50/p95/p99, error rate, baseline, EWMA, CUSUM, acceleration, latency↔error correlation. States: NORMAL → LATENCY INCREASE (min 127) → WARNING (137) → HIGH RISK (179) → SIMULATED DEGRADATION (191). Lead 54 min.", files: ["frontend/src/pages/UC4.tsx"] },
      { t: "UC5 · Periodic spikes vs genuine anomalies — REAL + SYNTHETIC tab", d: "STL seasonal baseline + persistence + hysteresis vs a naive detector. Example A (real, 2005-11-03 22:00 UTC) → EXPECTED. Example B (real, 2006-01-03 11:00 UTC) → GENUINE ANOMALY. Validation: false-alarm hours −39%; precision about the same (0.40 → 0.37) because BGL seasonality is weak (strength 0.25). Synthetic tab: false alarms 5 → 0, injected anomaly still caught.", files: ["backend/logpulse/usecases/uc5.py", "frontend/src/pages/UC5.tsx"] },
    ],
  },
  {
    id: "p4", title: "PART 4 · Core engine", status: "done",
    intro: "Everything below runs on REAL BGL data. Split rule everywhere: fit 0–40 % of the timeline, validation 40–50 %, test 50–100 % (never used for fitting or selection).",
    steps: [
      { t: "Drain3 template mining with full inspection", d: "Ingestion rebuilt with Drain3 → 403 templates. For each template: Drain3 cluster id, parameters (type, distinct values, most common values from a reproducible sample), first and latest occurrence (UTC time + BGL.log line), active days, nodes, alert ratio, and novelty (NOVEL = first seen in the evaluation period; RECENT; ESTABLISHED). Plus the template-discovery curve over time.", files: ["backend/logpulse/engine/templates.py", "frontend/src/pages/EngineTemplates.tsx"] },
      { t: "Feature engineering at 1 / 5 / 15 / 30 / 60 minutes", d: "56 features per resolution: volume, severity levels, components, distinct nodes/midplanes/templates, new templates, template entropy, data-quality flags, and for 5 key metrics an EWMA, trailing-24 h baseline + spread, robust z, change and 1-hour sum. All causal: a bucket only uses data up to its own end; baselines exclude the bucket itself. 1-min grid: 309,241 buckets (9 % non-empty).", files: ["backend/logpulse/engine/features.py", "data/processed/features_{1,5,15,30,60}m.parquet", "frontend/src/pages/EngineFeatures.tsx"] },
      { t: "Pluggable anomaly engine — 5 detectors", d: "robust z (MAD), EWMA control chart, CUSUM, Isolation Forest, PCA reconstruction error. A new detector = one class + one registry line. Every anomaly record has: ID, start/end/peak time, severity, score, algorithm + parameters, baseline, observed value, threshold, records in interval, explanation, model version. Severity = rank among the detector's own discovery-period anomalies (not risk). Alert labels are used only to evaluate, never as input.", files: ["backend/logpulse/engine/anomaly.py", "frontend/src/pages/EngineAnomaly.tsx"] },
      { t: "Anomaly benchmark — 5 detectors × 5 resolutions", d: "Example at 5 min: EWMA ≈ 3.2 anomalies/day, 69 % confirmed by alert labels, 89 % of evaluation incidents and 100 % of major incidents overlapped. Honest caveat shown on the page: 100 % of alert-labelled records have a severe log level, so detectors on 'severe' overlap incidents partly by construction. Isolation Forest: very precise (88 %) but quiet (overlaps 13 % of incidents).", files: ["data/reports/anomaly_engine.json"] },
      { t: "Predictive engine — horizons 5 / 15 / 30 / 60 min", d: "Target: ≥1 BGL alert record (and expected count) in (t, t+h]; per-category probabilities for the top 8 categories. Models: EWMA, autoregressive (OLS), Poisson GLM, negative-binomial GLM. Chronological splits with purging; calibrators on validation half A, model selection on half B; isotonic calibration; split-conformal count intervals (test coverage 91–99 %).", files: ["backend/logpulse/engine/predict.py", "frontend/src/pages/EnginePredict.tsx"] },
      { t: "Prediction record", d: "ID, issue time, horizon, probability, expected count, 80 %/95 % count intervals, risk category (provisional until Part 5), confidence + its basis, calibration (method, test bin, test metrics), uncertainty interval, contributing features, evidence (last-hour counts + latest records), observed outcome (hindsight only), model version, dataset checksum, limitations. Returns an explicit UNAVAILABLE when there is < 24 h history, a logging gap in the last 6 h, a time outside the data, or an unsupported horizon." },
      { t: "Honest result: prediction skill is weak", d: "On the test period the selected models do NOT beat 'always predict the base rate' on Brier score at 15/30/60 min (skill −0.01 to −0.02; +0.002 at 5 min). They do rank periods (PR lift 3.0× at 5 min, 1.4× at 60 min): quiet periods get lower probabilities. 25 min before major incidents the probability stays at the base rate — consistent with Part 3 UC1. Every prediction states this, and confidence is capped at LOW when there is no skill. Capping heavy-tailed targets was tested on validation only and did not help, so it was not adopted." },
      { t: "Engine tests — 15 tests, all passing", d: "Drain3 determinism, robust baseline excludes current and future buckets, prediction features identical when future data is removed (no look-ahead), dense nested grids, totals match the manifest, purged chronological splits, anomaly fields for every detector, prediction fields and UNAVAILABLE cases.", files: ["backend/tests/test_engine.py"] },
      { t: "API endpoints", d: "/api/engine/status · /templates · /templates/{E-id} · /features · /features/series · /anomaly/run · /anomaly/detail · /anomaly/benchmark · /predict · /predict/report · POST /engine/build. The engine is rebuilt automatically after every ingest.", files: ["backend/logpulse/api.py", "backend/logpulse/engine/build.py", "backend/logpulse/pipeline.py"] },
    ],
  },
  {
    id: "p5", title: "PART 5 · Risk intelligence", status: "done",
    intro: "Operational risk = calibrated probability of MAJOR-incident alert activity (≥ 8 midplanes or ≥ 1,000 alert records) in the next 60 minutes — deliberately different from Part 4's 'any alert' probability.",
    steps: [
      { t: "Nine measurable factors (exactly the list in the spec)", d: "Current anomaly score · alert rate · alert acceleration · alert persistence · novel event frequency · event sequence change (Jensen–Shannon divergence of the template mix, last hour vs 24 h before) · historical alert association (template alert ratios from the fit period only) · predicted alert probability (Part 4) · component-level abnormal activity.", files: ["backend/logpulse/engine/risk.py"] },
      { t: "No arbitrary weights", d: "Weights = logistic-regression coefficients learned on the fit period (0–40 %), shown in the UI. Calibrated with isotonic regression on validation (40–50 %). Bands on the calibrated probability: CRITICAL ≥ 50 %, HIGH ≥ 25 %, MEDIUM ≥ 2 × base rate, LOW otherwise." },
      { t: "Contributing factors + why the level changed", d: "Every risk value shows each factor's value, z-score, weight and contribution (log-odds), and compares with 5 min and 1 h earlier: e.g. 'Band changed LOW → CRITICAL since 5 min earlier: predicted alert probability ↑ (+2.00), alert rate ↑ (+1.43), anomaly score ↑ (+0.87)'." },
      { t: "Five quantities kept separate", d: "① operational risk score ② anomaly score (with its own threshold) ③ predicted alert probability ④ model confidence ⑤ prediction uncertainty — five separate cards, each with its own definition." },
      { t: "Test-period results (never used for fitting or calibration)", d: "Bands separate well: LOW 3.3 % → MEDIUM 6.8 % → HIGH 21 % → CRITICAL 39 % observed major activity (base 4.3 %; CRITICAL = 9× base). Honest limits: CRITICAL calibrated as ≥ 50 % but 39 % on test; Brier skill −0.009. Only 6 of 64 fresh major incidents reached HIGH/CRITICAL in the 6 h before they started; 53 of 64 are HIGH/CRITICAL in their first 5 min — it is a fast nowcast, not an early warning." },
      { t: "Tests", d: "Band rule, JSD bounds, factors identical when future data is removed (no leakage), all five quantities present and separate.", files: ["backend/tests/test_engine.py", "frontend/src/pages/Risk.tsx"] },
    ],
  },
  {
    id: "p6", title: "PART 6 · Event correlation engine", status: "done",
    intro: "Mined on the discovery period (first half); every correlation re-tested on the evaluation period and stored with a 'replicated' flag. Benjamini–Hochberg correction for multiple testing. Association only — never presented as causation.",
    steps: [
      { t: "1 Temporal", d: "Templates in the same 5-min window more than chance (phi, Fisher test). 2,950 stored, 64 % replicated (excluding same-report pairs)." },
      { t: "2 Event sequence", d: "Episode start of A followed by B within 5 min (binomial test vs B's base rate, lift ≥ 3). 3,004 stored, 78 % replicated. Example: 'LinkCard power module U58 is not accessible' → 'LinkCard is not fully functional' (did NOT replicate)." },
      { t: "3 Alert category", d: "Same test on alert categories with a 60-min window. 11 stored, 36 % replicated." },
      { t: "4 Node level", d: "Midplanes emitting alerts in the same 5-min window. 800 stored, 54 % replicated." },
      { t: "5 Component level", d: "Lagged correlation (±30 min) of component activity. 2 stored (HARDWARE↔DISCOVERY, MMCS↔BGLMASTER), both replicated." },
      { t: "6 Shared parameter", d: "Templates whose messages carry the same IP address, file path, hardware location or job id. 8 stored, 25 % replicated." },
      { t: "7 Repeated patterns", d: "Sequences of 2–3 distinct events within 10 min, seen ≥ 5 times on ≥ 3 days. 60 patterns, 90 % recur in the evaluation period." },
      { t: "8 Common abnormal windows", d: "Buckets where ≥ 3 abnormal sources coincide (5 detectors + 10 components): 1,010 windows; sources abnormal together are linked." },
      { t: "Stored fields + graph", d: "Each correlation: ID, source event, related event, time difference, method, score (+ name), supporting evidence (counts, tests, evaluation re-test, example instances), relationship type, replicated flag. NetworkX MultiDiGraph: 302 events, 6,898 correlations. 2,524 pairs flagged 'likely lines of one multi-line report' (register dumps) and hidden by default.", files: ["backend/logpulse/engine/correlation.py", "data/processed/correlations.parquet"] },
      { t: "Interactive visualisation + drill-down", d: "Clickable graph (filter by method / replicated / same-report), search any event (E179, KERNDTLB, R41-M0, KERNEL), see all related events, and open evidence: concrete instances with the original BGL log lines.", files: ["frontend/src/pages/Correlation.tsx"] },
      { t: "Tests", d: "Planted sequence detected and unrelated/reversed pairs not; phi; all 8 methods produce results with all required fields; evidence drill-down returns records." },
    ],
  },
  {
    id: "p7", title: "PART 7 · Root cause analysis engine (REAL)", status: "done",
    steps: [
      { t: "1 Earliest relevant abnormal event", d: "Templates whose count in the window (lookback before onset → ≤ 120 min after) is abnormal against their own rate in the preceding 24 h: Poisson p < 0.001, ≥ 3 records, ≥ 5× expected or unseen. The earliest one is shown with its original log line. The earliest Part 4 anomaly in the lookback is shown alongside." },
      { t: "2 Sequence of subsequent events", d: "All abnormal templates in order of first appearance, with minutes from onset and from the earliest event, counts vs expected, and midplanes." },
      { t: "3 Alert-frequency change", d: "Alerts per minute: 24 h baseline, lookback, first 10 min, peak (chart + ratios)." },
      { t: "4 Recurring templates", d: "For each abnormal template: in how many EARLIER incidents (and major ones) it occurred. Later incidents are never used." },
      { t: "5 Related nodes and components", d: "Affected midplanes, alerting nodes, components, categories, plus Part 6 node correlations among the affected midplanes." },
      { t: "6 Shared patterns", d: "Part 6 repeated patterns present in the window and Part 6 correlations among the abnormal events (same-report pairs excluded)." },
      { t: "7 Ranked hypotheses", d: "Candidates from the use-case-3 analysis (equal-weight mean of earliness, coverage, downstream, historical association, specificity), enriched with Part 6 replication, recurrence and earliest-event evidence. H0 'shared dependency' when ≥ 4 midplanes start alerting within 120 s." },
      { t: "8–9 Supporting / contradicting records", d: "Supporting: the event's first line on midplanes where it preceded the first alert. Contradicting: the first alert line on midplanes where it did NOT come first." },
      { t: "10 Uncertainty", d: "Per hypothesis (score, margin to the next candidate, coverage) and overall (no ground truth, window limits, top-20 candidate limit, coincidence)." },
      { t: "All required hypothesis fields", d: "Hypothesis, supporting/contradicting evidence, related event IDs, temporal relationship, affected nodes/components, ranking score + confidence, explanation, recommended investigation. Every one is labelled HYPOTHESIS, never a proven cause.", files: ["backend/logpulse/engine/rca.py"] },
      { t: "Evidence graph", d: "Hypotheses → trigger events → midplanes/components → alert categories, with the event sequence and Part 6 links. Click any node to see its original BGL records.", files: ["frontend/src/pages/RCA.tsx"] },
      { t: "Observed on real incidents", d: "Top candidates are often within 0.01–0.02 of each other (e.g. INC-0485, INC-0304); the page says the ranking between them is not reliable." },
    ],
  },
  {
    id: "p8", title: "PART 8 · Actionable recommendation engine (REAL evidence, SIMULATED execution)", status: "done",
    steps: [
      { t: "Remediation catalogue (8 entries)", d: "Investigate repeated alert category · Inspect affected node · Examine recurring templates · Investigate event burst · Validate suspected dependency · Review recent component changes · Examine resource pressure · Drain/isolate node card. Each has a trigger, risk of action, required approval and rollback." },
      { t: "Generated only from detected patterns", d: "From the Part 7 RCA, the Part 5 risk band at onset and the KB. Entries whose trigger is not met are listed as SUPPRESSED with the reason. Resource pressure is always suppressed: BGL has no resource measurements." },
      { t: "All 11 fields", d: "Recommendation ID, priority (P1–P4, documented rule), action, reason, supporting evidence, expected impact, confidence (documented rule), risk of action, required approval, execution status, rollback considerations.", files: ["backend/logpulse/engine/recommend.py"] },
      { t: "Approval workflow", d: "Suggested → Approved/Rejected; Approved → Executed/Failed; Failed → Suggested. Illegal transitions are refused. Stored in data/workflow/recommendations.json with an audit log (who, when, from, to)." },
      { t: "Simulated remediation adapter", d: "Only runs from Approved. It does read-only pre-checks on the BGL records and returns a result labelled SIMULATED; nothing is executed. It fails honestly when a pre-check fails, and the operator can force a failure to test that path.", files: ["frontend/src/pages/Recommendations.tsx"] },
    ],
  },
  {
    id: "p9", title: "PART 9 · Multi-agent system (LangGraph, no LLM)", status: "done",
    intro: "Five functional agents + a Supervisor, orchestrated by a LangGraph StateGraph. Every agent task calls a real backend function from Parts 1–8; numbers stay deterministic.",
    steps: [
      { t: "Agent 1 · Log Intelligence (8 tasks)", d: "Validates the dataset (full-file SHA-256 vs manifest, size, row count) · re-parses the window's raw lines with the BGL parser and compares them to the stored fields · structured fields · Drain3 templates · parameters · malformed data · event statistics · data-quality verdict." },
      { t: "Agent 2 · Anomaly Detection (7 tasks)", d: "Causal 5-min features · trailing-24 h robust baselines · all 5 detectors · alert bursts (robust z ≥ 4) · templates unseen in the previous 24 h · anomaly scores · evidence records from the peak bucket." },
      { t: "Agent 3 · Correlation & RCA (6 tasks)", d: "Part 7 RCA analysis · Part 6 stored correlations for the focus events · sequences · NetworkX evidence graph · ranked hypotheses (schema rejects any not labelled HYPOTHESIS) · supporting / contradicting records." },
      { t: "Agent 4 · Predictive Failure (6 tasks)", d: "Part 4 predictions at 5/15/30/60 min, issued at incident onset · probabilities · expected counts · Part 5 risk progression over the last 6 h · Wilson / conformal uncertainty · skill statement + contributing features." },
      { t: "Agent 5 · Advisor & Remediation (6 tasks)", d: "Explains the analysis · summarises the incident · explains hypotheses · generates Part 8 recommendations · answers 7 standard engineer questions with evidence references (refuses when the evidence is missing) · prepares a downloadable markdown incident report." },
      { t: "Agent 6 · Supervisor / Orchestrator", d: "Plans, then gates on dataset validity (aborts if invalid), fans out Anomaly ∥ Correlation/RCA ∥ Predictive in parallel, joins into the Advisor and consolidates a FinalResult. Validates every output with Pydantic. Retries only transient errors (max 3 attempts; all tasks are read-only or idempotent). A failed agent does not stop the others: status becomes completed_with_errors and the Advisor says what is missing.", files: ["backend/logpulse/agents/supervisor.py", "backend/logpulse/agents/agents.py", "backend/logpulse/agents/schemas.py", "backend/logpulse/agents/advisor_answers.py"] },
      { t: "Engineering requirements", d: "Pydantic schemas · shared IncidentState · deterministic numbers · structured JSON logging (data/logs/agents.jsonl) · workflow persistence (data/workflow/runs/<id>.json + .events.jsonl) · Server-Sent Events (/api/agents/runs/<id>/events) · complete workflow trace." },
      { t: "Live UI", d: "Per agent: name, current task, start, completion, status, output, errors, plus per-task attempts and timings. Live SSE feed, final result with clickable log lines, advisor Q&A, report download, past runs. A fault-injection selector demonstrates retries, failures and the supervisor abort (marked INJECTED).", files: ["frontend/src/pages/Agents.tsx"] },
      { t: "Bug found by the agents' own error handling", d: "The first run failed in the Predictive agent (the skill field was a string, not an object). The Supervisor recorded it, the other agents finished, and the Advisor answered 'not available' instead of guessing. Fixed." },
    ],
  },
  {
    id: "p10", title: "PART 10 · AI Incident Advisor (offline deterministic; optional LLM)", status: "done",
    intro: "Answers the 14 required questions from real LogPulse outputs only. Works fully offline; an LLM is used only if the anthropic package and an API key are configured, and only to rephrase.",
    steps: [
      { t: "Intent routing + grounded handlers", d: "Each of the 14 questions routes to a handler that calls the prediction, anomaly, RCA, recommendation and use-case engines for the selected incident and returns text + facts + citations + original log lines. Root causes are always labelled HYPOTHESIS. Unknown or off-topic questions are refused, never invented.", files: ["backend/logpulse/advisor/engine.py"] },
      { t: "Retrieval (RAG) layer", d: "FAISS exact index (IndexFlatIP) over 4,171 knowledge documents: 403 templates, 532 incidents, 631 anomalies, 41 categories, 2,500 replicated correlations, 60 patterns, 4 evaluation reports. Embeddings: all-MiniLM-L6-v2, local and offline (TF-IDF fallback). Raw BGL records are NOT indexed; they are fetched with structured DuckDB filters, max 40 lines per answer. Metadata filters on type, incident, event ID, category and time.", files: ["backend/logpulse/advisor/retrieval.py"] },
      { t: "Optional LLM with grounding check", d: "The LLM sees only the deterministic answer and its facts. Its output is checked before display: any number, ID or alert category not already in the grounded material rejects the rephrasing, and the deterministic answer is shown instead.", files: ["backend/logpulse/advisor/llm.py"] },
      { t: "API + streaming", d: "POST /api/advisor/ask, GET /api/advisor/stream (Server-Sent Events: status, meta, token, done), /api/advisor/status, /search, /session/{id}. Sessions keep the last finding so 'show the original logs behind this finding' works.", files: ["backend/logpulse/api.py"] },
      { t: "Tests", d: "9 tests: all 14 questions route correctly, every answer is grounded and cites evidence, probability equals the prediction engine, first event cites the real log line, unknown information is refused, retrieval filters work and 0 raw records are indexed.", files: ["backend/tests/test_advisor.py"] },
    ],
  },
  {
    id: "p11", title: "PART 11 · Enterprise dashboard shell", status: "done",
    steps: [
      { t: "14-item sidebar, exactly as specified", d: "Overview, Live Monitoring, Log Explorer, Event Intelligence, Anomaly Detection, Predictive Intelligence, Incident Correlation, Root Cause Analysis, AI Advisor, Recommendations, Scenario Lab, Model Evaluation, Agent Activity, System Settings. No multi-dataset navigation; the top bar and sidebar state 'Benchmark source: BGL (single dataset)'.", files: ["frontend/src/App.tsx"] },
      { t: "Visual design", d: "Dark navy sidebar, white surfaces, neutral greys, red used sparingly (active item, alerts, critical status). Status badges always carry an icon + label. Responsive: 3 breakpoints, off-canvas sidebar on narrow screens. Subtle fade-in and hover transitions, disabled under prefers-reduced-motion. Independent-prototype disclaimer in the footer.", files: ["frontend/src/styles.css", "frontend/src/components/ui.tsx"] },
      { t: "Dashboard backend", d: "One module computes every dashboard figure from the BGL data or the generated reports: overview KPIs and daily series, log search/filter/pagination/CSV export, single-record inspection (template + extracted parameters), event intelligence, historical-vs-predicted series with 95 % intervals, model evaluation aggregation, settings. 6 tests.", files: ["backend/logpulse/dashboard.py", "backend/tests/test_dashboard.py"] },
    ],
  },
  {
    id: "p12", title: "PART 12 · Page-by-page requirements", status: "done",
    steps: [
      { t: "Overview", d: "12 KPIs (dataset status, total/normal/alert records, alert rate, active anomalies, high-risk windows, incidents, nodes affected, model status, last analysis), 6 charts (alert frequency, event activity, anomaly trend, prediction trend, risk progression, category distribution), component and midplane health, recent activity with real timestamps.", files: ["frontend/src/pages/Overview.tsx"] },
      { t: "Live Monitoring", d: "Newest-first stream with timestamp, category, node, component, event ID, raw message and anomaly status; search, severity/category/node/time filters, pagination, expandable raw lines. BGL has no live feed, so a labelled REPLAY mode steps through the real timeline.", files: ["frontend/src/pages/LiveMonitoring.tsx", "frontend/src/components/Logs.tsx"] },
      { t: "Log Explorer", d: "Raw and parsed views, extended filters (component, event ID, parse status), CSV export (max 100,000 rows), go-to-line, and a record inspector with parsed fields, template, extracted parameters, parse confidence, anomaly/incident membership and neighbouring lines.", files: ["frontend/src/pages/LogExplorer.tsx"] },
      { t: "Event Intelligence", d: "Template catalogue, frequencies, rare events (≤ 5 records), 129 NOVEL templates, replicated transitions, category distribution, hour × weekday heatmaps; plus the Drain3 and feature-window views.", files: ["frontend/src/pages/EventIntelligence.tsx"] },
      { t: "Predictive Intelligence", d: "Historical-vs-predicted probability with observed outcomes, expected count with 95 % interval, model version, calibration status per bin, and the prediction/feature/evidence and risk views. The 'no skill beyond 5 min' finding is stated on the page.", files: ["frontend/src/pages/Predictive.tsx"] },
      { t: "AI Advisor", d: "Chat with 14 suggested questions, streamed answers, evidence citations linking to the relevant pages, related-event links, expandable original BGL records and retrieved documents, incident context selector, offline/LLM mode indicator.", files: ["frontend/src/pages/Advisor.tsx"] },
      { t: "Model Evaluation, Scenario Lab, System Settings", d: "Actual test metrics for prediction (with candidate models and reference baselines), risk, anomaly detectors, parser, correlation and scenarios; the five scenarios as tabs tagged REAL or SYNTHETIC; settings show benchmark source, versions, model artefacts, advisor mode, processing config, dataset setup, pipeline and this log.", files: ["frontend/src/pages/ModelEvaluation.tsx", "frontend/src/pages/ScenarioLab.tsx", "frontend/src/pages/Settings.tsx"] },
    ],
  },
  {
    id: "p13", title: "PART 13 · Model evaluation (controlled 70/15/15 study)", status: "done",
    intro: "Target: at time t, will at least one BGL alert record occur in the next 15 minutes? Issued every 5 min from data up to t only.",
    steps: [
      { t: "Chronological split + embargo", d: "Train = first 70 % of 5-min buckets (Jun 3 – Nov 1 2005), validation = next 15 % (to Dec 3), test = final 15 % (to Jan 4 2006). The suggested split was kept. 3 buckets (= horizon) are removed at each boundary so no label window crosses into the next split.", files: ["backend/logpulse/evaluation.py"] },
      { t: "Leakage control", d: "Imputation and scaling fitted on train only; hyper-parameters, model selection (validation PR-AUC), calibration (Platt/isotonic only if it improves validation Brier by ≥ 1 % on a held-out half) and decision threshold (max F1) all on validation; test scored once. A test proves features are unchanged when future data is removed." },
      { t: "Six models", d: "Majority class, historical alert-rate (causal 24 h), simple threshold detector (alerts in last 15 min ≥ k), Logistic Regression, Random Forest, Gradient Boosting. Random Forest was selected on validation." },
      { t: "Metrics", d: "Accuracy, precision, recall, F1, specificity, FPR, FNR, confusion matrices, PR-AUC, ROC-AUC, Brier + skill, log loss, ECE, calibration curve with binomial intervals, probability distribution, 1-day block-bootstrap CIs (overlapping targets), non-overlapping subsample, 5/30/60-min horizons, alert-count forecasting (MAE, RMSE, MAPE only on non-zero windows, conformal interval coverage)." },
      { t: "Early warning", d: "Alert episodes (not outages). A fresh episode counts as warned only if a warning's 15-min target window contains its first alert; lead = first alert − start of that warning run. Result on test: 2 of 53 fresh episodes warned, 0.68 false warnings/day. An earlier looser 60-min definition gave 6 of 53 and was replaced because it credited warnings whose own window stayed empty." },
      { t: "Operational metrics", d: "Recorded full ingest (39k rec/s), read+SHA-256, single-process parsing and masking+Drain3 on a random whole-file sample (the first lines repeat one message and flattered the first measurement), detection, inference and engine latency, end-to-end incident analysis, agent workflow duration, memory.", files: ["backend/logpulse/evaluation.py"] },
      { t: "Presentation + tests", d: "Model Evaluation page: protocol, test summary with CIs, comparison table, 6 confusion matrices, ROC/PR/calibration curves, probability distribution, early-warning table, TP/FP/FN examples with evidence records, operational tab. 'Not evaluated' shown when no report exists. 6 tests.", files: ["frontend/src/pages/Evaluation13.tsx", "frontend/src/pages/ModelEvaluation.tsx", "backend/tests/test_evaluation.py"] },
    ],
  },
  {
    id: "p14", title: "PART 14 · Day 1 — build the system's eyes", status: "done",
    steps: [
      { t: "One workflow, five steps", d: "Ingest & explore (file validation, structure, categories, timestamps, node identifiers, quality), parse & structure (labels, timestamps, nodes, Drain3 templates, parameter slots, event IDs, Parquet storage), discover key events & metrics (frequencies, alert ratios, important categories, baselines, monthly trend, repeated patterns), detect early anomalies (baseline robust-z, statistical EWMA/CUSUM, ML Isolation Forest/PCA, bursts, rare events, unusual hour-of-week activity), summarise findings.", files: ["backend/logpulse/day1.py"] },
      { t: "Evidence everywhere", d: "Every finding lists BGL.log line numbers that open in Log Explorer. Outputs: day1.json, a Markdown findings report and the event catalogue CSV (download buttons on Overview → Day 1 workflow)." },
      { t: "Data-quality findings", d: "89,296 records carry the literal location NULL in the source (system messages) — valid, not parse errors; 324 locations were unparseable; 0 out-of-order timestamps; 4 duplicate raw lines." },
      { t: "Fixes found while building", d: "Unusual-hour rule first flagged 27 % of hours (raw counts are too heavy-tailed); now robust z on log counts and ≥ 3× typical → 208 of 2,577 hours. Busiest/quietest hour used a median that is 0 at every hour; now the mean. The template-engine field is an object and crashed the page; now formatted." },
    ],
  },
  {
    id: "p15", title: "PART 15 · Brain and advisor: end-to-end demo chain", status: "done",
    steps: [
      { t: "Seven stages on a real incident", d: "Events (lift vs 24 h) → anomaly (robust z, EWMA, Isolation Forest) → correlation → prediction (−60/−30/−15 min, 15/60-min horizons) → root-cause HYPOTHESES with cited lines → recommendations (Suggested, approval required) → advisor (4 questions, cited). Each stage records its duration and result; a Markdown incident report is produced.", files: ["backend/logpulse/advanced.py", "frontend/src/pages/Advanced.tsx"] },
      { t: "Honest result on INC-0485", d: "P(alert in 15 min) issued 60, 30 and 15 min before onset was 20.0 %, 12.4 % and 6.7 % (LOW confidence); a logging gap from 17:16 to 18:16 is shown. The warning horizon counts only the continuous HIGH/CRITICAL run reaching onset and is labelled carry-over when alerts were present during that run. For INC-0485 it is 'none' (risk was LOW at onset); an earlier '81 min' figure came from carry-over risk and was removed." },
    ],
  },
  {
    id: "p16", title: "PART 16 · Differentiators", status: "done",
    steps: [
      { t: "16.1 Drill-down", d: "Prediction → feature contributions → anomalies in the prior hour → templates by lift → original records." },
      { t: "16.2 Similarity", d: "0.3 LCS of event order + 0.3 template Jaccard + 0.2 temporal cosine + 0.2 category cosine; earlier incidents only; not evidence of a shared cause." },
      { t: "16.3 Replay", d: "Deterministic 5-min frames with agent trigger at HIGH or onset; cached per (incident, window, agents flag)." },
      { t: "16.4 What-if", d: "Modified last hour re-scored by the real model; SIMULATED label, extrapolation flagged." },
      { t: "16.5 Custom upload", d: "ISO/BGL/syslog/epoch timestamps; binary, oversize and empty files rejected; CUSTOM INPUT label, never mixed with BGL." },
      { t: "16.6 Alert fatigue", d: "False-positive alarm hours 101 → 62 (−39 %); recall 22.8 % → 12.1 %: a trade-off." },
      { t: "16.7 SHAP", d: "TreeExplainer on the exact Part 13 model; base + ΣSHAP = raw probability (tested); refuses times outside the test period." },
    ],
  },
  {
    id: "p17", title: "PART 17 · Architecture and deployment", status: "partial",
    steps: [
      { t: "Stack", d: "FastAPI + Pydantic + SQLAlchemy (SQLite, PostgreSQL via LOGPULSE_DB_URL); React + TypeScript + Vite + Recharts. Deviation: plain CSS instead of Tailwind, inline SVG instead of React Flow, Unicode icons instead of Lucide (documented in ARCHITECTURE.md)." },
      { t: "Docker Compose", d: "Backend and nginx frontend images with health checks, optional PostgreSQL profile. `docker compose config` validates; the images were NOT built or run, because Docker Desktop failed to start on this machine.", files: ["docker-compose.yml", "backend/Dockerfile", "frontend/Dockerfile", "frontend/nginx.conf"] },
    ],
  },
  {
    id: "p18", title: "PART 18–19 · API and database", status: "done",
    steps: [
      { t: "Required routes", d: "Dataset, logs, events, anomalies, predictions, incidents, recommendations, agents, advisor, evaluation, scenarios, system — with validation, pagination envelopes and consistent errors.", files: ["backend/logpulse/routes.py", "docs/API_DOCUMENTATION.md"] },
      { t: "19 tables with indexes", d: "Synced from the generated artefacts (about 315 s); log_records left empty by policy because Parquet already holds the parsed copy.", files: ["backend/logpulse/db.py", "docs/DATABASE_SCHEMA.md"] },
    ],
  },
  {
    id: "p20", title: "PART 20 · Security and reliability", status: "done",
    steps: [
      { t: "Controls", d: "Secrets from environment only; parameterised SQL; upload name/extension/size/NUL checks; body limits (413); path-traversal-safe static serving; security headers and CSP; log text treated as untrusted data in the LLM prompt; no shell execution anywhere; approval gate before simulated execution; audit log of every mutating call; error IDs with server-side tracebacks; interrupted jobs marked on restart; model artefacts registered with SHA-256." },
    ],
  },
  {
    id: "p21", title: "PART 21–22 · Testing and deliverables", status: "done",
    steps: [
      { t: "Tests", d: "Unit, integration, database, scenario and a 13-step end-to-end test on a 1 M-line BGL slice. Counts are in docs/TESTING.md, copied from actual runs.", files: ["backend/tests/test_part15_21.py", "backend/tests/e2e_driver.py"] },
      { t: "Documentation", d: "README plus 11 documents in docs/, with Loghub attribution and citations." },
    ],
  },
  {
    id: "p24", title: "PART 24 · Gate 8 final validation (executed)", status: "done",
    steps: [
      { t: "Whole test suite", d: "125 passed, 0 failed, 0 skipped." },
      { t: "Complete BGL.log through the real API", d: "All 13 steps on 4,747,963 lines in an isolated directory (753 s); counts identical to production; peak memory 7.84 GiB.", files: ["backend/tests/e2e_driver.py"] },
      { t: "Offline mode", d: "No key, Hugging Face offline, proxies dead, non-local sockets refused: 12/12 flows passed with 0 outbound connection attempts.", files: ["backend/tests/offline_check.py"] },
      { t: "Frontend interactions", d: "Headless Chrome over DevTools Protocol: 44 page/tab renders and 9 interactions, 53/53 passed, no JS exceptions.", files: ["backend/tests/ui_check.py"] },
      { t: "Docker", d: "Still not built: WSL 2 is not installed on this machine (Docker Desktop requires it). Installing it needs admin rights and a reboot." },
    ],
  },
  {
    id: "fe", title: "Frontend (React 18 + Vite + TypeScript + Recharts)", status: "done",
    steps: [
      { t: "App shell with sidebar navigation", d: "Replaced in Part 11 by the 14-item enterprise sidebar; earlier pages are reused inside it (use cases → Scenario Lab, engine pages → Event Intelligence / Predictive Intelligence tabs, Dataset Setup and this log → System Settings).", files: ["frontend/src/App.tsx", "frontend/src/main.tsx", "frontend/src/api.ts"] },
      { t: "Shared UI kit", d: "Cards, KPIs, risk/state badges with icon + label, REAL/SYNTHETIC banners, sliders, legends, evidence tables, explanation and recommendation blocks. Fixed colour order; no dual axes.", files: ["frontend/src/components/ui.tsx", "frontend/src/styles.css"] },
      { t: "Build", d: "npm run build → frontend/dist, served by the backend at http://127.0.0.1:8000." },
    ],
  },
  {
    id: "fix", title: "Problems found and fixed", status: "done",
    steps: [
      { t: "Incident count 614 → 532", d: "Gap config was 30 min; corrected to 60." },
      { t: "Windows file-encoding crash", d: "Files written as cp1252; re-encoded to UTF-8 and all writes now force UTF-8." },
      { t: "UC1 false 6-hour leads", d: "Came from the previous incident's decaying EWMA; search now starts after the previous incident ends." },
      { t: "UC5 seasonal detector suppressed almost everything (recall 0.3%)", d: "Parameters now chosen on discovery data by a fixed rule (max precision with recall ≥ 50% of naive)." },
      { t: "UC2/UC4 inspection endpoints returned error 500", d: "Row-access bug; fixed." },
      { t: "UC2 change-point estimate 30–60 min too early", d: "Replaced with segmented-regression breakpoint; now within ±8 min." },
      { t: "Drain3 install downgraded a library used by Streamlit", d: "Restored cachetools 7.3.6; verified Drain3 works with it (its 4.2.1 pin is metadata only)." },
      { t: "Anomaly severity: 85 % CRITICAL", d: "BGL baselines are often 0, so 'peak ÷ threshold' exploded. Severity is now the rank among the detector's own discovery-period anomalies." },
      { t: "CUSUM never reset at 30/60 min (one 5-month 'anomaly')", d: "Input winsorised to ±3 so single bursts cannot hold it up; it now flags only sustained shifts." },
      { t: "Example predictions issued 30 min before incidents missed them by 2 min", d: "5-min grid rounding; examples now issued 25 min before so the incident start is inside the window." },
      { t: "Advisor stream endpoint did not compile", d: "Server-Sent-Event strings contained literal line breaks (introduced while editing); replaced with one _sse() helper. Found when the server was restarted for Part 11." },
      { t: "Store-reload race after ingestion (found in Gate 8)", d: "Only the full 4.7 M-line end-to-end run exposed it: the job said 'done' before the query store was reloaded, and the reload marked the store unloaded for several seconds, so requests got 409. Now the store is reloaded before 'done', the reload swaps the new data in at once (the old data is served until then, and kept if loading fails), and two regression tests guard it.", files: ["backend/logpulse/pipeline.py", "backend/logpulse/store.py"] },
      { t: "Evaluation report ROC-AUC rounding (found in Gate 8)", d: "A script compared 110 numbers in EVALUATION_REPORT.md with evaluation.json: the selected model's ROC-AUC was written 0.652 but is 0.6515 → 0.651. Fixed; 110/110 now match." },
      { t: "Template novelty label mismatch", d: "The dashboard looked for 'NOVEL' but the engine label is 'NOVEL (first seen in evaluation period)', so 0 new templates were shown instead of 129. Fixed by prefix match." },
      { t: "Correlations dominated by register-dump lines", d: "Consecutive lines of one multi-line dump looked like perfect correlations; flagged as 'likely same report' (Δt < 10 s, near-perfect co-occurrence) and hidden by default, with a toggle." },
    ],
  },
];

const BADGE = { done: ["st-good", "✓ Done"], partial: ["st-warning", "! Mostly done"], pending: ["st-serious", "○ Pending"] } as const;

export default function BuildLog() {
  return (
    <>
      <h1>Build Log · everything done so far</h1>
      <p className="sub">Every step, in order, with the files it lives in. Numbers are taken from the generated reports in data/.</p>
      <Card title="Contents">
        <ol style={{ margin: 0, paddingLeft: 20, lineHeight: 1.9 }}>
          {SECTIONS.map((s) => <li key={s.id}><a href={`#${s.id}`}>{s.title}</a> <span className={`badge ${BADGE[s.status][0]}`}>{BADGE[s.status][1]}</span></li>)}
        </ol>
      </Card>
      {SECTIONS.map((s) => (
        <div id={s.id} key={s.id}>
          <Card title={s.title} right={<span className={`badge ${BADGE[s.status][0]}`}>{BADGE[s.status][1]}</span>}>
            {s.intro && <p style={{ marginTop: 0 }}>{s.intro}</p>}
            <ol className="buildlog">
              {s.steps.map((st, i) => (
                <li key={i}>
                  <b>{st.t}</b>
                  {st.d && <div>{st.d}</div>}
                  {st.files && <div className="files">{st.files.map((f) => <code key={f}>{f}</code>)}</div>}
                </li>
              ))}
            </ol>
          </Card>
        </div>
      ))}
    </>
  );
}
