"""Structured communication protocols between agents."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field

from travel_agent.domain.enums import (
    AgentRole,
    AgentStatus,
    Capability,
    ErrorLayer,
    EvalTaskCategory,
    ResearchStatus,
)
from travel_agent.domain.models import (
    ApprovalRequest,
    BudgetRange,
    Candidate,
    ClarificationQuestion,
    DateRange,
    DomainModel,
    Evidence,
    Itinerary,
    Metrics,
    ValidationReport,
    new_id,
    utc_now,
)


class FreshnessRequirement(DomainModel):
    """Maximum acceptable age for one capability's data."""

    capability: Capability
    max_age_seconds: int = Field(ge=0)


class ResearchTask(DomainModel):
    """Structured query plan dispatched from planner to research agent."""

    task_id: str = Field(default_factory=lambda: new_id("research"), min_length=1)
    destinations: list[str] = Field(min_length=1)
    date_range: DateRange
    origin: str = Field(min_length=1)
    travelers: int = Field(default=1, ge=1)
    budget_range: BudgetRange | None = None
    interests: list[str] = Field(default_factory=list)
    required_capabilities: list[Capability] = Field(default_factory=list)
    tool_budget: int = Field(default=20, ge=1)
    freshness_requirements: list[FreshnessRequirement] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utc_now)


class ResearchResult(DomainModel):
    """Structured research agent response with candidates, evidence and failures."""

    task_id: str | None = None
    status: ResearchStatus
    candidates: list[Candidate] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    failed_capabilities: list[Capability] = Field(default_factory=list)
    fetched_at: datetime = Field(default_factory=utc_now)


class AgentError(DomainModel):
    """Structured error with a unified error layer."""

    layer: ErrorLayer
    code: str = Field(min_length=1)
    message: str = Field(min_length=1)
    retryable: bool = False
    capability: Capability | None = None
    item_id: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class AgentResult(DomainModel):
    """Structured envelope returned by planner, research or validator agents."""

    agent: AgentRole
    status: AgentStatus = AgentStatus.SUCCESS
    task_id: str | None = None
    research_task: ResearchTask | None = None
    research_result: ResearchResult | None = None
    itinerary: Itinerary | None = None
    validation: ValidationReport | None = None
    approval_request: ApprovalRequest | None = None
    clarification_questions: list[ClarificationQuestion] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    errors: list[AgentError] = Field(default_factory=list)
    next_node: str | None = None
    metrics: Metrics | None = None
    trace_id: str | None = None
    created_at: datetime = Field(default_factory=utc_now)


class EvalTask(DomainModel):
    """One fixed evaluation task definition."""

    task_id: str = Field(min_length=1)
    category: EvalTaskCategory
    input_text: str = Field(min_length=1)
    expectations: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)


class EvalResult(DomainModel):
    """Per-task evaluation record covering completion, cost and error layer."""

    task_id: str = Field(min_length=1)
    category: EvalTaskCategory = EvalTaskCategory.NORMAL
    completed: bool
    agent_rounds: int = Field(default=0, ge=0)
    tool_calls: int = Field(default=0, ge=0)
    elapsed_ms: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    failure_reason: str | None = None
    error_layer: ErrorLayer | None = None
    duplicate_tool_calls: int = Field(default=0, ge=0)
    repair_count: int = Field(default=0, ge=0)
    approval_rounds: int = Field(default=0, ge=0)
    metadata: dict[str, Any] = Field(default_factory=dict)
