"""Lightweight JSON-backed timeline store for the Memory Timeline / Replay view."""

from __future__ import annotations

import json
from pathlib import Path
from threading import Lock
from typing import Any

from app.models import TimelineEvent, TimelineResponse


class TimelineStore:
    """Stores chronological memory & triage events so judges can replay agent learning."""

    def __init__(self, log_path: Path) -> None:
        self.log_path = log_path
        self._lock = Lock()
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

    def _read_raw(self) -> list[dict[str, Any]]:
        if not self.log_path.exists():
            return []
        try:
            content = self.log_path.read_text(encoding="utf-8").strip()
            if not content:
                return []
            data = json.loads(content)
            return data if isinstance(data, list) else []
        except (OSError, json.JSONDecodeError):
            return []

    def _write_raw(self, events: list[dict[str, Any]]) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path.write_text(json.dumps(events, indent=2), encoding="utf-8")

    def append(self, event: TimelineEvent) -> TimelineEvent:
        with self._lock:
            events = self._read_raw()
            events.append(event.model_dump())
            # Keep the timeline bounded for fast UI rendering
            if len(events) > 250:
                events = events[-250:]
            self._write_raw(events)
        return event

    def clear(self, bank_id: str | None = None) -> None:
        with self._lock:
            if bank_id is None:
                self._write_raw([])
                return
            events = [e for e in self._read_raw() if e.get("bank_id") != bank_id]
            self._write_raw(events)

    def get_timeline(self, bank_id: str) -> TimelineResponse:
        with self._lock:
            raw_events = self._read_raw()

        filtered = [TimelineEvent.model_validate(item) for item in raw_events if item.get("bank_id") == bank_id]

        retained_count = sum(
            e.memories_count
            for e in filtered
            if e.event_type in ("seed", "retain", "resolve")
        )
        triage_events = [e for e in filtered if e.event_type == "triage"]
        deltas = [
            (e.specificity_score - e.baseline_specificity_score)
            for e in triage_events
            if e.specificity_score is not None and e.baseline_specificity_score is not None
        ]
        avg_gain = round(sum(deltas) / len(deltas), 1) if deltas else 0.0

        return TimelineResponse(
            bank_id=bank_id,
            total_events=len(filtered),
            retained_memories_count=retained_count,
            triage_runs_count=len(triage_events),
            average_specificity_gain=avg_gain,
            events=list(reversed(filtered)),  # newest first for replay feed
        )
