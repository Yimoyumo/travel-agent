"""Amap enhancement, weather fields, nearby and deeplink rendering tests."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone

from rendering_helpers import (
    make_amap_evidence,
    make_evidence,
    make_itinerary,
    visible_html_text,
)

from travel_agent.domain.enums import (
    Capability,
    EvidenceStatus,
    LinkType,
)
from travel_agent.domain.models import (
    Evidence,
)
from travel_agent.rendering import (
    render_itinerary_html,
    render_itinerary_markdown,
)

CST = timezone(timedelta(hours=8))


def test_markdown_amap_enhancement_groups_facts_and_deeplinks() -> None:
    itinerary = make_itinerary()
    evidence = make_amap_evidence()

    markdown = render_itinerary_markdown(itinerary, evidence)

    assert "## 高德出行增强" in markdown
    assert "### 路线/距离" in markdown
    assert "### 地理与地点" in markdown
    assert "### 天气" in markdown
    assert "### 高德唤端链接" in markdown
    for expected in (
        "`route`",
        "`distance`",
        "`geocode`",
        "`poi_detail`",
        "`nearby`",
        "`weather`",
        "`nav_link`",
        "`taxi_link`",
        "`personal_map`",
        "amap",
        "live",
        "cached",
        "5200",
        "900",
        "1200",
        "浙江省杭州市西湖区",
        "120.15,30.28",
        "西湖",
        "博物馆",
        "晴",
        "18",
        "https://example.com/geo/hangzhou",
        "amapuri://navi?sourceApplication=travel-agent&lat=30.28&lon=120.15",
        "amapuri://drive/taketaxi?sourceApplication=travel-agent&slon=120.15",
        "amapuri://workinamap/createwithtoken?sourceApplication=travel-agent",
        "仅用于跳转/唤起高德，不自动下单或支付",
    ):
        assert expected in markdown
    assert "已确认" not in markdown
    assert "已预订" not in markdown
    assert render_itinerary_markdown(itinerary, evidence) == markdown


def test_html_amap_enhancement_groups_facts_and_deeplinks() -> None:
    itinerary = make_itinerary()
    evidence = make_amap_evidence()

    output = render_itinerary_html(itinerary, evidence)

    assert 'id="amap-heading"' in output
    assert "高德出行增强" in output
    visible = visible_html_text(output)
    for expected in (
        "路线/距离",
        "地理与地点",
        "天气",
        "高德唤端链接",
        "5200",
        "900",
        "浙江省杭州市西湖区",
        "120.15,30.28",
        "西湖",
        "博物馆",
        "晴",
        "18",
        "仅用于跳转/唤起高德，不自动下单或支付",
    ):
        assert expected in visible or expected in output
    for raw_code in (
        "route",
        "distance",
        "geocode",
        "poi_detail",
        "nearby",
        "weather",
        "nav_link",
        "taxi_link",
        "personal_map",
        "ev-route-1",
        "ev-nearby-1",
        "live",
        "cached",
        "amap",
    ):
        assert raw_code not in visible
    for expected_url in (
        "https://example.com/geo/hangzhou",
        "amapuri://navi?sourceApplication=travel-agent",
        "amapuri://drive/taketaxi?sourceApplication=travel-agent",
        "amapuri://workinamap/createwithtoken?sourceApplication=travel-agent",
    ):
        assert expected_url in output
    assert (
        'href="amapuri://navi?sourceApplication=travel-agent&amp;lat=30.28&amp;lon=120.15"'
        in output
    )
    assert "已确认" not in output
    assert "已预订" not in output
    assert "<link" not in output
    assert "url(" not in output
    assert render_itinerary_html(itinerary, evidence) == output


def test_amap_enhancement_renders_real_amap_weather_fields() -> None:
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

    for expected in (
        "日期: 2026-12-20",
        "白天天气: 晴",
        "夜间天气: 多云",
        "最高温: 18",
        "最低温: 8",
        "白天风向: 北风",
        "夜间风向: 东北风",
        "白天风力: 1-3",
        "夜间风力: 1-3",
    ):
        assert expected in markdown
    for expected in (
        "日期",
        "2026-12-20",
        "白天天气",
        "晴",
        "夜间天气",
        "多云",
        "最高温",
        "18",
        "最低温",
        "8",
        "白天风向",
        "北风",
        "夜间风向",
        "东北风",
        "白天风力",
        "1-3",
        "夜间风力",
    ):
        assert expected in output
    assert "温度" not in markdown
    assert "温度" not in output


def test_amap_enhancement_section_omitted_without_amap_evidence() -> None:
    itinerary = make_itinerary()
    evidence = make_evidence()

    markdown = render_itinerary_markdown(itinerary, evidence)
    html_output = render_itinerary_html(itinerary, evidence)

    assert "高德出行增强" not in markdown
    assert "高德出行增强" not in html_output


def test_amap_enhancement_escapes_malicious_fields_and_blocks_unsafe_links() -> None:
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

    output = render_itinerary_html(itinerary, evidence)

    for marker in range(1, 8):
        assert f"<script>alert({marker})</script>" not in output
    assert "<img src=x" not in output
    assert "<svg onload" not in output
    assert 'href="javascript:' not in output
    assert "javascript:alert(5)" in output
    assert "&lt;script&gt;alert(6)&lt;/script&gt;" in output
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in output
    assert (
        'href="amapuri://navi?sourceApplication=travel-agent&amp;lat=30.28&amp;lon=120.15"'
        in output
    )
    assert "高德出行增强" in output
    assert "已确认" not in output
    assert "已预订" not in output


def test_markdown_and_html_limit_nearby_and_readable_json_queries() -> None:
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
    invalid_json = Evidence(
        evidence_id="ev-route-invalid-json",
        provider="amap",
        capability=Capability.DISTANCE,
        query="{not-json",
        fetched_at=datetime(2026, 12, 15, 9, 11, tzinfo=UTC),
        ttl=600,
        status=EvidenceStatus.LIVE,
        title="距离查询",
        data={"distance": 1200},
    )
    evidence = [*make_amap_evidence(), route_json, invalid_json, *extra_nearby]

    markdown = render_itinerary_markdown(itinerary, evidence)
    html_output = render_itinerary_html(itinerary, evidence)
    visible = visible_html_text(html_output)

    assert "西湖（120.15,30.28） → 灵隐寺（120.13,30.24）" in markdown
    assert '"origin"' not in markdown
    assert "{not-json" not in markdown
    assert "ev-nearby-1" in markdown
    assert "ev-nearby-extra-3" in markdown
    assert "ev-nearby-extra-4" not in markdown
    assert "其余 4 条见 evidence.json" in markdown
    assert "不覆盖本次行程日期" not in markdown or "天气" in markdown

    assert "周边点0" in visible
    assert "周边点3" in visible
    assert "周边点4" not in visible
    assert "周边点7" not in visible
    assert "其余 4 条周边地点已省略" in visible
    assert '"origin"' not in visible
    assert "{not-json" not in visible
    assert "ev-nearby-extra-4" not in visible
    assert "ev-route-json" not in visible
    assert "已确认" not in html_output
    assert "已预订" not in html_output
