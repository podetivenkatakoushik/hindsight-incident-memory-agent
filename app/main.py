"""FastAPI application entrypoint serving the REST API and lightweight SRE Console UI."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import router as api_router
from app.config import Settings, get_settings
from app.services.hindsight_memory import HindsightMemoryService
from app.services.llm_client import GroqTriageLLMClient
from app.services.timeline_store import TimelineStore
from app.services.triage_agent import IncidentTriageAgent

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)


def create_app(
    settings: Settings | None = None,
    memory_service: HindsightMemoryService | None = None,
    llm_client: GroqTriageLLMClient | None = None,
    timeline_store: TimelineStore | None = None,
) -> FastAPI:
    """Application factory supporting clean dependency injection for tests and production."""
    cfg = settings or get_settings()
    mem = memory_service or HindsightMemoryService(cfg)
    llm = llm_client or GroqTriageLLMClient(cfg)
    tl = timeline_store or TimelineStore(cfg.project_root / cfg.timeline_log_path)
    agent = IncidentTriageAgent(settings=cfg, memory=mem, llm=llm, timeline=tl)

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        yield
        await mem.close()

    application = FastAPI(
        title="Incident Response & Runbook Memory Agent",
        description="Hindsight-powered persistent memory SRE triage assistant for HackwithHyderabad 4.0",
        version="1.0.0",
        lifespan=lifespan,
    )

    application.state.settings = cfg
    application.state.memory_service = mem
    application.state.llm_client = llm
    application.state.timeline_store = tl
    application.state.triage_agent = agent

    application.include_router(api_router)

    static_dir = cfg.project_root / "static"
    if static_dir.exists():
        application.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

        @application.get("/", include_in_schema=False)
        async def serve_index() -> FileResponse:
            return FileResponse(str(static_dir / "index.html"))

    return application


app = create_app()
