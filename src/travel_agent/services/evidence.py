"""Deterministic evidence freshness, conflict detection and source merging."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime, tzinfo
from typing import Any

from pydantic import Field

from travel_agent.domain.enums import (
    CandidateType,
    Capability,
    EvidenceStatus,
    InformationStatus,
)
from travel_agent.domain.models import (
    Candidate,
    DomainModel,
    Evidence,
    EvidenceGap,
    utc_now,
)
from travel_agent.domain.protocols import FreshnessRequirement

# Higher score wins when two sources describe the same logical subject.
DEFAULT_SOURCE_PRIORITY: dict[str, int] = {
    "12306": 100,
    "rail12306": 100,
    "mcp.pianam.cn": 100,
    "amap": 90,
    "gaode": 90,
    "fliggy": 85,
    "trip": 80,
    "trip.com": 80,
    "ctrip": 75,
    "tavily": 40,
    "web": 30,
}

_STATUS_RANK: dict[EvidenceStatus, int] = {
    EvidenceStatus.LIVE: 5,
    EvidenceStatus.CACHED: 4,
    EvidenceStatus.ESTIMATED: 3,
    EvidenceStatus.CONFLICTING: 2,
    EvidenceStatus.UNAVAILABLE: 1,
}

_IGNORED_CONFLICT_FIELDS: frozenset[str] = frozenset(
    {
        "fetched_at",
        "updated_at",
        "timestamp",
        "raw_hash",
        "source_url",
        "action_url",
        "url",
        "link_type",
        "query",
    }
)


class EvidenceConflict(DomainModel):
    """Two or more evidence records disagree about the same subject."""

    capability: Capability
    subject: str
    evidence_ids: list[str] = Field(default_factory=list)
    fields: list[str] = Field(default_factory=list)
    message: str = Field(min_length=1)
    suggested_action: str | None = None


def _ensure_aware(value: datetime, default_tz: tzinfo = UTC) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=default_tz)
    return value


def _resolved_now(now: datetime | None) -> datetime:
    return _ensure_aware(now if now is not None else utc_now())


def evidence_age_seconds(evidence: Evidence, *, now: datetime | None = None) -> float:
    """Return the age of evidence in seconds relative to ``now``."""

    fetched = _ensure_aware(evidence.fetched_at)
    current = _ensure_aware(now if now is not None else utc_now())
    return (current - fetched).total_seconds()


def effective_max_age_seconds(
    evidence: Evidence,
    *,
    max_age_seconds: int | None = None,
    requirement: FreshnessRequirement | None = None,
) -> int | None:
    """Resolve the strictest applicable max-age for an evidence record."""

    candidates: list[int] = []
    if max_age_seconds is not None:
        candidates.append(max_age_seconds)
    if requirement is not None and requirement.capability is evidence.capability:
        candidates.append(requirement.max_age_seconds)
    if evidence.ttl is not None:
        candidates.append(evidence.ttl)
    if not candidates:
        return None
    return min(candidates)


def is_stale(
    evidence: Evidence,
    *,
    now: datetime | None = None,
    max_age_seconds: int | None = None,
    requirement: FreshnessRequirement | None = None,
) -> bool:
    """Return whether evidence has exceeded its TTL or freshness requirement."""

    max_age = effective_max_age_seconds(
        evidence,
        max_age_seconds=max_age_seconds,
        requirement=requirement,
    )
    if max_age is None:
        return False
    return evidence_age_seconds(evidence, now=now) > max_age


def is_evidence_fresh(
    evidence: Evidence,
    *,
    now: datetime | None = None,
    max_age_seconds: int | None = None,
    requirement: FreshnessRequirement | None = None,
) -> bool:
    """Fresh evidence is usable, not unavailable/conflicting and within its TTL."""

    if evidence.status in {EvidenceStatus.UNAVAILABLE, EvidenceStatus.CONFLICTING}:
        return False
    return not is_stale(
        evidence,
        now=now,
        max_age_seconds=max_age_seconds,
        requirement=requirement,
    )


def information_status_for_evidence(
    evidence: Evidence,
    *,
    now: datetime | None = None,
    max_age_seconds: int | None = None,
    requirement: FreshnessRequirement | None = None,
) -> InformationStatus:
    """Map an evidence record to the user-facing information status."""

    if evidence.status is EvidenceStatus.CONFLICTING:
        return InformationStatus.CONFLICTING
    if evidence.status is EvidenceStatus.UNAVAILABLE:
        return InformationStatus.UNAVAILABLE
    if evidence.status is EvidenceStatus.ESTIMATED:
        return InformationStatus.ESTIMATED
    if is_stale(
        evidence,
        now=now,
        max_age_seconds=max_age_seconds,
        requirement=requirement,
    ):
        return InformationStatus.STALE
    if evidence.status is EvidenceStatus.LIVE:
        return InformationStatus.LIVE_VERIFIED
    return InformationStatus.CACHED_FRESH


def source_priority(
    provider: str,
    priorities: Mapping[str, int] | None = None,
) -> int:
    """Return deterministic source priority for a provider name."""

    table = priorities if priorities is not None else DEFAULT_SOURCE_PRIORITY
    normalized = provider.strip().casefold()
    for key, value in table.items():
        if key.casefold() == normalized:
            return value
    return 10


def evidence_subject(evidence: Evidence) -> str:
    """Build a stable logical subject key used for conflicts and merging."""

    data = evidence.data
    identity_keys = (
        "entity_id",
        "external_id",
        "poi_id",
        "hotel_id",
        "train_no",
        "flight_no",
        "id",
        "name",
        "title",
    )
    for key in identity_keys:
        value = data.get(key)
        if isinstance(value, (str, int, float)) and str(value).strip():
            return f"{key}:{str(value).strip().casefold()}"
    query = evidence.query.strip().casefold()
    if query:
        return f"query:{query}"
    return f"evidence:{evidence.evidence_id}"


def index_evidence(evidence: Iterable[Evidence]) -> dict[str, Evidence]:
    """Index evidence by id; later records replace earlier ones."""

    return {item.evidence_id: item for item in evidence}


def _canonical_value(value: Any) -> str:
    if isinstance(value, bool):
        return f"bool:{value}"
    if isinstance(value, (int, float)):
        return f"number:{float(value):.10f}"
    if isinstance(value, dict):
        items = sorted((str(k), _canonical_value(v)) for k, v in value.items())
        return "{" + ",".join(f"{k}:{v}" for k, v in items) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_canonical_value(v) for v in value) + "]"
    return f"str:{value}"


def _values_equal(left: Any, right: Any) -> bool:
    return _canonical_value(left) == _canonical_value(right)


def detect_conflicts(
    evidence: Sequence[Evidence],
    *,
    ignored_fields: Iterable[str] | None = None,
) -> list[EvidenceConflict]:
    """Detect field-level disagreements among evidence with the same subject."""

    ignored = set(_IGNORED_CONFLICT_FIELDS)
    if ignored_fields is not None:
        ignored.update(ignored_fields)

    grouped: dict[tuple[Capability, str], list[Evidence]] = {}
    for item in evidence:
        key = (item.capability, evidence_subject(item))
        grouped.setdefault(key, []).append(item)

    conflicts: list[EvidenceConflict] = []
    for (capability, subject), group in grouped.items():
        if len(group) < 2:
            continue
        evidence_ids = list(dict.fromkeys(item.evidence_id for item in group))
        if len(evidence_ids) < 2:
            continue
        fields: set[str] = set()
        for index, left in enumerate(group):
            for right in group[index + 1 :]:
                if left.evidence_id == right.evidence_id:
                    continue
                common_keys = (set(left.data) & set(right.data)) - ignored
                for field_name in common_keys:
                    if not _values_equal(left.data[field_name], right.data[field_name]):
                        fields.add(field_name)
        if not fields:
            continue
        ordered_fields = sorted(fields)
        conflicts.append(
            EvidenceConflict(
                capability=capability,
                subject=subject,
                evidence_ids=evidence_ids,
                fields=ordered_fields,
                message=(
                    f"来源对 {subject} 的 {', '.join(ordered_fields)} 描述不一致"
                    f"（证据: {', '.join(evidence_ids)}）"
                ),
                suggested_action="核对冲突来源，按来源优先级采用权威数据并刷新证据",
            )
        )
    return conflicts


def find_conflicts(
    evidence: Sequence[Evidence],
    *,
    ignored_fields: Iterable[str] | None = None,
) -> list[EvidenceConflict]:
    """Alias for :func:`detect_conflicts`."""

    return detect_conflicts(evidence, ignored_fields=ignored_fields)


def merge_evidence_by_source_priority(
    evidence: Sequence[Evidence],
    *,
    priorities: Mapping[str, int] | None = None,
) -> list[Evidence]:
    """Merge duplicate evidence, preferring higher-priority and fresher sources.

    Records are first deduplicated by ``evidence_id`` (latest fetch wins), then
    grouped by logical subject. For each subject the winner is chosen by source
    priority, evidence status rank, fetch timestamp and finally evidence id so
    that the ordering is completely deterministic.
    """

    by_id: dict[str, Evidence] = {}
    for item in evidence:
        existing = by_id.get(item.evidence_id)
        if existing is None or _ensure_aware(item.fetched_at) >= _ensure_aware(
            existing.fetched_at
        ):
            by_id[item.evidence_id] = item
    deduped = list(by_id.values())

    grouped: dict[tuple[Capability, str], list[Evidence]] = {}
    order: list[tuple[Capability, str]] = []
    for item in deduped:
        key = (item.capability, evidence_subject(item))
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(item)

    merged: list[Evidence] = []
    for key in order:
        group = grouped[key]

        def _rank(item: Evidence) -> tuple[int, int, float, str]:
            return (
                source_priority(item.provider, priorities),
                _STATUS_RANK[item.status],
                _ensure_aware(item.fetched_at).timestamp(),
                item.evidence_id,
            )

        merged.append(max(group, key=_rank))
    return merged


def merge_evidence(
    evidence: Sequence[Evidence],
    *,
    priorities: Mapping[str, int] | None = None,
) -> list[Evidence]:
    """Alias for :func:`merge_evidence_by_source_priority`."""

    return merge_evidence_by_source_priority(evidence, priorities=priorities)


def capability_for_candidate_type(candidate_type: CandidateType) -> Capability:
    """Map a candidate category to the capability expected in evidence."""

    mapping = {
        CandidateType.ATTRACTION: Capability.POI,
        CandidateType.INTERCITY_TRANSPORT: Capability.TRAIN,
        CandidateType.LOCAL_TRANSPORT: Capability.ROUTE,
        CandidateType.HOTEL: Capability.HOTEL,
        CandidateType.TICKET: Capability.TICKET,
        CandidateType.OTHER: Capability.WEB,
    }
    return mapping[candidate_type]


def check_candidate_evidence(
    candidates: Sequence[Candidate],
    evidence: Sequence[Evidence],
    *,
    now: datetime | None = None,
    max_age_seconds: int | None = None,
    requirement: FreshnessRequirement | None = None,
) -> list[EvidenceGap]:
    """Check that every candidate's evidence references exist and are fresh."""

    index = index_evidence(evidence)
    resolved_now = _resolved_now(now)
    gaps: list[EvidenceGap] = []
    for candidate in candidates:
        candidate_key = f"{candidate.provider}:{candidate.external_id}"
        capability = capability_for_candidate_type(candidate.category)
        if not candidate.evidence_ids:
            gaps.append(
                EvidenceGap(
                    code="missing_evidence",
                    item_id=candidate_key,
                    capability=capability,
                    description=f"候选 {candidate.name} 缺少证据引用",
                    suggested_action=f"补查 {candidate.name} 的 {capability.value} 证据",
                )
            )
            continue
        seen_missing: set[str] = set()
        for evidence_id in candidate.evidence_ids:
            item = index.get(evidence_id)
            if item is None:
                if evidence_id not in seen_missing:
                    seen_missing.add(evidence_id)
                    gaps.append(
                        EvidenceGap(
                            code="missing_evidence",
                            item_id=candidate_key,
                            capability=capability,
                            description=(
                                f"候选 {candidate.name} 引用了不存在的证据 {evidence_id}"
                            ),
                            suggested_action=f"补查并补齐证据 {evidence_id}",
                        )
                    )
                continue
            if is_stale(
                item,
                now=resolved_now,
                max_age_seconds=max_age_seconds,
                requirement=requirement,
            ):
                gaps.append(
                    EvidenceGap(
                        code="stale_evidence",
                        item_id=candidate_key,
                        capability=item.capability,
                        description=f"候选 {candidate.name} 的证据 {evidence_id} 已过期",
                        suggested_action=f"重新查询 {candidate.name} 的最新信息",
                    )
                )
            elif item.status is EvidenceStatus.UNAVAILABLE:
                gaps.append(
                    EvidenceGap(
                        code="evidence_unavailable",
                        item_id=candidate_key,
                        capability=item.capability,
                        description=f"候选 {candidate.name} 的证据 {evidence_id} 不可用",
                        suggested_action=f"降级处理或重新查询 {candidate.name}",
                    )
                )
    return gaps


# Convenience aliases for callers using alternative naming.
is_fresh = is_evidence_fresh
validate_candidate_evidence = check_candidate_evidence
