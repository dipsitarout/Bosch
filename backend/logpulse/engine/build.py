"""Build all Part 4 core-engine artefacts: features (5 resolutions) → anomaly benchmark → predictive engine."""
from __future__ import annotations

import time

from . import anomaly, correlation, features, predict, risk, templates


def run(store, progress=None) -> dict:
    t = time.time()
    say = progress or (lambda p, m: None)
    say(0.0, "Building multi-resolution features")
    fr = features.build_all(store)
    anomaly._fitted.cache_clear()
    say(0.35, "Benchmarking anomaly detectors")
    ar = anomaly.benchmark(store)
    say(0.65, "Training predictive engine")
    pr = predict.train(store)
    say(0.85, "Building risk model")
    rr = risk.build(store)
    say(0.92, "Building correlation engine")
    cr = correlation.build(store)
    templates._activity.cache_clear()
    say(1.0, "Core engine built")
    return {"seconds": round(time.time() - t, 1), "features": fr["resolutions"], "anomaly_rows": len(ar["rows"]),
            "predict_selected": {h: v["selected_model"] for h, v in pr["horizons"].items()},
            "risk_test": rr["test"], "correlations": cr["counts"]}
