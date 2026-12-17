"""Structured constraint extraction helpers for PlannerAgent."""

from __future__ import annotations

from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel

from travel_agent.agents.planner.parsing import ExtractedConstraints
from travel_agent.agents.structured import invoke_structured_output
from travel_agent.domain.models import Constraints
from travel_agent.prompts import PLANNER_EXTRACT_CONSTRAINTS
from travel_agent.services.metrics import MetricsRecorder


class PlannerExtractionMixin:
    """Optional chat-model constraint extraction mixed into PlannerAgent."""

    model: BaseChatModel | None
    metrics: MetricsRecorder | None
    _extraction_cache: dict[str, ExtractedConstraints | None]

    def _extract_constraints_with_model(self, text: str) -> ExtractedConstraints | None:
        if self.model is None:
            return None
        if text in self._extraction_cache:
            return self._extraction_cache[text]
        prompt = PLANNER_EXTRACT_CONSTRAINTS.render(text=text)
        extracted, _ = invoke_structured_output(
            self.model,
            ExtractedConstraints,
            prompt,
            name="planner.extract_constraints",
            node="planner",
            metrics=self.metrics,
            metadata={"raw_input_length": len(text)},
        )
        self._extraction_cache[text] = extracted
        return extracted

    @staticmethod
    def _missing_fields_from_extraction(
        constraints: Constraints,
        deterministic_updates: dict[str, Any],
        extracted: ExtractedConstraints,
    ) -> dict[str, Any]:
        missing: dict[str, Any] = {}
        if (
            not constraints.origin
            and "origin" not in deterministic_updates
            and extracted.origin
        ):
            origin = extracted.origin.strip()
            if origin:
                missing["origin"] = origin
        if (
            not constraints.destinations
            and "destinations" not in deterministic_updates
            and extracted.destinations
        ):
            destinations = [
                item.strip() for item in extracted.destinations if item and item.strip()
            ]
            if destinations:
                missing["destinations"] = list(dict.fromkeys(destinations))
        if (
            constraints.date_range is None
            and "date_range" not in deterministic_updates
            and extracted.date_range is not None
        ):
            missing["date_range"] = extracted.date_range
        if (
            constraints.travelers is None
            and "travelers" not in deterministic_updates
            and extracted.travelers is not None
        ):
            missing["travelers"] = extracted.travelers
        if (
            constraints.trip_days is None
            and "trip_days" not in deterministic_updates
            and extracted.trip_days is not None
            and (
                constraints.date_range is None
                or constraints.date_range.days == extracted.trip_days
            )
        ):
            missing["trip_days"] = extracted.trip_days
        if (
            constraints.budget_range is None
            and "budget_range" not in deterministic_updates
            and extracted.budget_range is not None
        ):
            missing["budget_range"] = extracted.budget_range
        if (
            constraints.intercity_transport is None
            and "intercity_transport" not in deterministic_updates
            and extracted.intercity_transport is not None
        ):
            missing["intercity_transport"] = extracted.intercity_transport
        if (
            constraints.local_transport is None
            and "local_transport" not in deterministic_updates
            and extracted.local_transport is not None
        ):
            missing["local_transport"] = extracted.local_transport
        if (
            not constraints.interests
            and "interests" not in deterministic_updates
            and extracted.interests
        ):
            interests = [
                item.strip() for item in extracted.interests if item and item.strip()
            ]
            if interests:
                missing["interests"] = list(dict.fromkeys(interests))
        if (
            "pace" not in deterministic_updates
            and constraints.pace is None
            and extracted.pace is not None
        ):
            missing["pace"] = extracted.pace
        return missing
