"""Transit, buffer, evidence filtering and user-facing content rendering tests."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any

from rendering_helpers import (
    _make_transit_itinerary,
    make_amap_evidence,
    make_cost_mixed_itinerary,
    make_evidence,
    make_itinerary,
    visible_html_text,
)

from travel_agent.domain.enums import (
    Capability,
    EvidenceStatus,
    InformationStatus,
    ItineraryItemType,
    LinkType,
)
from travel_agent.domain.models import (
    Budget,
    Evidence,
    Itinerary,
    ItineraryDay,
    ItineraryItem,
    TravelLeg,
)
from travel_agent.rendering import (
    render_itinerary_html,
    render_itinerary_markdown,
    render_package,
)

CST = timezone(timedelta(hours=8))


def test_markdown_and_html_render_transit_web_links_and_buffer() -> None:
    itinerary = _make_transit_itinerary(sufficient_buffer=False)
    evidence = [*make_evidence(), *make_amap_evidence()]

    markdown = render_itinerary_markdown(itinerary, evidence)
    html_output = render_itinerary_html(itinerary, evidence)

    for expected in (
        "**交通衔接**",
        "杭州东 → 西湖",
        "公交 · 5200 米 · 15 分钟",
        "西湖 → 西湖酒店",
        "[高德路线](https://uri.amap.com/navigation?",
        "[高德地图](https://uri.amap.com/marker?",
        "返程前时间偏紧",
        "13:30",
        "14:39",
        "69",
    ):
        assert expected in markdown
    for removed in (
        "amapuri://",
        "高德专属地图",
        "状态: live",
        "ev-route-1",
        "已确认",
        "已预订",
    ):
        assert removed not in markdown

    for expected in (
        "交通衔接",
        "杭州东 → 西湖",
        "5200 米",
        "15 分钟",
        "西湖 → 西湖酒店",
        "高德地图",
        "高德路线",
        "https://uri.amap.com/navigation?",
        "https://uri.amap.com/marker?",
        "返程前时间偏紧",
        "13:30",
        "14:39",
        "69",
    ):
        assert expected in html_output
    assert "amapuri://" not in html_output
    assert "高德专属地图" not in html_output
    assert 'class="return-buffer is-tight" role="alert"' in html_output
    assert "已确认" not in html_output
    assert "已预订" not in html_output
    assert render_itinerary_markdown(itinerary, evidence) == markdown
    assert render_itinerary_html(itinerary, evidence) == html_output


def test_render_sufficient_return_buffer_shows_reserved_minutes() -> None:
    itinerary = _make_transit_itinerary(sufficient_buffer=True)

    markdown = render_itinerary_markdown(itinerary)
    html_output = render_itinerary_html(itinerary)

    assert "已预留约 159 分钟" in markdown
    assert "已预留约 159 分钟" in html_output
    assert 'class="return-buffer" role="note"' in html_output
    assert "返程前时间偏紧" not in markdown
    assert "返程前时间偏紧" not in html_output
    assert "已确认" not in markdown
    assert "已确认" not in html_output


def test_html_blocks_unsafe_transit_and_map_links() -> None:
    itinerary = _make_transit_itinerary()
    day_one = itinerary.days[0]
    malicious_item = day_one.items[1].model_copy(
        update={"map_url": "javascript:alert(21)"}
    )
    malicious_leg = day_one.transit_legs[0].model_copy(
        update={"taxi_url": "javascript:alert(22)"}
    )
    day_one = day_one.model_copy(
        update={
            "items": [day_one.items[0], malicious_item],
            "transit_legs": [malicious_leg, *day_one.transit_legs[1:]],
        }
    )
    malicious = itinerary.model_copy(
        update={
            "days": [day_one, itinerary.days[1]],
            "personal_map_url": "javascript:alert(23)",
        }
    )

    output = render_itinerary_html(malicious)

    assert 'href="javascript:' not in output
    assert "javascript:alert(21)" in output
    assert "javascript:alert(22)" in output
    assert "javascript:alert(23)" not in output
    assert "amapuri://" not in output
    assert "已确认" not in output
    assert "已预订" not in output


def test_markdown_omits_evidence_details_and_keeps_full_evidence_json() -> None:
    itinerary = make_itinerary()
    extra_evidence = [
        Evidence(
            evidence_id=f"ev-train-extra-{index}",
            provider="12306",
            capability=Capability.TRAIN,
            query=f"上海 到 杭州 extra-{index}",
            fetched_at=datetime(2026, 12, 15, 9, 0, tzinfo=UTC),
            ttl=900,
            status=EvidenceStatus.LIVE,
            title=f"extra-{index}",
            source_url=f"https://example.com/extra/{index}",
            action_url=f"https://example.com/extra-book/{index}",
            link_type=LinkType.BOOKING,
            data={"train_no": f"G{index}"},
        )
        for index in range(750)
    ]
    evidence = [*make_evidence(), *extra_evidence]

    markdown = render_itinerary_markdown(itinerary, evidence)
    files = render_package(itinerary, evidence)

    for hidden in (
        "ev-train-1",
        "ev-poi-1",
        "ev-train-extra-0",
        "ev-train-extra-749",
        "高德出行增强",
        "证据与来源",
    ):
        assert hidden not in markdown
    assert "完整证据见 `evidence.json`" in markdown
    assert len(markdown) < 5_000
    assert "已确认" not in markdown
    assert "已预订" not in markdown

    evidence_payload: Any = json.loads(files["evidence.json"])
    assert len(evidence_payload) == 752
    assert evidence_payload[-1]["evidence_id"] == "ev-train-extra-749"
    manifest: Any = json.loads(files["manifest.json"])
    assert manifest["evidence_count"] == 752
    assert len(manifest["evidence_ids"]) == 752

    minimal = Itinerary(
        trip_id="trip-no-linked-evidence",
        revision=1,
        budget=Budget(),
        days=[
            ItineraryDay(
                day=1,
                date=date(2026, 12, 20),
                items=[
                    ItineraryItem(
                        item_id="free-min",
                        kind=ItineraryItemType.FREE_TIME,
                        title="自由活动",
                        start_at=datetime(2026, 12, 20, 9, 0, tzinfo=CST),
                        information_status=InformationStatus.USER_PROVIDED,
                    )
                ],
            )
        ],
    )
    minimal_markdown = render_itinerary_markdown(minimal, extra_evidence)
    assert "完整证据见 `evidence.json`" in minimal_markdown
    assert "ev-train-extra-0" not in minimal_markdown
    assert "ev-train-extra-749" not in minimal_markdown


def test_markdown_omits_transit_evidence_details() -> None:
    itinerary = make_itinerary()
    day_one = itinerary.days[0].model_copy(
        update={
            "transit_legs": [
                TravelLeg(
                    from_item_id="transport-1",
                    to_item_id="poi-1",
                    from_name="杭州东",
                    to_name="西湖",
                    mode="bus",
                    distance_meters=5200,
                    duration_minutes=15,
                    evidence_ids=["ev-leg-linked"],
                    status="live",
                )
            ]
        }
    )
    linked = Evidence(
        evidence_id="ev-leg-linked",
        provider="amap",
        capability=Capability.TRAIN,
        query="transit leg",
        fetched_at=datetime(2026, 12, 15, 9, 0, tzinfo=UTC),
        ttl=600,
        status=EvidenceStatus.LIVE,
        title="行程衔接证据",
    )
    unrelated = linked.model_copy(update={"evidence_id": "ev-unrelated-999"})
    itinerary = itinerary.model_copy(update={"days": [day_one, itinerary.days[1]]})

    markdown = render_itinerary_markdown(itinerary, [*make_evidence(), linked, unrelated])

    assert "**交通衔接**" in markdown
    assert "杭州东 → 西湖" in markdown
    assert "ev-leg-linked" not in markdown
    assert "ev-unrelated-999" not in markdown
    assert "证据:" not in markdown


def test_html_user_facing_view_omits_internal_codes_and_keeps_guidance() -> None:
    itinerary = _make_transit_itinerary()
    evidence = [*make_evidence(), *make_amap_evidence()]
    cost_itinerary = make_cost_mixed_itinerary()
    combined = itinerary.model_copy(
        update={
            "days": [
                itinerary.days[0].model_copy(
                    update={
                        "items": [
                            *itinerary.days[0].items,
                            cost_itinerary.days[0].items[-2],
                            cost_itinerary.days[0].items[-1],
                        ]
                    }
                ),
                itinerary.days[1],
            ],
            "budget": cost_itinerary.budget,
        }
    )

    output = render_itinerary_html(combined, evidence)
    visible = visible_html_text(output)

    assert "行程 ID" not in visible
    assert "trip-render-001" not in output
    assert "data-item-id" not in output
    assert "data-booking-trip" not in output
    assert "ev-train-1" not in output
    assert "ev-poi-1" not in output
    assert "ev-route-1" not in output
    assert "ev-nearby-1" not in output
    assert "交通" in visible
    assert "景点" in visible
    assert "住宿" in visible
    assert "实时核验" not in visible
    assert "未预订" in visible
    assert "免费" in visible
    assert "费用：费用待确认" in visible
    assert "免费项目（无需购票；如需场馆预约请以官方要求为准）" in visible
    assert "交通衔接" in visible
    assert "杭州东 → 西湖" in visible
    assert "公交 · 5200 米 · 15 分钟" in visible
    assert "返程前时间偏紧" in visible
    assert "高德地图" in visible
    assert "高德路线" in visible
    assert "高德专属地图" not in visible
    assert "高德打车" not in visible
    assert "查看来源" in visible
    assert "查看预订" in visible
    assert "高德出行增强" not in visible
    assert "路线/距离" not in visible
    assert "地理与地点" not in visible
    assert "高德唤端链接" not in visible
    assert "仅用于跳转/唤起高德，不自动下单或支付" not in visible
    assert "amapuri://" not in output
    assert "已确认" not in output
    assert "已预订" not in output
    for internal in (
        "证据与来源",
        "项目 ID",
        "供应商/外部 ID",
        "链接类型",
        "证据 ID",
        "TTL",
        "raw_hash",
        "evidence_id",
        "ev-train-1",
        "ev-poi-1",
        "ev-route-1",
        "ev-nearby-1",
        "live_verified",
        "not_booked",
        "requires_external_booking",
        "cached_fresh",
        "estimated",
        "transport",
        "attraction",
        "hotel",
        "free_time",
        "transportation",
        "accommodation",
        "nav_link",
        "taxi_link",
        "personal_map",
        "route",
        "distance",
        "geocode",
        "poi_detail",
        "nearby",
        "weather",
    ):
        assert internal not in visible
    assert "https://example.com/book/g7301" in output
    assert "https://uri.amap.com/marker?" in output
    assert "https://uri.amap.com/navigation?" in output
    assert "amapuri://" not in output
