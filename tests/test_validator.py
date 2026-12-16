"""Tests for deterministic validation hard constraints and soft warnings."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from travel_agent.agents.validator import ValidatorAgent
from travel_agent.domain import (
    Budget,
    BudgetCategory,
    BudgetLine,
    BudgetRange,
    Candidate,
    CandidateType,
    Capability,
    Constraints,
    DateRange,
    ErrorLayer,
    Evidence,
    EvidenceStatus,
    InformationStatus,
    Itinerary,
    ItineraryDay,
    ItineraryItem,
    ItineraryItemType,
    LinkType,
    TravelRequest,
    ValidationStatus,
)
from travel_agent.services.validator import (
    ValidationOptions,
    validate_itinerary,
    validate_link,
)

SH = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 12, 15, 10, 0, tzinfo=SH)


def _evidence(
    evidence_id: str,
    capability: Capability,
    *,
    fetched_at: datetime | None = None,
    ttl: int | None = 3600,
    status: EvidenceStatus = EvidenceStatus.LIVE,
    data: dict[str, object] | None = None,
    source_url: str | None = None,
    action_url: str | None = None,
) -> Evidence:
    return Evidence(
        evidence_id=evidence_id,
        provider="amap" if capability is not Capability.TRAIN else "12306",
        capability=capability,
        query="西湖",
        fetched_at=fetched_at or NOW - timedelta(minutes=10),
        ttl=ttl,
        status=status,
        data=data if data is not None else {},
        source_url=source_url,
        action_url=action_url,
        link_type=LinkType.NONE,
    )


def _item(
    item_id: str,
    title: str,
    *,
    kind: ItineraryItemType = ItineraryItemType.ATTRACTION,
    start_hour: int,
    end_hour: int,
    status: InformationStatus = InformationStatus.LIVE_VERIFIED,
    evidence_ids: list[str] | None = None,
    source_url: str | None = None,
    action_url: str | None = None,
    notes: list[str] | None = None,
    provider: str | None = None,
    external_id: str | None = None,
) -> ItineraryItem:
    return ItineraryItem(
        item_id=item_id,
        kind=kind,
        title=title,
        start_at=datetime(2026, 12, 20, start_hour, 0, tzinfo=SH),
        end_at=datetime(2026, 12, 20, end_hour, 0, tzinfo=SH),
        city="杭州",
        provider=provider,
        external_id=external_id,
        evidence_ids=evidence_ids or [],
        information_status=status,
        link_type=LinkType.MAP if action_url else LinkType.NONE,
        source_url=source_url,
        action_url=action_url,
        notes=notes or [],
    )


def _budget_lines() -> list[BudgetLine]:
    return [
        BudgetLine(
            category=BudgetCategory.TICKETS,
            label="西湖门票",
            amount=35.0,
            quantity=2,
            information_status=InformationStatus.LIVE_VERIFIED,
        )
    ]


def _budget(
    *,
    total: float = 70.0,
    per_person: float = 35.0,
    limit: float = 1000.0,
    within_budget: bool = True,
    lines: list[BudgetLine] | None = None,
) -> Budget:
    return Budget(
        lines=lines if lines is not None else _budget_lines(),
        total=total,
        per_person=per_person,
        limit=limit,
        within_budget=within_budget,
    )


def _base_evidence() -> list[Evidence]:
    return [
        _evidence(
            "ev-poi",
            Capability.POI,
            ttl=86400,
            data={"name": "西湖", "opening_hours": "08:00-22:00"},
            source_url="https://www.amap.com/poi/1",
            action_url="https://uri.amap.com/marker?poi=1",
        ),
        _evidence(
            "ev-hotel",
            Capability.HOTEL,
            data={"name": "西湖酒店"},
            source_url="https://www.fliggy.com/hotel/1",
            action_url="https://www.fliggy.com/hotel/1/book",
        ),
        _evidence(
            "ev-weather",
            Capability.WEATHER,
            data={"condition": "晴", "temperature": 12},
            source_url="https://www.amap.com/weather/1",
        ),
    ]


def _constraints() -> Constraints:
    return Constraints(
        origin="上海",
        destinations=["杭州"],
        date_range=DateRange(start_date=date(2026, 12, 20), end_date=date(2026, 12, 21)),
        travelers=2,
        budget_range=BudgetRange(min_amount=0, max_amount=1000),
    )


def _itinerary(
    items: list[ItineraryItem] | None = None,
    *,
    budget: Budget | None = None,
) -> Itinerary:
    if items is None:
        items = [
            _item(
                "item-poi",
                "西湖",
                start_hour=9,
                end_hour=11,
                evidence_ids=["ev-poi"],
                source_url="https://www.amap.com/poi/1",
                action_url="https://uri.amap.com/marker?poi=1",
            ),
            _item(
                "item-meal",
                "午餐",
                kind=ItineraryItemType.MEAL,
                start_hour=12,
                end_hour=13,
                status=InformationStatus.USER_PROVIDED,
            ),
            _item(
                "item-hotel",
                "西湖酒店",
                kind=ItineraryItemType.HOTEL,
                start_hour=14,
                end_hour=15,
                evidence_ids=["ev-hotel"],
                source_url="https://www.fliggy.com/hotel/1",
            ),
        ]
    return Itinerary(
        trip_id="trip-1",
        revision=2,
        title="杭州两日",
        origin="上海",
        destinations=["杭州"],
        date_range=DateRange(start_date=date(2026, 12, 20), end_date=date(2026, 12, 21)),
        days=[ItineraryDay(day=1, date=date(2026, 12, 20), items=items)],
        budget=budget or _budget(),
    )


def _codes(report_codes: list[str]) -> set[str]:
    return set(report_codes)


def test_valid_itinerary_passes_hard_constraints_and_keeps_warnings_none() -> None:
    report = validate_itinerary(
        _itinerary(),
        evidence=_base_evidence(),
        constraints=_constraints(),
        now=NOW,
    )

    assert report.status is ValidationStatus.PASS
    assert report.hard_errors == []
    assert report.warnings == []
    assert report.evidence_gaps == []
    assert report.revision == 2
    assert report.reviewed_at == NOW


def test_budget_overrun_and_mismatch_are_hard_errors() -> None:
    itinerary = _itinerary(budget=_budget(total=70.0, per_person=35.0, limit=50.0))
    constraints = _constraints().model_copy(
        update={"budget_range": BudgetRange(min_amount=0, max_amount=50)}
    )

    report = validate_itinerary(
        itinerary,
        evidence=_base_evidence(),
        constraints=constraints,
        now=NOW,
    )

    codes = {issue.code for issue in report.hard_errors}
    assert "budget_overrun" in codes
    assert "budget_status_mismatch" in codes
    assert report.status is ValidationStatus.NEEDS_REPAIR
    overrun = next(i for i in report.hard_errors if i.code == "budget_overrun")
    assert overrun.layer is ErrorLayer.RESULT
    assert overrun.suggested_fix is not None
    assert "20.00" in overrun.message
    assert any("降低" in action for action in report.suggested_actions)


def test_budget_total_mismatch_detected_deterministically() -> None:
    itinerary = _itinerary(budget=_budget(total=700.0, per_person=350.0, limit=1000.0))
    report = validate_itinerary(
        itinerary,
        evidence=_base_evidence(),
        constraints=_constraints(),
        now=NOW,
    )
    codes = {issue.code for issue in report.hard_errors}
    assert "budget_total_mismatch" in codes
    assert "budget_per_person_mismatch" in codes


def test_time_conflict_and_opening_hours_conflict_are_hard_errors() -> None:
    items = [
        _item(
            "item-poi",
            "西湖",
            start_hour=7,
            end_hour=9,
            evidence_ids=["ev-poi"],
        ),
        _item(
            "item-hotel",
            "西湖酒店",
            kind=ItineraryItemType.HOTEL,
            start_hour=8,
            end_hour=10,
            evidence_ids=["ev-hotel"],
        ),
    ]
    report = validate_itinerary(
        _itinerary(items),
        evidence=_base_evidence(),
        constraints=_constraints(),
        now=NOW,
    )
    codes = {issue.code for issue in report.hard_errors}
    assert "time_overlap" in codes
    assert "opening_hours_conflict" in codes


def test_missing_evidence_creates_hard_error_and_gap() -> None:
    items = [
        _item(
            "item-poi",
            "西湖",
            start_hour=9,
            end_hour=11,
            evidence_ids=[],
        ),
        _item(
            "item-meal",
            "午餐",
            kind=ItineraryItemType.MEAL,
            start_hour=12,
            end_hour=13,
            status=InformationStatus.USER_PROVIDED,
        ),
    ]
    report = validate_itinerary(
        _itinerary(items),
        evidence=_base_evidence(),
        constraints=_constraints(),
        now=NOW,
    )
    assert "missing_evidence" in {issue.code for issue in report.hard_errors}
    assert report.evidence_gaps[0].code == "missing_evidence"
    assert report.evidence_gaps[0].item_id == "item-poi"
    assert report.evidence_gaps[0].capability is Capability.POI
    assert report.evidence_gaps[0].suggested_action


def test_stale_evidence_is_reported_as_hard_error_and_gap() -> None:
    stale = _evidence(
        "ev-poi",
        Capability.POI,
        fetched_at=NOW - timedelta(hours=3),
        ttl=3600,
        data={"name": "西湖", "opening_hours": "08:00-22:00"},
        source_url="https://www.amap.com/poi/1",
    )
    evidence = [stale, *_base_evidence()[1:]]
    report = validate_itinerary(
        _itinerary(),
        evidence=evidence,
        constraints=_constraints(),
        now=NOW,
    )
    codes = {issue.code for issue in report.hard_errors}
    assert "stale_evidence" in codes
    assert any(gap.code == "stale_evidence" for gap in report.evidence_gaps)
    assert any("重新查询" in action for action in report.suggested_actions)


def test_invalid_link_protocol_and_domain_are_hard_errors() -> None:
    items = [
        _item(
            "item-poi",
            "西湖",
            start_hour=9,
            end_hour=11,
            evidence_ids=["ev-poi"],
            source_url="http://www.amap.com/poi/1",
            action_url="https://evil.example.org/booking",
        ),
        _item(
            "item-meal",
            "午餐",
            kind=ItineraryItemType.MEAL,
            start_hour=12,
            end_hour=13,
            status=InformationStatus.USER_PROVIDED,
        ),
    ]
    report = validate_itinerary(
        _itinerary(items),
        evidence=_base_evidence(),
        constraints=_constraints(),
        now=NOW,
    )
    link_codes = {
        issue.code
        for issue in report.hard_errors
        if issue.item_id == "item-poi" and issue.code.startswith("invalid_link")
    }
    assert link_codes == {"invalid_link_protocol", "invalid_link_domain"}
    assert all(issue.layer is ErrorLayer.RESULT for issue in report.hard_errors)

    assert validate_link("https://www.amap.com/poi/1") is None
    assert validate_link("javascript:alert(1)") is not None
    assert validate_link("https://example.org/reference", enforce_domain=False) is None
    assert validate_link("https://example.org/reference") is not None
    custom = ValidationOptions(allowed_link_domains={"example.org"})
    assert validate_link("https://example.org/x", options=custom) is None


def test_only_allowlisted_amap_deep_links_are_valid() -> None:
    assert validate_link("amapuri://navi") is None
    assert validate_link("amapuri://navi?sourceApplication=travel&lon=120&lat=30") is None
    assert validate_link("amapuri://drive/takeTaxi?dlon=120&dlat=30") is None
    assert validate_link("amapuri://workInAmap/createWithToken?token=abc") is None
    assert validate_link("AMAPURI://navi?lon=120&lat=30") is None

    for invalid in (
        "amapuri://",
        "amapuri://evil.com/navi",
        "amapuri://navi.evil.com?x=1",
        "amapuri://navi2?x=1",
        "amapuri://navi/extra",
        "amapuri://drive/other",
        "amapuri://drive/takeTaxi/extra",
        "amapuri://workInAmap/other",
        "amapuri://other/createWithToken?token=abc",
    ):
        issue = validate_link(invalid)
        assert issue is not None, invalid
        assert issue.code in {"invalid_link_protocol", "invalid_link_domain"}
        assert issue.layer is ErrorLayer.RESULT


def test_status_mismatch_and_unsupported_booking_claim_are_hard_errors() -> None:
    evidence = _base_evidence()
    cached = _evidence(
        "ev-poi-cached",
        Capability.POI,
        status=EvidenceStatus.CACHED,
        ttl=86400,
        data={"name": "西湖", "opening_hours": "08:00-22:00"},
        source_url="https://www.amap.com/poi/2",
    )
    items = [
        _item(
            "item-poi",
            "西湖",
            start_hour=9,
            end_hour=11,
            evidence_ids=["ev-poi-cached"],
            notes=["门票已确认，酒店已预订"],
        ),
        _item(
            "item-meal",
            "午餐",
            kind=ItineraryItemType.MEAL,
            start_hour=12,
            end_hour=13,
            status=InformationStatus.USER_PROVIDED,
        ),
    ]
    report = validate_itinerary(
        _itinerary(items),
        evidence=[*evidence, cached],
        constraints=_constraints(),
        now=NOW,
    )
    codes = {issue.code for issue in report.hard_errors}
    assert "status_evidence_mismatch" in codes
    assert "unsupported_booking_claim" in codes
    claim = next(
        issue for issue in report.hard_errors if issue.code == "unsupported_booking_claim"
    )
    assert claim.layer is ErrorLayer.SEMANTIC
    assert claim.item_id == "item-poi"


def test_source_conflict_and_weather_are_soft_warnings() -> None:
    evidence = [
        *_base_evidence(),
        _evidence(
            "ev-poi-conflict",
            Capability.POI,
            ttl=86400,
            data={"name": "西湖", "opening_hours": "09:00-18:00"},
            source_url="https://www.tavily.com/search/1",
        ),
        _evidence(
            "ev-weather-alert",
            Capability.WEATHER,
            data={"condition": "暴雨", "alerts": ["暴雨橙色预警"]},
        ),
    ]
    report = validate_itinerary(
        _itinerary(),
        evidence=evidence,
        constraints=_constraints(),
        now=NOW,
    )

    assert report.status is ValidationStatus.PASS
    warning_codes = {issue.code for issue in report.warnings}
    assert "source_conflict" in warning_codes
    assert "weather_alert" in warning_codes
    assert all(issue.layer is ErrorLayer.SEMANTIC for issue in report.warnings)
    assert any("核对冲突来源" in action for action in report.suggested_actions)

    missing_weather = validate_itinerary(
        _itinerary(),
        evidence=_base_evidence()[:2],
        constraints=_constraints(),
        now=NOW,
    )
    assert missing_weather.status is ValidationStatus.PASS
    assert [issue.code for issue in missing_weather.warnings] == ["weather_missing"]


def test_used_candidate_evidence_references_are_checked() -> None:
    candidate = Candidate(
        provider="amap",
        external_id="poi-1",
        category=CandidateType.ATTRACTION,
        name="西湖",
        information_status=InformationStatus.LIVE_VERIFIED,
        evidence_ids=[],
        source_url="https://www.amap.com/poi/1",
    )
    base_items = list(_itinerary().days[0].items)
    base_items[0] = base_items[0].model_copy(
        update={"provider": "amap", "external_id": "poi-1"}
    )
    report = validate_itinerary(
        _itinerary(base_items),
        evidence=_base_evidence(),
        candidates=[candidate],
        constraints=_constraints(),
        now=NOW,
    )
    assert "missing_evidence" in {issue.code for issue in report.hard_errors}
    assert any(gap.item_id == "amap:poi-1" for gap in report.evidence_gaps)


def test_unused_candidate_with_bad_evidence_does_not_block() -> None:
    unused_candidate = Candidate(
        provider="amap",
        external_id="unused-poi",
        category=CandidateType.ATTRACTION,
        name="未使用的坏候选",
        information_status=InformationStatus.LIVE_VERIFIED,
        evidence_ids=[],
        source_url="https://www.amap.com/poi/unused",
    )
    report = validate_itinerary(
        _itinerary(),
        evidence=_base_evidence(),
        candidates=[unused_candidate],
        constraints=_constraints(),
        now=NOW,
    )

    assert report.status is ValidationStatus.PASS
    assert report.hard_errors == []
    assert not any(gap.item_id == "amap:unused-poi" for gap in report.evidence_gaps)


def test_date_range_mismatch_and_empty_itinerary() -> None:
    constraints = _constraints().model_copy(
        update={
            "date_range": DateRange(
                start_date=date(2026, 12, 21),
                end_date=date(2026, 12, 22),
            )
        }
    )
    report = validate_itinerary(
        _itinerary(),
        evidence=_base_evidence(),
        constraints=constraints,
        now=NOW,
    )
    codes = {issue.code for issue in report.hard_errors}
    assert "date_range_mismatch" in codes
    assert "date_out_of_range" in codes

    empty = _itinerary().model_copy(update={"days": []})
    empty_report = validate_itinerary(
        empty,
        evidence=_base_evidence(),
        constraints=_constraints(),
        now=NOW,
    )
    assert empty_report.status is ValidationStatus.BLOCKED
    assert "empty_itinerary" in {issue.code for issue in empty_report.hard_errors}


def _single_day_constraints() -> Constraints:
    return _constraints().model_copy(
        update={
            "date_range": DateRange(
                start_date=date(2026, 12, 20),
                end_date=date(2026, 12, 20),
            )
        }
    )


def _single_day_request() -> TravelRequest:
    return TravelRequest(
        request_id="req-validator-gate",
        raw_input="从上海去杭州一日游",
        constraints=_single_day_constraints(),
    )


def _single_day_itinerary(
    items: list[ItineraryItem] | None = None,
    *,
    budget: Budget | None = None,
) -> Itinerary:
    return _itinerary(items, budget=budget).model_copy(
        update={
            "date_range": DateRange(
                start_date=date(2026, 12, 20),
                end_date=date(2026, 12, 20),
            )
        }
    )


def test_validator_agent_flags_missing_intercity_transport_with_gap() -> None:
    agent = ValidatorAgent()
    request = _single_day_request()

    report = agent.validate(
        _single_day_itinerary(),
        evidence=_base_evidence(),
        candidates=[],
        request=request,
        now=NOW,
    )
    missing = [
        issue for issue in report.hard_errors if issue.code == "missing_transport_evidence"
    ]
    assert len(missing) == 1
    assert missing[0].layer is ErrorLayer.RESULT
    gap = next(
        gap for gap in report.evidence_gaps if gap.code == "missing_transport_evidence"
    )
    assert gap.capability is Capability.TRAIN
    assert gap.suggested_action is not None
    assert report.status is ValidationStatus.NEEDS_REPAIR

    with_train = [
        *_base_evidence(),
        _evidence("ev-train", Capability.TRAIN, data={"name": "G7301", "price": 73}),
    ]
    passed = agent.validate(
        _single_day_itinerary(),
        evidence=with_train,
        candidates=[],
        request=request,
        now=NOW,
    )
    assert "missing_transport_evidence" not in {i.code for i in passed.hard_errors}
    assert passed.status is ValidationStatus.PASS


def test_validator_agent_adds_capability_gaps_for_opening_hours_and_budget() -> None:
    agent = ValidatorAgent()
    request = _single_day_request()
    train = _evidence("ev-train", Capability.TRAIN, data={"name": "G7301", "price": 73})
    closed_window_evidence = [
        _evidence(
            "ev-poi",
            Capability.POI,
            ttl=86400,
            data={"name": "西湖", "opening_hours": "13:00-15:00"},
            source_url="https://www.amap.com/poi/1",
            action_url="https://uri.amap.com/marker?poi=1",
        ),
        *_base_evidence()[1:],
        train,
    ]
    opening_report = agent.validate(
        _single_day_itinerary(),
        evidence=closed_window_evidence,
        candidates=[],
        request=request,
        now=NOW,
    )
    opening_issue = next(
        issue
        for issue in opening_report.hard_errors
        if issue.code == "opening_hours_conflict"
    )
    assert opening_issue.layer is ErrorLayer.SEMANTIC
    opening_gap = next(
        gap
        for gap in opening_report.evidence_gaps
        if gap.code == "opening_hours_conflict"
    )
    assert opening_gap.capability is Capability.POI
    assert opening_gap.item_id == "item-poi"

    budget_report = agent.validate(
        _single_day_itinerary(budget=_budget(total=70.0, per_person=35.0, limit=50.0)),
        evidence=[*_base_evidence(), train],
        candidates=[],
        request=request.model_copy(
            update={
                "constraints": request.constraints.model_copy(
                    update={"budget_range": BudgetRange(min_amount=0, max_amount=50)}
                )
            }
        ),
        now=NOW,
    )
    overrun = next(
        issue for issue in budget_report.hard_errors if issue.code == "budget_overrun"
    )
    assert overrun.layer is ErrorLayer.RESULT
    budget_gap = next(
        gap
        for gap in budget_report.evidence_gaps
        if gap.code == "budget_overrun"
    )
    assert budget_gap.capability is Capability.HOTEL
