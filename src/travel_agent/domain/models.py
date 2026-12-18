"""Pydantic domain models shared by agents, services and the parent graph."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from travel_agent.core.time import utc_now as utc_now
from travel_agent.domain.enums import (
    ApprovalDecision,
    ApprovalStatus,
    BookingStatus,
    BudgetCategory,
    CandidateType,
    Capability,
    ErrorLayer,
    EvidenceStatus,
    InformationStatus,
    IntercityTransportPreference,
    ItineraryItemType,
    LinkType,
    LocalTransportPreference,
    OverwritePolicy,
    Pace,
    ValidationStatus,
    WorkflowStatus,
)


def new_id(prefix: str) -> str:
    """Create a short unique identifier with a readable prefix."""

    return f"{prefix}-{uuid4().hex}"


class DomainModel(BaseModel):
    """Shared strict Pydantic base configuration for domain models."""

    model_config = ConfigDict(
        extra="forbid",
        validate_assignment=True,
        str_strip_whitespace=True,
    )


class DateRange(DomainModel):
    """Inclusive travel date range."""

    start_date: date
    end_date: date

    @model_validator(mode="after")
    def validate_date_order(self) -> DateRange:
        """Ensure the end date is not earlier than the start date."""
        if self.end_date < self.start_date:
            raise ValueError("end_date must be on or after start_date")
        return self

    @property
    def nights(self) -> int:
        """Number of nights between the inclusive start and end dates."""
        return (self.end_date - self.start_date).days

    @property
    def days(self) -> int:
        """Number of calendar days in the inclusive range."""

        return self.nights + 1


class BudgetRange(DomainModel):
    """User budget range for the whole trip."""

    currency: str = Field(default="CNY", min_length=1)
    min_amount: float = Field(ge=0)
    max_amount: float = Field(ge=0)

    @model_validator(mode="after")
    def validate_amount_order(self) -> BudgetRange:
        """Ensure the maximum budget is not below the minimum budget."""
        if self.max_amount < self.min_amount:
            raise ValueError("max_amount must be greater than or equal to min_amount")
        return self


class ClarificationQuestion(DomainModel):
    """Structured question asked by the planner during clarification."""

    question_id: str = Field(default_factory=lambda: new_id("q"))
    field: str = Field(min_length=1)
    prompt: str = Field(min_length=1)
    options: list[str] = Field(default_factory=list)


class ClarificationAnswer(DomainModel):
    """User answer to a structured clarification question."""

    question_id: str = Field(min_length=1)
    field: str = Field(min_length=1)
    answer: str = Field(min_length=1)
    answered_at: datetime = Field(default_factory=utc_now)


class Constraints(DomainModel):
    """Extracted trip constraints; fields may be empty before clarification."""

    origin: str | None = None
    destinations: list[str] = Field(default_factory=list)
    date_range: DateRange | None = None
    travelers: int | None = Field(default=None, ge=1)
    trip_days: int | None = Field(default=None, ge=1)
    budget_range: BudgetRange | None = None
    intercity_transport: IntercityTransportPreference | None = None
    local_transport: LocalTransportPreference | None = None
    interests: list[str] = Field(default_factory=list)
    pace: Pace | None = None
    preferences: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_trip_days_consistency(self) -> Constraints:
        """Ensure trip_days matches the inclusive date range length when both exist."""
        if (
            self.trip_days is not None
            and self.date_range is not None
            and self.trip_days != self.date_range.days
        ):
            raise ValueError("trip_days must match date_range.days when both are provided")
        return self

    @property
    def is_complete(self) -> bool:
        """Return whether all required trip constraints have been provided."""
        return bool(self.origin and self.destinations and self.date_range and self.travelers)


class TravelRequest(DomainModel):
    """Original user request, constraints, clarification answers and assumptions."""

    request_id: str = Field(default_factory=lambda: new_id("req"), min_length=1)
    raw_input: str = Field(min_length=1)
    constraints: Constraints = Field(default_factory=Constraints)
    clarification_answers: list[ClarificationAnswer] = Field(default_factory=list)
    default_assumptions: list[str] = Field(default_factory=list)
    locale: str = "zh-CN"
    created_at: datetime = Field(default_factory=utc_now)


class Evidence(DomainModel):
    """Normalized evidence returned by a research tool."""

    evidence_id: str = Field(min_length=1)
    provider: str = Field(min_length=1)
    capability: Capability
    query: str = ""
    fetched_at: datetime = Field(default_factory=utc_now)
    ttl: int | None = Field(default=None, ge=0, description="Time-to-live in seconds.")
    status: EvidenceStatus
    data: dict[str, Any] = Field(default_factory=dict)
    title: str | None = None
    source_url: str | None = None
    action_url: str | None = None
    link_type: LinkType = LinkType.NONE
    raw_hash: str = ""


class Candidate(DomainModel):
    """Normalized selectable candidate from one provider."""

    provider: str = Field(min_length=1)
    external_id: str = Field(min_length=1)
    category: CandidateType
    name: str = Field(min_length=1)
    city: str | None = None
    summary: str = ""
    price: float | None = Field(default=None, ge=0)
    currency: str = "CNY"
    information_status: InformationStatus
    booking_status: BookingStatus = BookingStatus.NOT_BOOKED
    evidence_ids: list[str] = Field(default_factory=list)
    source_url: str | None = None
    action_url: str | None = None
    link_type: LinkType = LinkType.NONE
    data: dict[str, Any] = Field(default_factory=dict)
    fetched_at: datetime = Field(default_factory=utc_now)

    @property
    def key(self) -> tuple[str, str]:
        """Unique candidate identity as (provider, external_id)."""
        return (self.provider, self.external_id)


class BudgetLine(DomainModel):
    """Single deterministic budget line item."""

    category: BudgetCategory
    label: str = Field(min_length=1)
    amount: float = Field(ge=0)
    quantity: int = Field(default=1, ge=1)
    source_item_id: str | None = None
    information_status: InformationStatus | None = None
    cost_known: bool = True


class Budget(DomainModel):
    """Trip budget summary with deterministic totals."""

    currency: str = "CNY"
    lines: list[BudgetLine] = Field(default_factory=list)
    total: float = Field(default=0.0, ge=0)
    per_person: float = Field(default=0.0, ge=0)
    estimated_total: float = Field(default=0.0, ge=0)
    estimated_per_person: float = Field(default=0.0, ge=0)
    reference_total: float = Field(default=0.0, ge=0)
    reference_per_person: float = Field(default=0.0, ge=0)
    limit: float | None = Field(default=None, ge=0)
    within_budget: bool | None = None
    notes: list[str] = Field(default_factory=list)
    unconfirmed_count: int = Field(default=0, ge=0)
    unconfirmed_labels: list[str] = Field(default_factory=list)


class ItineraryItem(DomainModel):
    """Single scheduled item in an itinerary day."""

    item_id: str = Field(min_length=1)
    kind: ItineraryItemType
    title: str = Field(min_length=1)
    start_at: datetime
    end_at: datetime | None = None
    city: str | None = None
    location: str | None = None
    provider: str | None = None
    external_id: str | None = None
    evidence_ids: list[str] = Field(default_factory=list)
    information_status: InformationStatus
    booking_status: BookingStatus = BookingStatus.NOT_BOOKED
    cost: float = Field(default=0.0, ge=0)
    cost_known: bool = True
    currency: str = "CNY"
    source_url: str | None = None
    action_url: str | None = None
    link_type: LinkType = LinkType.NONE
    latitude: float | None = Field(default=None, ge=-90.0, le=90.0)
    longitude: float | None = Field(default=None, ge=-180.0, le=180.0)
    map_url: str | None = None
    notes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_time_order(self) -> ItineraryItem:
        """Ensure the optional end time is not earlier than the start time."""
        if self.end_at is not None and self.end_at < self.start_at:
            raise ValueError("end_at must be on or after start_at")
        return self


class TravelLeg(DomainModel):
    """Transport leg between consecutive itinerary stops with evidence."""

    from_item_id: str | None = None
    to_item_id: str | None = None
    from_name: str = Field(min_length=1)
    to_name: str = Field(min_length=1)
    mode: str | None = None
    distance_meters: float | None = Field(default=None, ge=0)
    duration_minutes: float | None = Field(default=None, ge=0)
    evidence_ids: list[str] = Field(default_factory=list)
    taxi_url: str | None = None
    status: str = "estimated"


class WeatherBackup(DomainModel):
    """Evidence-backed indoor alternative for a rainy itinerary day."""

    day: int = Field(ge=1)
    date: date
    weather: str = ""
    backup_name: str = ""
    address: str | None = None
    reason: str = ""
    evidence_ids: list[str] = Field(default_factory=list)
    source_url: str | None = None
    is_fallback_missing: bool = False


class ItineraryDay(DomainModel):
    """One day of the itinerary timeline."""

    day: int = Field(ge=1)
    date: date
    title: str = ""
    items: list[ItineraryItem] = Field(default_factory=list)
    transit_legs: list[TravelLeg] = Field(default_factory=list)
    weather_backups: list[WeatherBackup] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class Itinerary(DomainModel):
    """Versioned itinerary with budget, assumptions and open questions."""

    trip_id: str = Field(min_length=1)
    revision: int = Field(default=1, ge=1)
    title: str = ""
    origin: str = ""
    destinations: list[str] = Field(default_factory=list)
    date_range: DateRange | None = None
    days: list[ItineraryDay] = Field(default_factory=list)
    personal_map_url: str | None = None
    budget: Budget
    assumptions: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    pending_confirmations: list[str] = Field(default_factory=list)
    change_reason: str | None = None
    generated_at: datetime = Field(default_factory=utc_now)


class ValidationIssue(DomainModel):
    """Single deterministic or semantic validation problem."""

    code: str = Field(min_length=1)
    message: str = Field(min_length=1)
    layer: ErrorLayer
    item_id: str | None = None
    evidence_ids: list[str] = Field(default_factory=list)
    suggested_fix: str | None = None

    @property
    def key(self) -> tuple[str, str]:
        """Unique issue identity as (code, item_id)."""
        return (self.code, self.item_id or "")


class EvidenceGap(DomainModel):
    """Validation finding describing missing or stale evidence."""

    code: str = Field(default="missing_evidence", min_length=1)
    item_id: str | None = None
    capability: Capability | None = None
    description: str = Field(min_length=1)
    suggested_action: str | None = None

    @property
    def key(self) -> tuple[str, str]:
        """Unique gap identity as (code, item_id)."""
        return (self.code, self.item_id or "")


class ValidationReport(DomainModel):
    """Independent validator report plus deterministic issue list."""

    status: ValidationStatus
    revision: int = Field(default=1, ge=1)
    hard_errors: list[ValidationIssue] = Field(default_factory=list)
    warnings: list[ValidationIssue] = Field(default_factory=list)
    evidence_gaps: list[EvidenceGap] = Field(default_factory=list)
    suggested_actions: list[str] = Field(default_factory=list)
    reviewed_at: datetime = Field(default_factory=utc_now)


class SaveItineraryParams(DomainModel):
    """Structured parameters for the save-itinerary write tool."""

    trip_id: str = Field(min_length=1)
    revision: int = Field(ge=1)
    output_dir: str = Field(min_length=1)
    formats: list[str] = Field(min_length=1, max_length=6)
    content_hash: str = Field(min_length=1)
    overwrite_policy: OverwritePolicy = OverwritePolicy.REJECT_IF_EXISTS


class ApprovalRequest(DomainModel):
    """Structured approval request shown to the user before writing."""

    approval_id: str = Field(default_factory=lambda: new_id("approval"), min_length=1)
    action: str = "save-itinerary"
    params: SaveItineraryParams
    required_scope: str = "itinerary:write"
    round: int = Field(default=1, ge=1, le=2)
    requested_at: datetime = Field(default_factory=utc_now)


class ApprovalResponse(DomainModel):
    """Structured user decision for an approval request."""

    approval_id: str = Field(min_length=1)
    decision: ApprovalDecision
    feedback: str | None = None
    granted_scopes: list[str] = Field(default_factory=list)
    responder: str | None = None
    responded_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def validate_rejection_feedback(self) -> ApprovalResponse:
        """Require non-empty feedback when an approval is rejected."""
        has_feedback = bool(self.feedback and self.feedback.strip())
        if self.decision is ApprovalDecision.REJECT and not has_feedback:
            raise ValueError("feedback is required when rejecting an approval request")
        return self


class ApprovalState(DomainModel):
    """Approval state stored in the parent graph's approval field."""

    status: ApprovalStatus = ApprovalStatus.PENDING
    request: ApprovalRequest | None = None
    response: ApprovalResponse | None = None
    feedback: str | None = None
    round: int = Field(default=0, ge=0, le=2)
    max_rounds: int = Field(default=2, ge=1)
    granted_scopes: list[str] = Field(default_factory=list)


