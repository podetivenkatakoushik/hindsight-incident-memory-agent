"""FastAPI endpoint integration tests with mocked Hindsight and deterministic LLM fallback."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.hindsight_memory import HindsightMemoryService
from app.services.llm_client import GroqTriageLLMClient
from app.services.timeline_store import TimelineStore


def _build_test_client(tmp_path: Path) -> tuple[TestClient, SimpleNamespace]:
    settings = Settings(
        GROQ_API_KEY="",
        HINDSIGHT_BANK_ID="api-test-bank",
        TIMELINE_LOG_PATH=str(tmp_path / "timeline.json"),
    )

    state = {"memories": []}

    async def fake_retain(**kwargs):
        state["memories"].append(kwargs)
        return SimpleNamespace(success=True, items_count=1)

    async def fake_recall(**kwargs):
        if not state["memories"]:
            return SimpleNamespace(results=[])
        return SimpleNamespace(
            results=[
                SimpleNamespace(
                    id="mem-seeded-1",
                    type="experience",
                    text=state["memories"][0]["content"][:220],
                    context=state["memories"][0].get("context"),
                    occurred_start="2026-04-12T14:22:00Z",
                    metadata=state["memories"][0].get("metadata", {}),
                )
            ]
        )

    async def fake_reflect(**kwargs):
        if not state["memories"]:
            return SimpleNamespace(text="")
        return SimpleNamespace(text="Avoid pod restarts; lower SQLALCHEMY_POOL_SIZE=8 based on retained history.")

    async def fake_delete_bank(**kwargs):
        state["memories"].clear()

    fake_hindsight = SimpleNamespace(
        aretain=AsyncMock(side_effect=fake_retain),
        arecall=AsyncMock(side_effect=fake_recall),
        areflect=AsyncMock(side_effect=fake_reflect),
        acreate_bank=AsyncMock(return_value=None),
        adelete_bank=AsyncMock(side_effect=fake_delete_bank),
        aget_version=AsyncMock(return_value=SimpleNamespace(version="1.3.2")),
        aclose=AsyncMock(return_value=None),
    )

    app = create_app(
        settings=settings,
        memory_service=HindsightMemoryService(settings=settings, client=fake_hindsight),  # type: ignore[arg-type]
        llm_client=GroqTriageLLMClient(settings=settings),
        timeline_store=TimelineStore(tmp_path / "timeline.json"),
    )
    return TestClient(app), state  # type: ignore[return-value]


def test_cold_triage_seed_then_enriched_triage_and_reset(tmp_path: Path) -> None:
    client, _ = _build_test_client(tmp_path)

    # 0. Web Console UI served at /
    ui_resp = client.get("/")
    assert ui_resp.status_code == 200
    assert "Incident Response &amp; Runbook Memory Agent" in ui_resp.text

    # 1. Health & scenarios
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["hindsight_reachable"] is True

    scenarios = client.get("/api/scenarios")
    assert scenarios.status_code == 200
    assert len(scenarios.json()["scenarios"]) >= 3

    incident_payload = scenarios.json()["scenarios"][0]["incident"]

    # 2. Cold triage before seeding
    cold = client.post("/api/triage", json=incident_payload)
    assert cold.status_code == 200
    assert cold.json()["memory_influence"]["memory_bank_state"] == "cold_empty"
    assert cold.json()["memory_influence"]["specificity_delta"] == 0

    # 3. Seed historical incidents
    seed_resp = client.post("/api/memory/seed")
    assert seed_resp.status_code == 200
    assert seed_resp.json()["seeded_count"] >= 5

    # 4. Enriched triage after seeding
    warm = client.post("/api/triage", json=incident_payload)
    assert warm.status_code == 200
    assert warm.json()["memory_influence"]["memory_bank_state"] == "memory_enriched"
    assert warm.json()["memory_influence"]["memories_recalled_count"] >= 1
    assert warm.json()["memory_influence"]["specificity_delta"] > 0

    # 5. Timeline replay check
    tl = client.get("/api/timeline")
    assert tl.status_code == 200
    assert tl.json()["triage_runs_count"] == 2
    assert tl.json()["retained_memories_count"] >= 5

    # 6. Reset bank
    reset_resp = client.post("/api/memory/reset")
    assert reset_resp.status_code == 200
    assert reset_resp.json()["hindsight_cleared"] is True
