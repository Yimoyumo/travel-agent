"""Shared issue, deduplication and status-matching helpers for validation."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

from travel_agent.domain.enums import (
    Capability,
    ErrorLayer,
    EvidenceStatus,
    InformationStatus,
    ItineraryItemType,
)
from travel_agent.domain.models import (
    Evidence,
    EvidenceGap,
    ItineraryItem,
    ValidationIssue,
    utc_now,
)


def _resolved_now(now: datetime | None) -> datetime:
    current = now if now is not None else utc_now()
    if current.tzinfo is None or current.utcoffset() is None:
        return current.replace(tzinfo=UTC)
    return current


def _issue(
    code: str,
    message: str,
    layer: ErrorLayer,
    *,
    item_id: str | None = None,
    evidence_ids: Sequence[str] = (),
    suggested_fix: str | None = None,
) -> ValidationIssue:
    return ValidationIssue(
        code=code,
        message=message,
        layer=layer,
        item_id=item_id,
        evidence_ids=list(evidence_ids),
        suggested_fix=suggested_fix,
    )


def _capability_for_item(item: ItineraryItem) -> Capability | None:
    mapping = {
        ItineraryItemType.ATTRACTION: Capability.POI,
        ItineraryItemType.TRANSPORT: Capability.TRAIN,
        ItineraryItemType.HOTEL: Capability.HOTEL,
        ItineraryItemType.TICKET: Capability.TICKET,
    }
    return mapping.get(item.kind)


def _status_requires_evidence(status: InformationStatus) -> bool:
    return status in {
        InformationStatus.LIVE_VERIFIED,
        InformationStatus.CACHED_FRESH,
    }


def _status_matches_evidence(
    status: InformationStatus,
    linked: Sequence[tuple[Evidence, bool]],
) -> bool:
    if status is InformationStatus.LIVE_VERIFIED:
        return any(
            fresh and evidence.status is EvidenceStatus.LIVE for evidence, fresh in linked
        )
    if status is InformationStatus.CACHED_FRESH:
        return any(
            fresh and evidence.status is EvidenceStatus.CACHED for evidence, fresh in linked
        )
    if status is InformationStatus.STALE:
        return any(not fresh for _, fresh in linked)
    if status is InformationStatus.CONFLICTING:
        return any(
            evidence.status is EvidenceStatus.CONFLICTING for evidence, _ in linked
        )
    return True


def _dedupe_issues(issues: Sequence[ValidationIssue]) -> list[ValidationIssue]:
    seen: set[tuple[str, str | None, tuple[str, ...]]] = set()
    result: list[ValidationIssue] = []
    for issue in issues:
        key = (issue.code, issue.item_id, tuple(issue.evidence_ids))
        if key not in seen:
            seen.add(key)
            result.append(issue)
    return result


def _dedupe_gaps(gaps: Sequence[EvidenceGap]) -> list[EvidenceGap]:
    seen: set[tuple[str, str | None, str]] = set()
    result: list[EvidenceGap] = []
    for gap in gaps:
        key = (gap.code, gap.item_id, gap.description)
        if key not in seen:
            seen.add(key)
            result.append(gap)
    return result


def _collect_actions(
    hard_errors: Sequence[ValidationIssue],
    warnings: Sequence[ValidationIssue],
    gaps: Sequence[EvidenceGap],
) -> list[str]:
    actions: list[str] = []
    for issue in [*hard_errors, *warnings]:
        if issue.suggested_fix and issue.suggested_fix not in actions:
            actions.append(issue.suggested_fix)
    for gap in gaps:
        if gap.suggested_action and gap.suggested_action not in actions:
            actions.append(gap.suggested_action)
    return actions
