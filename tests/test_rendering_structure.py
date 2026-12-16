"""Structure, resource, safety and compatibility tests for split rendering."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path

import pytest

import travel_agent.rendering as rendering
import travel_agent.rendering.renderers as renderers_facade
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
from travel_agent.rendering.html.renderer import get_environment
from travel_agent.rendering.markdown import render_itinerary_markdown
from travel_agent.rendering.markdown.itinerary import (
    render_itinerary_markdown as module_markdown,
)

CST = timezone(timedelta(hours=8))


def _resource(path_parts: tuple[str, ...]) -> Traversable:
    traversable = resources.files("travel_agent.rendering")
    for part in path_parts:
        traversable = traversable.joinpath(part)
    return traversable


def _make_itinerary() -> Itinerary:
    day = ItineraryDay(
        day=1,
        date=date(2026, 12, 20),
        title="杭州",
        items=[
            ItineraryItem(
                item_id="item-1",
                kind=ItineraryItemType.ATTRACTION,
                title="西湖",
                start_at=datetime(2026, 12, 20, 9, 0, tzinfo=CST),
                end_at=datetime(2026, 12, 20, 11, 0, tzinfo=CST),
                city="杭州",
                location="西湖景区",
                provider="amap",
                information_status=InformationStatus.LIVE_VERIFIED,
                booking_status=BookingStatus.NOT_BOOKED,
                cost=0.0,
                source_url="https://example.com/poi/xihu",
                action_url="https://example.com/book/xihu",
                link_type=LinkType.MAP,
                notes=["提前预约"],
            )
        ],
        weather_backups=[
            WeatherBackup(
                day=1,
                date=date(2026, 12, 20),
                weather="小雨",
                backup_name="浙江省博物馆",
                address="杭州市孤山路25号",
                reason="雨天室内备选",
                source_url="https://example.com/poi/museum",
            )
        ],
        transit_legs=[
            TravelLeg(
                from_item_id="item-0",
                to_item_id="item-1",
                from_name="杭州东",
                to_name="西湖",
                mode="bus",
                distance_meters=5200,
                duration_minutes=15,
                evidence_ids=["ev-route"],
                taxi_url=(
                    "amapuri://drive/taketaxi?sourceApplication=travel-agent"
                    "&lat=30.28"
                ),
                status="live",
            )
        ],
    )
    return Itinerary(
        trip_id="trip-structure",
        revision=1,
        title="杭州一日",
        origin="上海",
        destinations=["杭州"],
        date_range=DateRange(start_date=date(2026, 12, 20), end_date=date(2026, 12, 20)),
        days=[day],
        budget=Budget(
            currency="CNY",
            lines=[
                BudgetLine(
                    category=BudgetCategory.TRANSPORTATION,
                    label="高铁",
                    amount=73.0,
                    quantity=1,
                    information_status=InformationStatus.LIVE_VERIFIED,
                )
            ],
            total=73.0,
            per_person=36.5,
            limit=500.0,
            within_budget=True,
        ),
        assumptions=["价格为查询时点展示价"],
        risks=["天气可能变化"],
        pending_confirmations=["预约规则待确认"],
        generated_at=datetime(2026, 12, 15, 10, 0, tzinfo=UTC),
    )


def test_package_resources_exist_and_template_loader_is_package_based() -> None:
    template = _resource(("templates", "itinerary.html.j2"))
    css = _resource(("static", "itinerary.css"))
    js = _resource(("static", "itinerary.js"))

    assert template.is_file()
    assert css.is_file()
    assert js.is_file()
    template_text = template.read_text(encoding="utf-8")
    assert "{{ title }}" in template_text
    assert "{% for day in days %}" in template_text

    environment = get_environment()
    assert environment.loader is not None
    assert type(environment.loader).__name__ == "PackageLoader"
    autoescape = environment.autoescape
    assert callable(autoescape)
    assert autoescape("itinerary.html.j2") is True
    assert environment.get_template("itinerary.html.j2") is not None


def test_static_and_template_assets_have_no_external_dependencies() -> None:
    for path in (
        ("templates", "itinerary.html.j2"),
        ("static", "itinerary.css"),
        ("static", "itinerary.js"),
    ):
        text = _resource(path).read_text(encoding="utf-8")
        for forbidden in (
            "<link",
            "@import",
            "@font-face",
            "url(",
            "http://",
            "https://",
            "cdn.",
            "fetch(",
            "xmlhttprequest",
            "innerhtml",
            " src=",
        ):
            assert forbidden not in text.casefold(), (path, forbidden)


def test_html_inlines_package_assets_from_any_working_directory(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    itinerary = _make_itinerary()
    monkeypatch.chdir(tmp_path)
    first = rendering.render_itinerary_html(itinerary)
    second = rendering.render_itinerary_html(itinerary)

    css_text = _resource(("static", "itinerary.css")).read_text(encoding="utf-8").strip()
    js_text = _resource(("static", "itinerary.js")).read_text(encoding="utf-8").strip()

    assert first == second
    assert first.startswith("<!DOCTYPE html>")
    assert first.endswith("\n")
    assert f"<style>\n{css_text}\n</style>" in first
    assert f"<script>\n{js_text}\n</script>" in first
    assert "<link" not in first
    assert "@import" not in first
    assert "url(" not in first


def test_html_autoescape_and_link_filtering_for_malicious_fields() -> None:
    base = _make_itinerary()
    day = base.days[0]
    malicious_item = ItineraryItem(
        item_id="malicious-item",
        kind=ItineraryItemType.ATTRACTION,
        title='<img src=x onerror="alert(99)">',
        start_at=datetime(2026, 12, 20, 14, 0, tzinfo=CST),
        end_at=datetime(2026, 12, 20, 15, 0, tzinfo=CST),
        city='"><script>alert(98)</script>',
        location="javascript:alert(97)",
        provider="<b>bad-provider</b>",
        information_status=InformationStatus.ESTIMATED,
        booking_status=BookingStatus.NOT_BOOKED,
        cost_known=False,
        source_url='https://example.com/?q="><script>alert(96)</script>',
        action_url="javascript:alert(95)",
        map_url="data:text/html,<script>alert(94)</script>",
        link_type=LinkType.MAP,
        notes=["<script>alert(93)</script>"],
    )
    day = day.model_copy(
        update={
            "items": [*day.items, malicious_item],
            "weather_backups": [
                WeatherBackup(
                    day=1,
                    date=date(2026, 12, 20),
                    weather="<script>alert(92)</script>",
                    backup_name='"><svg onload=alert(91)>',
                    address="<script>alert(90)</script>",
                    reason="<b>提醒</b>",
                    source_url="javascript:alert(89)",
                )
            ],
            "transit_legs": [
                TravelLeg(
                    from_item_id="item-1",
                    to_item_id="malicious-item",
                    from_name="<script>alert(88)</script>",
                    to_name='"><img src=x onerror="alert(87)">',
                    mode="<i>bus</i>",
                    distance_meters=100,
                    duration_minutes=10,
                    status="live",
                    taxi_url="vbscript:msgbox(86)",
                ),
                TravelLeg(
                    from_item_id="item-1",
                    to_item_id="malicious-item",
                    from_name="杭州东",
                    to_name="西湖",
                    mode="bus",
                    distance_meters=100,
                    duration_minutes=10,
                    status="live",
                    taxi_url=(
                        "amapuri://drive/taketaxi?sourceApplication=travel-agent"
                        "&lat=30.28"
                    ),
                ),
            ],
        }
    )
    itinerary = base.model_copy(
        update={
            "title": '<script>alert(99)</script>',
            "origin": '"><svg onload=alert(85)>',
            "destinations": ["<script>alert(84)</script>"],
            "personal_map_url": "amapuri://evil.com/navi?x=1",
            "days": [day],
            "risks": ['" onmouseover="alert(83)'],
            "pending_confirmations": ["<script>alert(82)</script>"],
        }
    )
    output = rendering.render_itinerary_html(itinerary)

    for marker in (99, 98, 97, 96, 95, 94, 93, 92, 91, 90, 89, 88, 87, 86, 85, 84, 83, 82):
        assert f"<script>alert({marker})</script>" not in output
    assert "&lt;script&gt;alert(99)&lt;/script&gt;" in output
    assert "&lt;img src=x onerror=&quot;alert(99)&quot;&gt;" in output
    assert 'href="javascript:' not in output
    assert 'href="data:' not in output
    assert 'href="vbscript:' not in output
    assert 'href="amapuri://evil.com/navi' not in output
    assert "javascript:alert(95)" in output
    assert "data:text/html" in output
    assert "vbscript:msgbox(86)" in output
    assert "amapuri://evil.com/navi?x=1" in output
    assert (
        'href="https://example.com/?q=&quot;&gt;&lt;script&gt;alert(96)'
        "&lt;/script&gt;" in output
    )
    assert (
        'href="amapuri://drive/taketaxi?sourceApplication=travel-agent&amp;lat=30.28"'
        in output
    )
    assert rendering.render_itinerary_html(itinerary) == output


def test_split_modules_and_compatibility_facade_export_same_functions() -> None:
    for name in rendering.__all__:
        assert getattr(rendering, name) is getattr(renderers_facade, name)
    assert render_itinerary_markdown is module_markdown

    itinerary = _make_itinerary()
    evidence = [
        Evidence(
            evidence_id="ev-route",
            provider="amap",
            capability=Capability.ROUTE,
            query='{"origin": "杭州东", "destination": "西湖"}',
            fetched_at=datetime(2026, 12, 15, 9, 0, tzinfo=UTC),
            ttl=600,
            status=EvidenceStatus.LIVE,
            title="路线",
            source_url="https://example.com/route",
            action_url="https://example.com/nav",
        )
    ]
    package_first = rendering.render_package(itinerary, evidence)
    package_second = renderers_facade.render_package(itinerary, evidence)

    assert package_first == package_second
    assert set(package_first) == set(rendering.CORE_PACKAGE_FILES)
    assert len(package_first) == 8
    assert "manifest.json" in package_first
    assert "itinerary.html" in package_first
