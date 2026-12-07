# Model methodology

Every model here is fitted on BGL only. Every output carries `data_origin` and cites original line numbers.
Statistical associations are never presented as causes.

## 1. Parsing and templates

A rule-based BGL parser (see [BGL_FORMAT.md](BGL_FORMAT.md)) feeds typed masking and then **Drain3**, a fixed-depth parse
tree (depth 4, similarity 0.5). That yields 403 event types (E1…E403). Each template keeps its counts, alert ratio,
top category, and first and last occurrence (time and line).

## 2. Features (`engine/features.py`)

Features are built per 1, 5, 15 and 60-minute bucket and are **causal**: every value at time t uses only records up to t.

- **Counts:** events, alerts, severe (FATAL/FAILURE/SEVERE/ERROR), warnings, nodes, midplanes, templates, new templates,
  non-standard parses, and per-component counts.
- **Template entropy and minutes since the last alert.**
- **Robust z against a trailing baseline:** EWMA level, trailing median and MAD scale, z-score, 1-hour sum and first
  difference for events, severe, alerts, nodes and templates.
- **Calendar:** hour of day and day of week (UTC).

A unit test checks causality by rebuilding the design matrix on a truncated table and comparing the values.

## 3. Anomaly detection (`engine/anomaly.py`)

| Family | Detector | Score |
|---|---|---|
| Statistical baseline | Robust z | (x − trailing median) / (1.4826·MAD) |
| Statistical | EWMA control chart | EWMA of the robust z against L·√(λ/(2−λ)) |
| Statistical | CUSUM | One-sided cumulative sum of the robust z |
| ML | Isolation Forest | Path-length anomaly score on the multivariate window vector |
| ML | PCA squared prediction error | Reconstruction error outside the principal subspace |

- **Fitting:** detectors are fitted on the discovery half only.
- **Severity:** set by rank against the peaks seen in the discovery half (LOW/MEDIUM/HIGH/CRITICAL).
- **Explanations:** each anomaly states its observed value, baseline, threshold and duration.
- **Evaluation:** detectors are scored against alert-episode onsets in the evaluation half (Model Evaluation → Engine: anomaly).

## 4. Correlation (`engine/correlation.py`)

| Method | Test |
|---|---|
| Temporal | Template pairs in the same 5-min window more often than chance (phi coefficient, significance test) |
| Sequence | A → B within Δt more often than chance, with lag |
| Node / spatial | Same midplane or node within a short window |
| Component | Component → component propagation |
| Cascade | Episode → episode chains validated on the evaluation half |
| Parameter | Templates sharing the same IP, path or hardware location |

Correlations replicated in both halves are flagged `replicated`.

## 5. Root-cause hypotheses (`engine/rca.py`)

For an alert episode, the 60 minutes before onset are compared with the preceding 24 hours:

- **Abnormal event types:** Poisson test on each template's count against its baseline rate. The earliest significant one is
  the "earliest abnormal event".
- **Candidate hypotheses** come from four sources: shared triggers (a template preceding alerts on many midplanes), shared
  dependencies (many midplanes starting within seconds), recurring categories, and correlation evidence.
- **Ranking score:** combines support (records and midplanes explained), temporal precedence, specificity and the
  contradicting evidence. Each hypothesis lists its supporting **and contradicting** records, affected nodes and components,
  confidence, and what to investigate.
- **Label:** every hypothesis is labelled *"HYPOTHESIS — inferred from statistical evidence; not a proven technical cause"*.

## 6. Recommendations (`engine/recommend.py`)

- **Catalogue:** a fixed catalogue of actions (investigate a category, inspect a midplane, check a shared dependency, and so on).
  Each entry has a trigger, the risk of the action, whether approval is required, and a rollback.
- **Generation:** recommendations are instantiated from hypotheses and risk, with priority (P1–P3), reason, supporting
  evidence, expected impact and confidence.
- **Approval:** the state machine is Suggested → Approved / Rejected → Executed / Failed. **Executed is reachable only from
  Approved**, and execution is a simulation adapter: no infrastructure is touched.

## 7. Risk (`engine/risk.py`)

A logistic model over nine standardised factors:

