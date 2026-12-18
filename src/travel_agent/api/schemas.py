"""Pydantic request/response schemas for the FastAPI application."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from travel_agent.domain.enums import (
    ApprovalDecision,
    ApprovalStatus,
    IntercityTransportPreference,
    LocalTransportPreference,
    Pace,
    WorkflowStatus,
)
from travel_agent.domain.models import (
    ApprovalState,
    BudgetRange,
    ClarificationQuestion,
    Constraints,
    DateRange,
    Itinerary,
    RuntimeState,
    TravelRequest,
    ValidationReport,
)


class CreateTripRequest(BaseModel):
    """Create a trip planning run from a raw request and optional constraints."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    raw_input: str = Field(min_length=1)
    request_id: str | None = None
    trip_id: str | None = None
    thread_id: str | None = None
    constraints: Constraints | None = None
    origin: str | None = None
    destinations: list[str] | None = None
    date_range: DateRange | None = None
    travelers: int | None = Field(default=None, ge=1)
    trip_days: int | None = Field(default=None, ge=1)
    budget_range: BudgetRange | None = None
    intercity_transport: IntercityTransportPreference | None = None
    local_transport: LocalTransportPreference | None = None
    interests: list[str] | None = None
    pace: Pace | None = None
    preferences: list[str] | None = None
    default_assumptions: list[str] = Field(default_factory=list)
    locale: str = "zh-CN"

    @model_validator(mode="before")
    @classmethod
    def _accept_common_input_aliases(cls, value: Any) -> Any:
        if isinstance(value, dict) and not value.get("raw_input"):
            for alias in ("query", "message", "input"):
                candidate = value.get(alias)
                if isinstance(candidate, str) and candidate.strip():
                    return {**value, "raw_input": candidate}
        return value

    def resolved_constraints(self) -> Constraints:
        """Merge explicit constraints with optional flat convenience fields."""

        base = self.constraints.model_dump(mode="python") if self.constraints is not None else {}
        overrides: dict[str, Any] = {}
        for key in (
            "origin",
            "destinations",
            "date_range",
            "travelers",
            "trip_days",
            "budget_range",
            "intercity_transport",
            "local_transport",
            "interests",
            "pace",
            "preferences",
        ):
            value = getattr(self, key)
            if value is not None:
                overrides[key] = value
        merged = {**Constraints().model_dump(mode="python"), **base, **overrides}
        return Constraints.model_validate(merged)


class ResumeRequest(BaseModel):
    """Resume a paused clarification or approval interrupt."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    decision: ApprovalDecision | None = None
    feedback: str | None = None
    granted_scopes: list[str] = Field(default_factory=list)
    approval_id: str | None = None
    answers: dict[str, Any] | list[Any] | None = None
    clarification_answers: dict[str, Any] | list[Any] | None = None
    response: dict[str, Any] | None = None
    payload: Any | None = None

    @field_validator("decision", mode="before")
    @classmethod
    def _coerce_decision(cls, value: Any) -> Any:
        if isinstance(value, ApprovalDecision) or value is None:
            return value
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in {"approve", "approved", "批准", "同意"}:
                return ApprovalDecision.APPROVE
            if normalized in {"reject", "rejected", "驳回", "拒绝"}:
                return ApprovalDecision.REJECT
            if normalized in {"cancel", "cancelled", "canceled", "取消"}:
                return ApprovalDecision.CANCEL
        return value

    @model_validator(mode="after")
    def _validate_has_action(self) -> ResumeRequest:
        response = self.response
        if self.decision is None and isinstance(response, dict):
            raw_decision = response.get("decision", response.get("action"))
            if raw_decision is not None:
                self.decision = self._coerce_decision(raw_decision)
            if self.feedback is None:
                self.feedback = response.get("feedback") or response.get("comment")
            if not self.granted_scopes:
                scopes = response.get("granted_scopes", response.get("scopes"))
                if isinstance(scopes, list):
                    self.granted_scopes = [str(scope) for scope in scopes]
            approval_id = response.get("approval_id")
            if self.approval_id is None and isinstance(approval_id, str):
                self.approval_id = approval_id
        if (
            self.decision is None
            and self.answers is None
            and self.clarification_answers is None
            and self.payload is None
        ):
            raise ValueError(
                "resume request requires decision, answers, clarification_answers or payload"
            )
        if self.decision is ApprovalDecision.REJECT and not (
            self.feedback and self.feedback.strip()
        ):
            raise ValueError("feedback is required when rejecting an approval request")
        return self

    def clarification_payload(self) -> Any:
        """Return the payload carrying clarification answers, if any."""
        if self.payload is not None:
            return self.payload
        if self.answers is not None:
            return self.answers
        if self.clarification_answers is not None:
            return self.clarification_answers
        return None


class ReplanRequest(BaseModel):
    """Request a feedback-driven revision of an existing trip."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    feedback: str | None = None
    raw_input: str | None = None
    constraints: Constraints | None = None


