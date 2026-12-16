"""Structured JSONL audit logging for tool intercepts, approvals and execution."""

from __future__ import annotations

import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import Field

from travel_agent.domain.enums import ErrorLayer
from travel_agent.domain.models import DomainModel, new_id, utc_now


class AuditEvent(DomainModel):
    """One structured audit event written as a single JSON line."""

    event_id: str = Field(default_factory=lambda: new_id("evt"))
    timestamp: datetime = Field(default_factory=utc_now)
    trip_id: str | None = None
    thread_id: str | None = None
    node: str | None = None
    tool: str | None = None
    params_hash: str | None = None
    event: str = Field(min_length=1)
    approval_id: str | None = None
    result_status: str | None = None
    latency_ms: int | None = Field(default=None, ge=0)
    error_layer: ErrorLayer | None = None
    attempt: int | None = Field(default=None, ge=1)
    cache_hit: bool = False
    detail: str | None = None


class AuditLogger:
    """Append-only JSONL audit writer with an in-memory mirror for inspection."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else None
        self._events: list[AuditEvent] = []
        self._lock = threading.Lock()
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    def log(self, event: AuditEvent) -> AuditEvent:
        """Write exactly one JSON object per line and flush immediately."""

        line = event.model_dump_json()
        with self._lock:
            self._events.append(event)
            if self.path is not None:
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
        return event

    def record(
        self,
        *,
        event: str,
        trip_id: str | None = None,
        thread_id: str | None = None,
        node: str | None = None,
        tool: str | None = None,
        params_hash: str | None = None,
        approval_id: str | None = None,
        result_status: str | None = None,
        latency_ms: int | None = None,
        error_layer: ErrorLayer | None = None,
        attempt: int | None = None,
        cache_hit: bool = False,
        detail: str | None = None,
    ) -> AuditEvent:
        """Build and persist an AuditEvent without repeating boilerplate."""

        return self.log(
            AuditEvent(
                trip_id=trip_id,
                thread_id=thread_id,
                node=node,
                tool=tool,
                params_hash=params_hash,
                event=event,
                approval_id=approval_id,
                result_status=result_status,
                latency_ms=latency_ms,
                error_layer=error_layer,
                attempt=attempt,
                cache_hit=cache_hit,
                detail=detail,
            )
        )

    @property
    def events(self) -> list[AuditEvent]:
        """Return a snapshot copy of the in-memory audit events."""
        with self._lock:
            return list(self._events)

    def read_events(self) -> list[AuditEvent]:
        """Read persisted events from the JSONL file (or memory when no path)."""

        if self.path is None:
            return self.events
        with self._lock:
            if not self.path.exists():
                return []
            lines = [line for line in self.path.read_text(encoding="utf-8").splitlines() if line]
            return [AuditEvent.model_validate_json(line) for line in lines]

    def extract(self, key: str) -> Any:
        """Debug helper returning one field from all in-memory events."""

        return [getattr(event, key) for event in self.events]