- anomaly score, alert rate, alert acceleration and alert persistence;
- novel events, sequence change (Jensen–Shannon divergence of the template mix) and historical association;
- the predicted probability and component abnormality.

The model is calibrated, and its target is major-incident alert activity within 60 minutes. Each explanation lists the
factor contributions and why the band changed since 5 minutes and 1 hour earlier.

## 8. Multi-agent workflow and advisor

- **Workflow:** a LangGraph supervisor plans the run, then runs log-intelligence, anomaly, correlation/RCA, prediction and
  advisor agents. It applies a dataset-validity gate, retries with back-off, supports fault injection for testing, and
  streams every event over SSE.
- **Retrieval:** FAISS over records, templates, incidents and results, using all-MiniLM-L6-v2 embeddings (TF-IDF if the
  model is unavailable).
- **Answers:** deterministic, grounded in retrieved facts and cited. If an API key is configured, an LLM may rephrase the
  answer; the rephrasing is rejected if it introduces any number, ID or category that is not in the grounded facts.

## 9. Differentiators (Part 16)

| Feature | Method |
|---|---|
| Evidence drill-down | Prediction → its feature contributions → anomalies in the prior hour → templates ranked by lift against their 24 h rate → the latest original records of each |
| Similarity | 0.3 × LCS of the first-20 event-type order + 0.3 × Jaccard of template sets + 0.2 × cosine of per-minute log alert profiles + 0.2 × cosine of category mixes. Window: 30 min before to 60 min after onset; earlier incidents only. Disclaimer: similarity is not evidence of a shared root cause |
| Replay | 5-min frames in timestamp order from stored records, features, risk and predictions. The agent workflow is triggered when risk reaches HIGH, or at onset. Cached, so the output is deterministic |
| What-if | The last hour of alert counts is modified (multiplier, linear acceleration, final-bucket burst), the real design matrix is recomputed, and the selected prediction model and risk model re-score it. The other risk factors are held at their observed values. Resource and latency growth come from the SYNTHETIC simulators. Labelled SIMULATED |
| Alert fatigue | Naive hourly detector versus a seasonal-context detector (STL weekly profile fitted on the discovery half), on the evaluation half |
| SHAP | TreeExplainer on the exact Part 13 random forest, test rows only. Additivity is checked: base + ΣSHAP = the RF's raw probability |

## References

- J. Zhu, S. He, P. He, J. Liu, M. R. Lyu. *Loghub: A Large Collection of System Log Datasets for AI-driven Log Analytics.* ISSRE 2023.
- A. Oliner, J. Stearley. *What Supercomputers Say: A Study of Five System Logs.* DSN 2007.
- P. He, J. Zhu, Z. Zheng, M. R. Lyu. *Drain: An Online Log Parsing Approach with Fixed Depth Tree.* ICWS 2017.
- F. T. Liu, K. M. Ting, Z.-H. Zhou. *Isolation Forest.* ICDM 2008.
- E. S. Page. *Continuous Inspection Schemes.* Biometrika, 1954 (CUSUM).
- S. W. Roberts. *Control Chart Tests Based on Geometric Moving Averages.* Technometrics, 1959 (EWMA).
- R. B. Cleveland, W. S. Cleveland, J. E. McRae, I. Terpenning. *STL: A Seasonal-Trend Decomposition Procedure Based on Loess.* J. Official Statistics, 1990.
- B. Zadrozny, C. Elkan. *Transforming Classifier Scores into Accurate Multiclass Probability Estimates.* KDD 2002 (isotonic calibration).
- J. Platt. *Probabilistic Outputs for Support Vector Machines.* 1999 (Platt scaling).
- J. Lei, M. G'Sell, A. Rinaldo, R. J. Tibshirani, L. Wasserman. *Distribution-Free Predictive Inference for Regression.* JASA, 2018 (split conformal).
- S. M. Lundberg, S.-I. Lee. *A Unified Approach to Interpreting Model Predictions.* NeurIPS 2017; S. M. Lundberg et al. *From local explanations to global understanding with explainable AI for trees.* Nature Machine Intelligence, 2020.
- E. B. Wilson. *Probable Inference, the Law of Succession, and Statistical Inference.* JASA, 1927 (Wilson interval).
