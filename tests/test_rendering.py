"""Rendering tests for delivery package provenance, statuses and links."""

from __future__ import annotations

import hashlib
import html as html_lib
import json
import re
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any

import pytest

from travel_agent.domain.enums import (
    BookingStatus,
    BudgetCategory,
    Capability,
    EvidenceStatus,
    InformationStatus,
    ItineraryItemType,
    LinkType,
)
from travel_agent.domain.models import (
    Budget,
    BudgetLine,
    DateRange,
    Evidence,
    Itinerary,
    ItineraryDay,
    ItineraryItem,
    TravelLeg,
    WeatherBackup,
)
from travel_agent.rendering import (
    CORE_PACKAGE_FILES,
    DEFAULT_PACKAGE_FORMATS,
    normalize_formats,
    render_booking_checklist_markdown,
    render_budget_markdown,
    render_evidence_json,
    render_itinerary_html,
    render_itinerary_ics,
    render_itinerary_markdown,
    render_manifest_json,
    render_package,
    render_trip_json,
)

CST = timezone(timedelta(hours=8))


def visible_html_text(document: str) -> str:
    """Extract user-visible text from an HTML document for assertions."""

    body = document.split("<body>", 1)[-1].split("</body>", 1)[0]
    body = re.sub(r"<script.*?</script>", " ", body, flags=re.DOTALL)
    body = re.sub(r"<style.*?</style>", " ", body, flags=re.DOTALL)
    text = html_lib.unescape(re.sub(r"<[^>]+>", " ", body))
    return " ".join(text.split())


def make_evidence() -> list[Evidence]:
    return [
        Evidence(
            evidence_id="ev-train-1",
            provider="12306",
            capability=Capability.TRAIN,
            query="上海 到 杭州 2026-12-20",
            fetched_at=datetime(2026, 12, 15, 9, 0, tzinfo=UTC),
            ttl=900,
            status=EvidenceStatus.LIVE,
            title="G7301 车次",
            source_url="https://example.com/train/g7301",
            action_url="https://example.com/book/g7301",
            link_type=LinkType.BOOKING,
            data={"train_no": "G7301", "price": 73},
        ),
        Evidence(
            evidence_id="ev-poi-1",
            provider="amap",
            capability=Capability.POI,
            query="杭州 西湖",
            fetched_at=datetime(2026, 12, 15, 8, 30, tzinfo=UTC),
            ttl=86400,
            status=EvidenceStatus.CACHED,
            title="西湖",
            source_url="https://example.com/poi/xihu",
            link_type=LinkType.MAP,
            data={"name": "西湖"},
        ),
    ]


def make_amap_evidence() -> list[Evidence]:
    return [
        Evidence(
            evidence_id="ev-route-1",
            provider="amap",
            capability=Capability.ROUTE,
            query="bus: 西湖->灵隐寺",
            fetched_at=datetime(2026, 12, 15, 9, 10, tzinfo=UTC),
            ttl=600,
            status=EvidenceStatus.LIVE,
            title="西湖→灵隐寺路线",
            source_url="https://uri.amap.com/route?p=120.15,30.28",
            data={
                "distance": 5200,
                "duration": 900,
                "origin": "西湖",
                "destination": "灵隐寺",
            },
        ),
        Evidence(
            evidence_id="ev-distance-1",
            provider="amap",
            capability=Capability.DISTANCE,
            query="straight: 西湖->灵隐寺",
            fetched_at=datetime(2026, 12, 15, 9, 11, tzinfo=UTC),
            ttl=600,
            status=EvidenceStatus.LIVE,
            title="直线距离",
            data={"distance": 1200, "duration": 300, "mode": "straight"},
        ),
        Evidence(
            evidence_id="ev-geo-1",
            provider="amap",
            capability=Capability.GEOCODE,
            query="杭州 杭州",
            fetched_at=datetime(2026, 12, 15, 9, 12, tzinfo=UTC),
            ttl=86400,
            status=EvidenceStatus.LIVE,
            title="杭州坐标",
            source_url="https://example.com/geo/hangzhou",
            data={
                "formatted_address": "浙江省杭州市西湖区",
                "location": "120.15,30.28",
                "city": "杭州",
            },
        ),
        Evidence(
            evidence_id="ev-poi-detail-1",
            provider="amap",
            capability=Capability.POI_DETAIL,
            query="B0POI001",
            fetched_at=datetime(2026, 12, 15, 9, 13, tzinfo=UTC),
            ttl=3600,
            status=EvidenceStatus.CACHED,
            title="西湖详情",
            source_url="https://uri.amap.com/marker?p=120.15,30.28",
            data={"name": "西湖", "address": "浙江省杭州市西湖区"},
        ),
        Evidence(
            evidence_id="ev-nearby-1",
            provider="amap",
            capability=Capability.NEARBY,
            query="博物馆 @120.15,30.28",
            fetched_at=datetime(2026, 12, 15, 9, 14, tzinfo=UTC),
            ttl=3600,
            status=EvidenceStatus.LIVE,
            title="周边博物馆",
            data={
                "name": "浙江省博物馆",
                "keyword": "博物馆",
                "radius": 2000,
            },
        ),
        Evidence(
            evidence_id="ev-weather-1",
            provider="amap",
            capability=Capability.WEATHER,
            query="杭州 2026-12-20 3d",
            fetched_at=datetime(2026, 12, 15, 9, 15, tzinfo=UTC),
            ttl=3600,
            status=EvidenceStatus.LIVE,
            title="杭州天气",
            data={"city": "杭州", "condition": "晴", "temperature": 18},
        ),
        Evidence(
            evidence_id="ev-nav-1",
            provider="amap",
            capability=Capability.NAV_LINK,
            query="navi 120.15,30.28",
            fetched_at=datetime(2026, 12, 15, 9, 16, tzinfo=UTC),
            ttl=600,
            status=EvidenceStatus.LIVE,
            title="高德导航",
            action_url=(
                "amapuri://navi?sourceApplication=travel-agent"
                "&lat=30.28&lon=120.15"
            ),
            link_type=LinkType.MAP,
            data={"name": "西湖"},
        ),
        Evidence(
            evidence_id="ev-taxi-1",
            provider="amap",
            capability=Capability.TAXI_LINK,
            query="taxi 120.15,30.28->120.13,30.24",
            fetched_at=datetime(2026, 12, 15, 9, 17, tzinfo=UTC),
            ttl=600,
            status=EvidenceStatus.LIVE,
            title="高德打车",
            action_url=(
                "amapuri://drive/taketaxi?sourceApplication=travel-agent"
                "&slon=120.15&slat=30.28&dlon=120.13&dlat=30.24"
            ),
            link_type=LinkType.MAP,
            data={"distance": 3500},
        ),
        Evidence(
            evidence_id="ev-map-1",
            provider="amap",
            capability=Capability.PERSONAL_MAP,
            query="personal_map 杭州行程点位 lines=1",
            fetched_at=datetime(2026, 12, 15, 9, 18, tzinfo=UTC),
            ttl=600,
            status=EvidenceStatus.LIVE,
            title="杭州行程点位",
            action_url=(
                "amapuri://workinamap/createwithtoken"
                "?sourceApplication=travel-agent&orgName=Hangzhou"
            ),
            link_type=LinkType.MAP,
            data={"name": "推荐点位", "org_name": "杭州行程点位"},
        ),
    ]


