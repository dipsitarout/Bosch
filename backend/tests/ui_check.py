"""Frontend interaction check: drives the real UI in headless Chrome over the DevTools Protocol.

Usage (server must be running on 127.0.0.1:8000):
    PYTHONUTF8=1 python tests/ui_check.py [--chrome PATH] [--base URL]

1. Opens every sidebar page and clicks every tab, recording JavaScript exceptions, console errors and
   rendered error boxes (.err).
2. Performs targeted interactions: log search, pagination, advisor question, what-if, drill-down,
   SHAP, end-to-end stage expansion and replay stepping. Each one checks that the DOM changed as expected.

Read-only except for the what-if call (persisted as a scenario run) and the advisor call (audited).
It does not approve, reject or simulate recommendations, and it does not start a DB sync.
Exit code 0 only if every check passes.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

import websocket  # websocket-client

DEFAULT_CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
PORT = 9333
ROUTES = ["/", "/live", "/logs", "/events", "/anomaly", "/predict", "/correlation", "/rca", "/advisor",
          "/recommendations", "/scenarios", "/evaluation", "/agents", "/settings", "/status"]


class Page:
    def __init__(self, ws_url: str):
        self.ws = websocket.create_connection(ws_url, timeout=120, suppress_origin=True)
        self.n = 0
        self.errors: list[str] = []
        self.send("Runtime.enable")
        self.send("Log.enable")
        self.send("Page.enable")

    def _drain(self, msg: dict) -> None:
        m = msg.get("method")
        if m == "Runtime.exceptionThrown":
            d = msg["params"]["exceptionDetails"]
            self.errors.append("exception: " + (d.get("exception", {}).get("description") or d.get("text", ""))[:300])
        elif m == "Runtime.consoleAPICalled" and msg["params"]["type"] == "error":
            self.errors.append("console.error: " + " ".join(str(a.get("value", a.get("description", ""))) for a in msg["params"]["args"])[:300])
        elif m == "Log.entryAdded" and msg["params"]["entry"]["level"] == "error":
            e = msg["params"]["entry"]
            self.errors.append(f"log: {e.get('text', '')[:200]} {e.get('url', '')}")

    def send(self, method: str, **params):
        self.n += 1
        my = self.n
        self.ws.send(json.dumps({"id": my, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == my:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})
            self._drain(msg)

    def js(self, expr: str):
        r = self.send("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in r:
            raise RuntimeError(f"js error: {r['exceptionDetails'].get('text')} in {expr[:80]}")
        return r["result"].get("value")

    def pump(self, seconds: float) -> None:
        """Process incoming events for a while (collects async errors)."""
        end = time.time() + seconds
        self.ws.settimeout(0.2)
        try:
            while time.time() < end:
                try:
                    self._drain(json.loads(self.ws.recv()))
                except websocket.WebSocketTimeoutException:
                    pass
        finally:
            self.ws.settimeout(120)

    def wait(self, expr: str, timeout: float = 90) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if self.js(expr):
                return True
            self.pump(0.5)
        return False

    def goto(self, url: str) -> None:
        self.send("Page.navigate", url=url)
        self.wait("document.readyState === 'complete'", 30)
        self.settle()

    def settle(self, timeout: float = 120) -> bool:
        """Wait until no 'Computing…' placeholders remain."""
        self.pump(0.8)
        return self.wait("!document.body.innerText.includes('Computing…') && !document.body.innerText.includes('Loading…')", timeout)


SET_INPUT = """(sel, val) => { const el = document.querySelector(sel);
  const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, val);
  el.dispatchEvent(new Event('input', {bubbles: true})); return true; }"""
CLICK_TEXT = """(txt) => { const b = [...document.querySelectorAll('button')].find(x => x.innerText.trim().startsWith(txt) && !x.disabled);
  if (!b) return false; b.click(); return true; }"""
ERR_BOXES = "[...document.querySelectorAll('.err')].map(e => e.innerText.trim()).filter(Boolean)"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--chrome", default=DEFAULT_CHROME)
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    a = ap.parse_args()

    prof = tempfile.mkdtemp(prefix="lp_ui_")
    proc = subprocess.Popen([a.chrome, "--headless=new", "--disable-gpu", f"--remote-debugging-port={PORT}",
                             f"--user-data-dir={prof}", "--window-size=1440,1000", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    results: list[tuple[str, bool, str]] = []
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never route localhost via a proxy
        tabs = None
        for _ in range(120):
            try:
                tabs = json.load(opener.open(f"http://127.0.0.1:{PORT}/json", timeout=2))
                break
            except OSError:
                time.sleep(0.5)
        if tabs is None:
            raise SystemExit("Chrome did not open the DevTools port within 60 s")
        tgt = next(t for t in tabs if t["type"] == "page")
        p = Page(tgt["webSocketDebuggerUrl"])

        def check(name: str, ok: bool, detail: str = "") -> None:
            results.append((name, bool(ok), detail))
            print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""), flush=True)

        # 1. every page, every tab
        for r in ROUTES:
            p.errors.clear()
            p.goto(a.base + r)
            tabs_ = p.js("[...document.querySelectorAll('[role=tab]')].map(b => b.innerText)") or [""]
            for i, label in enumerate(tabs_):
                if label:
                    p.js(f"document.querySelectorAll('[role=tab]')[{i}].click()")
                settled = p.settle()
                errs = p.js(ERR_BOXES) or []
                body = p.js("document.querySelector('main') ? document.querySelector('main').innerText.length : document.body.innerText.length")
                name = f"render {r}" + (f" › {label}" if label else "")
                problems = errs + p.errors
                check(name, settled and not problems and body > 200,
                      "; ".join(problems)[:300] if problems else ("still computing" if not settled else f"{body} chars"))
                p.errors.clear()

        # 2. targeted interactions
        # Log search + pagination
        p.goto(a.base + "/logs")
        p.js(f"({SET_INPUT})('input[placeholder^=\"e.g. lustre\"]', 'ciod')")
        p.js(f"({CLICK_TEXT})('Apply')")
        # the log table refetches without a "Computing…" placeholder, so wait for the rows themselves
        p.wait("(() => { const r = [...document.querySelectorAll('table tbody tr')].slice(0, 20);"
               " return r.length > 0 && r.every(x => x.innerText.toLowerCase().includes('ciod')); })()", 60)
        rows = p.js("[...document.querySelectorAll('table tbody tr')].slice(0, 20).map(r => r.innerText.toLowerCase())") or []
        check("logs: search 'ciod' filters rows", len(rows) > 0 and all("ciod" in x for x in rows), f"{len(rows)} rows checked")
        before = p.js("document.querySelector('table tbody tr') && document.querySelector('table tbody tr').innerText")
        p.js(f"({CLICK_TEXT})('Next')")
        p.wait(f"(() => {{ const r = document.querySelector('table tbody tr'); return r && r.innerText !== {json.dumps(before or '')}; }})()", 60)
        after = p.js("document.querySelector('table tbody tr') && document.querySelector('table tbody tr').innerText")
        check("logs: Next page changes rows", before and after and before != after)

        # Advisor question
        p.goto(a.base + "/advisor")
        n0 = p.js("document.querySelectorAll('.bubble').length")
        p.js(f"({SET_INPUT})('form.composer input', 'What is the probability of alert activity in the next 15 minutes?')")
        p.js("document.querySelector('form.composer').requestSubmit()")
        ok = p.wait(f"document.querySelectorAll('.bubble').length >= {n0 + 2} && !document.body.innerText.includes('Answering…')", 120)
        last = p.js("[...document.querySelectorAll('.bubble')].pop().innerText") or ""
        check("advisor: question answered", ok and len(last) > 40 and not p.js(ERR_BOXES), last[:120].replace("\n", " "))

        # What-if
        p.goto(a.base + "/scenarios?tab=whatif")
        p.wait("[...document.querySelectorAll('button')].some(b => b.innerText.trim().startsWith('Simulate') && !b.disabled)", 60)
        p.js(f"({CLICK_TEXT})('Simulate')")
        ok = p.wait("document.body.innerText.includes('SIMULATED')", 120)
        check("what-if: Simulate returns a SIMULATED result", ok and not p.js(ERR_BOXES))

        # Drill-down
        p.goto(a.base + "/predict?tab=drill")
        t0 = p.js("document.querySelector('main').innerText.length")
        p.wait("[...document.querySelectorAll('button')].some(b => b.innerText.trim().startsWith('Drill down') && !b.disabled)", 60)
        p.js(f"({CLICK_TEXT})('Drill down')")
        p.settle()
        ok = p.wait(f"document.querySelector('main').innerText.length > {t0} + 200", 90)
        check("drill-down: result rendered", ok and not p.js(ERR_BOXES))

        # SHAP
        p.goto(a.base + "/evaluation?tab=shap")
        p.js(f"({CLICK_TEXT})('Highest-probability')")
        p.settle()
        ok = p.wait("/SHAP/i.test(document.querySelector('main').innerText) && /base/i.test(document.querySelector('main').innerText)", 90)
        check("SHAP: explanation rendered", ok and not p.js(ERR_BOXES))

        # End-to-end stage expansion
        p.goto(a.base + "/?tab=e2e")
        t0 = p.js("document.querySelector('main').innerText.length")
        p.js("document.querySelectorAll('.chain-st')[1].click()")
        p.pump(1.5)
        t1 = p.js("document.querySelector('main').innerText.length")
        check("e2e: clicking a stage opens its detail", t1 > t0 + 100, f"{t0} → {t1} chars")

        # Replay stepping
        p.goto(a.base + "/scenarios?tab=replay")
        if p.js(f"({CLICK_TEXT})('Prepare replay')"):
            p.wait("document.body.innerText.includes('Play')", 240)
        f0 = p.js("document.querySelector('main').innerText")
        p.js(f"({CLICK_TEXT})('▶')")
        p.pump(1.0)
        f1 = p.js("document.querySelector('main').innerText")
        check("replay: step forward changes frame", f0 != f1)

        # Correlation graph: nodes must be spread over the canvas (a layout bug once drew all of them in one corner)
        p.goto(a.base + "/correlation")
        p.wait("document.querySelectorAll('.graph-wrap svg circle').length > 20", 90)
        box = p.js("(() => { const c = [...document.querySelectorAll('.graph-wrap svg circle')].map(e => [+e.getAttribute('cx'), +e.getAttribute('cy')]);"
                   " if (!c.length) return null; const xs = c.map(v => v[0]), ys = c.map(v => v[1]);"
                   " return [c.length, Math.max(...xs) - Math.min(...xs), Math.max(...ys) - Math.min(...ys)]; })()")
        check("correlation graph: nodes spread over the canvas", bool(box) and box[1] > 450 and box[2] > 280,
              f"{box[0]} circles, spread {box[1]:.0f}×{box[2]:.0f} of 900×560" if box else "no circles")

        # LLM narrative card: either usable (key configured) or visibly disabled with the reason -- never a silent dead button
        p.goto(a.base + "/rca")
        p.wait("!!document.querySelector('.card.llm')", 120)
        llm_state = p.js("(() => { const c = document.querySelector('.card.llm'); if (!c) return null; const b = c.querySelector('button');"
                         " return {disabled: b.disabled, off: c.innerText.includes('LLM is off'), text: b.innerText}; })()")
        check("RCA: LLM explanation card usable or disabled with a reason",
              bool(llm_state) and (llm_state["disabled"] == llm_state["off"]), str(llm_state))

        # Status page: clicking a check card opens its item list; clicking again closes it
        p.goto(a.base + "/status")
        p.wait("document.querySelectorAll('button.st-check').length === 5", 60)
        p.js("document.querySelector('button.st-check').click()")
        p.pump(0.8)
        n_items = p.js("document.querySelectorAll('.st-drawer .st-items li').length") or 0
        p.js("document.querySelector('button.st-check').click()")
        p.pump(0.5)
        closed = p.js("!document.querySelector('.st-drawer')")
        check("status: check card opens and closes its details", n_items > 0 and closed, f"{n_items} items")

        # Model Evaluation -> Early-warning study tab: the RE-RUN STUDY button recomputes the study
        g0 = json.load(opener.open(a.base + "/api/early-warning/study", timeout=30)).get("generated_at")
        p.goto(a.base + "/evaluation?tab=early")
        p.wait("[...document.querySelectorAll('button')].some(b => b.innerText === 'Re-run study')", 60)
        clicked = p.js(f"({CLICK_TEXT})('Re-run study')")
        p.wait("[...document.querySelectorAll('button')].some(b => b.innerText.startsWith('Re-running'))", 10)
        p.wait("![...document.querySelectorAll('button')].some(b => b.innerText.startsWith('Re-running'))", 600)
        g1 = json.load(opener.open(a.base + "/api/early-warning/study", timeout=30)).get("generated_at")
        check("evaluation: Re-run study recomputes the study", bool(clicked) and g1 != g0 and not p.js("document.querySelector('.st-fail')"),
              f"{g0} → {g1}")

        check("no JS exceptions during interactions", not p.errors, "; ".join(p.errors)[:300])
    finally:
        proc.terminate()
    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
