"""Tests for evidence freshness, conflicts, source merging and references."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from travel_agent.domain import (
    Candidate,
    CandidateType,
    Capability,
    Evidence,
    EvidenceStatus,
    FreshnessRequirement,
    InformationStatus,
)
from travel_agent.services.evidence import (
    check_candidate_evidence,
    detect_conflicts,
    evidence_age_seconds,
    index_evidence,
    information_status_for_evidence,
    is_evidence_fresh,
    is_stale,
    merge_evidence_by_source_priority,
    source_priority,
)

SH = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 12, 15, 10, 0, tzinfo=SH)


def _evidence(
    evidence_id: str = "ev-1",
    *,
    provider: str = "amap",
    capability: Capability = Capability.POI,
    fetched_at: datetime | None = None,
    ttl: int | None = 3600,
    status: EvidenceStatus = EvidenceStatus.LIVE,
    data: dict[str, object] | None = None,
) -> Evidence:
    return Evidence(
        evidence_id=evidence_id,
        provider=provider,
        capability=capability,
        query="西湖",
        fetched_at=fetched_at or NOW - timedelta(minutes=10),
        ttl=ttl,
        status=status,
        data=data if data is not None else {"name": "西湖", "price": 60},
    )


def _candidate(
    evidence_ids: list[str] | None = None,
    *,
    external_id: str = "poi-1",
) -> Candidate:
    return Candidate(
        provider="amap",
        external_id=external_id,
        category=CandidateType.ATTRACTION,
        name="西湖",
        information_status=InformationStatus.LIVE_VERIFIED,
        evidence_ids=[] if evidence_ids is None else evidence_ids,
    )


def test_freshness_uses_ttl_requirement_and_status() -> None:
    fresh = _evidence()
    assert evidence_age_seconds(fresh, now=NOW) == 600
    assert is_stale(fresh, now=NOW) is False
    assert is_evidence_fresh(fresh, now=NOW) is True
    assert information_status_for_evidence(fresh, now=NOW) is InformationStatus.LIVE_VERIFIED

    old = _evidence(fetched_at=NOW - timedelta(hours=2))
    assert is_stale(old, now=NOW) is True
    assert is_evidence_fresh(old, now=NOW) is False
    assert information_status_for_evidence(old, now=NOW) is InformationStatus.STALE

    requirement = FreshnessRequirement(capability=Capability.POI, max_age_seconds=300)
    assert is_stale(fresh, now=NOW, requirement=requirement) is True
    assert is_evidence_fresh(fresh, now=NOW, max_age_seconds=300) is False

    cached = _evidence(status=EvidenceStatus.CACHED)
    assert information_status_for_evidence(cached, now=NOW) is InformationStatus.CACHED_FRESH
    unavailable = _evidence(status=EvidenceStatus.UNAVAILABLE)
    assert is_evidence_fresh(unavailable, now=NOW) is False
    assert information_status_for_evidence(unavailable, now=NOW) is (
        InformationStatus.UNAVAILABLE
    )
    conflicting = _evidence(status=EvidenceStatus.CONFLICTING)
    assert information_status_for_evidence(conflicting, now=NOW) is (
        InformationStatus.CONFLICTING
    )


def test_evidence_without_ttl_is_not_stale_unless_max_age_given() -> None:
    evidence = _evidence(fetched_at=NOW - timedelta(days=30), ttl=None)
    assert is_stale(evidence, now=NOW) is False
    assert is_stale(evidence, now=NOW, max_age_seconds=60) is True


def test_detect_conflicts_reports_disagreeing_fields() -> None:
    amap = _evidence("ev-amap", data={"name": "西湖", "price": 0, "open": "08:00-22:00"})
    tavily = _evidence(
        "ev-tavily",
        provider="tavily",
        capability=Capability.POI,
        data={"name": "西湖", "price": 60, "open": "08:00-22:00"},
    )
    same = _evidence("ev-copy", provider="fliggy", data={"name": "西湖", "price": 0})

    conflicts = detect_conflicts([amap, tavily, same])

    assert len(conflicts) == 1
    assert conflicts[0].evidence_ids == ["ev-amap", "ev-tavily", "ev-copy"]
    assert conflicts[0].fields == ["price"]
    assert conflicts[0].capability is Capability.POI
    assert detect_conflicts([amap, same]) == []


def test_merge_evidence_by_source_priority_prefers_authoritative_source() -> None:
    amap = _evidence("ev-amap", provider="amap", fetched_at=NOW - timedelta(hours=1))
    tavily = _evidence("ev-tavily", provider="tavily", fetched_at=NOW)

    merged = merge_evidence_by_source_priority(
        [tavily, amap],
        priorities={"amap": 100, "tavily": 10},
    )

    assert [item.evidence_id for item in merged] == ["ev-amap"]
    assert source_priority("Tavily") == 40
    assert source_priority("unknown-provider") == 10

    other_subject = _evidence("ev-hotel", provider="fliggy", data={"name": "西湖酒店"})
    both = merge_evidence_by_source_priority([tavily, amap, other_subject])
    assert [item.evidence_id for item in both] == ["ev-amap", "ev-hotel"]


def test_merge_evidence_dedupes_same_id_with_latest_fetch() -> None:
    old = _evidence("ev-1", status=EvidenceStatus.CACHED, fetched_at=NOW - timedelta(hours=1))
    new = _evidence("ev-1", status=EvidenceStatus.LIVE, fetched_at=NOW)

    merged = merge_evidence_by_source_priority([new, old])

    assert len(merged) == 1
    assert merged[0].status is EvidenceStatus.LIVE
    assert index_evidence([old, new])["ev-1"].status is EvidenceStatus.LIVE


def test_check_candidate_evidence_reports_missing_dangling_and_stale() -> None:
    fresh = _evidence("ev-fresh")
    stale = _evidence("ev-stale", fetched_at=NOW - timedelta(hours=3))
    unavailable = _evidence("ev-down", status=EvidenceStatus.UNAVAILABLE)

    valid = check_candidate_evidence([_candidate(["ev-fresh"])], [fresh], now=NOW)
    assert valid == []

    missing = check_candidate_evidence([_candidate([])], [fresh], now=NOW)
    assert missing[0].code == "missing_evidence"
    assert missing[0].item_id == "amap:poi-1"

    dangling = check_candidate_evidence([_candidate(["ev-unknown"])], [fresh], now=NOW)
    assert dangling[0].code == "missing_evidence"
    assert "ev-unknown" in dangling[0].description

    stale_gaps = check_candidate_evidence(
        [_candidate(["ev-stale", "ev-down"])],
        [stale, unavailable],
        now=NOW,
    )
    assert {gap.code for gap in stale_gaps} == {"stale_evidence", "evidence_unavailable"}

    cached_old = _evidence(
        "ev-cached",
        fetched_at=datetime(2026, 12, 15, 1, 0, tzinfo=UTC),
        ttl=3600,
    )
    assert cached_old.capability is Capability.POI
