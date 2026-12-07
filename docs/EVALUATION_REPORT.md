# Evaluation report

All figures below are read from `data/reports/evaluation.json`, `operational.json` and `uc5.json`, which the code generates.
They are shown live on **Model Evaluation**. Results are reported as measured, including the weak ones.

## Protocol (Part 13)

| | |
|---|---|
| Grid | 5-minute buckets; issue time = end of bucket; features use records up to the issue time only |
| Target | y = 1 if ≥ 1 BGL alert record in (t, t+15 min] |
| Split | Chronological 70 / 15 / 15 with a 3-bucket embargo at each boundary |
| Train | 2005-06-03 22:00 → 2005-11-01 05:25 (43,289 rows, prevalence 4.6 %) |
| Validation | 2005-11-01 05:40 → 2005-12-03 10:30 (9,274 rows, prevalence 4.2 %) |
| Test | 2005-12-03 10:45 → 2006-01-04 15:50 (9,277 rows, prevalence **2.4 %**) |
| Tuning | Hyper-parameters, model choice, calibration and threshold use validation only; test is scored once |
| Overlap | Adjacent targets overlap, so CIs use a 1-day moving-block bootstrap (300 resamples); a non-overlapping subsample is also reported |
| Known limitation | Template IDs were mined once over the whole file, so "new template" features know identities in advance (their counts are causal) |

## Classification results on test (15 min)

| Model | PR-AUC | ROC-AUC | Brier | Brier skill | Precision | Recall | F1 | FPR | Accuracy |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Majority class | 0.024 | 0.500 | 0.0241 | 0.000 | — | 0.000 | 0.000 | 0.000 | 0.976 |
| Historical rate (isotonic) | 0.032 | 0.605 | 0.0237 | 0.018 | 0.036 | 0.116 | 0.055 | 0.077 | 0.903 |
| Threshold rule | 0.053 | 0.574 | 0.0248 | −0.027 | 0.170 | 0.169 | 0.169 | 0.021 | 0.960 |
| Logistic regression (C = 0.01) | 0.081 | 0.650 | 0.0236 | 0.021 | 0.103 | 0.191 | 0.134 | 0.042 | 0.940 |
| **Random forest (depth 8, isotonic) — selected** | **0.088** | **0.651** | **0.0227** | **0.057** | **0.107** | **0.240** | **0.148** | **0.050** | 0.933 |
| Gradient boosting (100 iter.) | 0.093 | 0.632 | 0.0235 | 0.025 | 0.117 | 0.138 | 0.126 | 0.026 | 0.954 |

- The random forest was selected on **validation** PR-AUC. Gradient boosting scores slightly higher PR-AUC on test, but
  choosing it now would be test-set selection.
- Selected-model 95 % block-bootstrap CIs: PR-AUC 0.045–0.148, ROC-AUC 0.540–0.732, Brier skill 0.032–0.092, F1 0.065–0.245.
- On a non-overlapping subsample (3,093 rows) PR-AUC is 0.115 and F1 0.161.
- **Reading:** about 3.6× better than the base rate at ranking 15-minute windows, which is real but weak. The always-"no alert"
  model reaches 97.6 % accuracy, so accuracy is not reported as a success metric.
- **Most important features:** minutes since the last alert, alerts in the last 15 min, alert z-score and alerts in the last
  5 min (impurity importance; the SHAP global importance agrees). The model mostly recognises that alert activity is already under way.

### Other horizons (test PR-AUC, selected model)

| Horizon | Prevalence | Selected | Majority | Hist. rate | Threshold | LogReg | RF | GB |
|---|---:|---|---:|---:|---:|---:|---:|---:|
| 5 min | 1.0 % | RF | 0.010 | 0.019 | 0.055 | 0.117 | 0.148 | 0.132 |
| 30 min | 4.4 % | RF | 0.044 | 0.056 | 0.064 | 0.095 | 0.114 | 0.095 |
| 60 min | 8.1 % | LogReg | 0.081 | 0.100 | 0.100 | 0.138 | 0.151 | 0.124 |

