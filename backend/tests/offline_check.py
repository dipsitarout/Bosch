"""Offline-mode check: runs the main flows with no LLM key and no network access.

Usage:  PYTHONUTF8=1 python tests/offline_check.py
Before importing the app, it removes any LLM credentials, forces Hugging Face offline and points every proxy at a
closed local port (127.0.0.1:9), so any outbound HTTP attempt fails instead of silently succeeding.
It also replaces socket.create_connection with a guard that refuses non-local hosts, and it counts the attempts.
Exit code 0 only if every flow succeeds without an external connection.
"""
from __future__ import annotations

import os
import socket
import sys
import time

# empty (not removed), so the app's .env loader cannot fill them back in
for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
    os.environ[k] = ""
os.environ.update({"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HTTP_PROXY": "http://127.0.0.1:9",
                   "HTTPS_PROXY": "http://127.0.0.1:9", "NO_PROXY": "testserver"})

BLOCKED: list[str] = []
_orig = socket.create_connection


def _guard(addr, *a, **kw):
    host = str(addr[0])
    if host not in ("127.0.0.1", "localhost", "::1", "testserver"):
        BLOCKED.append(host)
        raise OSError(f"offline check: outbound connection to {host} blocked")
    return _orig(addr, *a, **kw)


socket.create_connection = _guard

from fastapi.testclient import TestClient  # noqa: E402

from logpulse.api import app  # noqa: E402

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""), flush=True)


def poll(c: TestClient, url: str, timeout: float = 600) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        j = c.get(url).json()
        if j.get("status") not in ("running", "queued", "pending"):
            return j
        time.sleep(2)
    return {"status": "timeout"}


with TestClient(app) as c:
    s = c.get("/api/system/status").json()
    llm = s.get("llm") or s.get("llm_available")
    check("system status reports no LLM", "False" in str(llm) or "unavailable" in str(llm).lower() or "off" in str(llm).lower(), str(llm)[:120])

    r = c.post("/api/advisor/chat", json={"message": "Why was this classified as anomalous?", "incident_id": "INC-0485", "use_llm": True})
    j = r.json()
    check("advisor answers deterministically (use_llm requested, none available)",
          r.status_code == 200 and "deterministic" in str(j.get("mode", "")).lower() and len(j.get("citations") or []) > 0,
          f"mode={j.get('mode')}, citations={len(j.get('citations') or [])}")

    r = c.post("/api/predictions/run", json={"time": "2005-12-04T18:16:00Z", "horizon": 15})
    check("prediction runs", r.status_code == 200, str(r.json().get("probability", r.json().get("status")))[:60])

    demo = c.get("/api/demo/incidents").json()
    items = demo.get("items") or demo.get("incidents") or []
    other = next((i["id"] for i in items if i["id"] != "INC-0485"), "INC-0485")
    r = c.post("/api/e2e/run", json={"incident_id": other, "use_llm": True})
    j = poll(c, f"/api/e2e/job?incident_id={other}")
    rep = c.get(f"/api/e2e?incident_id={other}").json().get("report") or {}
    stages = [st["id"] for st in rep.get("stages", [])]
    check(f"end-to-end chain on a second incident ({other})", j.get("status") == "completed" and len(stages) == 7,
          f"status={j.get('status')}, {j.get('seconds')} s, stages={stages}")

    r = c.post("/api/agents/run", json={"incident_id": other})
    wf = r.json().get("workflow_id")
    end = time.time() + 600
    run = {}
    while time.time() < end:
        run = c.get(f"/api/agents/runs/{wf}").json()
        if run.get("status") not in ("running", "pending", "queued", None):
            break
        time.sleep(2)
    check("multi-agent workflow completes", run.get("status") == "completed", f"{wf}: {run.get('status')}")

    for sid, params in [("UC1", {"incident_id": "INC-0485"}), ("UC2", {"seed": 7}), ("UC3", {"incident_id": "INC-0485"}),
                        ("UC4", {"seed": 7}), ("UC5", {"example": "A"})]:
        r = c.post(f"/api/scenarios/{sid}/run", json={"params": params})
        j = r.json()
        res = j.get("result") if isinstance(j.get("result"), dict) else {}
        origin = str(res.get("data_origin", ""))
        want = "SYNTHETIC" if sid in ("UC2", "UC4") else "REAL"
        check(f"scenario {sid}", r.status_code == 200 and origin.startswith(want), f"origin={origin}")

    r = c.post("/api/custom/analyze", files={"file": ("svc.log", b"2024-01-01T10:00:00Z ERROR db timeout\n2024-01-01T10:00:05Z INFO ok\n", "text/plain")})
    check("custom log analysis", r.status_code == 200, r.json().get("data_origin", ""))

check("no outbound network connection attempted", not BLOCKED, ", ".join(sorted(set(BLOCKED))))
failed = [x for x in results if not x[1]]
print(f"\n{len(results) - len(failed)} passed, {len(failed)} failed")
sys.exit(1 if failed else 0)
