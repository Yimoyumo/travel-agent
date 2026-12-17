"""Shared state and value objects for the Research agent package."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import Field

from travel_agent.domain.enums import Capability
from travel_agent.domain.models import DomainModel, Evidence


class ResearchPrivateState(DomainModel):
    """Research-only execution trace; never persisted into ParentState."""

    planned_calls: int = Field(default=0, ge=0)
    executed_calls: int = Field(default=0, ge=0)
    tool_trace: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _PlannedCall:
    capability: Capability
    tool_name: str
    params: dict[str, Any]


@dataclass(frozen=True, slots=True)
class _EnrichStop:
    item_id: str | None
    name: str
    city: str | None
    lng: float
    lat: float


@dataclass(slots=True)
class _EnrichCallOutcome:
    evidence: list[Evidence]
    data: Any
    warnings: list[str]
    error: str | None