## Early warning (strict definition)

An **episode** is a maximal run of 5-minute buckets with at least one alert record, merging gaps of 30 minutes or less.
An episode is **warned** only if the model issued a warning during the 15 minutes before its first alert record. A **fresh**
episode is one preceded by at least 60 minutes without alerts. A **false warning** is a warning run that starts in a quiet
bucket and is followed by no alert record within the run plus 15 minutes.

| | |
|---|---|
| Test period | 32.2 days |
| Fresh episodes | 53 |
| Warned / missed | **2 / 51** (detection rate 3.8 %) |
| Lead time of warned episodes | median 14 min (IQR 12.9–15.1) |
| Warning runs / runs starting from quiet | 83 / 25 |
| False warnings | 22 (0.68 per day) |

**Conclusion:** BGL alert episodes mostly start without a precursor that this model can see in the log. LogPulse is useful
as a fast nowcast and an evidence tool; it is **not** a reliable early-warning system on this dataset.

## Why early warning is weak, and what was tried (early-warning study)

Module `logpulse/early_warning_study.py` → `data/reports/early_warning_study.json`; shown in the app under **Project status**.
It uses the same chronological 70/15/15 split with embargo: choices are made on validation, and test is scored once. A *fresh*
episode is a 5-min bucket with ≥ 1 alert record and no alert record in the previous 60 min (525 on the whole
timeline).

**1 · Diagnosis: what is visible in the hour before a fresh episode**

| Measure | Value |
|---|---|
| Fresh episodes with **no** non-alert record on the same midplane in the hour before | 73% |
| Median share of empty 5-min buckets in the hour before | 83% |
| Preceded by a completely empty hour | 21% |
| Events in the hour before: median before an episode vs a random quiet hour | 20 vs 5 |
| Severe non-alert records in the hour before: share with zero (episode vs quiet) | 83% vs 90% |
| Most common first alert | KERNMC 235, APPSEV 45, KERNMNTF 35, KERNTERM 33 |

The current model learns persistence ("alerts now → more alerts soon"). By definition a fresh episode has no recent alerts, and
in most cases the log holds almost nothing else in the preceding hour, so there is little left to learn from.

**2 · Dedicated onset models.** These were trained only on quiet issue times, with the warning threshold fixed on validation at
≤ 1 false-warning run per day.

| Horizon | Model | Test PR-AUC | Fresh episodes caught | False/day |
|---|---|---:|---:|---:|
| 15 min | Constant (base rate) | 0.019 | — | — |
| 15 min | Current Part 13 model (all rows, persistence-dominated) | 0.027 | — | — |
| 15 min | Onset model · aggregate features | 0.027 | 1/53 | 0.47 |
| 15 min | Onset model · aggregate + per-template precursors | 0.033 | 1/53 | 0.16 |
| 60 min | Constant (base rate) | 0.070 | — | — |
| 60 min | Onset model · aggregate features | 0.093 | 4/53 | 0.53 |
| 60 min | Onset model · aggregate + per-template precursors | 0.078 | 0/53 | 0.25 |

Values are from the run of 2026-12-07 19:51 UTC. Gradient boosting is not bit-identical across platforms and
thread counts: re-running the study on Windows and inside the Linux container moved the onset-model PR-AUCs by up to about 0.005.
The conclusion is the same either way.

Neither an onset-specific model nor per-template precursor features (318 features)
improved meaningfully on the current model, so **none was promoted**.

**3 · Watch list (where, not when).** Midplanes are ranked by alert records in the previous 30 days, using only data before the
issue time. On test, the next fresh episode started on a top-10 midplane in 8/52
cases (15.4%), against 7.8% by chance; on validation the figures were
20/87 (23.0%). This is modest,
small-sample evidence. It is served at `/api/early-warning/watchlist` as a prioritisation aid only.

