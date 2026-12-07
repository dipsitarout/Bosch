"""Agent 6 — Supervisor / Orchestrator (LangGraph).

Graph:  START → supervisor_plan → log_intelligence → supervisor_gate
                  ├─(dataset invalid / agent failed)→ supervisor_finalize → END
                  └─→ anomaly_detection ┐
                      correlation_rca   ├─(parallel, joined)→ advisor → supervisor_finalize → END
                      predictive_failure┘

Responsibilities implemented here:
  coordinate agents (LangGraph StateGraph) · manage the shared incident state (Pydantic IncidentState) ·
  validate every agent output against its Pydantic schema · track execution (TraceEvents with start/end/status/output/errors) ·
  safe retries (only TRANSIENT errors, max 3 attempts, all tasks are read-only or idempotent) · agent error handling
  (a failed analysis agent does not stop the others; the advisor states what is missing; an invalid dataset aborts) ·
  consolidate findings into a FinalResult · persistence (data/workflow/runs/<id>.json + .events.jsonl) ·
  structured JSON logging (data/logs/agents.jsonl) · live Server-Sent Events.

All numbers come from deterministic backend functions. No LLM is called anywhere in the workflow.
"""
from __future__ import annotations

import json
import logging
import operator
import threading
import time
import traceback
import uuid
from datetime import datetime, timezone
from typing import Annotated, Optional, TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError

from ..config import DATA_DIR
from ..store import STORE, iso
from .agents import AGENTS, Ctx
from .schemas import OUTPUT_SCHEMAS, AgentRun, FinalResult, IncidentState, TaskRun, TraceEvent

RUN_DIR = DATA_DIR / "workflow" / "runs"
LOG_PATH = DATA_DIR / "logs" / "agents.jsonl"
MAX_ATTEMPTS = 3
ANALYSIS_AGENTS = ("anomaly_detection", "correlation_rca", "predictive_failure")
NAMES = {"supervisor": "Supervisor / Orchestrator", **{k: a.name for k, a in AGENTS.items()}}


class TransientError(OSError):
    """Errors worth retrying (I/O, locks, timeouts)."""


class InjectedFault(Exception):
    pass


TRANSIENT = (OSError, TimeoutError, ConnectionError)


