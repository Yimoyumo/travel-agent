"""Validator Agent: deterministic gates plus independent semantic review."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date, datetime, timedelta

from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import Field

from travel_agent.agents.structured import invoke_structured_output
from travel_agent.domain.enums import (
    AgentRole,
    AgentStatus,
    CandidateType,
    Capability,
    ErrorLayer,
    ItineraryItemType,
    ValidationStatus,
)
from travel_agent.domain.models import (
    ApprovalState,
    Candidate,
    DomainModel,
    Evidence,
    EvidenceGap,
    Itinerary,
    TravelRequest,
    ValidationIssue,
    ValidationReport,
)
from travel_agent.domain.protocols import AgentError, AgentResult
from travel_agent.prompts import VALIDATOR_SEMANTIC_REVIEW
from travel_agent.services.metrics import MetricsRecorder
from travel_agent.services.validator import (
    ValidationOptions,
    validate_itinerary,
)


class SemanticFinding(DomainModel):
    """One independent semantic-review finding."""

    code: str = Field(min_length=1)
    message: str = Field(min_length=1)
    severity: str = "warning"
    item_id: str | None = None
    suggested_fix: str | None = None


class SemanticReviewOutput(DomainModel):
    """Structured output requested from an optional review model."""

    findings: list[SemanticFinding] = Field(default_factory=list)


class ValidatorPrivateState(DomainModel):
    """Validator-only intermediate review state kept out of ParentState."""

    deterministic_status: ValidationStatus = ValidationStatus.PASS
    semantic_hard_errors: list[ValidationIssue] = Field(default_factory=list)
    semantic_warnings: list[ValidationIssue] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class ValidatorAgent:
    """Combine deterministic validation with an independent semantic pass."""

    def __init__(
        self,
        model: BaseChatModel | None = None,
        *,
        options: ValidationOptions | None = None,
        metrics: MetricsRecorder | None = None,
    ) -> None:
        self.model = model
        self.options = options
        self.metrics = metrics

    def validate(
        self,
        itinerary: Itinerary,
        evidence: Sequence[Evidence] = (),
        candidates: Sequence[Candidate] = (),
        request: TravelRequest | None = None,
        *,
        now: datetime | None = None,
        approval: ApprovalState | None = None,
    ) -> ValidationReport:
        """Run deterministic checks and merge independent semantic findings."""

        del approval
        deterministic = validate_itinerary(
            itinerary,
            evidence=evidence,
            candidates=candidates,
            request=request,
            now=now,
            options=self.options,
        )
        semantic_hard, semantic_warnings, model_notes = self._semantic_review(
            itinerary,
            evidence,
            candidates,
            request,
        )
        private = ValidatorPrivateState(
            deterministic_status=deterministic.status,
            semantic_hard_errors=semantic_hard,
            semantic_warnings=semantic_warnings,
            notes=model_notes,
        )

        hard_errors = _dedupe_issues([*deterministic.hard_errors, *private.semantic_hard_errors])
        warnings = _dedupe_issues([*deterministic.warnings, *private.semantic_warnings])
        if request is not None and _missing_intercity_transport(
            request,
            evidence,
            candidates,
        ):
            if not any(issue.code == "missing_transport_evidence" for issue in hard_errors):
                hard_errors.append(
                    ValidationIssue(
                        code="missing_transport_evidence",
                        message="缺少城际交通证据，无法完成可靠排程",
                        layer=ErrorLayer.RESULT,
                        suggested_fix="重新查询城际交通并保留来源证据",
                    )
                )
        hard_errors = _dedupe_issues(hard_errors)
        hard_keys = {issue.key for issue in hard_errors}
        warnings = [issue for issue in warnings if issue.key not in hard_keys]

        gaps = list(_dedupe_gaps(deterministic.evidence_gaps))
        gap_keys = {(gap.code, gap.item_id or "", gap.capability) for gap in gaps}
        for issue in hard_errors:
            capability = _capability_for_issue(issue, itinerary, candidates)
            if capability is None:
                continue
            key = (issue.code, issue.item_id or "", capability)
            if key in gap_keys:
                continue
            gap_keys.add(key)
            gaps.append(
                EvidenceGap(
                    code=issue.code,
                    item_id=issue.item_id,
                    capability=capability,
                    description=issue.message,
                    suggested_action=issue.suggested_fix,
                )
            )
        gaps = _dedupe_gaps(gaps)

        if hard_errors:
            blocked = deterministic.status is ValidationStatus.BLOCKED or any(
                issue.code == "empty_itinerary" for issue in hard_errors
            )
            status = ValidationStatus.BLOCKED if blocked else ValidationStatus.NEEDS_REPAIR
        elif deterministic.status is ValidationStatus.BLOCKED:
            status = ValidationStatus.BLOCKED
        else:
            status = ValidationStatus.PASS

        actions = list(deterministic.suggested_actions)
        for issue in [*hard_errors, *warnings]:
            if issue.suggested_fix and issue.suggested_fix not in actions:
                actions.append(issue.suggested_fix)
        for gap in gaps:
            if gap.suggested_action and gap.suggested_action not in actions:
                actions.append(gap.suggested_action)

        return deterministic.model_copy(
            update={
                "status": status,
                "hard_errors": hard_errors,
                "warnings": warnings,
                "evidence_gaps": gaps,
                "suggested_actions": actions,
                "reviewed_at": deterministic.reviewed_at,
            }
        )

    def review(
        self,
        itinerary: Itinerary,
        evidence: list[Evidence],
        candidates: list[Candidate],
        request: TravelRequest,
        *,
        now: datetime | None = None,
    ) -> AgentResult:
        """Return the structured AgentResult envelope around the report."""

        report = self.validate(
            itinerary,
            evidence,
            candidates,
            request,
            now=now,
        )
        if report.status is ValidationStatus.PASS:
            status = AgentStatus.SUCCESS
            next_node: str | None = "request_approval"
        elif report.status is ValidationStatus.BLOCKED:
            status = AgentStatus.BLOCKED
            next_node = None
        else:
            status = AgentStatus.PARTIAL
            next_node = "repair"

        errors = [
            AgentError(
                layer=issue.layer,
                code=issue.code,
                message=issue.message,
                item_id=issue.item_id,
            )
            for issue in report.hard_errors
        ]
        warnings = [issue.message for issue in report.warnings]
        return AgentResult(
            agent=AgentRole.VALIDATOR,
            status=status,
            task_id=itinerary.trip_id,
            itinerary=itinerary,
            validation=report,
            warnings=warnings,
            errors=errors,
            next_node=next_node,
        )

    def _semantic_review(
        self,
        itinerary: Itinerary,
        evidence: Sequence[Evidence],
        candidates: Sequence[Candidate],
        request: TravelRequest | None,
    ) -> tuple[list[ValidationIssue], list[ValidationIssue], list[str]]:
        del evidence, candidates
        hard_errors: list[ValidationIssue] = []
        warnings: list[ValidationIssue] = []
        notes: list[str] = []

        if request is not None:
            constraints = request.constraints
            if constraints.destinations:
                missing_destinations = [
                    item for item in constraints.destinations if item not in itinerary.destinations
                ]
                if missing_destinations:
                    hard_errors.append(
                        ValidationIssue(
                            code="destination_mismatch",
                            message=(
                                "行程目的地缺少用户约束中的城市: "
                                + ", ".join(missing_destinations)
                            ),
                            layer=ErrorLayer.SEMANTIC,
                            suggested_fix="按用户确认的目的地城市重新生成行程",
                        )
                    )
            date_range = constraints.date_range or itinerary.date_range
            if date_range is not None:
                expected: list[date] = []
                cursor = date_range.start_date
                while cursor <= date_range.end_date:
                    expected.append(cursor)
                    cursor += timedelta(days=1)
                existing_dates = {day.date for day in itinerary.days}
                for missing_date in expected:
                    if missing_date not in existing_dates:
                        hard_errors.append(
                            ValidationIssue(
                                code="missing_itinerary_day",
                                message=f"缺少 {missing_date.isoformat()} 的行程安排",
                                layer=ErrorLayer.SEMANTIC,
                                item_id=f"day:{missing_date.isoformat()}",
                                suggested_fix=f"补充 {missing_date.isoformat()} 的行程安排",
                            )
                        )

        for day in itinerary.days:
            if not day.items:
                warnings.append(
                    ValidationIssue(
                        code="empty_day",
                        message=f"第 {day.day} 天没有任何安排",
                        layer=ErrorLayer.SEMANTIC,
                        item_id=f"day:{day.day}",
                        suggested_fix="为当天补充景点或自由活动安排",
                    )
                )

        model_result = self._model_review(itinerary, request)
        if model_result is not None:
            output, notes = model_result
            seen_semantic: set[tuple[str, str]] = set()
            for finding in output.findings:
                issue = ValidationIssue(
                    code=f"semantic_{finding.code}",
                    message=finding.message,
                    layer=ErrorLayer.SEMANTIC,
                    item_id=finding.item_id,
                    suggested_fix=finding.suggested_fix,
                )
                dedupe_key = _semantic_dedupe_key(issue)
                if dedupe_key in seen_semantic:
                    continue
                seen_semantic.add(dedupe_key)
                if finding.severity.strip().lower() in {"hard", "error", "hard_error"}:
                    hard_errors.append(issue)
                else:
                    warnings.append(issue)

        return hard_errors, warnings, notes

    def _model_review(
        self,
        itinerary: Itinerary,
        request: TravelRequest | None,
    ) -> tuple[SemanticReviewOutput, list[str]] | None:
        if self.model is None:
            return None
        prompt = VALIDATOR_SEMANTIC_REVIEW.render(
            itinerary=itinerary.model_dump_json(),
            request=request.model_dump_json() if request is not None else "无",
        )
        output, error = invoke_structured_output(
            self.model,
            SemanticReviewOutput,
            prompt,
            name="validator.semantic_review",
            node="validator",
            metrics=self.metrics,
            metadata={"trip_id": itinerary.trip_id, "revision": itinerary.revision},
        )
        if output is None:
            reason = error or "未知错误"
            return SemanticReviewOutput(), [
                f"语义模型审查不可用，已回退确定性审查: {reason}"
            ]
        return output, [f"model semantic findings: {len(output.findings)}"]


_DAY_PATTERN = re.compile(r"第\s*(\d+)\s*天")

_SEMANTIC_BUCKET_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "weather",
        (
            "weather",
            "rain",
            "outdoor",
            "backup",
            "雨",
            "雪",
            "天气",
            "户外",
            "室内",
            "攻略",
        ),
    ),
    (
        "transit",
        (
            "transit",
            "buffer",
            "transfer",
            "route",
            "通勤",
            "换乘",
            "缓冲",
            "路线",
            "到站",
        ),
    ),
    (
        "accommodation",
        ("accommodation", "hotel", "住宿", "酒店", "房型"),
    ),
    (
        "budget",
        ("budget", "预算", "费用", "金额", "超支"),
    ),
    (
        "opening_hours",
        ("opening", "closure", "monday", "开放", "闭馆", "周一", "预约"),
    ),
    (
        "link",
        ("link", "url", "链接", "协议", "域名"),
    ),
    (
        "evidence_status",
        ("stale", "evidence", "status", "证据", "状态", "过期"),
    ),
)


def _semantic_bucket(issue: ValidationIssue) -> str:
    """Map a semantic finding to a coarse issue family for deduplication."""

    text = f"{issue.code} {issue.message}".casefold()
    for bucket, keywords in _SEMANTIC_BUCKET_KEYWORDS:
        if any(keyword in text for keyword in keywords):
            return bucket
    return issue.code


def _semantic_dedupe_key(issue: ValidationIssue) -> tuple[str, str]:
    """Build a stable scope key so repeated model findings collapse."""

    scope = issue.item_id or ""
    if not scope:
        match = _DAY_PATTERN.search(issue.message)
        if match is not None:
            scope = f"day:{match.group(1)}"
    return scope, _semantic_bucket(issue)


def _missing_intercity_transport(
    request: TravelRequest,
    evidence: Sequence[Evidence],
    candidates: Sequence[Candidate],
) -> bool:
    constraints = request.constraints
    if not (
        constraints.origin
        and constraints.destinations
        and constraints.origin not in constraints.destinations
    ):
        return False
    if any(item.capability is Capability.TRAIN for item in evidence):
        return False
    return not any(
        candidate.category is CandidateType.INTERCITY_TRANSPORT
        for candidate in candidates
    )


def _capability_for_item_kind(kind: ItineraryItemType) -> Capability | None:
    mapping = {
        ItineraryItemType.ATTRACTION: Capability.POI,
        ItineraryItemType.TRANSPORT: Capability.TRAIN,
        ItineraryItemType.HOTEL: Capability.HOTEL,
        ItineraryItemType.TICKET: Capability.TICKET,
    }
    return mapping.get(kind)


def _capability_for_issue(
    issue: ValidationIssue,
    itinerary: Itinerary,
    candidates: Sequence[Candidate],
) -> Capability | None:
    if issue.code == "missing_transport_evidence":
        return Capability.TRAIN
    if issue.code == "opening_hours_conflict":
        for day in itinerary.days:
            for item in day.items:
                if item.item_id == issue.item_id:
                    return _capability_for_item_kind(item.kind)
        return Capability.POI
    if issue.code == "budget_overrun":
        has_hotel = any(
            item.kind is ItineraryItemType.HOTEL
            for day in itinerary.days
            for item in day.items
        ) or any(candidate.category is CandidateType.HOTEL for candidate in candidates)
        if has_hotel:
            return Capability.HOTEL
        items = [item for day in itinerary.days for item in day.items]
        if items:
            top = max(items, key=lambda item: item.cost)
            mapped = _capability_for_item_kind(top.kind)
            if mapped is not None:
                return mapped
        return Capability.POI
    return None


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


__all__ = [
    "SemanticFinding",
    "SemanticReviewOutput",
    "ValidatorAgent",
    "ValidatorPrivateState",
]
