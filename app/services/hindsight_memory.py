"""Hindsight persistent memory wrapper implementing retain, recall, reflect, seed, and reset flows."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hindsight_client import Hindsight

from app.config import Settings
from app.models import IncidentInput, IncidentResolutionRequest, RecalledMemoryItem

logger = logging.getLogger(__name__)


@dataclass
class RecallReflectOutput:
    """Combined Hindsight recall + reflect payload for a single triage request."""

    memories: list[RecalledMemoryItem]
    reflect_synthesis: str
    hindsight_status: str  # "ok" | "cold_empty" | "unavailable"
    error_message: str | None = None


def format_resolution_for_retain(res: IncidentResolutionRequest | dict[str, Any]) -> str:
    """Format an incident resolution into a high-signal memory document for Hindsight `retain`."""
    if isinstance(res, dict):
        incident_id = res.get("incident_id", "INC-UNKNOWN")
        title = res.get("title", "Incident")
        service = res.get("affected_service", "unknown-service")
        severity = res.get("severity", "SEV-2")
        deploy = res.get("deploy_version", "unknown")
        logs = res.get("error_logs", "")
        root_cause = res.get("confirmed_root_cause", "")
        applied_fix = res.get("applied_fix", "")
        failed_attempts = res.get("failed_attempts") or []
        postmortem = res.get("postmortem_note", "")
        resolved_by = res.get("resolved_by", "oncall-sre")
        ttr = res.get("time_to_resolve_minutes")
    else:
        incident_id = res.incident_id
        title = res.title
        service = res.affected_service
        severity = res.severity
        deploy = res.deploy_version
        logs = res.error_logs
        root_cause = res.confirmed_root_cause
        applied_fix = res.applied_fix
        failed_attempts = res.failed_attempts
        postmortem = res.postmortem_note
        resolved_by = res.resolved_by
        ttr = res.time_to_resolve_minutes

    failed_block = (
        "\n".join(f"  - FAILED ATTEMPT (DO NOT REPEAT): {item}" for item in failed_attempts)
        if failed_attempts
        else "  - None recorded."
    )
    ttr_str = f"{ttr} minutes" if ttr is not None else "not recorded"
    log_excerpt = "\n".join((logs or "").splitlines()[:8])

    return (
        f"Incident Record {incident_id}: {title}\n"
        f"Affected Service: {service} | Severity: {severity} | Deploy Version: {deploy}\n"
        f"Error Signature / Stack Trace Excerpt:\n{log_excerpt or 'N/A'}\n\n"
        f"Confirmed Root Cause:\n{root_cause}\n\n"
        f"Failed Remediation Attempts to Avoid Repeating:\n{failed_block}\n\n"
        f"Verified Applied Fix / Runbook Steps:\n{applied_fix}\n\n"
        f"Post-Mortem Takeaway ({resolved_by}, TTR {ttr_str}):\n{postmortem or applied_fix}"
    )


class HindsightMemoryService:
    """
    Encapsulates all Hindsight persistent memory operations (`retain`, `recall`, `reflect`)
    isolated under `settings.hindsight_bank_id`.
    """

    def __init__(self, settings: Settings, client: Hindsight | None = None) -> None:
        self.settings = settings
        self.bank_id = settings.hindsight_bank_id
        self._client = client or Hindsight(
            base_url=settings.hindsight_base_url,
            api_key=settings.hindsight_api_key or None,
            timeout=25.0,
            max_attempts=2,
        )

    async def close(self) -> None:
        """Cleanly close underlying aiohttp sessions on shutdown."""
        try:
            await self._client.aclose()
        except Exception:
            pass

    async def check_health(self) -> tuple[bool, str | None]:
        """Ping Hindsight server version endpoint to verify connectivity."""
        try:
            await self._client.aget_version()
            return True, None
        except Exception as exc:
            return False, str(exc)

    async def ensure_bank(self) -> None:
        """
        Create the isolated memory bank with an SRE-focused mission if it does not yet exist.
        Safe to call repeatedly.
        """
        try:
            await self._client.acreate_bank(
                bank_id=self.bank_id,
                name="Incident Response & Runbook Memory",
                mission=(
                    "Persistent SRE incident memory storing production outages, exact error signatures, "
                    "root causes, failed remediation attempts to avoid repeating, and verified fixes."
                ),
                retain_mission=(
                    "Extract concrete service names, deploy tags, error messages, root causes, "
                    "failed fixes, and exact config/command remediations."
                ),
                reflect_mission=(
                    "Synthesize past incidents on the affected service or similar error patterns, "
                    "explicitly warning against failed attempts and highlighting verified runbook fixes."
                ),
            )
        except Exception as exc:
            # Bank creation may return 409/already-exists on some versions; log and proceed.
            logger.debug("ensure_bank note for %s: %s", self.bank_id, exc)

    # -----------------------------------------------------------------------
    # 1. RECALL & REFLECT FLOW (Used during Incident Triage)
    # -----------------------------------------------------------------------
    async def recall_and_reflect(self, incident: IncidentInput) -> RecallReflectOutput:
        """
        Execute Hindsight `recall` (multi-strategy retrieval of atomic facts) and `reflect`
        (server-side synthesis over accumulated bank memories) concurrently.
        """
        log_snippet = " ".join((incident.error_logs or "").splitlines()[:5])[:500]
        recall_query = (
            f"Service: {incident.affected_service}. "
            f"Incident: {incident.title}. "
            f"Errors: {log_snippet}. "
            f"Find past root causes, verified fixes, and failed attempts to avoid."
        )
        reflect_query = (
            f"We have a {incident.severity} incident on service '{incident.affected_service}' "
            f"(deploy {incident.deploy_version}): {incident.title}. "
            f"Logs: {log_snippet}. Context: {incident.recent_context}. "
            "Based on prior incidents in memory, what are the most likely root causes, "
            "which failed remediation attempts must we avoid repeating, and what exact runbook steps worked?"
        )

        # Run Hindsight recall and reflect in parallel for low-latency live triage
        recall_task = self._client.arecall(
            bank_id=self.bank_id,
            query=recall_query,
            budget="mid",
            max_tokens=3072,
        )
        reflect_task = self._client.areflect(
            bank_id=self.bank_id,
            query=reflect_query,
            budget="mid",
            context=f"Incident triage for {incident.affected_service} ({incident.incident_id})",
        )

        recall_res, reflect_res = await asyncio.gather(recall_task, reflect_task, return_exceptions=True)

        # Handle errors gracefully (e.g., 404 bank not created yet -> cold empty bank)
        if isinstance(recall_res, Exception) and isinstance(reflect_res, Exception):
            err_str = str(recall_res)
            lowered = err_str.lower()
            if "404" in lowered or "not found" in lowered:
                return RecallReflectOutput(
                    memories=[],
                    reflect_synthesis="",
                    hindsight_status="cold_empty",
                    error_message=None,
                )
            logger.warning("Hindsight recall & reflect unavailable: %s", err_str)
            return RecallReflectOutput(
                memories=[],
                reflect_synthesis="",
                hindsight_status="unavailable",
                error_message=err_str,
            )

        recalled_items: list[RecalledMemoryItem] = []
        if not isinstance(recall_res, Exception):
            for item in getattr(recall_res, "results", []) or []:
                recalled_items.append(
                    RecalledMemoryItem(
                        memory_id=getattr(item, "id", None),
                        fact_type=getattr(item, "type", None) or "world",
                        text=getattr(item, "text", ""),
                        context=getattr(item, "context", None),
                        timestamp=getattr(item, "occurred_start", None) or getattr(item, "mentioned_at", None),
                        metadata=dict(getattr(item, "metadata", None) or {}),
                    )
                )
        else:
            logger.warning("Hindsight recall partial failure: %s", recall_res)

        reflect_text = ""
        if not isinstance(reflect_res, Exception):
            reflect_text = (getattr(reflect_res, "text", None) or "").strip()
        else:
            logger.warning("Hindsight reflect partial failure: %s", reflect_res)

        # Distinguish an empty bank from an enriched bank
        if not recalled_items and (not reflect_text or "no memor" in reflect_text.lower() or "don't have" in reflect_text.lower()):
            return RecallReflectOutput(
                memories=[],
                reflect_synthesis=reflect_text,
                hindsight_status="cold_empty",
            )

        return RecallReflectOutput(
            memories=recalled_items,
            reflect_synthesis=reflect_text,
            hindsight_status="ok",
        )

    # -----------------------------------------------------------------------
    # 2. RETAIN FLOW (Used when Resolving an Incident or Seeding History)
    # -----------------------------------------------------------------------
    async def retain_incident_resolution(
        self,
        resolution: IncidentResolutionRequest,
    ) -> tuple[bool, str, str | None]:
        """
        Persist a confirmed incident resolution into Hindsight via `aretain` so subsequent
        incidents on this service or error pattern immediately benefit.
        """
        narrative = format_resolution_for_retain(resolution)
        try:
            await self.ensure_bank()
            # Hindsight metadata requires string values (`dict[str, str]`)
            metadata = {
                "incident_id": str(resolution.incident_id),
                "service": str(resolution.affected_service),
                "severity": str(resolution.severity),
                "deploy_version": str(resolution.deploy_version),
                "resolved_by": str(resolution.resolved_by),
            }
            await self._client.aretain(
                bank_id=self.bank_id,
                content=narrative,
                context=f"Resolved production incident {resolution.incident_id} on {resolution.affected_service}",
                document_id=resolution.incident_id,
                metadata=metadata,
                tags=[resolution.affected_service, resolution.severity, "incident-resolution"],
            )
            return True, narrative, None
        except Exception as exc:
            logger.error("Hindsight retain failed for %s: %s", resolution.incident_id, exc)
            return False, narrative, str(exc)

    # -----------------------------------------------------------------------
    # 3. SEED & RESET FLOWS (Demo Controls)
    # -----------------------------------------------------------------------
    async def seed_from_file(self, seed_path: Path) -> tuple[int, int, list[str], str | None]:
        """
        Load realistic historical incidents from `data/incidents_seed.json` into Hindsight
        using `aretain` with original timestamps and document IDs.
        """
        raw = json.loads(seed_path.read_text(encoding="utf-8"))
        historical = raw.get("historical_incidents", [])
        if not historical:
            return 0, 0, ["No historical_incidents found in seed file."], None

        try:
            await self.ensure_bank()
        except Exception as exc:
            return 0, len(historical), [], str(exc)

        seeded = 0
        failed = 0
        details: list[str] = []
        last_error: str | None = None

        for item in historical:
            inc_id = item.get("incident_id", f"SEED-{seeded + 1}")
            service = item.get("affected_service", "unknown")
            narrative = format_resolution_for_retain(item)
            try:
                await self._client.aretain(
                    bank_id=self.bank_id,
                    content=narrative,
                    timestamp=item.get("timestamp"),
                    context=f"Historical post-mortem {inc_id} for {service}",
                    document_id=inc_id,
                    metadata={
                        "incident_id": str(inc_id),
                        "service": str(service),
                        "severity": str(item.get("severity", "SEV-2")),
                        "deploy_version": str(item.get("deploy_version", "unknown")),
                    },
                    tags=[str(service), str(item.get("severity", "SEV-2")), "seeded-history"],
                )
                seeded += 1
                details.append(f"Retained {inc_id} ({service}): {item.get('title', '')}")
            except Exception as exc:
                failed += 1
                last_error = str(exc)
                details.append(f"Failed {inc_id} ({service}): {exc}")

        return seeded, failed, details, last_error

    async def reset_bank(self) -> tuple[bool, str]:
        """
        Delete the configured Hindsight bank and recreate a fresh empty bank so judges can
        observe a cold/stateless run before seeding historical incidents.
        """
        try:
            try:
                await self._client.adelete_bank(bank_id=self.bank_id)
            except Exception as exc:
                # Ignore 404 when bank does not exist yet
                if "404" not in str(exc).lower() and "not found" not in str(exc).lower():
                    raise
            await self.ensure_bank()
            return True, f"Hindsight bank '{self.bank_id}' reset to a clean empty state."
        except Exception as exc:
            logger.warning("Hindsight reset_bank failed for %s: %s", self.bank_id, exc)
            return False, f"Could not reset Hindsight bank '{self.bank_id}': {exc}"
