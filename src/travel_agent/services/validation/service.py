"""Itinerary validation orchestration and report assembly."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from travel_agent.domain.enums import ErrorLayer, Pace, ValidationStatus
from travel_agent.domain.models import (
    Candidate,
    Constraints,
    DateRange,
    Evidence,
    EvidenceGap,
    Itinerary,
    TravelRequest,
    ValidationIssue,
    ValidationReport,
)
from travel_agent.services.scheduling.checks import check_schedule
from travel_agent.services.validation.budget import _check_budget
from travel_agent.services.validation.evidence import (
    _check_booking_claims,
    _check_evidence_and_status,
    _used_candidates,
)
from travel_agent.services.validation.helpers import (
    _collect_actions,
    _dedupe_gaps,
    _dedupe_issues,
    _issue,
    _resolved_now,
)
from travel_agent.services.validation.links import _check_links
from travel_agent.services.validation.options import ValidationOptions
from travel_agent.services.validation.weather import _check_weather


def validate_itinerary(
    itinerary: Itinerary,
    *,
    evidence: Sequence[Evidence] = (),
    candidates: Sequence[Candidate] = (),
    constraints: Constraints | None = None,
    request: TravelRequest | None = None,
    pace: Pace | None = None,
    now: datetime | None = None,
    options: ValidationOptions | None = None,
) -> ValidationReport:
    """Run all deterministic hard-constraint and soft-warning checks."""

    opts = options or ValidationOptions()
    resolved_now = _resolved_now(now)
    effective_constraints = constraints
    if effective_constraints is None and request is not None:
        effective_constraints = request.constraints

    travelers = 1
    effective_limit = itinerary.budget.limit
    effective_pace = pace or Pace.BALANCED
    effective_date_range: DateRange | None = itinerary.date_range
    if effective_constraints is not None:
        if effective_constraints.travelers is not None:
            travelers = effective_constraints.travelers
        if effective_constraints.budget_range is not None:
            effective_limit = effective_constraints.budget_range.max_amount
        effective_pace = pace or effective_constraints.pace or Pace.BALANCED
        if effective_constraints.date_range is not None:
            effective_date_range = effective_constraints.date_range

    hard_errors: list[ValidationIssue] = []
    warnings: list[ValidationIssue] = []
    gaps: list[EvidenceGap] = []
    active_candidates = _used_candidates(itinerary, candidates)

    if (
        effective_constraints is not None
        and effective_constraints.date_range is not None
        and itinerary.date_range is not None
        and itinerary.date_range != effective_constraints.date_range
    ):
        hard_errors.append(
            _issue(
                "date_range_mismatch",
                (
                    f"行程日期范围 {itinerary.date_range.start_date.isoformat()} 至 "
                    f"{itinerary.date_range.end_date.isoformat()} 与用户约束 "
                    f"{effective_constraints.date_range.start_date.isoformat()} 至 "
                    f"{effective_constraints.date_range.end_date.isoformat()} 不一致"
                ),
                ErrorLayer.PARAMETER,
                suggested_fix="按用户确认的出行日期范围调整行程日期",
            )
        )

    hard_errors.extend(
        _check_budget(
            itinerary,
            travelers=travelers,
            limit=effective_limit,
            tolerance=opts.budget_tolerance,
        )
    )

    schedule_report = check_schedule(
        itinerary,
        evidence=evidence,
        pace=effective_pace,
        date_range=effective_date_range,
        options=opts.schedule_options,
    )
    hard_errors.extend(schedule_report.hard_errors)
    warnings.extend(schedule_report.warnings)

    evidence_errors, evidence_warnings, evidence_gaps = _check_evidence_and_status(
        itinerary,
        evidence,
        active_candidates,
        now=resolved_now,
        options=opts,
    )
    hard_errors.extend(evidence_errors)
    warnings.extend(evidence_warnings)
    gaps.extend(evidence_gaps)

    hard_errors.extend(_check_booking_claims(itinerary))
    hard_errors.extend(
        _check_links(itinerary, evidence, active_candidates, options=opts)
    )
    warnings.extend(
        _check_weather(
            itinerary,
            evidence,
            now=resolved_now,
            options=opts,
        )
    )

    deduped_errors = _dedupe_issues(hard_errors)
    deduped_warnings = _dedupe_issues(warnings)
    error_keys = {(issue.code, issue.item_id) for issue in deduped_errors}
    deduped_warnings = [
        issue
        for issue in deduped_warnings
        if (issue.code, issue.item_id) not in error_keys
    ]
    deduped_gaps = _dedupe_gaps(gaps)

    if deduped_errors:
        blocked = any(issue.code == "empty_itinerary" for issue in deduped_errors)
        status = ValidationStatus.BLOCKED if blocked else ValidationStatus.NEEDS_REPAIR
    else:
        status = ValidationStatus.PASS

    return ValidationReport(
        status=status,
        revision=itinerary.revision,
        hard_errors=deduped_errors,
        warnings=deduped_warnings,
        evidence_gaps=deduped_gaps,
        suggested_actions=_collect_actions(
            deduped_errors,
            deduped_warnings,
            deduped_gaps,
        ),
        reviewed_at=resolved_now,
    )


validate = validate_itinerary