def make_itinerary() -> Itinerary:
    day_one = ItineraryDay(
        day=1,
        date=date(2026, 12, 20),
        title="杭州",
        items=[
            ItineraryItem(
                item_id="transport-1",
                kind=ItineraryItemType.TRANSPORT,
                title="G7301 上海→杭州",
                start_at=datetime(2026, 12, 20, 7, 30, tzinfo=CST),
                end_at=datetime(2026, 12, 20, 9, 30, tzinfo=CST),
                city="杭州",
                location="杭州东站",
                provider="12306",
                external_id="g7301",
                evidence_ids=["ev-train-1"],
                information_status=InformationStatus.LIVE_VERIFIED,
                booking_status=BookingStatus.REQUIRES_EXTERNAL_BOOKING,
                cost=73.0,
                source_url="https://example.com/train/g7301",
                action_url="https://example.com/book/g7301",
                link_type=LinkType.BOOKING,
                notes=["二等座查询价"],
            ),
            ItineraryItem(
                item_id="poi-1",
                kind=ItineraryItemType.ATTRACTION,
                title="西湖",
                start_at=datetime(2026, 12, 20, 10, 30, tzinfo=CST),
                end_at=datetime(2026, 12, 20, 12, 30, tzinfo=CST),
                city="杭州",
                provider="amap",
                external_id="poi-1",
                evidence_ids=["ev-poi-1"],
                information_status=InformationStatus.CACHED_FRESH,
                booking_status=BookingStatus.NOT_BOOKED,
                cost=0.0,
                source_url="https://example.com/poi/xihu",
                link_type=LinkType.MAP,
            ),
        ],
        notes=["雨天备选室内安排需自行确认"],
    )
    day_two = ItineraryDay(
        day=2,
        date=date(2026, 12, 21),
        title="杭州",
        items=[
            ItineraryItem(
                item_id="hotel-1",
                kind=ItineraryItemType.HOTEL,
                title="西湖酒店",
                start_at=datetime(2026, 12, 21, 15, 0, tzinfo=CST),
                city="杭州",
                provider="fliggy",
                external_id="hotel-1",
                evidence_ids=["ev-hotel-1"],
                information_status=InformationStatus.ESTIMATED,
                booking_status=BookingStatus.NOT_BOOKED,
                cost=400.0,
                action_url="https://example.com/hotel/hotel-1",
                link_type=LinkType.BOOKING,
            ),
            ItineraryItem(
                item_id="free-1",
                kind=ItineraryItemType.FREE_TIME,
                title="杭州自由活动",
                start_at=datetime(2026, 12, 21, 9, 30, tzinfo=CST),
                end_at=datetime(2026, 12, 21, 11, 30, tzinfo=CST),
                city="杭州",
                information_status=InformationStatus.USER_PROVIDED,
            ),
        ],
    )
    budget = Budget(
        currency="CNY",
        lines=[
            BudgetLine(
                category=BudgetCategory.TRANSPORTATION,
                label="G7301 上海→杭州",
                amount=73.0,
                quantity=1,
                source_item_id="transport-1",
                information_status=InformationStatus.LIVE_VERIFIED,
            ),
            BudgetLine(
                category=BudgetCategory.ACCOMMODATION,
                label="西湖酒店",
                amount=400.0,
                quantity=1,
                source_item_id="hotel-1",
                information_status=InformationStatus.ESTIMATED,
            ),
        ],
        total=473.0,
        per_person=236.5,
        limit=1000.0,
        within_budget=True,
        notes=["按 2 人分摊"],
    )
    return Itinerary(
        trip_id="trip-render-001",
        revision=2,
        title="杭州 2 日行程",
        origin="上海",
        destinations=["杭州"],
        date_range=DateRange(start_date=date(2026, 12, 20), end_date=date(2026, 12, 21)),
        days=[day_one, day_two],
        budget=budget,
        assumptions=["价格为查询时点展示价"],
        risks=["酒店证据为估算，出行前需复核"],
        pending_confirmations=["西湖预约规则待确认"],
        change_reason="调整酒店",
        generated_at=datetime(2026, 12, 15, 10, 0, tzinfo=UTC),
    )


def test_render_package_creates_core_files() -> None:
    itinerary = make_itinerary()
    evidence = make_evidence()

    files = render_package(itinerary, evidence)

    assert DEFAULT_PACKAGE_FORMATS == ("md", "json", "html", "ics")
    assert len(CORE_PACKAGE_FILES) == 8
    assert set(files) == set(CORE_PACKAGE_FILES)
    assert all(content.endswith("\n") for content in files.values())
    assert files["itinerary.md"].startswith("# 杭州 2 日行程")
    assert files["budget.md"].startswith("# 预算汇总")
    assert files["booking-checklist.md"].startswith("# 待预订清单")
    html_output = files["itinerary.html"]
    assert html_output.startswith("<!DOCTYPE html>")
    assert "localStorage" in html_output
    assert 'role="tablist"' in html_output
    ics_output = files["itinerary.ics"]
    assert ics_output.startswith("BEGIN:VCALENDAR\r\n")
    assert ics_output.endswith("END:VCALENDAR\r\n")
    assert "BEGIN:VEVENT" in ics_output
    assert "END:VEVENT" in ics_output
    assert "\n" not in ics_output.replace("\r\n", "")
    assert ics_output == render_itinerary_ics(itinerary)


def test_normalize_formats_supports_ics_aliases_and_deduplicates() -> None:
    assert normalize_formats(["HTML", "ical", "ics", "icalendar", "md"]) == [
        "html",
        "ics",
        "md",
    ]
    with pytest.raises(ValueError, match="unsupported format"):
        normalize_formats(["pdf"])


def test_trip_and_evidence_json_are_pure_model_facts() -> None:
    itinerary = make_itinerary()
    evidence = make_evidence()

    trip_payload: Any = json.loads(render_trip_json(itinerary))
    evidence_payload: Any = json.loads(render_evidence_json(evidence))

    assert trip_payload == itinerary.model_dump(mode="json")
    assert evidence_payload == [item.model_dump(mode="json") for item in evidence]
    assert trip_payload["trip_id"] == "trip-render-001"
    assert evidence_payload[0]["evidence_id"] == "ev-train-1"


def test_itinerary_markdown_contains_statuses_sources_links_and_sections() -> None:
    itinerary = make_itinerary()
    evidence = make_evidence()

    markdown = render_itinerary_markdown(itinerary, evidence)

    for expected in (
        "杭州 2 日行程",
        "## 第 1 天 · 2026-12-20（周日） · 杭州",
        "## 第 2 天 · 2026-12-21（周一） · 杭州",
        "trip-render-001",
        "版本: 2",
        "2026-12-20 ~ 2026-12-21",
        "G7301 上海→杭州",
        "07:30–09:30",
        "### 07:30–09:30 · 交通 · G7301 上海→杭州",
        "### 10:30–12:30 · 景点 · 西湖",
        "实时核验",
        "缓存有效",
        "估算",
        "用户提供",
        "需外部预订",
        "未预订",
        "预订链接",
        "地图链接",
        "https://example.com/train/g7301",
        "https://example.com/book/g7301",
        "https://example.com/poi/xihu",
        "https://example.com/hotel/hotel-1",
        "ev-train-1",
        "ev-poi-1",
        "12306",
        "amap",
        "CNY 473.00",
        "CNY 236.50",
        "价格为查询时点展示价",
        "酒店证据为估算，出行前需复核",
        "西湖预约规则待确认",
        "修改原因: 调整酒店",
    ):
        assert expected in markdown
    for raw_code in (
        "`transport`",
        "`attraction`",
        "`hotel`",
        "`free_time`",
        "`live_verified`",
        "`cached_fresh`",
        "`estimated`",
        "`user_provided`",
        "`requires_external_booking`",
        "`not_booked`",
        "`booking`",
        "`map`",
    ):
        assert raw_code not in markdown
    assert "第 1 天：杭州" not in markdown
    assert "已确认" not in markdown
    assert "已预订" not in markdown


