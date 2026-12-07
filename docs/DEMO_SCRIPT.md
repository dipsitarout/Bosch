# Demo script (about 5 minutes)

**Preparation:** the server is running (`uvicorn logpulse.api:app`, or `docker compose up`), BGL.log is ingested, and
`POST /api/e2e/run {"incident_id":"INC-0485"}` has been run once so the chain result is cached.
All data on screen is the real BGL.log unless a banner says SYNTHETIC, SIMULATED or CUSTOM INPUT.

| Time | Screen | What to show and say |
|---|---|---|
| 0:00 | **Overview** | 4,747,963 BGL records (Loghub), 348,460 alert records, 403 event types, 532 alert episodes. "BGL records alerts, not outages; we predict and explain alert activity." |
| 0:30 | **Overview → End-to-end** (INC-0485) | Walk the seven stages: events (lift vs 24 h) → anomaly (detectors, ranked) → correlation → prediction (P at −60/−30/−15 min) → root-cause **hypotheses** with cited line numbers → recommendations (Suggested, need approval) → advisor answers with citations. Point out the honest parts: pre-onset P(15 min) was only 6.7 %, there was a logging gap from 17:16 to 18:16, and the warning-horizon KPI shows *none*, because risk was not HIGH right before onset. |
| 1:30 | **Predictive → Drill-down** | Click a high-risk time: the prediction leads to its feature contributions, then to the anomalies in the prior hour, then to the templates ranked by lift, then to the original log lines. |
| 2:00 | **Scenario Lab → Replay** | Replay INC-0485 frame by frame. Risk rises, the agent workflow triggers at HIGH or at onset, and the frames are deterministic (cached). |
| 2:30 | **Scenario Lab → What-if** | Multiply the last hour's alerts ×3 and add a burst: the same model re-scores it. The result is labelled SIMULATED and extrapolation is flagged. |
| 3:00 | **Scenario Lab → Custom upload** | Upload a small messy service log (ISO/syslog/epoch timestamps). Stress-test it: a binary file is rejected with 400, and an oversized one with 413. The result is labelled CUSTOM INPUT and kept apart from BGL results. |
| 3:30 | **Model Evaluation** | Test PR-AUC 0.088 against a 0.024 base rate; 2 of 53 fresh episodes warned. "A fast nowcast and evidence tool, not a reliable early-warning system on BGL." Open SHAP: base plus ΣSHAP equals the model output. Show alert fatigue: false-positive hours −39 %, and recall falls too. |
| 4:15 | **Settings → Database, API & security** | The 19 tables with row counts, the audit log (the approval just made appears here), the route list, and `/docs`. |
| 4:40 | Terminal | `pytest -q` result (see [TESTING.md](TESTING.md)); `docker compose config` validates. Be clear that the images were **not built** on this machine because Docker Desktop would not start. |

**Fallback:** if the LLM key is not set, the advisor runs in grounded deterministic mode (this is the default, so nothing changes).
A full e2e run takes about 46 s, so use the cached result during the demo.
