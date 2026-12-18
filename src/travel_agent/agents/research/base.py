"""Base declarations shared by the Research agent mixins."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from typing import Any

from travel_agent.agents.research.models import _EnrichCallOutcome, _EnrichStop, _PlannedCall
from travel_agent.domain.enums import Capability
from travel_agent.domain.models import Candidate, Evidence, Itinerary, TravelRequest
from travel_agent.domain.protocols import ResearchResult, ResearchTask
from travel_agent.tools.gateway import ToolGateway
from travel_agent.tools.registry import RegisteredTool


class ResearchAgentBase(ABC):
    """Shared typing surface for ResearchAgent mixins."""

    gateway: ToolGateway

    @abstractmethod
    def _record_failure(
        self,
        capability: Capability,
        failures: list[Capability],
        failed_capabilities: list[Capability],
        private: Any,
        warning: str,
    ) -> None:
        """Record a capability failure and warning."""

    @abstractmethod
    def _plan_calls_for_capabilities(
        self,
        capabilities: Sequence[Capability],
        task: ResearchTask,
    ) -> tuple[list[_PlannedCall], list[Capability]]:
        """Plan first-phase calls for the requested capabilities."""

    @abstractmethod
    def _plan_second_phase_calls(
        self,
        capabilities: Sequence[Capability],
        task: ResearchTask,
        poi_candidates: Sequence[Candidate],
        failures: list[Capability],
        failed_capabilities: list[Capability],
        private: Any,
    ) -> list[_PlannedCall]:
        """Plan second-phase calls for the requested capabilities."""

    @abstractmethod
    def _refresh_poi_candidates(
        self,
        poi_candidates: Sequence[Candidate],
        detail_candidates_by_key: Mapping[tuple[str, str], Candidate],
        detail_candidates_by_request: Mapping[str, Candidate],
        detail_evidence_by_request: Mapping[str, Sequence[Evidence]],
    ) -> list[Candidate]:
        """Refresh POI candidates using detail results."""

    @abstractmethod
    def _normalize_result(
        self,
        call: _PlannedCall,
        data: Any,
        cache_hit: bool,
        query_text: str,
    ) -> tuple[list[Evidence], list[Candidate], list[str]]:
        """Normalize a tool result."""

    @abstractmethod
    def _registered_tool(self, capability: Capability) -> RegisteredTool | None:
        """Return the first registered tool for a capability."""

    @abstractmethod
    async def _call_registered(
        self,
        registered: RegisteredTool,
        capability: Capability,
        desired: Mapping[str, Any],
        context: Any,
    ) -> _EnrichCallOutcome:
        """Invoke a registered tool for enrichment."""

    @abstractmethod
    def _absorb_outcome(
        self,
        outcome: _EnrichCallOutcome,
        evidence_by_id: dict[str, Evidence],
        warnings: list[str],
    ) -> None:
        """Absorb an enrichment call outcome."""

    @abstractmethod
    async def _build_daily_transit_legs(
        self,
        itinerary: Itinerary,
        transport_anchors: Mapping[str, _EnrichStop],
        destination: str | None,
        route_mode: str,
        evidence_by_id: dict[str, Evidence],
        context: Any,
        warnings: list[str],
    ) -> None:
        """Build per-day route and taxi legs."""

    @abstractmethod
    async def _create_personal_map(
        self,
        itinerary: Itinerary,
        destination: str | None,
        evidence_by_id: dict[str, Evidence],
        context: Any,
        warnings: list[str],
    ) -> None:
        """Create the personal Amap map for an itinerary."""

    @abstractmethod
    async def _search_nearby_poi(
        self,
        itinerary: Itinerary,
        interests: Sequence[str],
        evidence_by_id: dict[str, Evidence],
        context: Any,
        warnings: list[str],
    ) -> None:
        """Search nearby Amap POIs around the chosen anchor."""

    @abstractmethod
    async def _fill_research_gaps(
        self,
        task: ResearchTask,
        result: ResearchResult,
        context: Any,
    ) -> ResearchResult:
        """Run bounded ReAct gap filling after deterministic research."""

    @abstractmethod
    async def _fill_enrichment_gaps(
        self,
        itinerary: Itinerary,
        task: ResearchTask | None,
        request: TravelRequest | None,
        evidence: Sequence[Evidence],
        candidates: Sequence[Candidate],
        context: Any,
        evidence_by_id: dict[str, Evidence],
    ) -> tuple[Itinerary, list[str]]:
        """Resolve rainy-day backup gaps with a bounded ReAct loop."""
