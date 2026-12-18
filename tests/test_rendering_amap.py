"""Amap web links, compact weather and evidence-omission rendering tests."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone

from rendering_helpers import (
    _make_transit_itinerary,
    make_amap_evidence,
    make_evidence,
    make_itinerary,
    visible_html_text,
)

from travel_agent.domain.enums import Capability, EvidenceStatus, LinkType
from travel_agent.domain.models import Evidence
from travel_agent.rendering import (
    render_itinerary_html,
    render_itinerary_markdown,
)

CST = timezone(timedelta(hours=8))


def test_human_docs_omit_amap_evidence_dump_and_internal_fields() -> None:
    itinerary = make_itinerary()
    evidence = [*make_amap_evidence(), *make_evidence()]

    markdown = render_itinerary_markdown(itinerary, evidence)
    html_output = render_itinerary_html(itinerary, evidence)
    visible = visible_html_text(html_output)

    for forbidden in (
        "高德出行增强",
        "路线/距离",
        "地理与地点",
        "高德唤端链接",
        "仅用于跳转/唤起高德",
        "ev-route-1",
        "ev-nearby-1",
        "ev-weather-1",
        "ev-nav-1",
        "ev-taxi-1",
        "ev-map-1",
        "`route`",
        "`distance`",
        "`geocode`",
        "`poi_detail`",
        "`nearby`",
        "`weather`",
        "`nav_link`",
        "`taxi_link`",
        "`personal_map`",
        "amapuri://",
    ):
        assert forbidden not in markdown
    for forbidden in (
        "高德出行增强",
        "路线/距离",
        "地理与地点",
        "高德唤端链接",
        "仅用于跳转/唤起高德",
        "ev-route-1",
        "ev-nearby-1",
        "ev-weather-1",
        "ev-nav-1",
        "ev-taxi-1",
        "ev-map-1",
        "nav_link",
        "taxi_link",
        "personal_map",
        "amapuri://",
    ):
        assert forbidden not in visible
    assert render_itinerary_markdown(itinerary, evidence) == markdown
    assert render_itinerary_html(itinerary, evidence) == html_output


def test_real_weather_fields_render_compactly_in_day_header() -> None:
    itinerary = make_itinerary()
    evidence = [
        Evidence(
            evidence_id="ev-amap-weather-real",
            provider="amap",
            capability=Capability.WEATHER,
            query="杭州 2026-12-20",
            fetched_at=datetime(2026, 12, 15, 9, 30, tzinfo=UTC),
            ttl=3600,
            status=EvidenceStatus.LIVE,
            title="杭州天气",
            data={
                "city": "杭州",
                "date": "2026-12-20",
                "dayweather": "晴",
                "nightweather": "多云",
                "daytemp": "18",
                "nighttemp": "8",
                "daywind": "北风",
                "nightwind": "东北风",
                "daypower": "1-3",
                "nightpower": "1-3",
            },
        )
    ]

    markdown = render_itinerary_markdown(itinerary, evidence)
    output = render_itinerary_html(itinerary, evidence)
    visible = visible_html_text(output)

    expected = "天气：⛅ 晴 / 多云 · 18℃ / 8℃ · 北风 1-3"
    assert expected in markdown
    assert "⛅ 晴 / 多云" in visible
    assert "18℃ / 8℃" in visible
    assert "北风 1-3" in visible
    assert "天气" in visible
    for verbose in (
        "白天天气",
        "夜间天气",
        "最高温",
        "最低温",
        "白天风向",
        "夜间风向",
        "白天风力",
        "夜间风力",
        "东北风",
        "ev-amap-weather-real",
    ):
        assert verbose not in markdown
        assert verbose not in visible


def test_amap_deeplinks_convert_to_https_web_links() -> None:
    itinerary = _make_transit_itinerary(sufficient_buffer=False)
    evidence = [*make_evidence(), *make_amap_evidence()]

    markdown = render_itinerary_markdown(itinerary, evidence)
    html_output = render_itinerary_html(itinerary, evidence)

    assert "https://uri.amap.com/marker?" in markdown
    assert "https://uri.amap.com/navigation?" in markdown
    assert "https://uri.amap.com/marker?" in html_output
    assert "https://uri.amap.com/navigation?" in html_output
    assert "amapuri://" not in markdown
    assert "amapuri://" not in html_output
    assert "高德专属地图" not in markdown
    assert "高德专属地图" not in html_output


def test_unsafe_or_malicious_evidence_never_leaks_into_human_docs() -> None:
    itinerary = make_itinerary()
    evidence = [
        Evidence(
            evidence_id="ev-amap-xss",
            provider='<script>alert(1)</script>',
            capability=Capability.NAV_LINK,
            query='"><script>alert(2)</script>',
            fetched_at=datetime(2026, 12, 15, 9, 20, tzinfo=UTC),
            ttl=600,
            status=EvidenceStatus.LIVE,
            title='<img src=x onerror="alert(3)">',
            source_url='https://example.com/?q="><script>alert(4)</script>',
            action_url="javascript:alert(5)",
            link_type=LinkType.MAP,
            data={
                "name": "<script>alert(6)</script>",
                "address": '"><svg onload=alert(7)>',
            },
        ),
        Evidence(
            evidence_id="ev-amap-safe",
            provider="amap",
            capability=Capability.NAV_LINK,
            query="navi",
            fetched_at=datetime(2026, 12, 15, 9, 21, tzinfo=UTC),
            ttl=600,
            status=EvidenceStatus.LIVE,
            title="安全深链",
            action_url=(
                "amapuri://navi?sourceApplication=travel-agent"
                "&lat=30.28&lon=120.15"
            ),
            link_type=LinkType.MAP,
            data={"name": "西湖"},
        ),
    ]

    markdown = render_itinerary_markdown(itinerary, evidence)
    output = render_itinerary_html(itinerary, evidence)

    for marker in range(1, 8):
        assert f"<script>alert({marker})</script>" not in output
        assert f"<script>alert({marker})</script>" not in markdown
    assert "javascript:alert(5)" not in output
    assert "ev-amap-xss" not in output
    assert "ev-amap-xss" not in markdown
    assert "amapuri://" not in output
    assert "amapuri://" not in markdown
    assert "高德出行增强" not in output
    assert "已确认" not in output
    assert "已预订" not in output


def test_nearby_and_raw_queries_are_not_dumped_into_human_docs() -> None:
    itinerary = make_itinerary()
    extra_nearby = [
        Evidence(
            evidence_id=f"ev-nearby-extra-{index}",
            provider="amap",
            capability=Capability.NEARBY,
            query="博物馆 @120.15,30.28",
            fetched_at=datetime(2026, 12, 15, 9, 14, tzinfo=UTC),
            ttl=3600,
            status=EvidenceStatus.LIVE,
            title=f"周边点{index}",
            data={"name": f"周边点{index}", "keyword": "博物馆"},
        )
        for index in range(8)
    ]
    json_query = json.dumps(
        {
            "origin": {"name": "西湖", "location": "120.15,30.28"},
            "destination": {"name": "灵隐寺", "location": "120.13,30.24"},
            "mode": "bus",
        },
        ensure_ascii=False,
    )
    route_json = Evidence(
        evidence_id="ev-route-json",
        provider="amap",
        capability=Capability.ROUTE,
        query=json_query,
        fetched_at=datetime(2026, 12, 15, 9, 10, tzinfo=UTC),
        ttl=600,
        status=EvidenceStatus.LIVE,
        title="路线查询",
        data={"distance": 5200, "duration": 900},
    )
    evidence = [*make_amap_evidence(), route_json, *extra_nearby]

    markdown = render_itinerary_markdown(itinerary, evidence)
    html_output = render_itinerary_html(itinerary, evidence)
    visible = visible_html_text(html_output)

    assert '"origin"' not in markdown
    assert '"origin"' not in visible
    assert "ev-nearby-extra-0" not in markdown
    assert "ev-nearby-extra-0" not in visible
    assert "ev-route-json" not in visible
    assert "周边点0" not in visible
    assert "其余 4 条见 evidence.json" not in markdown
    assert "高德出行增强" not in markdown
    assert "高德出行增强" not in visible
    assert "已确认" not in html_output
    assert "已预订" not in html_output