class InterruptView(BaseModel):
    """Serializable view of a LangGraph clarification or approval interrupt."""

    model_config = ConfigDict(extra="allow")

    type: str
    request_id: str | None = None
    questions: list[ClarificationQuestion] = Field(default_factory=list)
    approval_id: str | None = None
    action: str | None = None
    params: dict[str, Any] | None = None
    round: int | None = None
    revision: int | None = None

    @classmethod
    def from_value(cls, value: Any) -> InterruptView:
        """Normalize a LangGraph interrupt object/dict into an InterruptView."""

        raw = getattr(value, "value", value)
        if isinstance(raw, cls):
            return raw
        if not isinstance(raw, dict):
            return cls(type="unknown", params={"value": str(raw)})
        data = {str(key): item for key, item in raw.items()}
        questions: list[ClarificationQuestion] = []
        raw_questions = data.get("questions")
        if isinstance(raw_questions, list):
            for question in raw_questions:
                if isinstance(question, ClarificationQuestion):
                    questions.append(question)
                elif isinstance(question, dict):
                    try:
                        questions.append(ClarificationQuestion.model_validate(question))
                    except Exception:
                        continue
        params = data.get("params")
        if not isinstance(params, dict):
            if isinstance(params, BaseModel):
                params = params.model_dump(mode="json")
            else:
                params = None
        return cls(
            type=str(data.get("type") or "unknown"),
            request_id=_optional_str(data.get("request_id")),
            questions=questions,
            approval_id=_optional_str(data.get("approval_id")),
            action=_optional_str(data.get("action")),
            params=dict(params) if isinstance(params, dict) else None,
            round=_optional_int(data.get("round")),
            revision=_optional_int(data.get("revision")),
        )


class TripView(BaseModel):
    """Current persisted graph state plus any pending interrupts for a trip."""

    trip_id: str
    thread_id: str
    request_id: str | None = None
    status: WorkflowStatus = WorkflowStatus.CLARIFYING
    next_node: str | None = None
    progress: float = 0.0
    revision: int = 1
    interrupts: list[InterruptView] = Field(default_factory=list)
    approval_status: ApprovalStatus | None = None
    request: TravelRequest | None = None
    itinerary: Itinerary | None = None
    validation: ValidationReport | None = None
    approval: ApprovalState | None = None
    runtime: RuntimeState | None = None
    evidence_count: int = 0
    candidate_count: int = 0


class TripSummary(BaseModel):
    """Lightweight persisted trip summary for history lists."""

    trip_id: str
    thread_id: str
    status: WorkflowStatus = WorkflowStatus.CLARIFYING
    progress: float = 0.0
    revision: int = 1
    approval_status: ApprovalStatus | None = None
    title: str = "未命名行程"
    raw_input: str | None = None
    origin: str | None = None
    destinations: list[str] = Field(default_factory=list)
    start_date: date | None = None
    end_date: date | None = None
    travelers: int | None = None
    trip_days: int | None = None
    budget_limit: float | None = None
    known_cost: float | None = None
    reference_cost: float | None = None
    currency: str = "CNY"
    package_available: bool = False
    updated_at: datetime | None = None


class PackageView(BaseModel):
    """Delivery package metadata produced by an approved save-itinerary write."""

    trip_id: str
    revision: int | None = None
    available: bool = True
    output_dir: str
    content_hash: str | None = None
    files: list[str] = Field(default_factory=list)
    manifest: dict[str, Any] | None = None
    file_entries: list[dict[str, Any]] = Field(default_factory=list)


def _optional_str(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _optional_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return None
    return None


__all__ = [
    "CreateTripRequest",
    "InterruptView",
    "PackageView",
    "ReplanRequest",
    "ResumeRequest",
    "TripSummary",
    "TripView",
]
