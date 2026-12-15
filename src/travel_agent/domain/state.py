"""Parent graph state with exactly eight top-level fields and explicit reducers."""

from __future__ import annotations

from typing import Annotated, Final, TypedDict, TypeVar, cast

from travel_agent.domain.models import (
    ApprovalState,
    Candidate,
    Evidence,
    EvidenceGap,
    Itinerary,
    RuntimeState,
    TravelRequest,
    ValidationIssue,
    ValidationReport,
)
from travel_agent.domain.protocols import ResearchTask

T = TypeVar("T")

STATE_FIELDS: Final[tuple[str, ...]] = (
    "request",
    "research_task",
    "evidence",
    "candidates",
    "itinerary",
    "validation",
    "approval",
    "runtime",
)


def replace(_current: T, new: T) -> T:
    """Overwrite reducer for non-append state fields."""

    return new


def merge_by_evidence_id(current: list[Evidence], new: list[Evidence]) -> list[Evidence]:
    """Append evidence and deduplicate by evidence_id; later entries win."""

    merged: dict[str, Evidence] = {}
    for item in [*current, *new]:
        merged[item.evidence_id] = item
    return list(merged.values())


def merge_by_provider_external_id(
    current: list[Candidate], new: list[Candidate]
) -> list[Candidate]:
    """Append candidates, dedupe by provider+external_id and union evidence_ids."""

    merged: dict[tuple[str, str], Candidate] = {}
    for candidate in [*current, *new]:
        existing = merged.get(candidate.key)
        if existing is None:
            merged[candidate.key] = candidate
            continue
        evidence_ids = list(dict.fromkeys([*existing.evidence_ids, *candidate.evidence_ids]))
        merged[candidate.key] = candidate.model_copy(update={"evidence_ids": evidence_ids})
    return list(merged.values())


def _merge_issues(
    current: list[ValidationIssue], new: list[ValidationIssue]
) -> list[ValidationIssue]:
    merged: dict[tuple[str, str], ValidationIssue] = {}
    for issue in [*current, *new]:
        merged[issue.key] = issue
    return list(merged.values())


def _merge_gaps(current: list[EvidenceGap], new: list[EvidenceGap]) -> list[EvidenceGap]:
    merged: dict[tuple[str, str], EvidenceGap] = {}
    for gap in [*current, *new]:
        merged[gap.key] = gap
    return list(merged.values())


def merge_by_issue_code_and_item_id(
    current: ValidationReport | None, new: ValidationReport | None
) -> ValidationReport | None:
    """Overwrite report metadata and merge problems by (code, item_id)."""

    if current is None:
        return new
    if new is None:
        return current

    hard_errors = _merge_issues(current.hard_errors, new.hard_errors)
    warnings = _merge_issues(current.warnings, new.warnings)

    new_error_keys = {issue.key for issue in new.hard_errors}
    new_warning_keys = {issue.key for issue in new.warnings} - new_error_keys
    warnings = [issue for issue in warnings if issue.key not in new_error_keys]
    hard_errors = [issue for issue in hard_errors if issue.key not in new_warning_keys]

    return new.model_copy(
        update={
            "hard_errors": hard_errors,
            "warnings": warnings,
            "evidence_gaps": _merge_gaps(current.evidence_gaps, new.evidence_gaps),
        }
    )


def merge_runtime(current: RuntimeState, new: RuntimeState) -> RuntimeState:
    """Overwrite runtime status/metrics while appending unique node trace entries."""

    trace = list(current.node_trace)
    seen = {(entry.node, entry.event, entry.timestamp, entry.detail) for entry in trace}
    for entry in new.node_trace:
        key = (entry.node, entry.event, entry.timestamp, entry.detail)
        if key not in seen:
            trace.append(entry)
            seen.add(key)
    return new.model_copy(update={"node_trace": trace})


class ParentState(TypedDict, total=False):
    """LangGraph parent state converged to eight top-level fields."""

    request: Annotated[TravelRequest, replace]
    research_task: Annotated[ResearchTask | None, replace]
    evidence: Annotated[list[Evidence], merge_by_evidence_id]
    candidates: Annotated[list[Candidate], merge_by_provider_external_id]
    itinerary: Annotated[Itinerary | None, replace]
    validation: Annotated[ValidationReport | None, merge_by_issue_code_and_item_id]
    approval: Annotated[ApprovalState | None, replace]
    runtime: Annotated[RuntimeState, merge_runtime]


def create_initial_state(request: TravelRequest) -> ParentState:
    """Create a complete initial parent state snapshot."""

    return ParentState(
        request=request,
        research_task=None,
        evidence=[],
        candidates=[],
        itinerary=None,
        validation=None,
        approval=None,
        runtime=RuntimeState(),
    )


def merge_parent_state(current: ParentState, update: ParentState) -> ParentState:
    """Apply a partial parent state update using each field's declared reducer."""

    result = cast(ParentState, dict(current))

    if "request" in update:
        result["request"] = update["request"]
    if "research_task" in update:
        result["research_task"] = update["research_task"]
    if "evidence" in update:
        result["evidence"] = merge_by_evidence_id(result.get("evidence", []), update["evidence"])
    if "candidates" in update:
        result["candidates"] = merge_by_provider_external_id(
            result.get("candidates", []), update["candidates"]
        )
    if "itinerary" in update:
        result["itinerary"] = update["itinerary"]
    if "validation" in update:
        result["validation"] = merge_by_issue_code_and_item_id(
            result.get("validation"), update["validation"]
        )
    if "approval" in update:
        result["approval"] = update["approval"]
    if "runtime" in update:
        previous_runtime = result.get("runtime")
        runtime = (
            merge_runtime(previous_runtime, update["runtime"])
            if previous_runtime is not None
            else update["runtime"]
        )
        result["runtime"] = runtime
    return result
