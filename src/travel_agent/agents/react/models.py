"""Models and policy objects for bounded ReAct tool loops."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from pydantic import Field, model_validator

from travel_agent.domain.enums import Capability
from travel_agent.domain.models import Candidate, DomainModel, Evidence


class ReactActionType(StrEnum):
    """Action selected by a ReAct model step."""

    TOOL_CALL = "tool_call"
    FINISH = "finish"


class ReactAction(DomainModel):
    """Structured decision emitted by the ReAct model."""

    action: ReactActionType = Field(
        description=(
            "tool_call to invoke one tool from the available list; finish when evidence is "
            "sufficient or further calls cannot help."
        ),
    )
    tool_name: str | None = Field(
        default=None,
        description="Exact tool name copied from the available tools list; required for tool_call.",
    )
    params: dict[str, Any] = Field(
        default_factory=dict,
        description="Tool arguments matching the selected tool's JSON schema exactly.",
    )
    reason: str = Field(
        default="",
        description="Concise Chinese justification, including why stopping when action is finish.",
    )

    @model_validator(mode="after")
    def validate_tool_action(self) -> ReactAction:
        """Require a tool name for tool calls and one-step-only actions."""

        if self.action is ReactActionType.TOOL_CALL and not (self.tool_name or "").strip():
            raise ValueError("tool_call action requires tool_name")
        return self


class ReactPolicy(DomainModel):
    """Hard limits and capability whitelist for one bounded ReAct loop."""

    enabled: bool = True
    max_steps: int = Field(default=5, ge=1)
    max_tool_calls: int = Field(default=8, ge=1)
    timeout_seconds: float = Field(default=60.0, gt=0)
    max_consecutive_failures: int = Field(default=2, ge=1)
    max_no_progress_steps: int = Field(default=1, ge=1)
    allowed_capabilities: list[Capability] = Field(default_factory=list)


class ReactToolInfo(DomainModel):
    """Compact description of one whitelisted read-only tool."""

    name: str = Field(min_length=1)
    capability: Capability
    description: str = ""
    parameters_schema: dict[str, Any] = Field(default_factory=dict)


class ReactStep(DomainModel):
    """One recorded reason-action-observation step."""

    index: int = Field(ge=1)
    action: str
    tool_name: str | None = None
    capability: Capability | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    success: bool = False
    error: str | None = None
    new_evidence_count: int = Field(default=0, ge=0)
    new_candidate_count: int = Field(default=0, ge=0)
    observation: str = ""
    reason: str = ""


class ReactLoopOutcome(DomainModel):
    """New evidence, candidates and trace produced by one bounded loop."""

    evidence: list[Evidence] = Field(default_factory=list)
    candidates: list[Candidate] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    steps: list[ReactStep] = Field(default_factory=list)
    stop_reason: str = "finished"
    tool_calls: int = Field(default=0, ge=0)
    llm_calls: int = Field(default=0, ge=0)


@dataclass(slots=True)
class ReactLoopState:
    """Mutable view of the loop passed to prompt builders each iteration."""

    goal: str
    gaps: list[str]
    existing_evidence: list[Evidence] = field(default_factory=list)
    existing_candidates: list[Candidate] = field(default_factory=list)
    evidence: list[Evidence] = field(default_factory=list)
    candidates: list[Candidate] = field(default_factory=list)
    steps: list[ReactStep] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    available_tools: list[ReactToolInfo] = field(default_factory=list)
    remaining_steps: int = 0
    remaining_tool_calls: int = 0


__all__ = [
    "ReactAction",
    "ReactActionType",
    "ReactLoopOutcome",
    "ReactLoopState",
    "ReactPolicy",
    "ReactStep",
    "ReactToolInfo",
]
