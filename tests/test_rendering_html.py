"""Interactive HTML structure, layout, safety, accessibility and print tests."""

from __future__ import annotations

import hashlib
import re
from datetime import date, datetime, timedelta, timezone

from rendering_helpers import (
    _make_transit_itinerary,
    make_amap_evidence,
    make_evidence,
    make_itinerary,
    make_weather_evidence,
    visible_html_text,
)

from travel_agent.domain.enums import (
    BookingStatus,
    BudgetCategory,
    Capability,
    InformationStatus,
    ItineraryItemType,
)
from travel_agent.domain.models import (
    Budget,
    BudgetLine,
    Itinerary,
    ItineraryDay,
    ItineraryItem,
)
from travel_agent.rendering import (
    render_booking_checklist_markdown,
    render_budget_markdown,
    render_itinerary_html,
    render_itinerary_markdown,
)

CST = timezone(timedelta(hours=8))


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