**What could still help, but needs data BGL does not have:** hardware telemetry (temperatures, ECC counters), which could
foreshadow machine-check alerts; job-scheduler logs; and maintenance calendars.

## Count forecast (alert records in the next 15 min)

97.6 % of test targets are 0, so MAPE over all windows is undefined. It is reported only on non-zero windows.

| Model | MAE | RMSE | MAE log1p | MAE (non-zero) | MAPE (non-zero) |
|---|---:|---:|---:|---:|---:|
| Training mean | 25.33 | 60.14 | 3.059 | 201.9 | 3.36 |
| **Persistence — selected** (lowest validation MAE log1p) | 9.55 | 80.33 | **0.160** | 201.7 | 0.98 |
| Ridge on log counts | 5.25 | 58.14 | 0.202 | 209.3 | 0.97 |
| Gradient boosting (Poisson) | 11.18 | 84.49 | 0.941 | 213.4 | 1.10 |

Split-conformal intervals: 80 % nominal → 95.6 % empirical test coverage; 95 % nominal → 96.5 %.
The over-coverage comes from the many zero targets.

## Production engines (their own 40 / 10 / 50 split)

- 5-min prediction Brier skill 0.0018. 60-min Brier skill −0.0202, with a PR lift of 1.40×.
- The risk engine flagged 6 of 64 test-period major incidents before they started; it behaves mainly as a nowcast.

Per-detector anomaly metrics are on Model Evaluation → Engine tabs.

## Alert fatigue (Part 16.6)

Evaluation half (1,793 hours, 298 of them with alert records, 59,705 alert records).

| Hourly alarms | Naive baseline | Contextual (seasonal) |
|---|---:|---:|
| Alarm hours | 169 | 98 |
| False-positive hours | 101 | 62 |
| False-positive rate | 6.8 % | 4.1 % |
| Recall of alert hours | 22.8 % | 12.1 % |
| Precision | 40.2 % | 36.7 % |
| Alarms per day | 1.57 | 0.91 |

- **Baseline:** hourly record count above its trailing robust threshold. **Contextual:** the same signal against the
  expected value for that hour of the week (STL profile fitted on the discovery half).
- 108 naive alarms are explained by the weekly pattern.
- **Verdict:** false-positive alarm hours fall by 39 %, but recall also falls. This is a trade-off, not a free improvement.

## SHAP consistency (Part 16.7)

- The explainer is TreeExplainer on the saved random forest. For the highest-probability test row, base value 4.6 % plus
  ΣSHAP gives 66.34 %, which equals the RF's raw probability (the difference is below 10⁻⁶, and a test checks it).
- The displayed probability is that value after isotonic calibration (monotone, not additive). This is stated in the UI.

## Operational metrics (12-core laptop, 15.3 GiB)

| Metric | Value |
|---|---|
| Full ingestion (parallel parse + SHA-256 + Parquet) | 121.6 s for 4,747,963 lines ≈ 39,000 records/s |
| Analytics pipeline | 173.9 s |
| Single-process parsing (200 k-line random sample) | ≈ 21,000 records/s |
| Masking + Drain3 | ≈ 30,000 records/s (1,614 distinct masked messages per 200 k sample) |
| Detection latency (EWMA, last 24 h) | median 781 ms |
| One 60-min engine prediction with evidence | median 340 ms |
| Part 13 RF inference | median 138 ms single row; 19,400 rows/s batched |
| End-to-end incident analysis (RCA + prediction + detection) | 11.2 s |
| Multi-agent workflow | median 15.6 s |
| End-to-end demo chain, all 7 stages (INC-0485) | 46–47 s over two runs; slowest stage 34 s in one run (anomaly), 13 s in the other (correlation) |
| Process memory | RSS ≈ 0.9 GiB, peak 0.98 GiB |

Timings vary between runs on a shared laptop, by up to 2× between measurement sessions.
