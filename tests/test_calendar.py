"""Tests for the RFC 5545 iCalendar itinerary renderer."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from travel_agent.domain.enums import (
    BookingStatus,
    InformationStatus,
    ItineraryItemType,
    LinkType,
)
from travel_agent.domain.models import (
    Budget,
    DateRange,
    Itinerary,
    ItineraryDay,
    ItineraryItem,
)
from travel_agent.rendering.calendar import render_itinerary_ics

CST = timezone(timedelta(hours=8))


def make_item(
    item_id: str = "poi-1",
    *,
    kind: ItineraryItemType = ItineraryItemType.ATTRACTION,
    title: str = "西湖",
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    city: str | None = "杭州",
    location: str | None = "西湖景区",
    provider: str | None = "amap",
    external_id: str | None = "poi-1",
    evidence_ids: list[str] | None = None,
    information_status: InformationStatus = InformationStatus.LIVE_VERIFIED,
    booking_status: BookingStatus = BookingStatus.NOT_BOOKED,
    cost: float = 30.0,
    currency: str = "CNY",
    source_url: str | None = "https://example.com/poi/xihu",
    action_url: str | None = "https://example.com/map/xihu",
    link_type: LinkType = LinkType.MAP,
    notes: list[str] | None = None,
) -> ItineraryItem:
    return ItineraryItem(
        item_id=item_id,
        kind=kind,
        title=title,
        start_at=start_at or datetime(2026, 12, 20, 10, 30, tzinfo=CST),
        end_at=end_at,
        city=city,
        location=location,
        provider=provider,
        external_id=external_id,
        evidence_ids=evidence_ids if evidence_ids is not None else ["ev-poi-1"],
        information_status=information_status,
        booking_status=booking_status,
        cost=cost,
        currency=currency,
        source_url=source_url,
        action_url=action_url,
        link_type=link_type,
        notes=notes if notes is not None else ["需出示预约码"],
    )


def make_itinerary(
    days: list[ItineraryDay] | None = None,
    *,
    title: str = "杭州周末游",
    generated_at: datetime | None = None,
) -> Itinerary:
    if days is None:
        days = [
            ItineraryDay(
                day=2,
                date=date(2026, 12, 21),
                items=[
                    make_item(
                        "late-1",
                        start_at=datetime(2026, 12, 21, 9, 0, tzinfo=CST),
                    ),
                    make_item(
                        "free-1",
                        kind=ItineraryItemType.FREE_TIME,
                        title="自由活动",
                        start_at=datetime(2026, 12, 21, 8, 0, tzinfo=CST),
                        end_at=datetime(2026, 12, 21, 9, 0, tzinfo=CST),
                    ),
                ],
            ),
            ItineraryDay(
                day=1,
                date=date(2026, 12, 20),
                items=[
                    make_item(
                        "transport-1",
                        kind=ItineraryItemType.TRANSPORT,
                        title="G7301 上海→杭州",
                        start_at=datetime(2026, 12, 20, 7, 30, tzinfo=CST),
                        end_at=datetime(2026, 12, 20, 9, 30, tzinfo=CST),
                        provider="12306",
                        external_id="g7301",
                        evidence_ids=["ev-train-1"],
                        booking_status=BookingStatus.REQUIRES_EXTERNAL_BOOKING,
                        cost=73.0,
                        source_url="https://example.com/train/g7301",
                        action_url="https://example.com/book/g7301",
                        link_type=LinkType.BOOKING,
                        notes=["二等座查询价"],
                    ),
                ],
            ),
        ]
    return Itinerary(
        trip_id="trip-hangzhou-1",
        revision=2,
        title=title,
        origin="上海",
        destinations=["杭州"],
        date_range=DateRange(start_date=date(2026, 12, 20), end_date=date(2026, 12, 21)),
        days=days,
        budget=Budget(currency="CNY", total=103.0, per_person=103.0),
        generated_at=generated_at or datetime(2026, 12, 15, 4, 5, 6, tzinfo=CST),
    )


def unfold(content: str) -> str:
    return content.replace("\r\n ", "")


def physical_lines(content: str) -> list[str]:
    assert content.endswith("\r\n")
    return content[:-2].split("\r\n")


def parse_events(content: str) -> list[dict[str, str]]:
    events: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    for line in unfold(content).split("\r\n"):
        if line == "BEGIN:VEVENT":
            current = {}
        elif line == "END:VEVENT":
            assert current is not None
            events.append(current)
            current = None
        elif current is not None and ":" in line:
            name, value = line.split(":", 1)
            current[name] = value
    return events


def test_calendar_structure_crlf_and_event_order() -> None:
    content = render_itinerary_ics(make_itinerary())

    assert content.startswith("BEGIN:VCALENDAR\r\n")
    assert content.endswith("END:VCALENDAR\r\n")
    assert "\n" not in content.replace("\r\n", "")

    lines = physical_lines(content)
    assert lines[0] == "BEGIN:VCALENDAR"
    assert lines[1] == "VERSION:2.0"
    assert any(line.startswith("PRODID:") for line in lines)
    assert "CALSCALE:GREGORIAN" in lines
    assert "METHOD:PUBLISH" in lines
    assert "X-WR-CALNAME:杭州周末游" in lines
    assert lines[-1] == "END:VCALENDAR"
    assert "STATUS:" not in content

    events = parse_events(content)
    assert len(events) == 3
    assert [event["SUMMARY"] for event in events] == [
        "G7301 上海→杭州",
        "自由活动",
        "西湖",
    ]
    # Sorted by start_at UTC, independent of input day/item ordering.
    assert events[0]["DTSTART"] == "20261219T233000Z"
    assert events[1]["DTSTART"] == "20261221T000000Z"
    assert events[2]["DTSTART"] == "20261221T010000Z"
    assert "trip-hangzhou-1" in events[0]["UID"]
    assert "transport-1" in events[0]["UID"]
    assert events[0]["UID"] != events[1]["UID"]


def test_event_times_dtstamp_and_missing_end() -> None:
    itinerary = make_itinerary(
        days=[
            ItineraryDay(
                day=1,
                date=date(2026, 12, 20),
                items=[
                    make_item(
                        "naive-1",
                        start_at=datetime(2026, 12, 20, 1, 2, 3),
                        end_at=datetime(2026, 12, 20, 2, 3, 4),
                    ),
                    make_item(
                        "aware-1",
                        start_at=datetime(2026, 12, 20, 8, 0, tzinfo=CST),
                        end_at=None,
                    ),
                ],
            )
        ],
        generated_at=datetime(2026, 12, 15, 12, 5, 6, tzinfo=CST),
    )
    events = parse_events(render_itinerary_ics(itinerary))

    assert len(events) == 2
    naive_event = next(event for event in events if "naive-1" in event["UID"])
    aware_event = next(event for event in events if "aware-1" in event["UID"])

    assert naive_event["DTSTAMP"] == "20261215T040506Z"
    assert naive_event["DTSTART"] == "20261220T010203Z"
    assert naive_event["DTEND"] == "20261220T020304Z"
    assert aware_event["DTSTART"] == "20261220T000000Z"
    assert "DTEND" not in aware_event


def test_escape_chinese_special_chars_and_folding() -> None:
    long_title = (
        "西湖游船、灵隐寺、河坊街；"
        + "非常长的中文标题用于验证按 UTF-8 字节折叠不会超过七十五字节" * 4
        + r" end\path; a,b"
    )
    item = make_item(
        title=long_title,
        location="杭州, 西湖; 断桥",
        notes=["第一行\n第二行\x07 控制符"],
    )
    itinerary = make_itinerary(
        days=[ItineraryDay(day=1, date=date(2026, 12, 20), items=[item])]
    )
    content = render_itinerary_ics(itinerary)

    for line in physical_lines(content):
        assert len(line.encode("utf-8")) <= 75
        line.encode("utf-8").decode("utf-8")
    continuation_lines = [
        line for line in physical_lines(content) if line.startswith(" ")
    ]
    assert continuation_lines

    unfolded = unfold(content)
    events = parse_events(content)
    assert len(events) == 1
    summary = events[0]["SUMMARY"]
    assert "西湖游船、灵隐寺、河坊街" in summary
    assert r"\\" in summary
    assert r"\;" in summary
    assert r"\," in summary
    assert "控制符" not in summary
    assert "第一行" in unfolded
    assert r"\n" in unfolded
    assert "断桥" in events[0]["LOCATION"]
    assert r"\;" in events[0]["LOCATION"]
    assert r"\," in events[0]["LOCATION"]


def test_description_preserves_facts_links_and_raw_statuses() -> None:
    content = render_itinerary_ics(make_itinerary())
    events = parse_events(content)
    event = events[0]
    description = event["DESCRIPTION"]

    assert "transport-1" in description
    assert "live_verified" in description
    assert "requires_external_booking" in description
    assert "CNY 73.00" in description
    assert "12306" in description
    assert "g7301" in description
    assert "ev-train-1" in description
    assert "https://example.com/train/g7301" in description
    assert "https://example.com/book/g7301" in description
    assert "二等座查询价" in description
    assert "已确认" not in content
    assert "已预订" not in content


def test_render_is_deterministic_and_independent_of_item_order() -> None:
    itinerary = make_itinerary()
    first = render_itinerary_ics(itinerary)
    second = render_itinerary_ics(itinerary)
    assert first == second

    days = [
        ItineraryDay(day=1, date=date(2026, 12, 20), items=list(day.items))
        for day in reversed(itinerary.days)
    ]
    reordered = itinerary.model_copy(deep=True)
    reordered.days = days
    assert render_itinerary_ics(reordered) == first


def test_empty_itinerary_is_valid_vcalendar() -> None:
    itinerary = make_itinerary(days=[], title="")
    content = render_itinerary_ics(itinerary)

    assert content.startswith("BEGIN:VCALENDAR\r\n")
    assert content.endswith("END:VCALENDAR\r\n")
    assert "BEGIN:VEVENT" not in content
    assert "X-WR-CALNAME" not in content
    assert "VERSION:2.0" in content
    assert "\n" not in content.replace("\r\n", "")
    for line in physical_lines(content):
        assert len(line.encode("utf-8")) <= 75