# ---------------------------------------------------------------- structured logging
class _JsonFormatter(logging.Formatter):
    def format(self, r):
        d = {"at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "level": r.levelname, "logger": r.name, "msg": r.getMessage()}
        d.update(getattr(r, "extra_fields", {}))
        return json.dumps(d, default=str)


log = logging.getLogger("logpulse.agents")
if not log.handlers:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    _h = logging.FileHandler(LOG_PATH, encoding="utf-8")
    _h.setFormatter(_JsonFormatter())
    log.addHandler(_h)
    log.setLevel(logging.INFO)
    log.propagate = False


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


# ---------------------------------------------------------------- run recorder (shared state + trace + SSE bus)
class Recorder:
    def __init__(self, state: IncidentState):
        self.state = state
        self.events: list[dict] = []
        self.cond = threading.Condition()
        self.done = False
        RUN_DIR.mkdir(parents=True, exist_ok=True)
        self.ev_path = RUN_DIR / f"{state.workflow_id}.events.jsonl"

    def emit(self, agent: str, event: str, **kw) -> dict:
        with self.cond:
            ev = TraceEvent(seq=len(self.events) + 1, at=_now(), workflow_id=self.state.workflow_id, agent=agent, event=event, **kw).model_dump(exclude_none=True)
            self.events.append(ev)
            with open(self.ev_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(ev, default=str) + "\n")
            log.info(f"{agent}:{event}", extra={"extra_fields": ev})
            self.cond.notify_all()
            return ev

    def persist(self):
        with self.cond:
            p = RUN_DIR / f"{self.state.workflow_id}.json"
            tmp = p.with_suffix(".tmp")
            tmp.write_text(self.state.model_dump_json(indent=1), encoding="utf-8")
            tmp.replace(p)

    def finish(self):
        with self.cond:
            self.done = True
            self.cond.notify_all()


_RUNS: dict[str, Recorder] = {}
_LOCK = threading.Lock()


# ---------------------------------------------------------------- LangGraph state
def _merge(a: dict, b: dict) -> dict:
    return {**(a or {}), **(b or {})}


class GState(TypedDict):
    workflow_id: str
    outputs: Annotated[dict, _merge]
    errors: Annotated[list, operator.add]
    abort: bool


def _run_agent(key: str, gs: GState) -> dict:
    rec = _RUNS[gs["workflow_id"]]
    st = rec.state
    agent = AGENTS[key]
    ar = st.agents[key]
    upstream = {k: v for k, v in (gs.get("outputs") or {}).items() if v is not None}
    missing = [d for d in agent.depends_on if d not in upstream and d == "log_intelligence"]
    if missing:
        ar.status = "skipped"
        rec.emit(key, "agent_skipped", status="skipped", message=f"required input missing: {missing}")
        return {"outputs": {key: None}}
    ar.status, ar.started_at = "running", _now()
    rec.emit(key, "agent_started", status="running", message=f"{agent.name}: {len(agent.tasks)} tasks")
    ctx = Ctx(STORE, st.incident_id, st.analysis_time_us, upstream)
    fault = st.fault_injection or {}
    for (tname, fn, meth), tr in zip(agent.tasks, ar.tasks):
        ar.current_task = tname
        tr.status, tr.started_at = "running", _now()
        rec.emit(key, "task_started", task=tname, status="running", message=f"calls {fn}")
        while True:
            tr.attempts += 1
            t0 = time.perf_counter()
            try:
                if fault.get("agent") == key and fault.get("task", tname) == tname and fault.setdefault("_fired", 0) < fault.get("times", 1):
                    fault["_fired"] += 1
                    if fault.get("kind") == "transient":
                        raise TransientError(f"INJECTED transient fault (demo) in '{tname}'")
                    raise InjectedFault(f"INJECTED fatal fault (demo) in '{tname}'")
                summary = getattr(agent, meth)(ctx)
                tr.duration_ms = round((time.perf_counter() - t0) * 1000, 1)
                tr.status, tr.completed_at, tr.output_summary = "completed", _now(), summary
                rec.emit(key, "task_completed", task=tname, status="completed", attempt=tr.attempts, duration_ms=tr.duration_ms, output=summary)
                break
            except TRANSIENT as e:
                if tr.attempts < MAX_ATTEMPTS:
                    tr.status = "retrying"
                    rec.emit(key, "task_retry", task=tname, status="retrying", attempt=tr.attempts, error=f"{type(e).__name__}: {e}",
                             message=f"transient error — safe retry {tr.attempts + 1}/{MAX_ATTEMPTS} (task is read-only / idempotent)")
                    time.sleep(0.2 * tr.attempts)
                    continue
                return _fail(rec, key, ar, tr, e, gs)
            except Exception as e:                       # deterministic errors are not retried
                return _fail(rec, key, ar, tr, e, gs)
    out = ctx.out
    try:
        OUTPUT_SCHEMAS[key].model_validate(out)
    except ValidationError as e:
        rec.emit(key, "validation_failed", status="failed", error=str(e)[:800])
        ar.status, ar.completed_at, ar.current_task = "failed", _now(), None
        ar.errors.append(f"output failed schema validation: {str(e)[:300]}")
        st.errors.append(f"{key}: output failed validation")
        rec.persist()
        return {"outputs": {key: None}, "errors": [f"{key}: validation failed"]}
    rec.emit("supervisor", "validation_passed", task=f"validate {key}", status="completed", message=f"{OUTPUT_SCHEMAS[key].__name__} schema OK")
    ar.status, ar.completed_at, ar.current_task = "completed", _now(), None
    ar.output_summary = agent.summary(out)
    st.outputs[key] = out
    rec.emit(key, "agent_completed", status="completed", output=ar.output_summary)
    rec.persist()
    return {"outputs": {key: out}}


def _fail(rec, key, ar, tr, e, gs):
    msg = f"{type(e).__name__}: {e}"
    tr.status, tr.completed_at, tr.error = "failed", _now(), msg
    ar.status, ar.completed_at = "failed", _now()
    ar.errors.append(f"{tr.name}: {msg}")
    rec.state.errors.append(f"{key} / {tr.name}: {msg}")
    rec.emit(key, "task_failed", task=tr.name, status="failed", attempt=tr.attempts, error=msg)
    rec.emit(key, "agent_failed", status="failed", error=msg)
    log.error(f"{key} failed", extra={"extra_fields": {"workflow_id": rec.state.workflow_id, "agent": key, "trace": traceback.format_exc()[-2000:]}})
    rec.persist()
    return {"outputs": {key: None}, "errors": [f"{key}: {msg}"]}


def _plan(gs: GState) -> dict:
    rec = _RUNS[gs["workflow_id"]]
    st = rec.state
    st.status = "running"
    st.agents["supervisor"].status, st.agents["supervisor"].started_at = "running", _now()
    st.agents["supervisor"].current_task = "Coordinate the agents"
    rec.emit("supervisor", "decision", task="Plan workflow", status="running",
             message="Plan: Log Intelligence → (Anomaly ∥ Correlation/RCA ∥ Predictive) → Advisor → consolidate")
    rec.persist()
    return {}


def _gate(gs: GState) -> dict:
    rec = _RUNS[gs["workflow_id"]]
    L = (gs.get("outputs") or {}).get("log_intelligence")
    abort = not L or not L.get("dataset_valid")
    rec.emit("supervisor", "decision", task="Validate dataset gate", status="completed",
             message="ABORT: dataset not valid or Log Intelligence failed — downstream analysis would be untrustworthy" if abort
             else "Dataset verified → fan out to Anomaly, Correlation/RCA and Predictive agents in parallel")
    return {"abort": abort}


def _route(gs: GState):
    return "supervisor_finalize" if gs.get("abort") else list(ANALYSIS_AGENTS)


def _finalize(gs: GState) -> dict:
    rec = _RUNS[gs["workflow_id"]]
    st = rec.state
    st.agents["supervisor"].current_task = "Consolidate findings"
    O = {k: v for k, v in (gs.get("outputs") or {}).items() if v}
    for k, a in st.agents.items():
        if k != "supervisor" and a.status == "pending":
            a.status = "skipped"
            rec.emit(k, "agent_skipped", status="skipped", message="not run (workflow aborted by supervisor)")
    inc = STORE.incidents.loc[st.incident_id]
    findings = []
    L, A, R, P, V = (O.get(k) for k in ("log_intelligence", "anomaly_detection", "correlation_rca", "predictive_failure", "advisor"))
    if L:
        findings.append({"agent": "log_intelligence", "finding": f"Dataset {'verified' if L['dataset_valid'] else 'NOT verified'}; {L['records_in_window']:,} records in window; "
                         f"re-parse agreement {L['reparse_agreement']:.2%}", "evidence": [{"type": "sha256", "id": L["validation"]["sha256"]}]})
    if A:
        findings.append({"agent": "anomaly_detection", "finding": f"{len(A['detections'])} anomalies, {len(A['bursts'])} bursts, {len(A['new_patterns'])} new patterns",
                         "evidence": [{"type": "anomaly", "id": d["anomaly_id"]} for d in A["detections"][:5]] + [{"type": "record", "line_no": r["line_no"]} for r in A["evidence"][:3]]})
    top = None
    if R and R["ranked_hypotheses"]:
        top = R["ranked_hypotheses"][0]
        e = R["evidence"]["earliest_abnormal_event"]
        findings.append({"agent": "correlation_rca", "finding": f"Top HYPOTHESIS {top['id']}: {top['hypothesis']} (score {top['ranking_score']}, not proven)",
                         "evidence": [{"type": "record", "line_no": r["line_no"]} for r in R["evidence"]["records_by_hypothesis"][top["id"]]["supporting"][:3]]})
        if e:
            findings.append({"agent": "correlation_rca", "finding": f"Earliest abnormal event {e['event_id']} at {e['first']} ({e['min_from_onset']} min from onset)",
                             "evidence": [{"type": "record", "line_no": e["first_line"]}]})
    pred = None
    if P:
        f60 = next((f for f in P["forecasts"] if f["horizon_min"] == 60), None)
        pred = {"issue_time": P["issue_time"], "p_60m": f60 and f60.get("probability"), "confidence": f60 and f60.get("confidence"),
                "risk_now": (P["risk_progression"]["now"] or {}).get("band")}
        p_txt = "unavailable" if pred["p_60m"] is None else f"{pred['p_60m']:.1%}"
        findings.append({"agent": "predictive_failure", "finding": f"P(alert in 60 min) at {P['issue_time']} = {p_txt}; risk band {pred['risk_now']}",
                         "evidence": [{"type": "prediction", "id": f["prediction_id"]} for f in P["forecasts"]]})
    recs = (V or {}).get("recommendations", [])[:3]
    failed = [k for k, a in st.agents.items() if a.status == "failed"]
    skipped = [k for k, a in st.agents.items() if a.status == "skipped"]
    st.status = "failed" if not L or not L.get("dataset_valid") else ("completed_with_errors" if failed else "completed")
    st.final = FinalResult(
        headline=(f"{st.incident_id} · {'MAJOR' if inc.major else 'minor'} {inc.category} incident · "
                  + (f"top hypothesis {top['id']} (unverified) · " if top else "")
                  + (f"P(60 min) {pred['p_60m']:.1%} · " if pred and pred["p_60m"] is not None else "")
                  + f"{len((V or {}).get('recommendations', []))} recommendations"),
        incident={"id": st.incident_id, "onset": iso(int(inc.start_us)), "end": iso(int(inc.end_us)), "major": bool(inc.major), "category": inc.category},
        status_by_agent={k: a.status for k, a in st.agents.items() if k != "supervisor"},
        key_findings=findings, top_hypothesis=top and {k: top[k] for k in ("id", "hypothesis", "label", "ranking_score", "confidence")},
        prediction=pred, top_recommendations=recs, errors=list(st.errors),
        caveats=["Root causes are hypotheses ranked by evidence; BGL has no ground-truth causes.",
                 "Prediction skill on BGL is weak (no Brier skill beyond 5 min); risk behaves as a nowcast.",
                 "Recommendations require approval; execution is SIMULATED."]
                + ([f"Failed agents: {', '.join(failed)} — their findings are absent."] if failed else [])
                + ([f"Skipped agents: {', '.join(skipped)}."] if skipped else []))
    sup = st.agents["supervisor"]
    sup.status, sup.completed_at, sup.current_task = "completed", _now(), None
    sup.output_summary = st.final.headline
    st.completed_at = _now()
    rec.emit("supervisor", "workflow_completed", status="completed" if st.status != "failed" else "failed", output=st.final.headline,
             message=f"workflow {st.status}")
    rec.persist()
    return {}


def build_graph():
    g = StateGraph(GState)
    g.add_node("supervisor_plan", _plan)
    for k in AGENTS:
        g.add_node(k, lambda gs, k=k: _run_agent(k, gs))
    g.add_node("supervisor_gate", _gate)
    g.add_node("supervisor_finalize", _finalize)
    g.add_edge(START, "supervisor_plan")
    g.add_edge("supervisor_plan", "log_intelligence")
    g.add_edge("log_intelligence", "supervisor_gate")
    g.add_conditional_edges("supervisor_gate", _route, ["supervisor_finalize", *ANALYSIS_AGENTS])
    g.add_edge(list(ANALYSIS_AGENTS), "advisor")
    g.add_edge("advisor", "supervisor_finalize")
    g.add_edge("supervisor_finalize", END)
    return g.compile()


GRAPH = None


def graph_description() -> dict:
    global GRAPH
    GRAPH = GRAPH or build_graph()
    G = GRAPH.get_graph()
    return {"nodes": [n for n in G.nodes if not n.startswith("__")], "edges": [{"source": e.source, "target": e.target, "conditional": e.conditional} for e in G.edges],
            "mermaid": G.draw_mermaid(), "agents": [{"key": k, "name": a.name, "depends_on": list(a.depends_on),
                                                     "tasks": [{"name": t, "function": f} for t, f, _ in a.tasks]} for k, a in AGENTS.items()],
            "framework": "LangGraph StateGraph", "retry_policy": f"transient errors (OSError/Timeout/Connection) retried up to {MAX_ATTEMPTS} attempts; "
            "deterministic errors and schema-validation failures are not retried", "llm_used": False}


# ---------------------------------------------------------------- public API
def start(incident_id: str, analysis_time_us: Optional[int] = None, fault: Optional[dict] = None) -> str:
    global GRAPH
    if not STORE.loaded:
        raise RuntimeError("analytics not loaded")
    if incident_id not in STORE.incidents.index:
        raise KeyError(incident_id)
    GRAPH = GRAPH or build_graph()
    t = analysis_time_us or int(STORE.incidents.loc[incident_id].start_us)
    wf = f"WF-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    st = IncidentState(workflow_id=wf, incident_id=incident_id, analysis_time=iso(t), analysis_time_us=t, created_at=_now(),
                       plan=["log_intelligence", *ANALYSIS_AGENTS, "advisor"], fault_injection=fault)
    st.agents["supervisor"] = AgentRun(agent="supervisor", name=NAMES["supervisor"],
                                       tasks=[TaskRun(name=n, function="supervisor") for n in ("Plan workflow", "Validate dataset gate", "Validate outputs", "Consolidate findings")])
    for k, a in AGENTS.items():
        st.agents[k] = AgentRun(agent=k, name=a.name, tasks=[TaskRun(name=n, function=f) for n, f, _ in a.tasks])
    rec = Recorder(st)
    with _LOCK:
        _RUNS[wf] = rec
    rec.emit("supervisor", "workflow_started", status="running", message=f"{incident_id} at {iso(t)}" + (" · FAULT INJECTION (demo) enabled" if fault else ""))
    rec.persist()

    def _go():
        try:
            GRAPH.invoke({"workflow_id": wf, "outputs": {}, "errors": [], "abort": False})
        except Exception as e:                               # orchestrator-level failure
            st.status = "failed"
            st.errors.append(f"orchestrator: {type(e).__name__}: {e}")
            rec.emit("supervisor", "workflow_completed", status="failed", error=str(e))
            log.error("workflow crashed", extra={"extra_fields": {"workflow_id": wf, "trace": traceback.format_exc()[-3000:]}})
            rec.persist()
        finally:
            rec.finish()

    threading.Thread(target=_go, daemon=True, name=wf).start()
    return wf


