"""Shared data models for the evaluation runner."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from travel_agent.domain.enums import ErrorLayer, WorkflowStatus
from travel_agent.domain.models import (
    ApprovalState,
    Candidate,
    Evidence,
    Itinerary,
    TravelRequest,
    ValidationReport,
)
from travel_agent.services.idempotency import SqliteIdempotencyStore
from travel_agent.tools import FakeTool, ToolGateway, ToolRegistry


@dataclass(frozen=True)
class ScenarioData:
    """Deterministic fake-tool payloads for one evaluation task."""

    destination: str
    train_responses: list[Any]
    poi_responses: list[Any]
    hotel_responses: list[Any]
    train_max_retries: int = 0


@dataclass
class ParsedTaskRequest:
    """Result of deterministic clarification/parameter validation."""

    request: TravelRequest | None = None
    invalid_date: str | None = None
    policy_refusal: bool = False
    refusal_reason: str | None = None
    rejection_feedback: str | None = None


@dataclass
class TaskToolkit:
    """Fake tools, gateway and mutable approval verifier for one task run."""

    tools: dict[str, FakeTool]
    registry: ToolRegistry
    gateway: ToolGateway
    expected_approval: dict[str, str]
    write_calls: list[dict[str, Any]] = field(default_factory=list)

    def close(self) -> None:
        """Release SQLite handles owned by the toolkit."""
        store = self.gateway.idempotency_store
        if isinstance(store, SqliteIdempotencyStore):
            store.close()


@dataclass
class RunObservation:
    """Normalized run facts used for metrics and completion checks."""

    final_status: WorkflowStatus | None = None
    validation: ValidationReport | None = None
    itinerary: Itinerary | None = None
    first_itinerary: Itinerary | None = None
    evidence: list[Evidence] = field(default_factory=list)
    candidates: list[Candidate] = field(default_factory=list)
    approval: ApprovalState | None = None
    agent_rounds: int = 0
    repair_count: int = 0
    approval_rounds: int = 0
    save_calls: int = 0
    total_tokens: int = 0
    tool_calls: int = 0
    duplicate_tool_calls: int = 0
    observed_layers: list[ErrorLayer] = field(default_factory=list)
    failure_detail: str | None = None
    invalid_date: str | None = None
    policy_refusal: bool = False
    refusal_reason: str | None = None


__all__ = [
    "ParsedTaskRequest",
    "RunObservation",
    "ScenarioData",
    "TaskToolkit",
]