def test_budget_markdown_renders_lines_and_totals() -> None:
    itinerary = make_itinerary()

    markdown = render_budget_markdown(itinerary)

    assert "预算明细" in markdown
    assert "G7301 上海→杭州" in markdown
    assert "西湖酒店" in markdown
    assert "CNY 473.00" in markdown
    assert "CNY 1000.00" in markdown
    assert "实时核验" in markdown
    assert "估算" in markdown
    assert "live_verified" not in markdown
    assert "estimated" not in markdown
    assert "按 2 人分摊" in markdown


def test_booking_checklist_uses_booking_status_and_links() -> None:
    itinerary = make_itinerary()
    evidence = make_evidence()

    markdown = render_booking_checklist_markdown(itinerary, evidence)

    assert "G7301 上海→杭州" in markdown
    assert "西湖酒店" in markdown
    assert "需外部预订" in markdown
    assert "未预订" in markdown
    assert "requires_external_booking" not in markdown
    assert "not_booked" not in markdown
    assert "https://example.com/book/g7301" in markdown
    assert "https://example.com/hotel/hotel-1" in markdown
    assert "杭州自由活动" not in markdown
    assert "已确认" not in markdown
    assert "已预订" not in markdown


def test_manifest_lists_hashes_and_sizes_for_rendered_files() -> None:
    itinerary = make_itinerary()
    evidence = make_evidence()

    files = render_package(itinerary, evidence)
    manifest: Any = json.loads(files["manifest.json"])

    assert manifest["trip_id"] == itinerary.trip_id
    assert manifest["revision"] == itinerary.revision
    assert manifest["content_hash"].startswith("sha256:")
    assert manifest["evidence_count"] == len(evidence)
    entries = {entry["path"]: entry for entry in manifest["files"]}
    assert set(entries) == set(files) - {"manifest.json"}
    assert "manifest.json" not in entries
    assert {"itinerary.html", "itinerary.ics"} <= set(entries)
    assert b"\r\n" in files["itinerary.ics"].encode("utf-8")
    for name, entry in entries.items():
        encoded = files[name].encode("utf-8")
        assert entry["sha256"] == f"sha256:{hashlib.sha256(encoded).hexdigest()}"
        assert entry["size_bytes"] == len(encoded)


def test_manifest_can_be_rendered_standalone() -> None:
    itinerary = make_itinerary()
    evidence = make_evidence()

    manifest: Any = json.loads(render_manifest_json(itinerary, evidence))

    assert manifest["trip_id"] == itinerary.trip_id
    assert {entry["path"] for entry in manifest["files"]} == set(CORE_PACKAGE_FILES) - {
        "manifest.json"
    }


def test_formats_filter_optional_files() -> None:
    itinerary = make_itinerary()
    evidence = make_evidence()

    default_files = render_package(itinerary, evidence)
    assert set(default_files) == set(CORE_PACKAGE_FILES)
    assert "itinerary.html" in default_files
    assert "itinerary.ics" in default_files

    md_only = render_package(itinerary, evidence, formats=["md"])
    assert len(md_only) == 4
    assert set(md_only) == {
        "itinerary.md",
        "budget.md",
        "booking-checklist.md",
        "manifest.json",
    }

    json_only = render_package(itinerary, evidence, formats=["json"])
    assert len(json_only) == 3
    assert set(json_only) == {"trip.json", "evidence.json", "manifest.json"}

    md_json = render_package(itinerary, evidence, formats=["md", "json"])
    assert "itinerary.html" not in md_json
    assert "itinerary.ics" not in md_json

    html_only = render_package(itinerary, evidence, formats=["html"])
    assert set(html_only) == {"itinerary.html", "manifest.json"}
    html_manifest: Any = json.loads(html_only["manifest.json"])
    assert {entry["path"] for entry in html_manifest["files"]} == {"itinerary.html"}

    ics_only = render_package(itinerary, evidence, formats=["ics"])
    assert set(ics_only) == {"itinerary.ics", "manifest.json"}
    ics_manifest: Any = json.loads(ics_only["manifest.json"])
    assert {entry["path"] for entry in ics_manifest["files"]} == {"itinerary.ics"}

    with_html = render_package(itinerary, evidence, formats=["md", "json", "html"])
    assert "itinerary.html" in with_html
    assert "itinerary.ics" not in with_html
    manifest: Any = json.loads(with_html["manifest.json"])
    assert any(entry["path"] == "itinerary.html" for entry in manifest["files"])

    with pytest.raises(ValueError, match="unsupported format"):
        render_package(itinerary, evidence, formats=["pdf"])


def test_html_rendering_escapes_facts_and_keeps_links() -> None:
    itinerary = make_itinerary().model_copy(update={"title": "杭州 <script>alert(1)</script>"})
    evidence = make_evidence()

    output = render_itinerary_html(itinerary, evidence)
    visible = visible_html_text(output)

    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in output
    assert "<script>alert(1)</script>" not in output
    assert "https://example.com/book/g7301" in output
    assert "实时核验" in visible
    assert "未预订" in visible
    assert "需外部预订" in visible
    for raw_code in (
        "live_verified",
        "cached_fresh",
        "not_booked",
        "requires_external_booking",
        "evidence_id",
        "link_type",
    ):
        assert raw_code not in visible
    assert "证据与来源" not in output
    assert "ev-train-1" not in visible
    assert "ev-poi-1" not in visible
    assert "已确认" not in output
    assert "已预订" not in output


