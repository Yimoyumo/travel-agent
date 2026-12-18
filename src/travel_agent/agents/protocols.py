"""Structural protocols decoupling the parent graph from concrete agents."""

from __future__ import annotations

from collections.abc import Sequence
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
from travel_agent.domain.protocols import (
    AgentResult,
    ItineraryEnrichmentResult,
    ResearchResult,
    ResearchTask,
)
from travel_agent.tools.base import ToolContext


class PlannerLike(Protocol):
    """Planner surface used by the parent graph."""

    def enrich_request(self, request: TravelRequest) -> TravelRequest:
        """Return a request enriched with default assumptions and constraints."""
        ...

    def clarify(self, request: TravelRequest) -> AgentResult:
        """Ask structured clarification questions for an incomplete request."""
        ...

    def apply_default_assumptions(self, request: TravelRequest) -> TravelRequest:
        """Fill unmentioned optional constraints with documented defaults."""
        ...

    def apply_clarification_answers(
        self,
        request: TravelRequest,
        payload: object,
        questions: list[ClarificationQuestion] | None = None,
    ) -> TravelRequest:
        """Apply user clarification answers and return the updated request."""
        ...

    def plan_research(self, request: TravelRequest) -> AgentResult:
        """Build a research plan and task for the request."""
        ...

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
    ) -> AgentResult:
        """Generate a new or revised itinerary from research results."""
        ...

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
    ) -> AgentResult:
        """Prepare repair actions for a failed validation or rejected approval."""
        ...


class ResearchLike(Protocol):
    """Research agent surface used by the parent graph."""

    async def run(
        self,
        task: ResearchTask,
        context: ToolContext | None = None,
    ) -> ResearchResult:
        """Execute the research task and return evidence and candidates."""
        ...

    async def enrich_itinerary(
        self,
        itinerary: Itinerary,
        task: ResearchTask | None = None,
        evidence: Sequence[Evidence] | None = None,
        candidates: Sequence[Candidate] | None = None,
        context: ToolContext | None = None,
        *,
        request: TravelRequest | None = None,
    ) -> ItineraryEnrichmentResult:
        """Enrich the final itinerary with Amap details, links and transit legs."""
        ...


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
    ) -> AgentResult:
        """Semantically review an itinerary and return validation findings."""
        ...


__all__ = ["PlannerLike", "ResearchLike", "ValidatorLike"]
