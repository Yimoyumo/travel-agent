"""Evidence, information-status and booking-claim validation rules."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime

from travel_agent.domain.enums import (
    ErrorLayer,
    EvidenceStatus,
    InformationStatus,
    ItineraryItemType,
)
from travel_agent.domain.models import (
    Candidate,
    Evidence,
    EvidenceGap,
    Itinerary,
    ValidationIssue,
)
from travel_agent.services.evidence import (
    check_candidate_evidence,
    detect_conflicts,
    index_evidence,
    is_evidence_fresh,
    is_stale,
)
from travel_agent.services.validation.helpers import (
    _capability_for_item,
    _issue,
    _status_matches_evidence,
    _status_requires_evidence,
)
from travel_agent.services.validation.options import ValidationOptions

_BOOKING_CLAIM_RE = re.compile(
    r"(已预订|已确认|已支付|已出票|预订成功|出票成功|\bconfirmed\b|\bbooked\b|\bpaid\b)",
    re.IGNORECASE,
)

_EVIDENCE_REQUIRED_KINDS: frozenset[ItineraryItemType] = frozenset(
    {
        ItineraryItemType.ATTRACTION,
        ItineraryItemType.HOTEL,
        ItineraryItemType.TICKET,
        ItineraryItemType.TRANSPORT,
    }
)


def _used_candidates(
    itinerary: Itinerary,
    candidates: Sequence[Candidate],
) -> list[Candidate]:
    """Return candidates actually referenced by an itinerary item."""

    referenced_keys = {
        (item.provider, item.external_id)
        for day in itinerary.days
        for item in day.items
        if item.provider is not None and item.external_id is not None
    }
    return [
        candidate
        for candidate in candidates
        if (candidate.provider, candidate.external_id) in referenced_keys
    ]


def _check_booking_claims(itinerary: Itinerary) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    texts: list[tuple[str | None, str, str]] = []
    if itinerary.title:
        texts.append((None, "行程标题", itinerary.title))
    for day in itinerary.days:
        if day.title:
            texts.append((f"day:{day.day}", f"第 {day.day} 天标题", day.title))
        for note in day.notes:
            texts.append((f"day:{day.day}", f"第 {day.day} 天备注", note))
        for item in day.items:
            texts.append((item.item_id, f"行程项 {item.title}", item.title))
            for note in item.notes:
                texts.append((item.item_id, f"行程项 {item.title} 备注", note))
    for item_id, label, text in texts:
        match = _BOOKING_CLAIM_RE.search(text)
        if match is None:
            continue
        issues.append(
            _issue(
                "unsupported_booking_claim",
                f"{label} 出现未经供应商确认的预订表述“{match.group(1)}”：{text}",
                ErrorLayer.SEMANTIC,
                item_id=item_id,
                suggested_fix="改为“待预订/需外部预订/待确认”，并保持 booking_status 为未预订",
            )
        )
    return issues


def _check_evidence_and_status(
    itinerary: Itinerary,
    evidence: Sequence[Evidence],
    candidates: Sequence[Candidate],
    *,
    now: datetime,
    options: ValidationOptions,
) -> tuple[list[ValidationIssue], list[ValidationIssue], list[EvidenceGap]]:
    hard_errors: list[ValidationIssue] = []
    warnings: list[ValidationIssue] = []
    gaps: list[EvidenceGap] = []
    evidence_by_id = index_evidence(evidence)
    max_age = options.default_evidence_max_age_seconds

    for day in itinerary.days:
        for item in day.items:
            item_id = item.item_id
            capability = _capability_for_item(item)
            requires_evidence = (
                item.kind in _EVIDENCE_REQUIRED_KINDS
                and item.information_status
                not in {
                    InformationStatus.USER_PROVIDED,
                    InformationStatus.ESTIMATED,
                    InformationStatus.UNAVAILABLE,
                }
            ) or _status_requires_evidence(item.information_status)

            linked: list[tuple[Evidence, bool]] = []
            missing_ids: list[str] = []
            for evidence_id in item.evidence_ids:
                referenced = evidence_by_id.get(evidence_id)
                if referenced is None:
                    missing_ids.append(evidence_id)
                    continue
                fresh = is_evidence_fresh(referenced, now=now, max_age_seconds=max_age)
                linked.append((referenced, fresh))
                if is_stale(referenced, now=now, max_age_seconds=max_age):
                    hard_errors.append(
                        _issue(
                            "stale_evidence",
                            f"行程项 {item.title} 引用的证据 {evidence_id} 已过期",
                            ErrorLayer.RESULT,
                            item_id=item_id,
                            evidence_ids=[evidence_id],
                            suggested_fix=f"重新查询 {item.title} 的最新证据",
                        )
                    )
                    gaps.append(
                        EvidenceGap(
                            code="stale_evidence",
                            item_id=item_id,
                            capability=referenced.capability,
                            description=f"行程项 {item.title} 的证据 {evidence_id} 已过期",
                            suggested_action=f"重新查询 {item.title} 的最新信息",
                        )
                    )
                elif referenced.status is EvidenceStatus.UNAVAILABLE:
                    hard_errors.append(
                        _issue(
                            "evidence_unavailable",
                            f"行程项 {item.title} 引用的证据 {evidence_id} 不可用",
                            ErrorLayer.RESULT,
                            item_id=item_id,
                            evidence_ids=[evidence_id],
                            suggested_fix=f"补查或降级处理 {item.title}",
                        )
                    )
                    gaps.append(
                        EvidenceGap(
                            code="evidence_unavailable",
                            item_id=item_id,
                            capability=referenced.capability,
                            description=f"行程项 {item.title} 的证据 {evidence_id} 不可用",
                            suggested_action=f"补查或标记为待确认：{item.title}",
                        )
                    )
                elif referenced.status is EvidenceStatus.CONFLICTING:
                    warnings.append(
                        _issue(
                            "source_conflict",
                            f"行程项 {item.title} 引用的证据 {evidence_id} 标记为冲突",
                            ErrorLayer.SEMANTIC,
                            item_id=item_id,
                            evidence_ids=[evidence_id],
                            suggested_fix="核对冲突证据并采用权威来源",
                        )
                    )

            if not item.evidence_ids:
                if requires_evidence:
                    hard_errors.append(
                        _issue(
                            "missing_evidence",
                            f"行程项 {item.title} 缺少证据引用",
                            ErrorLayer.RESULT,
                            item_id=item_id,
                            suggested_fix=f"补查 {item.title} 的供应商证据",
                        )
                    )
                    gaps.append(
                        EvidenceGap(
                            code="missing_evidence",
                            item_id=item_id,
                            capability=capability,
                            description=f"行程项 {item.title} 缺少证据引用",
                            suggested_action=(
                                f"补查 {item.title} 的 {capability.value} 证据"
                                if capability is not None
                                else f"补查 {item.title} 的证据"
                            ),
                        )
                    )
            elif missing_ids:
                hard_errors.append(
                    _issue(
                        "missing_evidence",
                        (
                            f"行程项 {item.title} 引用了不存在的证据: "
                            f"{', '.join(missing_ids)}"
                        ),
                        ErrorLayer.RESULT,
                        item_id=item_id,
                        evidence_ids=missing_ids,
                        suggested_fix=f"补查并补齐 {item.title} 的证据 {', '.join(missing_ids)}",
                    )
                )
                gaps.append(
                    EvidenceGap(
                        code="missing_evidence",
                        item_id=item_id,
                        capability=capability,
                        description=(
                            f"行程项 {item.title} 引用了不存在的证据 "
                            f"{', '.join(missing_ids)}"
                        ),
                        suggested_action=f"补查并补齐证据 {', '.join(missing_ids)}",
                    )
                )

            if item.evidence_ids and not _status_matches_evidence(
                item.information_status, linked
            ):
                hard_errors.append(
                    _issue(
                        "status_evidence_mismatch",
                        (
                            f"行程项 {item.title} 的信息状态 "
                            f"{item.information_status.value} 与引用证据不一致"
                        ),
                        ErrorLayer.SEMANTIC,
                        item_id=item_id,
                        evidence_ids=list(item.evidence_ids),
                        suggested_fix="根据证据状态修正信息状态（live_verified/cached_fresh 等）",
                    )
                )

    for gap in check_candidate_evidence(
        candidates,
        evidence,
        now=now,
        max_age_seconds=max_age,
    ):
        gaps.append(gap)
        hard_errors.append(
            _issue(
                gap.code,
                gap.description,
                ErrorLayer.RESULT,
                item_id=gap.item_id,
                suggested_fix=gap.suggested_action,
            )
        )

    for candidate in candidates:
        candidate_key = f"{candidate.provider}:{candidate.external_id}"
        linked_candidate: list[tuple[Evidence, bool]] = []
        for evidence_id in candidate.evidence_ids:
            referenced = evidence_by_id.get(evidence_id)
            if referenced is None:
                continue
            linked_candidate.append(
                (
                    referenced,
                    is_evidence_fresh(referenced, now=now, max_age_seconds=max_age),
                )
            )
        if candidate.evidence_ids and not _status_matches_evidence(
            candidate.information_status, linked_candidate
        ):
            hard_errors.append(
                _issue(
                    "status_evidence_mismatch",
                    (
                        f"候选 {candidate.name} 的信息状态 "
                        f"{candidate.information_status.value} 与引用证据不一致"
                    ),
                    ErrorLayer.SEMANTIC,
                    item_id=candidate_key,
                    evidence_ids=list(candidate.evidence_ids),
                    suggested_fix="根据证据状态修正候选的信息状态",
                )
            )

    conflicts = detect_conflicts(evidence)
    for conflict in conflicts:
        warnings.append(
            _issue(
                "source_conflict",
                conflict.message,
                ErrorLayer.SEMANTIC,
                evidence_ids=conflict.evidence_ids,
                suggested_fix=conflict.suggested_action,
            )
        )
    conflict_ids = {
        evidence_id
        for conflict in conflicts
        for evidence_id in conflict.evidence_ids
    }
    for evidence_item in evidence:
        if (
            evidence_item.status is EvidenceStatus.CONFLICTING
            and evidence_item.evidence_id not in conflict_ids
        ):
            warnings.append(
                _issue(
                    "source_conflict",
                    f"证据 {evidence_item.evidence_id} 标记为冲突状态",
                    ErrorLayer.SEMANTIC,
                    evidence_ids=[evidence_item.evidence_id],
                    suggested_fix="核对冲突来源并优先采用高优先级来源",
                )
            )
    return hard_errors, warnings, gaps
