"""OpenAI-compatible Groq LLM client with retry, model fallback, and strict Pydantic validation."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from typing import Any

from openai import APIConnectionError, APIError, APITimeoutError, AsyncOpenAI, RateLimitError
from pydantic import ValidationError

from app.config import Settings
from app.models import DiagnosisPayload, IncidentInput, RecalledMemoryItem, RemediationStep, RootCauseHypothesis

logger = logging.getLogger(__name__)

THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


@dataclass
class LLMCallResult:
    """Result container including model metadata and fallback status."""

    payload: DiagnosisPayload
    model_used: str
    fallback_triggered: bool = False
    error_note: str | None = None


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    """Strip reasoning tags/markdown fences and parse a JSON object from model text."""
    cleaned = THINK_BLOCK_RE.sub("", raw_text or "").strip()

    fence_match = CODE_FENCE_RE.search(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    # Fast path: direct JSON parse
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    # Fallback: locate outermost {...} slice
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        candidate = cleaned[start : end + 1]
        parsed = json.loads(candidate)
        if isinstance(parsed, dict):
            return parsed

    raise ValueError("Model response did not contain a valid JSON object.")


def _normalize_diagnosis_dict(data: dict[str, Any]) -> dict[str, Any]:
    """Normalize minor structural drift from LLM JSON before strict Pydantic validation."""
    normalized = dict(data)

    raw_hypotheses = normalized.get("hypotheses")
    if isinstance(raw_hypotheses, list):
        fixed_h = []
        for idx, item in enumerate(raw_hypotheses, start=1):
            if not isinstance(item, dict):
                continue
            item_copy = dict(item)
            item_copy.setdefault("rank", idx)
            try:
                conf = float(item_copy.get("confidence", 0.5))
                if conf > 1.0:
                    conf = conf / 100.0
                item_copy["confidence"] = max(0.0, min(1.0, conf))
            except (TypeError, ValueError):
                item_copy["confidence"] = 0.5
            ev = item_copy.get("supporting_evidence", [])
            if isinstance(ev, str):
                item_copy["supporting_evidence"] = [ev]
            fixed_h.append(item_copy)
        normalized["hypotheses"] = fixed_h

    raw_steps = normalized.get("remediation_checklist")
    if isinstance(raw_steps, list):
        fixed_s = []
        allowed_priorities = {"immediate", "high", "verify", "avoid"}
        for idx, item in enumerate(raw_steps, start=1):
            if not isinstance(item, dict):
                continue
            item_copy = dict(item)
            item_copy.setdefault("step_number", idx)
            prio = str(item_copy.get("priority", "high")).lower().strip()
            item_copy["priority"] = prio if prio in allowed_priorities else "high"
            fixed_s.append(item_copy)
        normalized["remediation_checklist"] = fixed_s

    raw_pitfalls = normalized.get("pitfalls_to_avoid")
    if isinstance(raw_pitfalls, str):
        normalized["pitfalls_to_avoid"] = [raw_pitfalls]

    try:
        score = int(normalized.get("specificity_score", 55))
        normalized["specificity_score"] = max(0, min(100, score))
    except (TypeError, ValueError):
        normalized["specificity_score"] = 55

    return normalized


class GroqTriageLLMClient:
    """Resilient OpenAI-compatible client targeting Groq with primary -> fallback model failover."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client: AsyncOpenAI | None = None
        api_key = settings.resolved_llm_api_key
        if api_key:
            self._client = AsyncOpenAI(
                api_key=api_key,
                base_url=settings.llm_base_url,
                timeout=settings.llm_timeout_seconds,
            )

    @property
    def is_configured(self) -> bool:
        return self._client is not None

    async def generate_diagnosis(
        self,
        incident: IncidentInput,
        recalled_memories: list[RecalledMemoryItem] | None = None,
        reflect_synthesis: str = "",
        mode: str = "memory_enriched",
    ) -> LLMCallResult:
        """
        Generate a strictly validated DiagnosisPayload.
        Tries PRIMARY_MODEL with retries, falls back to FALLBACK_MODEL, and finally
        falls back to a safe deterministic structured diagnosis if API calls fail.
        """
        if not self._client:
            return self._deterministic_fallback(
                incident=incident,
                recalled_memories=recalled_memories or [],
                reflect_synthesis=reflect_synthesis,
                mode=mode,
                reason="GROQ_API_KEY is not configured; returning deterministic offline fallback diagnosis.",
            )

        messages = self._build_messages(
            incident=incident,
            recalled_memories=recalled_memories or [],
            reflect_synthesis=reflect_synthesis,
            mode=mode,
        )

        models_to_try = [self.settings.primary_model]
        if self.settings.fallback_model and self.settings.fallback_model != self.settings.primary_model:
            models_to_try.append(self.settings.fallback_model)

        errors: list[str] = []
        for idx, model_name in enumerate(models_to_try):
            is_fallback_model = idx > 0
            try:
                payload = await self._call_model_with_retries(model_name=model_name, messages=messages)
                return LLMCallResult(
                    payload=payload,
                    model_used=model_name,
                    fallback_triggered=is_fallback_model,
                    error_note="; ".join(errors) if errors else None,
                )
            except Exception as exc:
                msg = f"{model_name} failed: {exc}"
                logger.warning(msg)
                errors.append(msg)

        return self._deterministic_fallback(
            incident=incident,
            recalled_memories=recalled_memories or [],
            reflect_synthesis=reflect_synthesis,
            mode=mode,
            reason=" | ".join(errors),
        )

    async def _call_model_with_retries(
        self,
        model_name: str,
        messages: list[dict[str, str]],
    ) -> DiagnosisPayload:
        assert self._client is not None
        attempts = max(1, self.settings.llm_max_retries + 1)
        last_exc: Exception | None = None
        use_json_mode = True

        for attempt in range(1, attempts + 1):
            try:
                kwargs: dict[str, Any] = {
                    "model": model_name,
                    "messages": messages,
                    "temperature": 0.15,
                    "max_tokens": 1800,
                }
                if use_json_mode:
                    kwargs["response_format"] = {"type": "json_object"}

                completion = await self._client.chat.completions.create(**kwargs)
                raw_content = (completion.choices[0].message.content or "").strip()
                parsed = _extract_json_object(raw_content)
                normalized = _normalize_diagnosis_dict(parsed)
                return DiagnosisPayload.model_validate(normalized)

            except APIError as exc:
                last_exc = exc
                # Some models/endpoints return 400 if response_format=json_object is unsupported
                status_code = getattr(exc, "status_code", None)
                if status_code == 400 and use_json_mode:
                    use_json_mode = False
                if attempt < attempts:
                    await asyncio.sleep(0.6 * attempt)
            except (APITimeoutError, APIConnectionError, RateLimitError) as exc:
                last_exc = exc
                if attempt < attempts:
                    await asyncio.sleep(0.8 * attempt)
            except (json.JSONDecodeError, ValidationError, ValueError) as exc:
                last_exc = exc
                if attempt < attempts:
                    await asyncio.sleep(0.4 * attempt)

        raise RuntimeError(str(last_exc) if last_exc else "Unknown LLM error")

    def _build_messages(
        self,
        incident: IncidentInput,
        recalled_memories: list[RecalledMemoryItem],
        reflect_synthesis: str,
        mode: str,
    ) -> list[dict[str, str]]:
        schema_guide = {
            "summary": "2-3 sentence executive triage summary.",
            "hypotheses": [
                {
                    "rank": 1,
                    "hypothesis": "Specific technical root-cause hypothesis",
                    "confidence": 0.85,
                    "supporting_evidence": ["Log line or historical match"],
                    "historical_match": "Optional INC-ID or recalled memory reference, or null",
                }
            ],
            "remediation_checklist": [
                {
                    "step_number": 1,
                    "action": "Concrete remediation or verification action",
                    "command_or_check": "Exact command, config key, or query to run",
                    "priority": "immediate | high | verify | avoid",
                    "rationale": "Why this step matters",
                }
            ],
            "pitfalls_to_avoid": [
                "Specific action NOT to take and why (e.g. from prior failed attempts)"
            ],
            "specificity_score": "Integer 0-100 measuring how service-specific, historically grounded, and exact the guidance is",
        }

        system_prompt = (
            "You are a senior Staff SRE / Incident Response Agent.\n"
            "Analyze the incident and return ONLY a valid JSON object matching this exact schema:\n"
            f"{json.dumps(schema_guide, indent=2)}\n\n"
            "Rules:\n"
            "- Output raw JSON only (no markdown fences, no commentary outside JSON).\n"
            "- Rank 2 to 4 root-cause hypotheses from most likely to least likely.\n"
            "- Provide 3 to 6 actionable remediation_checklist steps with concrete commands/config keys.\n"
            "- When historical memories are provided, explicitly cite exact past INC IDs, failed attempts to avoid, "
            "and proven config/runbook values, and reflect that higher confidence in specificity_score (typically 78-96).\n"
            "- When NO memories are provided (stateless baseline), rely strictly on general SRE knowledge and the raw logs "
            "(specificity_score typically 35-62)."
        )

        incident_block = (
            f"INCOMING INCIDENT:\n"
            f"- ID: {incident.incident_id}\n"
            f"- Title: {incident.title}\n"
            f"- Service: {incident.affected_service}\n"
            f"- Severity: {incident.severity}\n"
            f"- Deploy Version: {incident.deploy_version}\n"
            f"- Timestamp: {incident.timestamp}\n"
            f"- Recent Context: {incident.recent_context or 'None provided'}\n"
            f"- Error Logs / Stack Trace:\n{incident.error_logs}\n"
        )

        if mode == "stateless" or (not recalled_memories and not reflect_synthesis):
            memory_block = (
                "HINDSIGHT PERSISTENT MEMORY:\n"
                "No historical incident memory available (stateless / cold bank mode). "
                "Do not invent past incidents."
            )
        else:
            mem_lines = [
                f"- [{m.fact_type}] {m.text}" + (f" (context: {m.context})" if m.context else "")
                for m in recalled_memories[:12]
            ]
            memory_block = (
                "HINDSIGHT PERSISTENT MEMORY (RECALLED FACTS):\n"
                + ("\n".join(mem_lines) if mem_lines else "- None")
                + "\n\nHINDSIGHT REFLECT SYNTHESIS:\n"
                + (reflect_synthesis or "No synthesis returned.")
            )

        return [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"{incident_block}\n\n{memory_block}"},
        ]

    def _deterministic_fallback(
        self,
        incident: IncidentInput,
        recalled_memories: list[RecalledMemoryItem],
        reflect_synthesis: str,
        mode: str,
        reason: str,
    ) -> LLMCallResult:
        """Graceful non-crashing fallback response if Groq API is unavailable or returns invalid JSON."""
        has_memory = mode != "stateless" and (len(recalled_memories) > 0 or bool(reflect_synthesis))

        if has_memory:
            evidence = [m.text[:220] for m in recalled_memories[:3]]
            if reflect_synthesis:
                evidence.insert(0, f"Hindsight Reflect: {reflect_synthesis[:240]}")
            pitfalls = [
                m.text for m in recalled_memories if "failed" in m.text.lower() or "never" in m.text.lower()
            ][:3] or ["Review recalled historical post-mortems before restarting pods or scaling replicas."]
            payload = DiagnosisPayload(
                summary=(
                    f"[Graceful Fallback] Memory-backed triage for {incident.affected_service} ({incident.severity}) "
                    f"synthesized directly from {len(recalled_memories)} recalled Hindsight memories."
                ),
                hypotheses=[
                    RootCauseHypothesis(
                        rank=1,
                        hypothesis=f"Recurring {incident.affected_service} failure pattern matched in Hindsight memory",
                        confidence=0.82,
                        supporting_evidence=evidence or [incident.error_logs.splitlines()[0]],
                        historical_match="Hindsight Recall + Reflect",
                    ),
                    RootCauseHypothesis(
                        rank=2,
                        hypothesis=f"Regression or configuration drift introduced around {incident.deploy_version}",
                        confidence=0.55,
                        supporting_evidence=[incident.recent_context or "Recent deploy/traffic context"],
                        historical_match=None,
                    ),
                ],
                remediation_checklist=[
                    RemediationStep(
                        step_number=1,
                        action="Apply verified Hindsight runbook mitigation before attempting risky restarts",
                        command_or_check=reflect_synthesis[:180] if reflect_synthesis else f"Inspect {incident.affected_service} logs & config",
                        priority="immediate",
                        rationale="Derived directly from Hindsight persistent memory while LLM endpoint was unavailable.",
                    ),
                    RemediationStep(
                        step_number=2,
                        action=f"Verify error rate and downstream health for {incident.affected_service}",
                        command_or_check=f"kubectl logs -l app={incident.affected_service} --tail=100",
                        priority="verify",
                        rationale="Confirm stabilization after applying known fix.",
                    ),
                ],
                pitfalls_to_avoid=pitfalls,
                specificity_score=78,
            )
        else:
            first_log_line = incident.error_logs.splitlines()[0][:180] if incident.error_logs else "No log lines"
            payload = DiagnosisPayload(
                summary=(
                    f"[Graceful Fallback] Stateless baseline triage for {incident.affected_service} "
                    f"({incident.severity}) based on incoming error logs."
                ),
                hypotheses=[
                    RootCauseHypothesis(
                        rank=1,
                        hypothesis=f"Runtime dependency or resource saturation in {incident.affected_service}",
                        confidence=0.55,
                        supporting_evidence=[first_log_line],
                        historical_match=None,
                    ),
                    RootCauseHypothesis(
                        rank=2,
                        hypothesis=f"Recent change or config mismatch in {incident.deploy_version}",
                        confidence=0.42,
                        supporting_evidence=[incident.recent_context or "Recent deployment/traffic shift"],
                        historical_match=None,
                    ),
                ],
                remediation_checklist=[
                    RemediationStep(
                        step_number=1,
                        action=f"Inspect live pod logs and dependency latency for {incident.affected_service}",
                        command_or_check=f"kubectl logs -l app={incident.affected_service} --tail=150",
                        priority="immediate",
                        rationale="Isolate failing downstream component.",
                    ),
                    RemediationStep(
                        step_number=2,
                        action=f"Compare {incident.deploy_version} diff and environment config against last known good",
                        command_or_check=f"kubectl rollout history deploy/{incident.affected_service}",
                        priority="high",
                        rationale="Identify recent regressions or pool/timeout overrides.",
                    ),
                    RemediationStep(
                        step_number=3,
                        action="Monitor p95 latency and HTTP 5xx/4xx error budget after mitigation",
                        command_or_check="Check service dashboard / Prometheus error rate panel",
                        priority="verify",
                        rationale="Confirm incident recovery.",
                    ),
                ],
                pitfalls_to_avoid=[
                    "Avoid blind cluster-wide restarts or cache flushes without confirming downstream saturation."
                ],
                specificity_score=44,
            )

        return LLMCallResult(
            payload=payload,
            model_used="deterministic-fallback",
            fallback_triggered=True,
            error_note=reason,
        )
