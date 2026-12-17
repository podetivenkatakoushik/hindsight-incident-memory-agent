"""Unit tests for LLM validation, model fallback, deterministic safety, and triage flow."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.config import Settings
from app.models import IncidentInput, IncidentResolutionRequest
from app.services.hindsight_memory import HindsightMemoryService, format_resolution_for_retain
from app.services.llm_client import GroqTriageLLMClient, _extract_json_object
from app.services.timeline_store import TimelineStore
from app.services.triage_agent import IncidentTriageAgent


def test_extract_json_strips_think_tags_and_code_fences() -> None:
    raw = """<think>Analyzing stack trace carefully...</think>
```json
{
  "summary": "PgBouncer pool exhausted due to idle-in-transaction sessions.",
  "hypotheses": [],
  "remediation_checklist": [],
  "pitfalls_to_avoid": [],
  "specificity_score": 88
}
```"""
    parsed = _extract_json_object(raw)
    assert parsed["specificity_score"] == 88
    assert "PgBouncer" in parsed["summary"]


def test_llm_failover_to_fallback_model_on_malformed_primary() -> None:
    settings = Settings(
        GROQ_API_KEY="test-key",
        PRIMARY_MODEL="openai/gpt-oss-120b",
        FALLBACK_MODEL="qwen/qwen3-32b",
        LLM_MAX_RETRIES=0,
    )
    client = GroqTriageLLMClient(settings)

    valid_json = json.dumps(
        {
            "summary": "Fallback model recovered cleanly with valid structured JSON.",
            "hypotheses": [
                {
                    "rank": 1,
                    "hypothesis": "JWKS cache stale in Redis key idp:jwks:v1",
                    "confidence": 0.91,
                    "supporting_evidence": ["JWTError for unknown kid"],
                    "historical_match": "INC-2026-0519",
                }
            ],
            "remediation_checklist": [
                {
                    "step_number": 1,
                    "action": "Delete stale JWKS cache key only",
                    "command_or_check": "redis-cli DEL idp:jwks:v1",
                    "priority": "immediate",
                    "rationale": "Preserves user sessions",
                }
            ],
            "pitfalls_to_avoid": ["Do not roll back auth-gateway container image"],
            "specificity_score": 90,
        }
    )

    bad_resp = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="NOT JSON AT ALL"))])
    good_resp = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=f"<think>ok</think>{valid_json}"))])

    mock_create = AsyncMock(side_effect=[bad_resp, good_resp])
    client._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=mock_create)))  # type: ignore[assignment]

    incident = IncidentInput(
        title="Auth 401 Spike",
        affected_service="auth-gateway",
        severity="SEV-1",
        error_logs="jose.exceptions.JWTError: Signature verification failed",
    )

    res = asyncio.run(client.generate_diagnosis(incident=incident, mode="memory_enriched"))
    assert res.fallback_triggered is True
    assert res.model_used == "qwen/qwen3-32b"
    assert res.payload.specificity_score == 90
    assert res.payload.hypotheses[0].historical_match == "INC-2026-0519"


def test_llm_graceful_deterministic_fallback_when_no_api_key() -> None:
    settings = Settings(GROQ_API_KEY="", OPENAI_API_KEY="")
    client = GroqTriageLLMClient(settings)

    incident = IncidentInput(
        title="Checkout 504",
        affected_service="checkout-api",
        severity="SEV-1",
        error_logs="sqlalchemy.exc.TimeoutError: QueuePool limit reached",
    )

    res = asyncio.run(client.generate_diagnosis(incident=incident, mode="stateless"))
    assert res.fallback_triggered is True
    assert res.model_used == "deterministic-fallback"
    assert len(res.payload.remediation_checklist) >= 2


def test_triage_before_after_and_resolve_retain_flow(tmp_path: Path) -> None:
    settings = Settings(GROQ_API_KEY="", HINDSIGHT_BANK_ID="test-bank")
    timeline = TimelineStore(tmp_path / "timeline.json")
    llm = GroqTriageLLMClient(settings)

    fake_hindsight = SimpleNamespace(
        aretain=AsyncMock(return_value=SimpleNamespace(success=True, items_count=1)),
        arecall=AsyncMock(
            return_value=SimpleNamespace(
                results=[
                    SimpleNamespace(
                        id="mem-1",
                        type="experience",
                        text="INC-2026-0412: Restarting checkout-api pods caused a 90s thundering herd. Fix: SQLALCHEMY_POOL_SIZE=8.",
                        context="Historical post-mortem INC-2026-0412",
                        occurred_start="2026-04-12T14:22:00Z",
                        metadata={"incident_id": "INC-2026-0412"},
                    )
                ]
            )
        ),
        areflect=AsyncMock(
            return_value=SimpleNamespace(
                text="Past incident INC-2026-0412 shows PgBouncer pool exhaustion; avoid restarting pods and set SQLALCHEMY_POOL_SIZE=8."
            )
        ),
        acreate_bank=AsyncMock(return_value=None),
        adelete_bank=AsyncMock(return_value=None),
        aget_version=AsyncMock(return_value=SimpleNamespace(version="1.3.2")),
        aclose=AsyncMock(return_value=None),
    )

    memory = HindsightMemoryService(settings=settings, client=fake_hindsight)  # type: ignore[arg-type]
    agent = IncidentTriageAgent(settings=settings, memory=memory, llm=llm, timeline=timeline)

    incident = IncidentInput(
        title="Checkout API 504 Spike",
        affected_service="checkout-api",
        severity="SEV-1",
        error_logs="sqlalchemy.exc.TimeoutError: QueuePool limit reached",
    )

    triage_res = asyncio.run(agent.triage(incident))
    assert triage_res.memory_influence.memory_bank_state == "memory_enriched"
    assert triage_res.memory_influence.memories_recalled_count == 1
    assert triage_res.memory_influence.specificity_delta > 0

    resolution = IncidentResolutionRequest(
        incident_id=incident.incident_id,
        title=incident.title,
        affected_service=incident.affected_service,
        confirmed_root_cause="Unclosed session held across HTTP call",
        applied_fix="Moved HTTP call outside transaction",
        failed_attempts=["Pod restart worsened 504s"],
    )
    resolve_res = asyncio.run(agent.resolve_and_retain(resolution))
    assert resolve_res.retained_to_hindsight is True
    fake_hindsight.aretain.assert_awaited_once()

    tl = timeline.get_timeline("test-bank")
    assert tl.total_events == 2
    assert tl.triage_runs_count == 1
    assert tl.retained_memories_count == 1


def test_seed_dataset_is_valid_and_free_of_placeholders() -> None:
    seed_path = Path(__file__).resolve().parent.parent / "data" / "incidents_seed.json"
    data = json.loads(seed_path.read_text(encoding="utf-8"))
    historical = data["historical_incidents"]
    assert len(historical) >= 5
    for item in historical:
        text = format_resolution_for_retain(item)
        assert "foo" not in text.lower()
        assert "bar" not in text.lower()
        assert item["confirmed_root_cause"]
        assert item["applied_fix"]
