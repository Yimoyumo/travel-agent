"""Tests for deterministic schedule checks, repair and construction."""

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from travel_agent.domain import (
    Budget,
    Capability,
    DateRange,
    Evidence,
    EvidenceStatus,
    InformationStatus,
    Itinerary,
    ItineraryDay,
    ItineraryItem,
    ItineraryItemType,
    LinkType,
    Pace,
)
from travel_agent.services.scheduler import (
    ScheduleOptions,
    build_daily_schedule,
    check_daily_intensity,
    check_dates,
    check_opening_hours,
    check_overlaps,
    check_schedule,
    check_transport_buffers,
    normalize_datetime,
    parse_opening_hours,
    repair_schedule,
    sort_itinerary_items,
)

SH = ZoneInfo("Asia/Shanghai")


def _dt(hour: int, minute: int = 0, day: int = 20) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=SH)


def _item(
    item_id: str,
    start: datetime,
    end: datetime | None,
    *,
    kind: ItineraryItemType = ItineraryItemType.ATTRACTION,
    title: str | None = None,
    status: InformationStatus = InformationStatus.USER_PROVIDED,
    evidence_ids: list[str] | None = None,
) -> ItineraryItem:
    return ItineraryItem(
        item_id=item_id,
        kind=kind,
        title=title or item_id,
        start_at=start,
        end_at=end,
        city="杭州",
        information_status=status,
        evidence_ids=[] if evidence_ids is None else evidence_ids,
        link_type=LinkType.NONE,
    )


def _itinerary(
    days: list[ItineraryDay],
    *,
    date_range: DateRange | None = None,
) -> Itinerary:
    return Itinerary(
        trip_id="trip-1",
        date_range=date_range
        or DateRange(start_date=date(2026, 12, 20), end_date=date(2026, 12, 22)),
        days=days,
        budget=Budget(),
    )


def test_normalize_datetime_attaches_china_timezone_and_converts_utc() -> None:
    naive = datetime(2026, 12, 20, 9, 0)
    assert normalize_datetime(naive).tzinfo == SH
    assert normalize_datetime(naive).hour == 9

    utc_time = datetime(2026, 12, 20, 1, 0, tzinfo=UTC)
    converted = normalize_datetime(utc_time, SH)
    assert converted.hour == 9
    assert converted.utcoffset() == timedelta(hours=8)


def test_parse_opening_hours_supports_strings_dicts_and_last_entry() -> None:
    windows = parse_opening_hours("08:00-22:00; 最后入场 21:00")
    assert len(windows) == 1
    assert windows[0].open_minute == 480
    assert windows[0].close_minute == 1320
    assert windows[0].last_entry_minute == 1260

    dict_windows = parse_opening_hours(
        {"open": "09:00", "close": "17:30", "last_admission": "16:30"}
    )
    assert dict_windows[0].open_minute == 540
    assert dict_windows[0].close_minute == 1050
    assert dict_windows[0].last_entry_minute == 990

    overnight = parse_opening_hours("20:00-02:00")
    assert overnight[0].close_minute == 26 * 60


def test_check_dates_reports_range_numbering_naive_and_mismatch() -> None:
    day = ItineraryDay(
        day=2,
        date=date(2026, 12, 23),
        items=[
            _item("i-1", datetime(2026, 12, 23, 9, 0), datetime(2026, 12, 23, 10, 0)),
            _item("i-2", _dt(9), _dt(10)),
        ],
    )
    itinerary = _itinerary(
        [day],
        date_range=DateRange(start_date=date(2026, 12, 20), end_date=date(2026, 12, 22)),
    )

    issues = check_dates(itinerary)
    codes = {issue.code for issue in issues}

    assert "date_out_of_range" in codes
    assert "day_number_mismatch" in codes
    assert "naive_datetime" in codes
    assert "item_date_mismatch" in codes


def test_check_overlaps_detects_time_conflict() -> None:
    day = ItineraryDay(
        day=1,
        date=date(2026, 12, 20),
        items=[
            _item("a", _dt(9), _dt(11)),
            _item("b", _dt(10, 30), _dt(12)),
        ],
    )
    issues = check_overlaps(_itinerary([day]))
    assert len(issues) == 1
    assert issues[0].code == "time_overlap"
    assert issues[0].item_id == "b"
    assert issues[0].suggested_fix is not None


def test_check_opening_hours_conflicts_with_hours_last_entry_and_closed() -> None:
    evidence = [
        Evidence(
            evidence_id="ev-open",
            provider="amap",
            capability=Capability.POI,
            status=EvidenceStatus.LIVE,
            data={"opening_hours": "08:00-22:00", "last_entry": "21:00"},
        ),
        Evidence(
            evidence_id="ev-closed",
            provider="amap",
            capability=Capability.POI,
            status=EvidenceStatus.LIVE,
            data={"closed": True},
        ),
    ]
    day = ItineraryDay(
        day=1,
        date=date(2026, 12, 20),
        items=[
            _item("early", _dt(7), _dt(8, 30), evidence_ids=["ev-open"]),
            _item("late", _dt(21, 30), _dt(22), evidence_ids=["ev-open"]),
            _item("closed", _dt(11), _dt(12), evidence_ids=["ev-closed"]),
        ],
    )
    issues = check_opening_hours(_itinerary([day]), evidence)
    assert [issue.item_id for issue in issues] == ["early", "late", "closed"]
    assert all(issue.code == "opening_hours_conflict" for issue in issues)
    assert "最后入场" in issues[1].message

    valid_day = ItineraryDay(
        day=1,
        date=date(2026, 12, 20),
        items=[_item("ok", _dt(9), _dt(11), evidence_ids=["ev-open"])],
    )
    assert check_opening_hours(_itinerary([valid_day]), evidence) == []


