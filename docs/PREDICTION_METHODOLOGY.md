# Prediction methodology

## Targets

| Engine | Target | Horizons |
|---|---|---|
| Prediction engine (`engine/predict.py`, Part 4) | Number of BGL alert records in (t, t+H], and P(≥ 1) | 5, 15, 30, 60 min |
| Part 13 evaluation (`evaluation.py`) | y = 1 if ≥ 1 alert record in (t, t+15 min] | 15 min primary; 5, 30 and 60 also reported |
| Risk engine (`engine/risk.py`) | Major-incident alert activity in the next 60 min | 60 min |
| Part 1 forecaster (`models/predictor.py`) | Onset of a major incident in the next 60 min | 60 min |

The issue time t is the end of a 5-minute bucket. Features use only records with timestamps up to t.
None of these targets is an outage; they are all defined by BGL alert labels.

## Prediction engine

1. **Models:**
   - EWMA rate × H (the persistence baseline);
   - direct autoregressive regression on log(1 + count) lags;
   - Poisson GLM on standardised features;
   - negative-binomial GLM (NB2 by IRLS, statsmodels).
2. **Model selection:** on the validation block only (the engine's own 40 / 10 / 50 chronological split).
3. **Probability:** P(N ≥ 1) is derived from the expected count (Poisson, or NB with fitted dispersion), then **isotonic-calibrated** on validation.
4. **Uncertainty:**
   - count intervals (80 % / 95 %) from split-conformal quantiles of the log1p residuals;
   - a probability interval from the Wilson interval of observed frequencies among validation predictions near p;
   - confidence (LOW / MEDIUM / HIGH) from the width of that interval and the number of supporting predictions.
5. **Contributing features:** each feature's log-rate contribution w·z, with the multiplier exp(w·z), for the selected count model.
6. **Evidence:** the last hour's alert records (line numbers). The observed outcome is attached only in hindsight and is never used to predict.
7. **Unavailable:** if the 6 hours before t contain no records (a logging gap), the engine returns `status: unavailable` with
   the reason, not a number.

## Part 13 classifier (used for SHAP and the headline metrics)

- **Design:** the engine's design matrix plus lags and z features.
- **Split:** chronological 70 / 15 / 15, with an **embargo** of H/5 buckets at each boundary so label windows never cross splits.
- **Models:** majority class, causal historical rate, alert-count threshold rule, logistic regression (C grid), random forest
  (300 trees, depth grid) and histogram gradient boosting (iteration grid).
- **Selection:** highest validation PR-AUC. Calibration (none / Platt / isotonic) is adopted only if it improves validation
  Brier by at least 1 %. The threshold is the one that maximises validation F1. The test set is scored once.
- **Persistence:** the selected model, test features, issue times and calibrated test probabilities are saved to
  `data/models/eval_selected.joblib`, so SHAP explains the same model and rows that produced the reported metrics.

## Warning horizon (end-to-end demo)

The demo reports a warning horizon only for the **continuous** HIGH/CRITICAL risk run that reaches the onset. When alert
records were present during that run, it is labelled as carry-over from earlier activity (a nowcast), **not** an
independent early warning. The strict early-warning statistic is in the evaluation report.

## What-if

- **Modification:** the last 12 buckets (1 hour) of `alerts`, `severe` and `events` are changed by a multiplier, a linear
  acceleration and a final-bucket burst.
- **Re-scoring:** the design matrix is recomputed from the modified table and scored with the same model and calibrator.
  Risk factors that depend on alerts are recomputed; the others keep their observed values.
- **Uncertainty:** the conformal count interval, plus the observed test frequency in the simulated probability's reliability bin.
- **Labelling:** results are labelled SIMULATED, and inputs outside the observed range are flagged as extrapolation.
