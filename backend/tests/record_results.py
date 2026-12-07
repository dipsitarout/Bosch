"""Run the test suites and checks and RECORD their real outcomes in data/reports/test_results.json.

The Project Status dashboard reads only this file, so it never shows a result that was not executed.

    PYTHONUTF8=1 python tests/record_results.py                 # pytest + offline check
    PYTHONUTF8=1 python tests/record_results.py --ui            # + UI check (needs the server on :8000 and Chrome)
    PYTHONUTF8=1 python tests/record_results.py --full          # + 13-step end-to-end on the complete BGL.log (~13 min, ~8 GiB)
    PYTHONUTF8=1 python tests/record_results.py --only ui       # re-record one source, keep the others
    LOGPULSE_PORT=8088 PYTHONUTF8=1 python tests/record_results.py --only docker   # containers must be up
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
OUT = ROOT / "data" / "reports" / "test_results.json"
RUNS = ROOT / "data" / "reports" / "test_runs"
RAW = ROOT / "data" / "raw" / "BGL.log"
FULL_LINES = 4_747_963


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def env(**kw):
    return dict(os.environ, PYTHONUTF8="1", PYTHONPATH=str(BACKEND), **kw)


def save(rec):
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(rec, indent=1), encoding="utf-8")


def run_pytest() -> dict:
    RUNS.mkdir(parents=True, exist_ok=True)
    xml = RUNS / "pytest.xml"
    t = time.time()
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:warnings", f"--junitxml={xml}"], cwd=BACKEND,
                       env=env(), capture_output=True, text=True, encoding="utf-8", errors="replace")
    (RUNS / "pytest.txt").write_text(p.stdout + p.stderr, encoding="utf-8")
    files: dict[str, dict] = {}
    failures = []
    for tc in ET.parse(xml).getroot().iter("testcase"):
        f = tc.get("classname", "").split(".")
        name = (f[1] if len(f) > 1 else f[0]) + ".py"
        d = files.setdefault(name, {"file": name, "passed": 0, "failed": 0, "errors": 0, "skipped": 0, "seconds": 0.0})
        d["seconds"] += float(tc.get("time", 0))
        if tc.find("failure") is not None:
            d["failed"] += 1; failures.append(f"{name}::{tc.get('name')}")
        elif tc.find("error") is not None:
            d["errors"] += 1; failures.append(f"{name}::{tc.get('name')}")
        elif tc.find("skipped") is not None:
            d["skipped"] += 1
        else:
            d["passed"] += 1
    fl = sorted(files.values(), key=lambda x: x["file"])
    for d in fl:
        d["seconds"] = round(d["seconds"], 1)
    tot = {k: sum(d[k] for d in fl) for k in ("passed", "failed", "errors", "skipped")}
    return {"ran_at": now(), "seconds": round(time.time() - t, 1), "exit_code": p.returncode, **tot, "files": fl,
            "failures": failures, "summary_line": (p.stdout.strip().splitlines() or [""])[-1]}


def run_check(script: str, timeout: int, args: list[str] | None = None, tag: str | None = None) -> dict:
    t = time.time()
    try:
        p = subprocess.run([sys.executable, str(BACKEND / "tests" / script), *(args or [])], cwd=BACKEND, env=env(), capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=timeout)
        out, code = p.stdout + p.stderr, p.returncode
    except subprocess.TimeoutExpired as e:
        out, code = (e.stdout or "") if isinstance(e.stdout, str) else "", -1
    RUNS.mkdir(parents=True, exist_ok=True)
    (RUNS / f"{tag or script.replace('.py', '')}.txt").write_text(out, encoding="utf-8")
    items = [{"name": m.group(2).split(" — ")[0][:160], "ok": m.group(1) == "PASS"} for m in re.finditer(r"^(PASS|FAIL) (.+)$", out, re.M)]
    m = re.search(r"(\d+) passed, (\d+) failed", out)
    passed, failed = (int(m.group(1)), int(m.group(2))) if m else (sum(i["ok"] for i in items), sum(not i["ok"] for i in items))
    return {"ran_at": now(), "seconds": round(time.time() - t, 1), "exit_code": code, "ok": code == 0 and failed == 0 and passed > 0,
            "passed": passed, "failed": failed, "items": items}


def run_full() -> dict:
    import psutil
    d = tempfile.mkdtemp(prefix="logpulse_e2e_full_")
    t = time.time()
    p = subprocess.Popen([sys.executable, str(BACKEND / "tests" / "e2e_driver.py"), str(RAW), str(FULL_LINES)], cwd=BACKEND,
                         env=env(LOGPULSE_DATA_DIR=d, LOGPULSE_LLM="off"), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, encoding="utf-8", errors="replace")
    out: list[str] = []
    th = threading.Thread(target=lambda: out.extend(p.stdout)); th.start()
    peak, pp = 0, psutil.Process(p.pid)
    while p.poll() is None:
        try:
            peak = max(peak, pp.memory_info().rss + sum(c.memory_info().rss for c in pp.children(recursive=True)))
        except psutil.Error:
            pass
        time.sleep(1)
    th.join()
    import shutil
    shutil.rmtree(d, ignore_errors=True)
    js = [l for l in out if l.startswith("{")]
    steps = json.loads(js[-1])["steps"] if js else []
    items = [{"name": f"{s['step']}. {s['name']}" if "name" in s else str(s["step"]), "ok": bool(s["ok"]), "seconds": s.get("seconds"),
              "detail": json.dumps(s.get("detail") or s.get("error"), default=str)[:300]} for s in steps]
    ok = p.returncode == 0 and len(items) == 13 and all(i["ok"] for i in items)
    return {"ran_at": now(), "seconds": round(time.time() - t, 1), "exit_code": p.returncode, "ok": ok,
            "passed": sum(i["ok"] for i in items), "failed": sum(not i["ok"] for i in items), "lines": FULL_LINES,
            "peak_memory_gib": round(peak / 2 ** 30, 2), "items": items,
            "log_tail": "" if js else "".join(out[-30:])[-3000:]}


def run_docker() -> dict:
    """Docker deployment: container health, nginx security headers, then the full UI check through nginx."""
    import urllib.request
    port = os.environ.get("LOGPULSE_PORT", "8080")
    base = f"http://127.0.0.1:{port}"
    health = {}
    for c in ("bosch-backend-1", "bosch-frontend-1"):
        r = subprocess.run(["docker", "inspect", "-f", "{{.State.Health.Status}}", c], capture_output=True, text=True)
        health[c] = r.stdout.strip() or "absent"
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        hdr = {k.lower() for k in op.open(base + "/", timeout=10).headers.keys()}
    except OSError:
        hdr = set()
    need = {"x-frame-options", "x-content-type-options", "referrer-policy", "content-security-policy"}
    r = run_check("ui_check.py", 1800, ["--base", base], "ui_check_docker")
    pre = [{"name": f"{c} healthy", "ok": v == "healthy"} for c, v in health.items()]
    pre.append({"name": "nginx security headers on /", "ok": need <= hdr})
    r["items"] = pre + r["items"]
    r["passed"] += sum(i["ok"] for i in pre); r["failed"] += sum(not i["ok"] for i in pre)
    r["ok"] = r["ok"] and all(i["ok"] for i in pre)
    r["base"] = base
    return r


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ui", action="store_true"); ap.add_argument("--full", action="store_true")
    ap.add_argument("--only", choices=["pytest", "offline", "ui", "e2e_full", "docker"])
    a = ap.parse_args()
    rec = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    rec.setdefault("checks", {})
    import psutil
    rec["machine"] = {"os": platform.platform(), "python": platform.python_version(), "cpus": os.cpu_count(),
                      "memory_gib": round(psutil.virtual_memory().total / 2 ** 30, 1)}
    want = [a.only] if a.only else ["pytest", "offline"] + (["ui"] if a.ui else []) + (["e2e_full"] if a.full else [])
    for w in want:
        print(f"[{now()}] running {w} …", flush=True)
        if w == "pytest":
            rec["pytest"] = run_pytest()
        elif w == "offline":
            rec["checks"]["offline"] = run_check("offline_check.py", 1800)
        elif w == "ui":
            rec["checks"]["ui"] = run_check("ui_check.py", 1800)
        elif w == "docker":
            rec["checks"]["docker"] = run_docker()
        elif w == "e2e_full":
            rec["checks"]["e2e_full"] = run_full()
        rec["updated_at"] = now()
        save(rec)
        r = rec["pytest"] if w == "pytest" else rec["checks"][w]
        print(f"   → {r['passed']} passed, {r['failed']} failed ({r['seconds']} s)", flush=True)
    bad = (rec.get("pytest", {}).get("failed", 0) + rec.get("pytest", {}).get("errors", 0)
           + sum(c.get("failed", 0) for c in rec["checks"].values()))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