def test_minimal_itinerary_does_not_invent_links_or_statuses() -> None:
    itinerary = Itinerary(
        trip_id="trip-minimal",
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

    markdown = render_itinerary_markdown(itinerary)
    checklist = render_booking_checklist_markdown(itinerary)
    budget = render_budget_markdown(itinerary)

    assert "http://" not in markdown
    assert "https://" not in markdown
    assert "无待预订项" in checklist
    assert "无预算明细" in budget
    assert "用户提供" in markdown
    assert "未预订" in markdown
    assert "user_provided" not in markdown
    assert "not_booked" not in markdown
    assert "已确认" not in markdown
    assert "已预订" not in markdown


def test_interactive_html_structure_and_progressive_enhancement() -> None:
    itinerary = make_itinerary()
    evidence = make_evidence()

    output = render_itinerary_html(itinerary, evidence)

    assert output.startswith("<!DOCTYPE html>")
    assert '<html lang="zh-CN">' in output
    assert 'name="viewport"' in output
    assert 'role="tablist"' in output
    assert output.count('role="tab"') >= 2
    assert 'role="tabpanel"' in output
    assert 'aria-controls="day-panel-0"' in output
    assert 'aria-labelledby="day-tab-0"' in output
    assert 'aria-selected="true"' in output
    assert 'aria-selected="false"' in output
    assert 'tabindex="-1"' in output
    # Day panels must stay readable without JavaScript.
    assert not re.search(r'id="day-panel-\d+"[^>]*\bhidden\b', output)
    assert 'class="day-panel is-active"' in output
    assert "每日行程" in output
    assert "G7301 上海→杭州" in output
    assert "西湖酒店" in output
    assert "杭州自由活动" in output
    assert "<details" in output
    assert "<summary" in output
    assert "@media print" in output
    assert "localStorage" in output
    assert "JSON.parse" in output
    assert "JSON.stringify" in output
    # Self-contained: no external CSS/JS/fonts/images or remote imports.
    assert "<link" not in output
    assert "@import" not in output
    assert "url(" not in output
    assert not re.search(r"<script[^>]*\bsrc=", output)
    assert not re.search(r"<img\b", output)
    assert "cdn." not in output.casefold()


def test_interactive_html_budget_booking_and_evidence_sections() -> None:
    itinerary = make_itinerary()
    evidence = make_evidence()

    output = render_itinerary_html(itinerary, evidence)

    # Overview and budget facts derived from the models.
    assert "trip-render-001" not in output
    assert "杭州 2 日行程" in output
    assert "修改原因" in output and "调整酒店" in output
    assert "CNY 473.00" in output
    assert "CNY 236.50" in output
    assert "CNY 1000.00" in output
    assert "在预算范围内" in output
    assert "G7301 上海→杭州" in output
    assert "西湖酒店" in output
    assert "15.43%" in output
    assert "84.57%" in output
    assert "47.30%" in output
    assert "预算使用比例" in output
    assert "按 2 人分摊" in output
    # Local-only booking checklist uses hashed storage keys without raw IDs.
    assert 'data-booking-scope="' in output
    assert 'data-booking-trip=' not in output
    assert 'data-item-id=' not in output
    assert output.count('data-booking-key="') == 3
    assert 'type="checkbox"' in output
    assert "travel-agent:booking:" in output
    assert "不代表已完成预订或支付" in output
    assert "仅作为当前浏览器本地标记" in output
    # Simplified HTML keeps provenance links but drops the full evidence dump.
    assert "证据与来源" not in output
    visible = visible_html_text(output)
    assert "ev-train-1" not in visible
    assert "ev-poi-1" not in visible
    assert "上海 到 杭州 2026-12-20" not in visible
    assert "2026-12-15T09:00:00+00:00" not in visible
    assert "900s" not in visible
    assert "12306" in visible
    assert "高德" in visible
    assert "https://example.com/train/g7301" in output
    assert "https://example.com/book/g7301" in output
    assert "https://example.com/poi/xihu" in output
    assert "已确认" not in output
    assert "已预订" not in output


def test_interactive_html_escapes_malicious_content_everywhere() -> None:
    base_itinerary = make_itinerary()
    day_one = base_itinerary.days[0]
    malicious_item = ItineraryItem(
        item_id="xss-item",
        kind=ItineraryItemType.ATTRACTION,
        title="<svg onload=alert(14)>",
        start_at=datetime(2026, 12, 20, 16, 0, tzinfo=CST),
        end_at=datetime(2026, 12, 20, 17, 0, tzinfo=CST),
        city="杭州",
        location='"><img src=x onerror="alert(15)">',
        provider="<script>alert(17)</script>",
        external_id="xss-external-id",
        evidence_ids=["ev-xss"],
        information_status=InformationStatus.ESTIMATED,
        booking_status=BookingStatus.NOT_BOOKED,
        cost_known=False,
        source_url='https://example.com/?q="><script>alert(18)</script>',
        action_url="javascript:alert(19)",
        map_url="javascript:alert(20)",
        notes=["<script>alert(16)</script>"],
    )
    day_one = day_one.model_copy(
        update={"items": [*day_one.items, malicious_item]}
    )
    itinerary = base_itinerary.model_copy(
        update={
            "title": '行程 <img src=x onerror="alert(1)">',
            "origin": "<script>alert(2)</script>",
            "destinations": ['杭州"><script>alert(3)</script>'],
            "change_reason": "<b>修改</b>",
            "assumptions": ["假设 <script>alert(4)</script>"],
            "risks": ['" onmouseover="alert(5)'],
            "pending_confirmations": ["<svg onload=alert(6)>"],
            "days": [day_one, base_itinerary.days[1]],
        }
    )
    evidence = make_evidence()
    evidence[0] = evidence[0].model_copy(
        update={
            "capability": Capability.WEATHER,
            "title": "<script>alert(7)</script>",
            "query": '"><script>alert(8)</script>',
            "provider": "12306<script>alert(9)</script>",
            "source_url": 'https://example.com/?q="><script>alert(10)</script>',
            "action_url": "javascript:alert(11)",
            "data": {"city": "<script>alert(12)</script>"},
        }
    )

    output = render_itinerary_html(itinerary, evidence)

    for marker in range(1, 21):
        assert f"<script>alert({marker})</script>" not in output
    assert "<img src=x" not in output
    assert "<svg onload" not in output
    assert 'onmouseover="alert(5)"' not in output
    assert 'href="javascript:' not in output
    assert "javascript:alert(11)" in output  # Displayed as escaped plain text, not a link.
    assert "javascript:alert(19)" in output
    assert "javascript:alert(20)" in output
    assert "&lt;script&gt;alert(2)&lt;/script&gt;" in output
    assert "&lt;script&gt;alert(7)&lt;/script&gt;" in output
    assert "杭州&quot;&gt;&lt;script&gt;alert(3)&lt;/script&gt;" in output
    assert "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;" in output
    assert "&lt;svg onload=alert(14)&gt;" in output
    assert "&lt;script&gt;alert(16)&lt;/script&gt;" in output
    assert "&lt;script&gt;alert(17)&lt;/script&gt;" in output
    assert "xss-external-id" not in visible_html_text(output)
    assert "已确认" not in output
    assert "已预订" not in output


def test_interactive_html_is_deterministic_and_handles_zero_budget() -> None:
    itinerary = Itinerary(
        trip_id="trip-zero",
        revision=1,
        budget=Budget(
            currency="CNY",
            lines=[
                BudgetLine(
                    category=BudgetCategory.OTHER,
                    label="免费项目",
                    amount=0.0,
                    quantity=1,
                )
            ],
            total=0.0,
            per_person=0.0,
            limit=0.0,
            within_budget=False,
        ),
        days=[
            ItineraryDay(
                day=1,
                date=date(2026, 12, 20),
                items=[
                    ItineraryItem(
                        item_id="free-zero",
                        kind=ItineraryItemType.FREE_TIME,
                        title="自由活动",
                        start_at=datetime(2026, 12, 20, 9, 0, tzinfo=CST),
                        information_status=InformationStatus.USER_PROVIDED,
                    )
                ],
            )
        ],
    )

    first = render_itinerary_html(itinerary)
    second = render_itinerary_html(itinerary)

    assert first == second
    assert "CNY 0.00" in first
    assert "0.00%" in first
    assert "超出预算" in first
    assert "无待预订项" in first
    assert "免费项目" in first
    assert "已确认" not in first
    assert "已预订" not in first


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


def make_cost_mixed_itinerary() -> Itinerary:
    """Build an itinerary with known-free, priced and unknown-cost items."""

    itinerary = make_itinerary()
    day_one = itinerary.days[0]
    free_item = ItineraryItem(
        item_id="free-museum",
        kind=ItineraryItemType.ATTRACTION,
        title="免费博物馆",
        start_at=datetime(2026, 12, 20, 14, 0, tzinfo=CST),
        end_at=datetime(2026, 12, 20, 15, 0, tzinfo=CST),
        city="杭州",
        information_status=InformationStatus.LIVE_VERIFIED,
        booking_status=BookingStatus.NOT_BOOKED,
        cost=0.0,
        cost_known=True,
    )
    unknown_item = ItineraryItem(
        item_id="unknown-venue",
        kind=ItineraryItemType.ATTRACTION,
        title="待确认展馆",
        start_at=datetime(2026, 12, 20, 15, 30, tzinfo=CST),
        end_at=datetime(2026, 12, 20, 16, 30, tzinfo=CST),
        city="杭州",
        information_status=InformationStatus.ESTIMATED,
        booking_status=BookingStatus.NOT_BOOKED,
        cost=0.0,
        cost_known=False,
    )
    updated_day_one = day_one.model_copy(
        update={"items": [*day_one.items, free_item, unknown_item]}
    )
    budget = itinerary.budget.model_copy(
        update={
            "lines": [
                *itinerary.budget.lines,
                BudgetLine(
                    category=BudgetCategory.TICKETS,
                    label="免费博物馆",
                    amount=0.0,
                    quantity=1,
                    source_item_id="free-museum",
                    information_status=InformationStatus.LIVE_VERIFIED,
                    cost_known=True,
                ),
                BudgetLine(
                    category=BudgetCategory.TICKETS,
                    label="待确认展馆",
                    amount=0.0,
                    quantity=1,
                    source_item_id="unknown-venue",
                    information_status=InformationStatus.ESTIMATED,
                    cost_known=False,
                ),
            ],
            "unconfirmed_count": 1,
            "unconfirmed_labels": ["待确认展馆"],
        }
    )
    return itinerary.model_copy(
        update={"days": [updated_day_one, itinerary.days[1]], "budget": budget}
    )


def test_markdown_and_html_distinguish_unknown_and_free_costs() -> None:
    itinerary = make_cost_mixed_itinerary()

    markdown = render_itinerary_markdown(itinerary)
    html_output = render_itinerary_html(itinerary)
    budget_markdown = render_budget_markdown(itinerary)
    checklist = render_booking_checklist_markdown(itinerary)

    assert "费用: 免费" in markdown
    assert "费用: 费用待确认" in markdown
    assert "CNY 0.00" not in markdown
    assert "已知费用小计: CNY 473.00" in markdown
    assert "待确认项目: 1 项" in markdown
    assert "人均（已知费用）: CNY 236.50" in markdown
    assert "已知费用在预算范围内（仍有 1 项待确认）" in markdown
    assert "待确认项目列表: 待确认展馆" in markdown
    assert "已确认" not in markdown
    assert "已预订" not in markdown

    assert "已知费用小计: CNY 473.00" in budget_markdown
    assert "待确认项目数: 1" in budget_markdown
    assert "人均（已知费用）: CNY 236.50" in budget_markdown
    assert "待确认项目 1 项：待确认展馆" in budget_markdown
    free_row = next(
        row
        for row in budget_markdown.splitlines()
        if row.startswith("| 门票 | 免费博物馆")
    )
    unknown_row = next(
        row
        for row in budget_markdown.splitlines()
        if row.startswith("| 门票 | 待确认展馆")
    )
    assert "免费" in free_row and "CNY" not in free_row
    assert "待确认" in unknown_row and "CNY" not in unknown_row
    assert "估算" in unknown_row
    assert "`tickets`" not in budget_markdown
    assert "已确认" not in budget_markdown
    assert "已预订" not in budget_markdown

    assert "免费博物馆" in checklist
    assert "待确认展馆" in checklist
    assert "费用: 免费" in checklist
    assert "费用: 费用待确认" in checklist
    assert "CNY 0.00" not in checklist
    assert "已确认" not in checklist
    assert "已预订" not in checklist

    assert "费用 免费" in html_output
    assert "费用待确认" in html_output
    assert "已知费用小计" in html_output
    assert "已知费用在预算范围内（仍有 1 项待确认）" in html_output
    assert '<div class="meter is-over has-pending"' not in html_output
    assert '<div class="meter has-pending"' in html_output
    assert "未包含待确认费用，实际占比可能更高" in html_output
    assert '<li class="tag is-warning">待确认展馆</li>' in html_output
    assert "待确认项目" in visible_html_text(html_output)
    assert "费用：免费" in html_output
    assert "费用：费用待确认" in html_output
    assert "CNY 0.00" not in html_output
    assert "已确认" not in html_output
    assert "已预订" not in html_output


def make_weather_evidence(dates: list[str] | None) -> list[Evidence]:
    if dates is None:
        data: dict[str, Any] = {"city": "杭州", "condition": "晴", "temperature": 18}
    else:
        data = {"city": "杭州", "condition": "晴", "temperature": 18}
        if len(dates) == 1:
            data["date"] = dates[0]
        else:
            data["start_date"] = dates[0]
            data["days"] = len(dates)
    return [
        Evidence(
            evidence_id="ev-weather-coverage",
            provider="amap",
            capability=Capability.WEATHER,
            query="杭州天气",
            fetched_at=datetime(2026, 12, 15, 9, 30, tzinfo=UTC),
            ttl=3600,
            status=EvidenceStatus.LIVE,
            title="杭州天气",
            data=data,
        )
    ]


def test_weather_out_of_range_shows_explicit_warning_in_markdown_and_html() -> None:
    itinerary = make_itinerary()
    evidence = make_weather_evidence(
        ["2026-12-16", "2026-12-17", "2026-12-18", "2026-12-19"]
    )

    markdown = render_itinerary_markdown(itinerary, evidence)
    html_output = render_itinerary_html(itinerary, evidence)

    expected = (
        "注意：以下为近期天气预报（2026-12-16 ~ 2026-12-19），"
        "不覆盖本次行程日期（2026-12-20 ~ 2026-12-21），请出行前重新确认。"
    )
    assert expected in markdown
    assert "不覆盖本次行程日期" in html_output
    assert "2026-12-16 ~ 2026-12-19" in html_output
    assert "weather-warning" in html_output
    assert "已确认" not in markdown
    assert "已预订" not in markdown
    assert "已确认" not in html_output
    assert "已预订" not in html_output


def test_weather_matching_range_does_not_warn_and_missing_dates_are_generic() -> None:
    itinerary = make_itinerary()
    matching = make_weather_evidence(["2026-12-20"])
    missing_dates = make_weather_evidence(None)

    matching_markdown = render_itinerary_markdown(itinerary, matching)
    matching_html = render_itinerary_html(itinerary, matching)
    missing_markdown = render_itinerary_markdown(itinerary, missing_dates)
    missing_html = render_itinerary_html(itinerary, missing_dates)

    assert "不覆盖本次行程日期" not in matching_markdown
    assert "天气日期未提供" not in matching_markdown
    assert "不覆盖本次行程日期" not in matching_html
    assert "天气日期未提供" not in matching_html
    assert "天气日期未提供，请确认是否覆盖行程日期。" in missing_markdown
    assert "天气日期未提供，请确认是否覆盖行程日期。" in missing_html


def test_html_escapes_unknown_cost_labels_and_item_titles() -> None:
    itinerary = make_cost_mixed_itinerary()
    budget = itinerary.budget.model_copy(
        update={"unconfirmed_labels": ['<script>alert(12)</script>']}
    )
    day_one = itinerary.days[0].model_copy(
        update={
            "items": [
                *itinerary.days[0].items,
                ItineraryItem(
                    item_id="xss-unknown",
                    kind=ItineraryItemType.ATTRACTION,
                    title='"><svg onload=alert(13)>',
                    start_at=datetime(2026, 12, 20, 17, 0, tzinfo=CST),
                    information_status=InformationStatus.ESTIMATED,
                    cost_known=False,
                ),
            ]
        }
    )
    malicious = itinerary.model_copy(
        update={"budget": budget, "days": [day_one, itinerary.days[1]]}
    )

    output = render_itinerary_html(malicious)

    assert "<script>alert(12)</script>" not in output
    assert "<svg onload=alert(13)>" not in output
    assert "&lt;script&gt;alert(12)&lt;/script&gt;" in output
    assert "&lt;svg onload=alert(13)&gt;" in output
    assert "已确认" not in output
    assert "已预订" not in output


def _make_transit_itinerary(*, sufficient_buffer: bool = False) -> Itinerary:
    """Build an itinerary with Amap links, transit legs and a return buffer."""

    itinerary = make_itinerary()
    day_one = itinerary.days[0]
    day_one_items = [
        item.model_copy(
            update={
                "map_url": (
                    "amapuri://navi?sourceApplication=travel-agent"
                    "&lat=30.25&lon=120.15"
                )
                if item.item_id == "poi-1"
                else item.map_url
            }
        )
        for item in day_one.items
    ]
    day_one = day_one.model_copy(
        update={
            "items": day_one_items,
            "transit_legs": [
                TravelLeg(
                    from_item_id="transport-1",
                    to_item_id="poi-1",
                    from_name="杭州东",
                    to_name="西湖",
                    mode="bus",
                    distance_meters=5200,
                    duration_minutes=15,
                    evidence_ids=["ev-route-1"],
                    taxi_url=(
                        "amapuri://drive/taketaxi?sourceApplication=travel-agent"
                        "&slon=120.15&slat=30.28&dlon=120.15&dlat=30.25"
                    ),
                    status="live",
                ),
                TravelLeg(
                    from_item_id="poi-1",
                    to_item_id="hotel-1",
                    from_name="西湖",
                    to_name="西湖酒店",
                    mode="bus",
                    distance_meters=None,
                    duration_minutes=None,
                    evidence_ids=[],
                    status="estimated",
                ),
            ],
        }
    )
    day_two = itinerary.days[1]
    activity_end = (12, 0) if sufficient_buffer else (13, 30)
    free_item = day_two.items[1].model_copy(
        update={
            "end_at": datetime(
                2026,
                12,
                21,
                activity_end[0],
                activity_end[1],
                tzinfo=CST,
            )
        }
    )
    return_item = ItineraryItem(
        item_id="return-transport-1",
        kind=ItineraryItemType.TRANSPORT,
        title="返程 G7301 杭州→上海",
        start_at=datetime(2026, 12, 21, 14, 39, tzinfo=CST),
        end_at=datetime(2026, 12, 21, 15, 50, tzinfo=CST),
        city="杭州",
        location="杭州东 14:39 → 上海虹桥 15:50",
        provider="12306",
        external_id="return:g7301",
        information_status=InformationStatus.LIVE_VERIFIED,
        booking_status=BookingStatus.REQUIRES_EXTERNAL_BOOKING,
        cost=73.0,
        action_url="https://example.com/book/g7301-return",
        link_type=LinkType.BOOKING,
    )
    day_two = day_two.model_copy(
        update={
            "items": [free_item, return_item],
            "transit_legs": [
                TravelLeg(
                    from_item_id="free-1",
                    to_item_id="return-transport-1",
                    from_name="杭州自由活动",
                    to_name="杭州东",
                    mode="bus",
                    distance_meters=4800,
                    duration_minutes=60,
                    evidence_ids=["ev-route-2"],
                    taxi_url=(
                        "amapuri://drive/taketaxi?sourceApplication=travel-agent"
                        "&slon=120.15&slat=30.28&dlon=120.20&dlat=30.29"
                    ),
                    status="cached",
                )
            ],
        }
    )
    return itinerary.model_copy(
        update={
            "days": [day_one, day_two],
            "personal_map_url": (
                "amapuri://workInAmap/createWithToken"
                "?sourceApplication=travel-agent&orgName=Hangzhou"
            ),
        }
    )


def test_markdown_and_html_render_transit_nav_personal_map_and_buffer() -> None:
    itinerary = _make_transit_itinerary(sufficient_buffer=False)
    evidence = [*make_evidence(), *make_amap_evidence()]

    markdown = render_itinerary_markdown(itinerary, evidence)
    html_output = render_itinerary_html(itinerary, evidence)

    for expected in (
        "导航链接: [高德导航](amapuri://navi?sourceApplication=travel-agent",
        "专属地图: [高德专属地图](amapuri://workInAmap/createWithToken",
        "### 每日交通衔接",
        "杭州东 → 西湖",
        "方式: bus",
        "距离: 5200 米",
        "耗时: 15 分钟",
        "状态: live",
        "ev-route-1",
        "[高德打车](amapuri://drive/taketaxi",
        "西湖 → 西湖酒店",
        "距离: 待确认",
        "耗时: 待确认",
        "返程前时间偏紧",
        "13:30",
        "14:39",
        "69",
    ):
        assert expected in markdown
    assert "已确认" not in markdown
    assert "已预订" not in markdown

    for expected in (
        "每日交通衔接",
        "杭州东 → 西湖",
        "5200 米",
        "15 分钟",
        "西湖 → 西湖酒店",
        "待确认",
        "高德导航",
        "高德专属地图",
        "amapuri://navi?sourceApplication=travel-agent",
        "amapuri://drive/taketaxi",
        "返程前时间偏紧",
        "13:30",
        "14:39",
        "69",
    ):
        assert expected in html_output
    expected_href = (
        'href="amapuri://navi?sourceApplication=travel-agent'
        '&amp;lat=30.25&amp;lon=120.15"'
    )
    assert expected_href in html_output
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
    assert "javascript:alert(23)" in output
    assert "已确认" not in output
    assert "已预订" not in output


def test_booking_and_html_mark_free_items_and_enrich_hotel_transport_ticket_fields() -> None:
    itinerary = make_cost_mixed_itinerary()
    evidence = make_evidence()

    checklist = render_booking_checklist_markdown(itinerary, evidence)
    markdown = render_itinerary_markdown(itinerary, evidence)
    html_output = render_itinerary_html(itinerary, evidence)
    visible = visible_html_text(html_output)

    free_section = checklist.split(
        "## 第 1 天 · 2026-12-20 · 免费博物馆", 1
    )[1].split("## ", 1)[0]
    assert "免费博物馆" in checklist
    assert "费用: 免费" in free_section
    assert "预订说明: 免费项目（无需购票；如需场馆预约请以官方要求为准）" in free_section
    assert "not_booked" not in free_section
    assert "未预订" not in free_section

    unknown_section = checklist.split(
        "## 第 1 天 · 2026-12-20 · 待确认展馆", 1
    )[1].split("## ", 1)[0]
    assert "费用: 费用待确认" in unknown_section
    assert "未预订" in unknown_section
    assert "not_booked" not in unknown_section
    assert "类型: 景点" in unknown_section

    assert "免费博物馆" in visible
    assert "待确认展馆" in visible
    assert "免费项目（无需购票；如需场馆预约请以官方要求为准）" in visible
    assert visible.count("免费项目（无需购票；如需场馆预约请以官方要求为准）") >= 2
    assert "费用：免费" in visible
    assert "费用：费用待确认" in visible
    for raw_code in (
        "live_verified",
        "not_booked",
        "requires_external_booking",
        "estimated",
        "cached_fresh",
    ):
        assert raw_code not in visible

    expected_stay = "入住日期 2026-12-20 · 离店日期 2026-12-21 · 共 1 晚"
    assert f"住宿信息: {expected_stay}" in checklist
    assert f"住宿信息: {expected_stay}" in markdown
    assert "预订提示: 查询价，房型/是否含税/取消政策待确认" in checklist
    assert "查询价，房型/是否含税/取消政策待确认" in markdown
    assert expected_stay in visible
    assert "查询价，房型/是否含税/取消政策待确认" in visible

    # Unknown transport cost still shows confirmation wording and a carrier hint.
    day_one = itinerary.days[0]
    unknown_transport = day_one.items[0].model_copy(
        update={"cost": 0.0, "cost_known": False}
    )
    ticket_item = ItineraryItem(
        item_id="ticket-1",
        kind=ItineraryItemType.TICKET,
        title="博物馆门票",
        start_at=datetime(2026, 12, 20, 18, 0, tzinfo=CST),
        end_at=datetime(2026, 12, 20, 19, 0, tzinfo=CST),
        city="杭州",
        information_status=InformationStatus.ESTIMATED,
        booking_status=BookingStatus.REQUIRES_EXTERNAL_BOOKING,
        cost=0.0,
        cost_known=False,
    )
    updated_day = day_one.model_copy(
        update={"items": [unknown_transport, *day_one.items[1:], ticket_item]}
    )
    updated = itinerary.model_copy(
        update={"days": [updated_day, itinerary.days[1]]}
    )

    updated_markdown = render_itinerary_markdown(updated, evidence)
    updated_checklist = render_booking_checklist_markdown(updated, evidence)
    updated_html = visible_html_text(render_itinerary_html(updated, evidence))

    for output in (updated_markdown, updated_checklist, updated_html):
        assert "费用待确认" in output
        assert "票价/余票/座席以 12306 或承运方为准" in output
        assert "门票价格/预约规则待确认" in output
        assert "已确认" not in output
        assert "已预订" not in output

    # Missing date_range still reports unprovided stay dates without inventing them.
    without_dates = itinerary.model_copy(update={"date_range": None})
    no_dates_checklist = render_booking_checklist_markdown(without_dates, evidence)
    no_dates_html = visible_html_text(render_itinerary_html(without_dates, evidence))
    assert "住宿信息: 入住日期/离店日期/晚数未提供" in no_dates_checklist
    assert "入住日期/离店日期/晚数未提供" in no_dates_html


def test_markdown_lists_only_associated_evidence_and_keeps_full_evidence_json() -> None:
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

    assert "ev-train-1" in markdown
    assert "ev-poi-1" in markdown
    assert "ev-train-extra-0" not in markdown
    assert "ev-train-extra-749" not in markdown
    assert "完整检索证据共 752 条，已保存在 `evidence.json`。" in markdown
    assert len(markdown) < 20_000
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
    assert "当前行程暂无关联证据" in minimal_markdown
    assert "完整检索证据共 750 条，已保存在 `evidence.json`。" in minimal_markdown
    assert "ev-train-extra-0" not in minimal_markdown
    assert "ev-train-extra-749" not in minimal_markdown


def test_markdown_evidence_section_includes_transit_leg_evidence_only() -> None:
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

    assert "ev-leg-linked" in markdown
    assert "ev-unrelated-999" not in markdown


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
    assert "实时核验" in visible
    assert "未预订" in visible
    assert "免费" in visible
    assert "费用待确认" in visible
    assert "免费项目（无需购票；如需场馆预约请以官方要求为准）" in visible
    assert "每日交通衔接" in visible
    assert "杭州东 → 西湖" in visible
    assert "方式：公交" in visible
    assert "距离：5200 米" in visible
    assert "耗时：15 分钟" in visible
    assert "返程前时间偏紧" in visible
    assert "高德导航" in visible
    assert "高德专属地图" in visible
    assert "高德打车" in visible
    assert "查看来源" in visible
    assert "查看预订" in visible
    assert "高德出行增强" in visible
    assert "路线/距离" in visible
    assert "地理与地点" in visible
    assert "天气" in visible
    assert "高德唤端链接" in visible
    assert "仅用于跳转/唤起高德，不自动下单或支付" in visible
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
    assert "amapuri://navi?sourceApplication=travel-agent" in output
    assert "amapuri://drive/taketaxi?sourceApplication=travel-agent" in output
    assert "amapuri://workinamap/createwithtoken?sourceApplication=travel-agent" in output


def test_day_titles_strip_legacy_prefix_and_use_chinese_weekdays() -> None:
    itinerary = make_itinerary()
    legacy_day = itinerary.days[0].model_copy(update={"title": "第 1 天：杭州"})
    untitled_day = itinerary.days[1].model_copy(update={"title": ""})
    updated = itinerary.model_copy(update={"days": [legacy_day, untitled_day]})

    markdown = render_itinerary_markdown(updated)
    html_output = render_itinerary_html(updated)
    visible = visible_html_text(html_output)

    assert "## 第 1 天 · 2026-12-20（周日） · 杭州" in markdown
    assert "## 第 2 天 · 2026-12-21（周一）" in markdown
    assert "第 1 天：杭州" not in markdown
    assert "第 1 天 · 2026-12-20（周日） · 杭州" in html_output
    assert "2026-12-20（周日）" in visible
    assert "2026-12-21（周一）" in visible
    assert "第 1 天 · 2026-12-20（周日） · 第 1 天" not in markdown
    assert "第 1 天 · 2026-12-20（周日） · 第 1 天" not in visible
    assert "第 1 天：杭州" not in visible


def test_markdown_and_html_render_real_weather_backups() -> None:
    itinerary = make_itinerary()
    day_one = itinerary.days[0].model_copy(
        update={
            "weather_backups": [
                WeatherBackup(
                    day=1,
                    date=date(2026, 12, 20),
                    weather="小雨/中雨",
                    backup_name="浙江省博物馆",
                    address="杭州市上城区孤山路25号",
                    reason="第 1 天有雨，可优先安排室内备选 浙江省博物馆，请确认开放时间与预约。",
                    evidence_ids=["ev-rain-indoor"],
                    source_url="https://example.com/poi/zhejiang-museum",
                )
            ]
        }
    )
    updated = itinerary.model_copy(update={"days": [day_one, itinerary.days[1]]})

    markdown = render_itinerary_markdown(updated)
    html_output = render_itinerary_html(updated)
    visible = visible_html_text(html_output)

    assert "## 雨天备选" in markdown
    assert "### 第 1 天 · 2026-12-20（周日） · 杭州" in markdown
    assert "- 日期: 2026-12-20（周日）" in markdown
    assert "- 天气: 小雨/中雨" in markdown
    assert "- 备选: 浙江省博物馆" in markdown
    assert "- 地址: 杭州市上城区孤山路25号" in markdown
    assert (
        "- 原因: 第 1 天有雨，可优先安排室内备选 浙江省博物馆，"
        "请确认开放时间与预约。" in markdown
    )
    assert "[查看来源](https://example.com/poi/zhejiang-museum)" in markdown

    assert "雨天备选" in visible
    assert "浙江省博物馆" in visible
    assert "2026-12-20（周日）" in visible
    assert "小雨/中雨" in visible
    assert "杭州市上城区孤山路25号" in visible
    assert "请确认开放时间与预约" in visible
    assert "https://example.com/poi/zhejiang-museum" in html_output
    assert "ev-rain-indoor" not in visible
    assert "已确认" not in markdown
    assert "已预订" not in markdown
    assert "已确认" not in html_output
    assert "已预订" not in html_output


def test_markdown_and_html_render_missing_weather_backup_warning() -> None:
    itinerary = make_itinerary()
    day_two = itinerary.days[1].model_copy(
        update={
            "weather_backups": [
                WeatherBackup(
                    day=2,
                    date=date(2026, 12, 21),
                    weather="大雨",
                    backup_name="",
                    reason=(
                        "第 2 天有雨，但当前证据中暂无合适室内备选，请出行前确认或调整行程。"
                    ),
                    is_fallback_missing=True,
                )
            ]
        }
    )
    updated = itinerary.model_copy(update={"days": [itinerary.days[0], day_two]})

    markdown = render_itinerary_markdown(updated)
    html_output = render_itinerary_html(updated)
    visible = visible_html_text(html_output)

    assert "## 雨天备选" in markdown
    assert "- 备选: 暂无合适室内备选" in markdown
    assert "第 2 天有雨，但当前证据中暂无合适室内备选，请出行前确认或调整行程。" in markdown
    assert "雨天备选" in visible
    assert "暂无合适室内备选" in visible
    assert "第 2 天有雨，但当前证据中暂无合适室内备选" in visible
    assert "weather-backup-item is-missing" in html_output
    assert "已确认" not in markdown
    assert "已预订" not in markdown
    assert "已确认" not in html_output
    assert "已预订" not in html_output


def test_html_weather_backups_escape_malicious_fields_and_block_unsafe_links() -> None:
    itinerary = make_itinerary()
    day_one = itinerary.days[0].model_copy(
        update={
            "weather_backups": [
                WeatherBackup(
                    day=1,
                    date=date(2026, 12, 20),
                    weather="<script>alert(31)</script>",
                    backup_name='<img src=x onerror="alert(32)">',
                    address='"><svg onload=alert(33)>',
                    reason="<b>提醒</b>",
                    evidence_ids=["ev-secret-indoor"],
                    source_url="javascript:alert(34)",
                )
            ]
        }
    )
    updated = itinerary.model_copy(update={"days": [day_one, itinerary.days[1]]})

    output = render_itinerary_html(updated)
    visible = visible_html_text(output)

    for marker in (31, 32, 33):
        assert f"<script>alert({marker})</script>" not in output
    assert "<script>alert(31)</script>" not in output
    assert "<script" not in output.split("<style>")[1].split("</style>")[0]
    assert '<img src=x onerror="alert(32)">' not in output
    assert "<img src=x" not in output
    assert "<svg onload=alert(33)>" not in output
    assert "<svg onload" not in output
    assert 'href="javascript:' not in output
    assert "&lt;script&gt;alert(31)&lt;/script&gt;" in output
    assert "&lt;img src=x onerror=&quot;alert(32)&quot;&gt;" in output
    assert "&lt;svg onload=alert(33)&gt;" in output
    assert "&lt;b&gt;提醒&lt;/b&gt;" in output
    assert "javascript:alert(34)" in output
    assert "ev-secret-indoor" not in visible
    assert "已确认" not in output
    assert "已预订" not in output


def test_html_modern_guide_layout_and_navigation() -> None:
    itinerary = make_itinerary()
    evidence = [*make_evidence(), *make_amap_evidence()]

    output = render_itinerary_html(itinerary, evidence)
    visible = visible_html_text(output)

    assert '<header class="topbar">' in output
    assert '<nav class="quick-nav" aria-label="快速跳转">' in output
    for label, anchor in (
        ("行程", "#days"),
        ("预算", "#budget"),
        ("待预订", "#booking"),
        ("提示", "#insights"),
        ("高德", "#amap"),
    ):
        assert f'<a href="{anchor}">{label}</a>' in output
    for section_id in ("days", "budget", "booking", "insights", "amap"):
        assert f'id="{section_id}"' in output
    assert '<header class="hero" aria-labelledby="trip-title">' in output
    assert 'class="hero-kpis" aria-label="预算概览"' in output
    assert 'class="hero-alerts"' in output
    assert "风险提示" in visible
    assert "待确认提示" in visible
    assert "查看全部" in visible
    assert "在预算范围内" in visible

    plain = render_itinerary_html(itinerary)
    plain_visible = visible_html_text(plain)
    assert 'href="#amap"' not in plain
    assert 'id="amap"' not in plain
    assert "高德出行增强" not in plain
    assert "高德出行增强" not in plain_visible


def test_html_hero_weather_and_return_buffer_alerts() -> None:
    itinerary = _make_transit_itinerary(sufficient_buffer=False)
    weather = make_weather_evidence(["2026-12-16", "2026-12-17"])
    output = render_itinerary_html(itinerary, weather)
    visible = visible_html_text(output)
    hero = output.split('<div class="hero-alerts">', 1)[1].split("</header>", 1)[0]

    assert 'class="hero-alert is-warning" role="alert"' in hero
    assert "天气提醒" in hero
    assert "不覆盖本次行程日期" in hero
    assert "返程提醒" in hero
    assert "返程前时间偏紧" in hero
    assert "高德专属地图" in visible
    assert 'class="btn btn-light"' in output
    assert 'href="amapuri://workInAmap/createWithToken' in output
    assert "已确认" not in output
    assert "已预订" not in output


def test_html_booking_checklist_hashed_keys_and_local_storage_guards() -> None:
    itinerary = make_itinerary()
    output = render_itinerary_html(itinerary, make_evidence())
    scope = hashlib.sha256(itinerary.trip_id.encode()).hexdigest()[:12]

    assert f'data-booking-scope="{scope}"' in output
    assert "trip-render-001" not in output
    for item_id in ("transport-1", "poi-1", "hotel-1"):
        key = hashlib.sha256(
            f"{itinerary.trip_id}:{item_id}".encode()
        ).hexdigest()[:16]
        assert f'data-booking-key="{key}"' in output

    checkbox_ids = re.findall(
        r'<input class="booking-check" type="checkbox" id="([^"]+)"', output
    )
    assert len(checkbox_ids) == 3
    for checkbox_id in checkbox_ids:
        assert output.count(f'id="{checkbox_id}"') == 1
        assert f'<label class="booking-title" for="{checkbox_id}">' in output

    script = output.split("<script>", 1)[1].split("</script>", 1)[0]
    assert "localStorage.getItem" in script
    assert "localStorage.setItem" in script
    assert script.count("try {") >= 2
    assert script.count("catch (error)") >= 2
    assert "JSON.parse(raw) === true" in script
    assert "JSON.stringify(checked === true)" in script
    assert "travel-agent:booking:" in script
    assert "innerHTML" not in script
    assert "fetch(" not in script
    assert "XMLHttpRequest" not in output
    assert 'class="booking-item is-free"' in output
    assert "免费项目（无需购票；如需场馆预约请以官方要求为准）" in visible_html_text(
        output
    )


def test_html_responsive_print_reduced_motion_and_self_contained() -> None:
    output = render_itinerary_html(make_itinerary(), make_evidence())

    assert "@media (max-width: 720px)" in output
    assert "@media (prefers-reduced-motion: reduce)" in output
    assert "scroll-behavior: auto" in output
    assert "font-family: -apple-system" in output
    assert "PingFang SC" in output
    assert "overflow-x: auto" in output
    assert ":focus-visible" in output
    assert "outline:" in output

    print_css = output.split("@media print", 1)[1]
    for marker in (".topbar", ".day-tabs", ".no-print"):
        assert marker in print_css
    assert ".js .day-panel:not(.is-active)" in print_css
    assert "display: block !important" in print_css
    assert "break-inside: avoid" in print_css
    assert "details::details-content" in print_css
    assert "a[href]::after" in print_css

    for forbidden in ("<link", "@import", "url(", "<img", "cdn.", "@font-face"):
        assert forbidden not in output
    assert not re.search(r"<script[^>]*\bsrc=", output)
    assert "innerHTML" not in output
    assert "fetch(" not in output
    assert "XMLHttpRequest" not in output


def test_html_progressive_enhancement_and_tab_keyboard_support() -> None:
    itinerary = make_itinerary()
    output = render_itinerary_html(itinerary)
    markup = output.split("<script>", 1)[0]

    assert markup.count('role="tabpanel"') == len(itinerary.days)
    assert markup.count('role="tab"') == len(itinerary.days)
    assert not re.search(r'id="day-panel-\d+"[^>]*\bhidden\b', output)
    assert ".js .day-panel:not(.is-active)" in output
    assert "杭州自由活动" in output
    for key in ("ArrowRight", "ArrowLeft", "ArrowUp", "ArrowDown", "Home", "End"):
        assert key in output
    assert "event.preventDefault()" in output
    assert "setAttribute(\"aria-selected\"" in output
    assert "setAttribute(\"tabindex\"" in output
    assert "tab.focus()" in output


def test_html_body_omits_internal_technical_fields_in_markup() -> None:
    itinerary = _make_transit_itinerary()
    evidence = [*make_evidence(), *make_amap_evidence()]
    output = render_itinerary_html(itinerary, evidence)
    body = output.split("<body", 1)[1]

    for forbidden in (
        "data-item-id",
        "data-evidence-id",
        "data-booking-trip",
        "item_id",
        "evidence_id",
        "external_id",
        "link_type",
        "raw_hash",
        "live_verified",
        "not_booked",
        "requires_external_booking",
        "cached_fresh",
        "attraction",
        "transportation",
        "accommodation",
        "nav_link",
        "taxi_link",
        "personal_map",
        "poi_detail",
        "trip-render-001",
        "transport-1",
        "poi-1",
        "free-1",
        "return-transport-1",
        "ev-train-1",
        "ev-poi-1",
        "ev-route-1",
        "ev-nearby-1",
    ):
        assert forbidden not in body
    assert "localStorage" in body
    assert "data-booking-scope=" in body
    assert "data-booking-key=" in body
