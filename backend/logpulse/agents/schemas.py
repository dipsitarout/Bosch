"""Pydantic schemas for the Part 9 multi-agent system: shared incident state, trace events and per-agent outputs.

Every agent output is validated against its schema by the Supervisor before it enters the shared state.
"""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator

AgentKey = Literal["supervisor", "log_intelligence", "anomaly_detection", "correlation_rca", "predictive_failure", "advisor"]
Status = Literal["pending", "running", "retrying", "completed", "failed", "skipped"]


class TraceEvent(BaseModel):
    seq: int
    at: str
    workflow_id: str
    agent: AgentKey
    event: Literal["workflow_started", "agent_started", "task_started", "task_completed", "task_retry", "task_failed",
                   "validation_passed", "validation_failed", "agent_completed", "agent_failed", "agent_skipped",
                   "decision", "workflow_completed"]
    task: Optional[str] = None
    status: Optional[Status] = None
    attempt: Optional[int] = None
    duration_ms: Optional[float] = None
    output: Optional[Any] = None
    error: Optional[str] = None
    message: Optional[str] = None


class TaskRun(BaseModel):
    name: str
    function: str                       # the real backend function the task calls
    status: Status = "pending"
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    attempts: int = 0
    duration_ms: Optional[float] = None
    output_summary: Optional[str] = None
    error: Optional[str] = None


class AgentRun(BaseModel):
    agent: AgentKey
    name: str
    status: Status = "pending"
    current_task: Optional[str] = None
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    tasks: list[TaskRun] = Field(default_factory=list)
    output_summary: Optional[str] = None
    errors: list[str] = Field(default_factory=list)


# ------------------------------------------------------------------ per-agent outputs (validated)
class LogIntelOutput(BaseModel):
    dataset_valid: bool
    sha256_verified: bool
    window: dict
    records_in_window: int = Field(ge=0)
    reparse_agreement: float = Field(ge=0, le=1)
    fields: dict
    templates_in_window: list[dict]
    parameters: list[dict]
    malformed: dict
    statistics: dict
    data_quality: dict


class AnomalyOutput(BaseModel):
    features: dict
    baselines: dict
    detections: list[dict]
    bursts: list[dict]
    new_patterns: list[dict]
    scores: dict
    evidence: list[dict]


class CorrelationRcaOutput(BaseModel):
    correlations: list[dict]
    sequence: list[dict]
    graph: dict
    candidates: list[dict]
    ranked_hypotheses: list[dict]
    evidence: dict

    @field_validator("ranked_hypotheses")
    @classmethod
    def _labelled(cls, v):
        for h in v:
            if "HYPOTHESIS" not in h.get("label", ""):
                raise ValueError(f"hypothesis {h.get('id')} is not labelled as a hypothesis")
        return v


class PredictiveOutput(BaseModel):
    issue_time: str
    forecasts: list[dict]
    probabilities: dict
    expected_counts: dict
    risk_progression: dict
    uncertainty: dict
    explanation: dict

    @field_validator("probabilities")
    @classmethod
    def _probs(cls, v):
        for k, p in v.items():
            if p is not None and not 0 <= p <= 1:
                raise ValueError(f"probability {k}={p} outside [0,1]")
        return v


class AdvisorOutput(BaseModel):
    explanation: list[str]
    summary: str
    standard_answers: list[dict]
    hypothesis_explanations: list[dict]
    recommendations: list[dict]
    suppressed: list[dict]
    report_markdown: str


OUTPUT_SCHEMAS = {"log_intelligence": LogIntelOutput, "anomaly_detection": AnomalyOutput, "correlation_rca": CorrelationRcaOutput,
                  "predictive_failure": PredictiveOutput, "advisor": AdvisorOutput}


class FinalResult(BaseModel):
    headline: str
    incident: dict
    status_by_agent: dict
    key_findings: list[dict]
    top_hypothesis: Optional[dict] = None
    prediction: Optional[dict] = None
    top_recommendations: list[dict] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=list)


class IncidentState(BaseModel):
    """The shared incident state. Persisted to data/workflow/runs/<workflow_id>.json."""
    workflow_id: str
    incident_id: str
    analysis_time: str
    analysis_time_us: int
    created_at: str
    completed_at: Optional[str] = None
    status: Literal["queued", "running", "completed", "completed_with_errors", "failed"] = "queued"
    plan: list[str] = Field(default_factory=list)
    agents: dict[str, AgentRun] = Field(default_factory=dict)
    outputs: dict[str, Any] = Field(default_factory=dict)
    errors: list[str] = Field(default_factory=list)
    final: Optional[FinalResult] = None
    fault_injection: Optional[dict] = None
    llm_used: bool = False
