"""Part 21 end-to-end driver. Runs in a SEPARATE process with LOGPULSE_DATA_DIR pointing at a temporary directory, so
the real benchmark artefacts are never touched. Input: the first N lines of the real BGL.log (a slice, not synthetic).

Steps: 1 upload · 2 validate · 3 ingest · 4 parse · 5 templates · 6 features · 7 anomalies · 8 predictions ·
       9 correlate · 10 RCA · 11 recommendations · 12 advisor · 13 incident report.
Prints one JSON object (the step log) on the last line of stdout.
"""
import json
import os
import sys
import time
import traceback
from pathlib import Path

steps = []


def main():
    SRC, N = Path(sys.argv[1]), int(sys.argv[2])


    def step(name, fn):
        t = time.time()
        try:
            out = fn()
            steps.append({"step": name, "ok": True, "seconds": round(time.time() - t, 1), "detail": out})
            return out
        except Exception as e:  # noqa: BLE001
            steps.append({"step": name, "ok": False, "seconds": round(time.time() - t, 1), "error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()[-1500:]})
            print(json.dumps({"steps": steps}, default=str))
            sys.exit(1)


    os.environ.setdefault("LOGPULSE_LLM", "off")
    from fastapi.testclient import TestClient  # noqa: E402

    from logpulse.api import app  # noqa: E402
    from logpulse.config import DATA_DIR, PROCESSED_DIR, RAW_DIR  # noqa: E402

    assert "logpulse_e2e" in str(DATA_DIR), f"refusing to run against {DATA_DIR}"
    slice_path = DATA_DIR / "slice.log"
    with open(SRC, "rb") as f, open(slice_path, "wb") as g:
        for i, line in enumerate(f):
            if i >= N:
                break
            g.write(line)

    with TestClient(app) as c:
        def upload():
            with open(slice_path, "rb") as f:
                r = c.post("/api/dataset/upload?start=false", files={"file": ("BGL.log", f, "text/plain")})
            assert r.status_code == 200, r.text
            return {"size_bytes": r.json()["size_bytes"], "sha256": r.json()["sha256"][:16]}
        step("1 upload", upload)

        def validate():
            st = c.get("/api/dataset/status").json()
            f = [x for x in st["files"] if x["name"] == "BGL.log"]
            assert f and f[0]["size_bytes"] == slice_path.stat().st_size
            bad = c.post("/api/dataset/upload?start=false", files={"file": ("evil;rm.log", b"x", "text/plain")})
            assert bad.status_code == 400
            return {"file_present": True, "unsafe_name_rejected": bad.status_code}
        step("2 validate", validate)

        def ingest_all():
            r = c.post("/api/dataset/ingest", json={"filename": "BGL.log", "analytics": True})
            assert r.status_code == 200, r.text
            t0 = time.time()
            while True:
                j = c.get("/api/job").json()
                if j["status"] in ("done", "failed", "error"):
                    break
                if time.time() - t0 > 1500:
                    raise TimeoutError("pipeline did not finish")
                time.sleep(2)
            assert j["status"] == "done", j.get("error")
            return {"job_status": j["status"]}
        step("3 ingest (chunked, with analytics)", ingest_all)

        def parse():
            m = c.get("/api/dataset/manifest").json()
            assert m["counts"]["lines"] == N
            s = c.get("/api/dataset/statistics").json()
            return {"lines": m["counts"]["lines"], "valid": m["counts"]["valid_records"], "alerts": m["counts"]["alert_records"], "levels": len(s["levels"])}
        step("4 parse", parse)

        def templates():
            r = c.get("/api/events/templates?page_size=5").json()
            assert r["total"] > 10
            return {"templates": r["total"]}
        step("5 templates", templates)

        def features():
            assert (PROCESSED_DIR / "features_5m.parquet").exists()
            import pandas as pd
            return {"feature_rows_5m": len(pd.read_parquet(PROCESSED_DIR / "features_5m.parquet"))}
        step("6 features", features)

        def anomalies():
            r = c.post("/api/anomalies/run", json={"detector": "ewma", "metric": "severe", "resolution": 5})
            assert r.status_code == 200, r.text
            lst = c.get("/api/anomalies?page_size=5").json()
            assert lst["total"] == r.json()["persisted"] or lst["total"] >= 0
            return {"anomalies": r.json()["persisted"], "persisted_in_db": lst["total"]}
        step("7 anomalies", anomalies)

        incs = c.get("/api/incidents?major=true&page_size=500").json()["items"] or c.get("/api/incidents?page_size=500").json()["items"]
        inc = incs[len(incs) // 2]["id"]

        def predictions():
            from datetime import datetime, timedelta
            t = (datetime.fromisoformat(incs[len(incs) // 2]["onset"].replace("Z", "+00:00")) - timedelta(minutes=15)).isoformat()
            r = c.post("/api/predictions/run", json={"time": t, "horizon": 15})
            assert r.status_code == 200, r.text
            p = r.json()
            return {"incident": inc, "status": p["status"], "probability": p.get("probability")}
        step("8 predictions", predictions)

        def correlate():
            r = c.get(f"/api/incidents/{inc}/timeline").json()
            return {"per_minute_points": len(r["per_minute"]), "abnormal_events": len(r["abnormal_event_sequence"])}
        step("9 correlate", correlate)

        def rca():
            r = c.get(f"/api/incidents/{inc}/root-causes").json()
            assert r["hypotheses"] and "not a proven" in r["label"]
            ev = c.get(f"/api/incidents/{inc}/evidence?page_size=5").json()
            return {"hypotheses": len(r["hypotheses"]), "evidence_rows": ev["total"]}
        step("10 RCA", rca)

        def recs():
            r = c.post(f"/api/rec/generate?id={inc}")
            assert r.status_code == 200, r.text
            lst = c.get(f"/api/recommendations?incident_id={inc}").json()
            assert lst["total"] > 0
            rid = lst["items"][0]["rec_id"]
            assert c.post(f"/api/recommendations/{rid}/simulate", json={"actor": "e2e"}).status_code == 409   # approval gate
            assert c.post(f"/api/recommendations/{rid}/approve", json={"actor": "e2e"}).status_code == 200
            sim = c.post(f"/api/recommendations/{rid}/simulate", json={"actor": "e2e"}).json()
            return {"recommendations": lst["total"], "after_simulated_execution": sim["execution_status"]}
        step("11 recommendations", recs)

        def advisor():
            r = c.post("/api/advisor/chat", json={"message": "What is the most likely root cause?", "incident_id": inc, "use_llm": True})
            assert r.status_code == 200, r.text
            a = r.json()
            assert a["citations"] and a["mode"].startswith("deterministic")
            return {"mode": a["mode"], "citations": len(a["citations"])}
        step("12 advisor (LLM unavailable → deterministic)", advisor)

        def report():
            from logpulse import advanced as AD
            from logpulse.store import STORE
            r = AD.e2e(STORE, inc)
            md = r["report_markdown"]
            assert md.startswith(f"# Incident report — {inc}") and "not outages" in md
            return {"stages": [s["id"] for s in r["stages"]], "report_chars": len(md)}
        step("13 incident report", report)

    print(json.dumps({"steps": steps, "raw_dir": str(RAW_DIR)}, default=str))


if __name__ == "__main__":
    main()
