"""Incident Triage Agent orchestrating Hindsight recall/reflect and Before-vs-After diagnosis."""

from __future__ import annotations

import asyncio

from app.config import Settings
from app.models import (
    IncidentInput,
    IncidentResolutionRequest,
    MemoryInfluenceBreakdown,
    ResolveResponse,
    TimelineEvent,
    TriageResponse,
)
from app.services.hindsight_memory import HindsightMemoryService, RecallReflectOutput
from app.services.llm_client import GroqTriageLLMClient, LLMCallResult
from app.services.timeline_store import TimelineStore


class IncidentTriageAgent:
    """
    Coordinates Hindsight persistent memory (`recall`, `reflect`, `retain`) with the
    Groq LLM client and produces a Before-vs-After memory influence breakdown.
    """

    def __init__(
        self,
        settings: Settings,
        memory: HindsightMemoryService,
        llm: GroqTriageLLMClient,
        timeline: TimelineStore,
    ) -> None:
        self.settings = settings
        self.memory = memory
        self.llm = llm
        self.timeline = timeline

    async def triage(self, incident: IncidentInput) -> TriageResponse:
        """Run memory recall/reflect, compare stateless vs. enriched diagnosis, and log timeline."""
        # Step 1: Retrieve relevant memories & server-side synthesis from Hindsight
        rr: RecallReflectOutput = await self.memory.recall_and_reflect(incident)
        has_memory = bool(rr.memories) or (rr.hindsight_status == "ok" and bool(rr.reflect_synthesis))

        # Step 2: Generate stateless baseline AND memory-enriched diagnosis
        if has_memory:
            stateless_res, enriched_res = await asyncio.gather(
                self.llm.generate_diagnosis(incident=incident, mode="stateless"),
                self.llm.generate_diagnosis(
                    incident=incident,
                    recalled_memories=rr.memories,
                    reflect_synthesis=rr.reflect_synthesis,
                    mode="memory_enriched",
                ),
            )
            bank_state = "memory_enriched"
        else:
            # Cold bank or Hindsight unreachable: avoid redundant duplicate LLM call
            stateless_res = await self.llm.generate_diagnosis(incident=incident, mode="stateless")
            enriched_res = stateless_res
            bank_state = "hindsight_unavailable" if rr.hindsight_status == "unavailable" else "cold_empty"

        influence = self._build_memory_influence(
            rr=rr,
            bank_state=bank_state,
            stateless_res=stateless_res,
            enriched_res=enriched_res,
        )

        # Combine any fallback/error notes cleanly for UI visibility
        notes = [n for n in [enriched_res.error_note, rr.error_message] if n]
        combined_note = " | ".join(notes) if notes else None

        response = TriageResponse(
            incident=incident,
            bank_id=self.memory.bank_id,
            model_used=enriched_res.model_used,
            fallback_triggered=enriched_res.fallback_triggered,
            llm_error_note=combined_note,
            hindsight_status=rr.hindsight_status,
            diagnosis=enriched_res.payload,
            stateless_diagnosis=stateless_res.payload,
            memory_influence=influence,
        )

        # Step 3: Record triage run in the Memory Timeline / Replay feed
        self.timeline.append(
            TimelineEvent(
                event_type="triage",
                bank_id=self.memory.bank_id,
                incident_id=incident.incident_id,
                service=incident.affected_service,
                title=f"Triaged {incident.affected_service}: {incident.title}",
                summary=(
                    f"Recalled {len(rr.memories)} memories ({bank_state}). "
                    f"Top hypothesis: {enriched_res.payload.hypotheses[0].hypothesis if enriched_res.payload.hypotheses else enriched_res.payload.summary}"
                ),
                memories_count=len(rr.memories),
                specificity_score=influence.memory_enriched_specificity_score,
                baseline_specificity_score=influence.stateless_specificity_score,
                model_used=enriched_res.model_used,
                details={
                    "severity": incident.severity,
                    "deploy_version": incident.deploy_version,
                    "specificity_delta": influence.specificity_delta,
                },
            )
        )

        return response

    async def resolve_and_retain(self, resolution: IncidentResolutionRequest) -> ResolveResponse:
        """Persist confirmed resolution into Hindsight via `retain` and record timeline event."""
        retained, narrative, err = await self.memory.retain_incident_resolution(resolution)

        self.timeline.append(
            TimelineEvent(
                event_type="resolve",
                bank_id=self.memory.bank_id,
                incident_id=resolution.incident_id,
                service=resolution.affected_service,
                title=f"Resolved & Retained {resolution.incident_id} ({resolution.affected_service})",
                summary=f"Root cause: {resolution.confirmed_root_cause[:180]} | Fix: {resolution.applied_fix[:180]}",
                memories_count=1 if retained else 0,
                details={
                    "failed_attempts_count": len(resolution.failed_attempts),
                    "retained_to_hindsight": retained,
                    "hindsight_error": err,
                },
            )
        )

        return ResolveResponse(
            status="retained" if retained else "retain_failed",
            incident_id=resolution.incident_id,
            bank_id=self.memory.bank_id,
            retained_to_hindsight=retained,
            retained_summary=narrative,
            hindsight_error=err,
        )

    def _build_memory_influence(
        self,
        rr: RecallReflectOutput,
        bank_state: str,
        stateless_res: LLMCallResult,
        enriched_res: LLMCallResult,
    ) -> MemoryInfluenceBreakdown:
        base_score = stateless_res.payload.specificity_score
        mem_score = enriched_res.payload.specificity_score

        if bank_state == "memory_enriched":
            key_diffs: list[str] = []
            base_top = stateless_res.payload.hypotheses[0].hypothesis if stateless_res.payload.hypotheses else "Generic diagnosis"
            mem_top = enriched_res.payload.hypotheses[0].hypothesis if enriched_res.payload.hypotheses else "Memory-backed diagnosis"

            key_diffs.append(
                f"Recalled {len(rr.memories)} relevant Hindsight memories and synthesized historical patterns via Reflect."
            )
            if base_top != mem_top:
                key_diffs.append(f"Primary hypothesis sharpened from '{base_top}' to '{mem_top}'.")

            historical_refs = [
                h.historical_match for h in enriched_res.payload.hypotheses if h.historical_match
            ]
            if historical_refs:
                key_diffs.append(f"Grounded diagnosis in prior incident evidence: {', '.join(historical_refs)}.")

            new_pitfalls = [
                p for p in enriched_res.payload.pitfalls_to_avoid if p not in stateless_res.payload.pitfalls_to_avoid
            ]
            if new_pitfalls:
                key_diffs.append(
                    f"Added {len(new_pitfalls)} memory-backed warnings against previously failed remediation attempts."
                )

            key_diffs.append(f"Actionability/specificity improved by {mem_score - base_score:+d} points ({base_score} -> {mem_score}).")
        elif bank_state == "hindsight_unavailable":
            key_diffs = [
                "Hindsight server was unreachable; ran stateless diagnosis only. Check HINDSIGHT_BASE_URL / API key."
            ]
            new_pitfalls = []
        else:
            key_diffs = [
                "Memory bank is currently cold/empty (0 memories recalled), so Before and After are identical.",
                "Click 'Seed Demo History' or resolve an incident to immediately observe Hindsight memory gains.",
            ]
            new_pitfalls = []

        return MemoryInfluenceBreakdown(
            memories_recalled_count=len(rr.memories),
            memory_bank_state=bank_state,  # type: ignore[arg-type]
            recalled_memories=rr.memories,
            reflect_synthesis=rr.reflect_synthesis,
            stateless_summary=stateless_res.payload.summary,
            memory_enriched_summary=enriched_res.payload.summary,
            key_differences=key_diffs,
            avoided_failed_attempts=new_pitfalls or enriched_res.payload.pitfalls_to_avoid,
            stateless_specificity_score=base_score,
            memory_enriched_specificity_score=mem_score,
            specificity_delta=mem_score - base_score,
        )
