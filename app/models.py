"""Strict Pydantic schemas for incidents, Hindsight memory objects, triage outputs, and timeline replay."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Incoming Incident & Resolution Schemas
# ---------------------------------------------------------------------------

class IncidentInput(BaseModel):
    """Incoming incident payload submitted for triage."""

    incident_id: str = Field(default_factory=lambda: f"INC-{uuid4().hex[:8].upper()}")
    title: str = Field(..., min_length=3, max_length=240)
    affected_service: str = Field(..., min_length=2, max_length=120)
    severity: Literal["SEV-1", "SEV-2", "SEV-3", "SEV-4"] = "SEV-2"
    timestamp: str = Field(default_factory=utc_now_iso)
    deploy_version: str = Field(default="unknown", max_length=120)
    error_logs: str = Field(..., min_length=3, max_length=12000)
    recent_context: str = Field(default="", max_length=4000)

    @field_validator("affected_service", "title", "error_logs", mode="before")
    @classmethod
    def strip_text(cls, value: Any) -> str:
        if value is None:
            return ""
        return str(value).strip()


class IncidentResolutionRequest(BaseModel):
    """Outcome submitted by an engineer after resolving an incident."""

    incident_id: str = Field(..., min_length=2, max_length=120)
    title: str = Field(..., min_length=3, max_length=240)
    affected_service: str = Field(..., min_length=2, max_length=120)
    severity: Literal["SEV-1", "SEV-2", "SEV-3", "SEV-4"] = "SEV-2"
    deploy_version: str = Field(default="unknown", max_length=120)
    error_logs: str = Field(default="", max_length=12000)
    confirmed_root_cause: str = Field(..., min_length=5, max_length=4000)
    applied_fix: str = Field(..., min_length=5, max_length=4000)
    failed_attempts: list[str] = Field(default_factory=list)
    postmortem_note: str = Field(default="", max_length=4000)
    resolved_by: str = Field(default="oncall-sre", max_length=120)
    time_to_resolve_minutes: int | None = Field(default=None, ge=0, le=10080)

    @field_validator("failed_attempts", mode="before")
    @classmethod
    def clean_failed_attempts(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            return [line.strip() for line in value.splitlines() if line.strip()]
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        return []


# ---------------------------------------------------------------------------
# Structured LLM Triage Output Schemas (Strictly Validated)
# ---------------------------------------------------------------------------

class RootCauseHypothesis(BaseModel):
    """Single ranked root-cause hypothesis returned by the triage LLM."""

    rank: int = Field(ge=1, le=10)
    hypothesis: str = Field(..., min_length=3)
    confidence: float = Field(ge=0.0, le=1.0)
    supporting_evidence: list[str] = Field(default_factory=list)
    historical_match: str | None = None


class RemediationStep(BaseModel):
    """Actionable runbook checklist item."""

    step_number: int = Field(ge=1, le=20)
    action: str = Field(..., min_length=3)
    command_or_check: str = Field(default="")
    priority: Literal["immediate", "high", "verify", "avoid"] = "high"
    rationale: str = Field(default="")


class DiagnosisPayload(BaseModel):
    """Strict structured schema expected from the Groq LLM."""

    summary: str = Field(..., min_length=5)
    hypotheses: list[RootCauseHypothesis] = Field(default_factory=list)
    remediation_checklist: list[RemediationStep] = Field(default_factory=list)
    pitfalls_to_avoid: list[str] = Field(default_factory=list)
    specificity_score: int = Field(default=50, ge=0, le=100)


# ---------------------------------------------------------------------------
# Hindsight Recall / Reflect & Before-vs-After Comparison Schemas
# ---------------------------------------------------------------------------

class RecalledMemoryItem(BaseModel):
    """Normalized view of a memory item returned by Hindsight `recall`."""

    memory_id: str | None = None
    fact_type: str = "world"
    text: str
    context: str | None = None
    timestamp: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class MemoryInfluenceBreakdown(BaseModel):
    """Explicit Before vs. After comparison showing how Hindsight changed the answer."""

    memories_recalled_count: int = 0
    memory_bank_state: Literal["cold_empty", "memory_enriched", "hindsight_unavailable"] = "cold_empty"
    recalled_memories: list[RecalledMemoryItem] = Field(default_factory=list)
    reflect_synthesis: str = ""
    stateless_summary: str = ""
    memory_enriched_summary: str = ""
    key_differences: list[str] = Field(default_factory=list)
    avoided_failed_attempts: list[str] = Field(default_factory=list)
    stateless_specificity_score: int = Field(default=0, ge=0, le=100)
    memory_enriched_specificity_score: int = Field(default=0, ge=0, le=100)
    specificity_delta: int = 0


class TriageResponse(BaseModel):
    """Full API response returned by POST /api/triage."""

    incident: IncidentInput
    bank_id: str
    model_used: str
    fallback_triggered: bool = False
    llm_error_note: str | None = None
    hindsight_status: str = "ok"
    diagnosis: DiagnosisPayload
    stateless_diagnosis: DiagnosisPayload
    memory_influence: MemoryInfluenceBreakdown
    triage_timestamp: str = Field(default_factory=utc_now_iso)


# ---------------------------------------------------------------------------
# Memory Management & Timeline Replay Schemas
# ---------------------------------------------------------------------------

class ResolveResponse(BaseModel):
    status: str
    incident_id: str
    bank_id: str
    retained_to_hindsight: bool
    retained_summary: str
    hindsight_error: str | None = None
    timestamp: str = Field(default_factory=utc_now_iso)


class SeedResponse(BaseModel):
    status: str
    bank_id: str
    seeded_count: int
    failed_count: int = 0
    details: list[str] = Field(default_factory=list)
    hindsight_error: str | None = None


class ResetBankResponse(BaseModel):
    status: str
    bank_id: str
    hindsight_cleared: bool
    timeline_cleared: bool
    message: str


class TimelineEvent(BaseModel):
    """Single timeline entry for the Memory Timeline / Replay View."""

    event_id: str = Field(default_factory=lambda: uuid4().hex[:10])
    timestamp: str = Field(default_factory=utc_now_iso)
    event_type: Literal["seed", "retain", "recall_reflect", "triage", "resolve", "reset"]
    bank_id: str
    incident_id: str | None = None
    service: str | None = None
    title: str
    summary: str
    memories_count: int = 0
    specificity_score: int | None = None
    baseline_specificity_score: int | None = None
    model_used: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class TimelineResponse(BaseModel):
    bank_id: str
    total_events: int
    retained_memories_count: int
    triage_runs_count: int
    average_specificity_gain: float
    events: list[TimelineEvent]
