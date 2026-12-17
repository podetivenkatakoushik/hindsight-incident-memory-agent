"""FastAPI REST endpoints for triage, resolution learning, seeding, reset, and timeline replay."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from app.config import Settings, get_settings
from app.models import (
    IncidentInput,
    IncidentResolutionRequest,
    ResetBankResponse,
    ResolveResponse,
    SeedResponse,
    TimelineEvent,
    TimelineResponse,
    TriageResponse,
)
from app.services.hindsight_memory import HindsightMemoryService
from app.services.llm_client import GroqTriageLLMClient
from app.services.timeline_store import TimelineStore
from app.services.triage_agent import IncidentTriageAgent

router = APIRouter(prefix="/api", tags=["incident-agent"])


def get_agent(request: Request) -> IncidentTriageAgent:
    return request.app.state.triage_agent


def get_memory_service(request: Request) -> HindsightMemoryService:
    return request.app.state.memory_service


def get_llm_client(request: Request) -> GroqTriageLLMClient:
    return request.app.state.llm_client


def get_timeline_store(request: Request) -> TimelineStore:
    return request.app.state.timeline_store


@router.get("/health")
async def health_check(
    settings: Settings = Depends(get_settings),
    memory: HindsightMemoryService = Depends(get_memory_service),
    llm: GroqTriageLLMClient = Depends(get_llm_client),
) -> dict[str, Any]:
    """Report connectivity to Hindsight and Groq LLM configuration."""
    hs_ok, hs_err = await memory.check_health()
    return {
        "status": "ok",
        "hindsight_base_url": settings.hindsight_base_url,
        "hindsight_bank_id": settings.hindsight_bank_id,
        "hindsight_reachable": hs_ok,
        "hindsight_error": hs_err,
        "llm_base_url": settings.llm_base_url,
        "primary_model": settings.primary_model,
        "fallback_model": settings.fallback_model,
        "llm_configured": llm.is_configured,
    }


@router.get("/scenarios")
async def list_demo_scenarios(settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    """Return preset incoming incident scenarios and seed corpus metadata."""
    seed_path = settings.project_root / settings.seed_file_path
    if not seed_path.exists():
        return {"scenarios": [], "historical_count": 0}
    data = json.loads(seed_path.read_text(encoding="utf-8"))
    return {
        "scenarios": data.get("demo_incoming_scenarios", []),
        "historical_count": len(data.get("historical_incidents", [])),
    }


@router.post("/triage", response_model=TriageResponse)
async def triage_incident(
    incident: IncidentInput,
    agent: IncidentTriageAgent = Depends(get_agent),
) -> TriageResponse:
    """Triage an incoming incident using Hindsight recall + reflect and compare vs. stateless baseline."""
    return await agent.triage(incident)


@router.post("/resolve", response_model=ResolveResponse)
async def resolve_incident(
    resolution: IncidentResolutionRequest,
    agent: IncidentTriageAgent = Depends(get_agent),
) -> ResolveResponse:
    """Mark an incident resolved and retain its root cause, failed fixes, and runbook fix in Hindsight."""
    return await agent.resolve_and_retain(resolution)


@router.post("/memory/seed", response_model=SeedResponse)
async def seed_demo_history(
    settings: Settings = Depends(get_settings),
    memory: HindsightMemoryService = Depends(get_memory_service),
    timeline: TimelineStore = Depends(get_timeline_store),
) -> SeedResponse:
    """Seed realistic historical microservices incidents into Hindsight."""
    seed_path = settings.project_root / settings.seed_file_path
    if not seed_path.exists():
        raise HTTPException(status_code=404, detail=f"Seed dataset not found at {seed_path}")

    seeded, failed, details, err = await memory.seed_from_file(seed_path)
    if seeded > 0:
        timeline.append(
            TimelineEvent(
                event_type="seed",
                bank_id=memory.bank_id,
                title=f"Seeded {seeded} Historical Incidents into Hindsight",
                summary="Loaded microservices post-mortems, failed fixes, and verified runbooks into persistent memory.",
                memories_count=seeded,
                details={"details": details, "failed_count": failed},
            )
        )

    return SeedResponse(
        status="seeded" if seeded > 0 and failed == 0 else ("partial" if seeded > 0 else "error"),
        bank_id=memory.bank_id,
        seeded_count=seeded,
        failed_count=failed,
        details=details,
        hindsight_error=err,
    )


@router.post("/memory/reset", response_model=ResetBankResponse)
async def reset_memory_bank(
    memory: HindsightMemoryService = Depends(get_memory_service),
    timeline: TimelineStore = Depends(get_timeline_store),
) -> ResetBankResponse:
    """Reset the Hindsight bank and local timeline so judges can observe a fresh cold start."""
    hs_ok, msg = await memory.reset_bank()
    timeline.clear(bank_id=memory.bank_id)
    timeline.append(
        TimelineEvent(
            event_type="reset",
            bank_id=memory.bank_id,
            title=f"Reset Memory Bank '{memory.bank_id}'",
            summary=msg,
            memories_count=0,
        )
    )
    return ResetBankResponse(
        status="reset" if hs_ok else "partial_reset",
        bank_id=memory.bank_id,
        hindsight_cleared=hs_ok,
        timeline_cleared=True,
        message=msg,
    )


@router.get("/timeline", response_model=TimelineResponse)
async def get_timeline(
    memory: HindsightMemoryService = Depends(get_memory_service),
    timeline: TimelineStore = Depends(get_timeline_store),
) -> TimelineResponse:
    """Return the chronological Memory Timeline / Replay view for the active bank."""
    return timeline.get_timeline(bank_id=memory.bank_id)
