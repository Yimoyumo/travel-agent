"""Compatibility tests for the split Planner and Research agent packages."""

from __future__ import annotations

from dataclasses import is_dataclass

import travel_agent.agents.planner as planner_package
import travel_agent.agents.research as research_package
from travel_agent.agents.planner import (
    ExtractedConstraints,
    PlannerAgent,
    PlannerPrivateState,
    build_save_itinerary_params,
    compute_itinerary_content_hash,
    trip_id_for_request,
)
from travel_agent.agents.planner import common as planner_common
from travel_agent.agents.planner import itinerary as planner_itinerary
from travel_agent.agents.planner import parsing as planner_parsing
from travel_agent.agents.planner import reminders as planner_reminders
from travel_agent.agents.planner import research_plan as planner_research_plan
from travel_agent.agents.planner import weather_backups as planner_weather
from travel_agent.agents.planner.agent import PlannerAgent as ModernPlannerAgent
from travel_agent.agents.planner.constants import _PLANNER_INFO_LABELS
from travel_agent.agents.planner.extraction import PlannerExtractionMixin
from travel_agent.agents.planner.itinerary import PlannerItineraryMixin
from travel_agent.agents.planner.research_plan import PlannerResearchPlanMixin
from travel_agent.agents.research import ResearchAgent, ResearchPrivateState, _PlannedCall
from travel_agent.agents.research.agent import ResearchAgent as ModernResearchAgent
from travel_agent.agents.research.enrichment import EnrichmentMixin
from travel_agent.agents.research.enrichment_legs import EnrichmentLegsMixin
from travel_agent.agents.research.pipeline import PipelineMixin
from travel_agent.domain.enums import Capability
from travel_agent.domain.protocols import AgentResult


def test_planner_package_exports_original_public_symbols() -> None:
    """Planner package preserves the legacy public import surface."""

    assert planner_package.PlannerAgent is PlannerAgent
    assert planner_package.PlannerAgent is ModernPlannerAgent
    assert planner_package.ExtractedConstraints is ExtractedConstraints
    assert planner_package.PlannerPrivateState is PlannerPrivateState
    assert planner_package.build_save_itinerary_params is build_save_itinerary_params
    assert planner_package.compute_itinerary_content_hash is compute_itinerary_content_hash
    assert planner_package.trip_id_for_request is trip_id_for_request
    assert planner_package.AgentResult is AgentResult
    assert planner_package.PlannerItineraryMixin is PlannerItineraryMixin
    assert set(planner_package.__all__) == {
        "ExtractedConstraints",
        "PlannerAgent",
        "PlannerPrivateState",
        "build_save_itinerary_params",
        "compute_itinerary_content_hash",
        "trip_id_for_request",
    }


def test_planner_agent_keeps_mixin_inheritance() -> None:
    """PlannerAgent remains a PlannerItineraryMixin and supports extraction mixins."""

    assert issubclass(PlannerAgent, PlannerItineraryMixin)
    assert issubclass(PlannerAgent, PlannerResearchPlanMixin)
    assert issubclass(PlannerAgent, PlannerExtractionMixin)
    planner = PlannerAgent()
    assert isinstance(planner, PlannerItineraryMixin)


def test_planner_legacy_facades_reexport_split_modules() -> None:
    """Old planner_common/parsing/itinerary imports resolve to split modules."""

    import travel_agent.agents.planner_common as common_facade
    import travel_agent.agents.planner_itinerary as itinerary_facade
    import travel_agent.agents.planner_parsing as parsing_facade

    assert common_facade.PlannerPrivateState is planner_common.PlannerPrivateState
    assert (
        common_facade.compute_itinerary_content_hash
        is planner_common.compute_itinerary_content_hash
    )
    assert common_facade._candidate_clock is planner_common._candidate_clock
    assert common_facade._FOOD_KEYWORDS is planner_common._FOOD_KEYWORDS

    assert parsing_facade.ExtractedConstraints is planner_parsing.ExtractedConstraints
    assert (
        parsing_facade._parse_date_range_from_text
        is planner_parsing._parse_date_range_from_text
    )
    assert parsing_facade._CN_DIGITS is planner_parsing._CN_DIGITS

    assert itinerary_facade.PlannerItineraryMixin is PlannerItineraryMixin
    assert itinerary_facade.AgentResult is AgentResult
    assert itinerary_facade._IndoorOption is planner_weather._IndoorOption
    assert (
        itinerary_facade._collect_indoor_options
        is planner_weather._collect_indoor_options
    )
    assert itinerary_facade._PLANNER_INFO_LABELS is _PLANNER_INFO_LABELS

    assert planner_itinerary.PlannerItineraryMixin is PlannerItineraryMixin
    assert planner_research_plan.PlannerResearchPlanMixin is PlannerResearchPlanMixin
    assert planner_reminders.build_risks_and_pending is not None


def test_research_package_exports_original_and_planned_call() -> None:
    """Research package keeps ResearchAgent, state and _PlannedCall exports."""

    assert research_package.ResearchAgent is ResearchAgent
    assert research_package.ResearchAgent is ModernResearchAgent
    assert research_package.ResearchPrivateState is ResearchPrivateState
    assert research_package._PlannedCall is _PlannedCall
    assert set(research_package.__all__) == {"ResearchAgent", "ResearchPrivateState"}

    call = _PlannedCall(
        capability=Capability.POI,
        tool_name="search-pois",
        params={"city": "杭州", "keyword": "景点"},
    )
    assert is_dataclass(call)
    assert call.capability is Capability.POI
    assert call.tool_name == "search-pois"
    assert call.params == {"city": "杭州", "keyword": "景点"}


def test_research_agent_keeps_split_mixin_composition() -> None:
    """ResearchAgent composes pipeline and enrichment mixins."""

    assert issubclass(ResearchAgent, PipelineMixin)
    assert issubclass(ResearchAgent, EnrichmentMixin)
    assert issubclass(ResearchAgent, EnrichmentLegsMixin)
    assert hasattr(ResearchAgent, "run")
    assert hasattr(ResearchAgent, "enrich_itinerary")
    assert hasattr(ResearchAgent, "_normalize_legacy_result")