def get(wf: str) -> dict:
    if wf in _RUNS:
        return json.loads(_RUNS[wf].state.model_dump_json())
    p = RUN_DIR / f"{wf}.json"
    if not p.exists():
        raise KeyError(wf)
    d = json.loads(p.read_text(encoding="utf-8"))
    if d["status"] in ("queued", "running"):
        d["status"] = "failed"
        d["errors"].append("interrupted: the server stopped while this workflow was running")
    return d


def list_runs() -> list[dict]:
    out = []
    for p in sorted(RUN_DIR.glob("WF-*.json"), reverse=True)[:100]:
        try:
            d = get(p.stem)
        except Exception:
            continue
        out.append({"workflow_id": d["workflow_id"], "incident_id": d["incident_id"], "status": d["status"], "created_at": d["created_at"],
                    "completed_at": d.get("completed_at"), "headline": (d.get("final") or {}).get("headline"), "fault_injection": bool(d.get("fault_injection"))})
    return out


def trace(wf: str) -> list[dict]:
    if wf in _RUNS:
        return list(_RUNS[wf].events)
    p = RUN_DIR / f"{wf}.events.jsonl"
    if not p.exists():
        raise KeyError(wf)
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def stream(wf: str, after: int = 0):
    """Generator of Server-Sent Events. Replays from `after`, then follows live until the workflow ends."""
    rec = _RUNS.get(wf)
    if rec is None:
        for ev in trace(wf):
            if ev["seq"] > after:
                yield f"id: {ev['seq']}\nevent: trace\ndata: {json.dumps(ev, default=str)}\n\n"
        yield "event: end\ndata: {}\n\n"
        return
    i = after
    while True:
        with rec.cond:
            while len(rec.events) <= i and not rec.done:
                if not rec.cond.wait(timeout=15):
                    break
            new, done = rec.events[i:], rec.done
        if not new and not done:
            yield ": keep-alive\n\n"
            continue
        for ev in new:
            yield f"id: {ev['seq']}\nevent: trace\ndata: {json.dumps(ev, default=str)}\n\n"
        i += len(new)
        if done and i >= len(rec.events):
            yield "event: end\ndata: {}\n\n"
            return


def ask(wf: str, question: str) -> dict:
    from .advisor_answers import answer
    d = get(wf)
    o = d["outputs"]
    return answer(question, o, d["incident_id"], o.get("advisor"))