def test_check_transport_buffers_enforces_minimum_and_transport_gap() -> None:
    options = ScheduleOptions(min_transition_buffer_minutes=10, transport_buffer_minutes=30)
    day = ItineraryDay(
        day=1,
        date=date(2026, 12, 20),
        items=[
            _item("a", _dt(9), _dt(10)),
            _item("tight", _dt(10, 5), _dt(11)),
            _item(
                "train",
                _dt(11, 15),
                _dt(12, 15),
                kind=ItineraryItemType.TRANSPORT,
            ),
        ],
    )
    issues = check_transport_buffers(_itinerary([day]), options=options)
    assert [issue.item_id for issue in issues] == ["tight", "train"]
    assert all(issue.code == "insufficient_transport_buffer" for issue in issues)

    ok_day = ItineraryDay(
        day=1,
        date=date(2026, 12, 20),
        items=[
            _item("a", _dt(9), _dt(10)),
            _item("b", _dt(10, 20), _dt(11)),
            _item(
                "train",
                _dt(11, 40),
                _dt(12, 40),
                kind=ItineraryItemType.TRANSPORT,
            ),
        ],
    )
    assert check_transport_buffers(_itinerary([ok_day]), options=options) == []


def test_check_daily_intensity_warns_when_day_too_packed() -> None:
    day = ItineraryDay(
        day=1,
        date=date(2026, 12, 20),
        items=[
            _item("a1", _dt(8), _dt(9)),
            _item("a2", _dt(10), _dt(11)),
            _item("a3", _dt(12), _dt(13)),
        ],
    )
    warnings = check_daily_intensity(_itinerary([day]), pace=Pace.RELAXED)
    assert len(warnings) == 1
    assert warnings[0].code == "day_too_packed"
    assert warnings[0].suggested_fix is not None
    assert check_daily_intensity(_itinerary([day]), pace=Pace.PACKED) == []


def test_check_schedule_aggregates_errors_and_warnings() -> None:
    day = ItineraryDay(
        day=1,
        date=date(2026, 12, 20),
        items=[
            _item("a1", _dt(9), _dt(11)),
            _item("a2", _dt(10), _dt(12)),
            _item("a3", _dt(12, 5), _dt(13)),
        ],
    )
    report = check_schedule(_itinerary([day]), pace=Pace.RELAXED)
    assert report.feasible is False
    assert {issue.code for issue in report.hard_errors} == {
        "time_overlap",
        "insufficient_transport_buffer",
    }
    assert [issue.code for issue in report.warnings] == ["day_too_packed"]
    assert report.suggested_actions


def test_sort_and_repair_schedule_removes_overlap_and_spacing_issues() -> None:
    day = ItineraryDay(
        day=1,
        date=date(2026, 12, 20),
        items=[
            _item("later", _dt(9), _dt(11)),
            _item("earlier", _dt(8), _dt(9, 30)),
        ],
    )
    itinerary = _itinerary([day])

    sorted_itinerary = sort_itinerary_items(itinerary)
    assert [item.item_id for item in sorted_itinerary.days[0].items] == [
        "earlier",
        "later",
    ]

    repaired = repair_schedule(itinerary)
    repaired_items = repaired.days[0].items
    assert [item.item_id for item in repaired_items] == ["earlier", "later"]
    assert repaired_items[1].start_at >= repaired_items[0].end_at  # type: ignore[operator]
    report = check_schedule(repaired)
    assert report.feasible is True
    assert report.hard_errors == []


def test_build_daily_schedule_aligns_date_and_orders_feasible_items() -> None:
    items = [
        _item("later", _dt(9), _dt(10)),
        _item("earlier", _dt(9), _dt(9, 30)),
    ]
    day = build_daily_schedule(
        date(2026, 12, 21),
        items,
        day=1,
        title="杭州一日",
        pace=Pace.BALANCED,
    )

    assert day.date == date(2026, 12, 21)
    assert day.title == "杭州一日"
    assert [item.item_id for item in day.items] == ["earlier", "later"]
    assert all(item.start_at.date() == date(2026, 12, 21) for item in day.items)
    assert day.items[1].start_at >= day.items[0].end_at  # type: ignore[operator]
    report = check_schedule(
        _itinerary([day], date_range=DateRange(
            start_date=date(2026, 12, 21),
            end_date=date(2026, 12, 21),
        ))
    )
    assert report.feasible is True
