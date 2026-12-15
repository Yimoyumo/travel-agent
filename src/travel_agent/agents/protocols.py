"""Structural protocols decoupling the parent graph from concrete agents."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from travel_agent.domain.models import (
    ApprovalState,
    Candidate,
    ClarificationQuestion,
    Evidence,
    Itinerary,
    TravelRequest,
    ValidationReport,
)
from travel_agent.domain.protocols import AgentResult, ResearchResult, ResearchTask
from travel_agent.tools.base import ToolContext


class PlannerLike(Protocol):
    """Planner surface used by the parent graph."""

    def enrich_request(self, request: TravelRequest) -> TravelRequest: ...

    def clarify(self, request: TravelRequest) -> AgentResult: ...

    def apply_clarification_answers(
        self,
        request: TravelRequest,
        payload: object,
        questions: list[ClarificationQuestion] | None = None,
    ) -> TravelRequest: ...

    def plan_research(self, request: TravelRequest) -> AgentResult: ...

    def generate_itinerary(
        self,
        request: TravelRequest,
        task: ResearchTask,
        evidence: list[Evidence],
        candidates: list[Candidate],
        *,
        revision: int = 1,
        change_reason: str | None = None,
        feedback: str | None = None,
        repair_actions: list[str] | None = None,
        previous: Itinerary | None = None,
    ) -> AgentResult: ...

    def prepare_repair(
        self,
        request: TravelRequest,
        task: ResearchTask | None,
        validation: ValidationReport | None,
        approval: ApprovalState | None,
        evidence: list[Evidence],
        candidates: list[Candidate],
        *,
        next_revision: int,
    ) -> AgentResult: ...


class ResearchLike(Protocol):
    """Research agent surface used by the parent graph."""

    async def run(
        self,
        task: ResearchTask,
        context: ToolContext | None = None,
    ) -> ResearchResult: ...


class ValidatorLike(Protocol):
    """Validator agent surface used by the parent graph."""

    def review(
        self,
        itinerary: Itinerary,
        evidence: list[Evidence],
        candidates: list[Candidate],
        request: TravelRequest,
        *,
        now: datetime | None = None,
    ) -> AgentResult: ...


__all__ = ["PlannerLike", "ResearchLike", "ValidatorLike"]
