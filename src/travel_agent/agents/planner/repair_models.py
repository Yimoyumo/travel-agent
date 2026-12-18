"""Structured repair proposals and outcomes for ReAct-driven itinerary repair."""

from __future__ import annotations

from pydantic import Field, model_validator

from travel_agent.domain.enums import ItineraryItemType, RepairOperationType
from travel_agent.domain.models import (
    Candidate,
    DomainModel,
    Evidence,
    Itinerary,
)


class RepairOperation(DomainModel):
    """One bounded, deterministically validated itinerary edit."""

    action: RepairOperationType = Field(
        description=(
            "One supported repair operation: shift_time, replace_item, add_item, remove_item, "
            "add_weather_backup or add_note."
        ),
    )
    item_id: str | None = Field(
        default=None,
        description="Existing itinerary item_id to modify or remove; never invent an id.",
    )
    day: int | None = Field(
        default=None,
        ge=1,
        description="1-based trip day number; required for add_item and add_weather_backup.",
    )
    start_time: str | None = Field(
        default=None,
        description=(
            "Start time in HH:MM (Asia/Shanghai local time); required for shift_time and add_item."
        ),
    )
    end_time: str | None = Field(
        default=None,
        description="Optional end time in HH:MM for shift_time or add_item.",
    )
    candidate_ref: str | None = Field(
        default=None,
        description="Exact provider:external_id reference copied from the candidate list.",
    )
    kind: ItineraryItemType | None = Field(
        default=None,
        description="Kind for add_item; omit for operations that preserve an existing item kind.",
    )
    note: str | None = Field(
        default=None,
        description=(
            "Concise Chinese note without internal provider refs or repair narration; "
            "required for add_note."
        ),
    )
    reason: str = Field(
        default="",
        description="One concise Chinese sentence explaining the factual basis for this operation.",
    )

    @model_validator(mode="after")
    def validate_required_fields(self) -> RepairOperation:
        """Require the minimal fields needed for each supported operation."""

        if self.action is RepairOperationType.SHIFT_TIME and not (
            self.item_id and self.start_time
        ):
            raise ValueError("shift_time requires item_id and start_time")
        if self.action is RepairOperationType.REPLACE_ITEM and not (
            self.item_id and self.candidate_ref
        ):
            raise ValueError("replace_item requires item_id and candidate_ref")
        if self.action is RepairOperationType.ADD_ITEM and not (
            self.day and self.start_time and self.candidate_ref
        ):
            raise ValueError("add_item requires day, start_time and candidate_ref")
        if self.action is RepairOperationType.REMOVE_ITEM and not self.item_id:
            raise ValueError("remove_item requires item_id")
        if self.action is RepairOperationType.ADD_WEATHER_BACKUP and not (
            self.day and self.candidate_ref
        ):
            raise ValueError("add_weather_backup requires day and candidate_ref")
        if self.action is RepairOperationType.ADD_NOTE and not self.note:
            raise ValueError("add_note requires note")
        return self


class RepairProposal(DomainModel):
    """Model-produced repair plan applied by deterministic code."""

    summary: str = Field(
        default="",
        description="One concise Chinese sentence summarizing the minimal repair.",
    )
    operations: list[RepairOperation] = Field(
        default_factory=list,
        description="Ordered minimal repairs; empty when no safe repair is available.",
    )


class RepairOutcome(DomainModel):
    """Result of one ReAct repair attempt, including new evidence/candidates."""

    itinerary: Itinerary
    evidence: list[Evidence] = Field(default_factory=list)
    candidates: list[Candidate] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    applied_operations: int = Field(default=0, ge=0)
    stop_reason: str = "applied"


__all__ = ["RepairOperation", "RepairOutcome", "RepairProposal"]