class NodeTrace(DomainModel):
    """One node execution entry recorded in runtime state."""

    node: str = Field(min_length=1)
    event: str = "completed"
    timestamp: datetime = Field(default_factory=utc_now)
    detail: str | None = None
    error_layers: list[ErrorLayer] = Field(default_factory=list)


class Metrics(DomainModel):
    """Aggregated model and tool call metrics for one planning task."""

    llm_calls: int = Field(default=0, ge=0)
    tool_calls: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    elapsed_ms: int = Field(default=0, ge=0)
    cache_hits: int = Field(default=0, ge=0)
    cache_misses: int = Field(default=0, ge=0)
    cache_hit_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    estimated_cost: float = Field(default=0.0, ge=0.0)


class RuntimeState(DomainModel):
    """Graph runtime status, repair counters, node trace and metrics."""

    status: WorkflowStatus = WorkflowStatus.CLARIFYING
    next_node: str | None = None
    last_step: str | None = None
    progress: float = Field(default=0.0, ge=0.0, le=1.0)
    repair_count: int = Field(default=0, ge=0)
    max_repairs: int = Field(default=1, ge=0)
    approval_rounds: int = Field(default=0, ge=0)
    revision: int = Field(default=1, ge=1)
    node_trace: list[NodeTrace] = Field(default_factory=list)
    metrics: Metrics = Field(default_factory=Metrics)
    updated_at: datetime = Field(default_factory=utc_now)
