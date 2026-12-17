"""CLI helper for seeding, resetting, triaging, and resolving incidents against Hindsight."""

from __future__ import annotations

import argparse
import asyncio
import json

from app.config import get_settings
from app.models import IncidentInput, IncidentResolutionRequest, TimelineEvent
from app.services.hindsight_memory import HindsightMemoryService
from app.services.llm_client import GroqTriageLLMClient
from app.services.timeline_store import TimelineStore
from app.services.triage_agent import IncidentTriageAgent


async def _run_cli(args: argparse.Namespace) -> int:
    settings = get_settings()
    memory = HindsightMemoryService(settings)
    llm = GroqTriageLLMClient(settings)
    timeline = TimelineStore(settings.project_root / settings.timeline_log_path)
    agent = IncidentTriageAgent(settings=settings, memory=memory, llm=llm, timeline=timeline)

    try:
        if args.command == "health":
            ok, err = await memory.check_health()
            print(
                json.dumps(
                    {
                        "hindsight_base_url": settings.hindsight_base_url,
                        "bank_id": settings.hindsight_bank_id,
                        "hindsight_reachable": ok,
                        "hindsight_error": err,
                        "llm_configured": llm.is_configured,
                        "primary_model": settings.primary_model,
                        "fallback_model": settings.fallback_model,
                    },
                    indent=2,
                )
            )
            return 0 if ok else 1

        if args.command == "seed":
            seed_path = settings.project_root / settings.seed_file_path
            seeded, failed, details, err = await memory.seed_from_file(seed_path)
            if seeded > 0:
                timeline.append(
                    TimelineEvent(
                        event_type="seed",
                        bank_id=memory.bank_id,
                        title=f"CLI Seeded {seeded} Historical Incidents",
                        summary="Loaded seed corpus into Hindsight.",
                        memories_count=seeded,
                    )
                )
            print(json.dumps({"seeded": seeded, "failed": failed, "error": err, "details": details}, indent=2))
            return 0 if failed == 0 else 1

        if args.command == "reset":
            ok, msg = await memory.reset_bank()
            timeline.clear(bank_id=memory.bank_id)
            print(json.dumps({"hindsight_cleared": ok, "message": msg}, indent=2))
            return 0 if ok else 1

        if args.command == "triage":
            if args.scenario:
                seed_data = json.loads((settings.project_root / settings.seed_file_path).read_text(encoding="utf-8"))
                match = next(
                    (s for s in seed_data.get("demo_incoming_scenarios", []) if s["scenario_id"] == args.scenario),
                    None,
                )
                if not match:
                    print(f"Scenario '{args.scenario}' not found.")
                    return 1
                incident = IncidentInput.model_validate(match["incident"])
            else:
                incident = IncidentInput(
                    title=args.title,
                    affected_service=args.service,
                    severity=args.severity,
                    deploy_version=args.deploy,
                    error_logs=args.logs,
                    recent_context=args.context,
                )
            result = await agent.triage(incident)
            print(result.model_dump_json(indent=2))
            return 0

        if args.command == "resolve":
            req = IncidentResolutionRequest(
                incident_id=args.incident_id,
                title=args.title,
                affected_service=args.service,
                confirmed_root_cause=args.root_cause,
                applied_fix=args.fix,
                failed_attempts=args.failed or [],
                postmortem_note=args.note or "",
            )
            res = await agent.resolve_and_retain(req)
            print(res.model_dump_json(indent=2))
            return 0 if res.retained_to_hindsight else 1

        return 1
    finally:
        await memory.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Incident Response & Runbook Memory Agent CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("health", help="Check Hindsight and Groq configuration")
    sub.add_parser("seed", help="Seed realistic historical incidents into Hindsight")
    sub.add_parser("reset", help="Delete and recreate the configured Hindsight bank")

    p_triage = sub.add_parser("triage", help="Run triage on an incident or preset demo scenario")
    p_triage.add_argument("--scenario", help="Preset scenario_id from data/incidents_seed.json")
    p_triage.add_argument("--title", default="Service Error Spike")
    p_triage.add_argument("--service", default="checkout-api")
    p_triage.add_argument("--severity", default="SEV-1", choices=["SEV-1", "SEV-2", "SEV-3", "SEV-4"])
    p_triage.add_argument("--deploy", default="unknown")
    p_triage.add_argument("--logs", default="HTTP 504 Gateway Timeout")
    p_triage.add_argument("--context", default="")

    p_resolve = sub.add_parser("resolve", help="Mark an incident resolved and retain into Hindsight")
    p_resolve.add_argument("--incident-id", required=True)
    p_resolve.add_argument("--title", default="Resolved Production Incident")
    p_resolve.add_argument("--service", required=True)
    p_resolve.add_argument("--root-cause", required=True)
    p_resolve.add_argument("--fix", required=True)
    p_resolve.add_argument("--failed", action="append", help="Failed attempt to avoid repeating (repeatable)")
    p_resolve.add_argument("--note", default="")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return asyncio.run(_run_cli(args))


if __name__ == "__main__":
    raise SystemExit(main())
