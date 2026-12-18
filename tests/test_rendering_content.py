"""Cost, weather warning, booking enrichment and weather backup rendering tests."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from rendering_helpers import (
    make_cost_mixed_itinerary,
    make_evidence,
    make_itinerary,
    make_weather_evidence,
    visible_html_text,
)

from travel_agent.domain.enums import (
    BookingStatus,
    InformationStatus,
    ItineraryItemType,
)
from travel_agent.domain.models import (
    ItineraryItem,
    WeatherBackup,
)
from travel_agent.rendering import (
    render_booking_checklist_markdown,
    render_budget_markdown,
    render_itinerary_html,
    render_itinerary_markdown,
)

CST = timezone(timedelta(hours=8))


def test_markdown_and_html_distinguish_unknown_and_free_costs() -> None:
    itinerary = make_cost_mixed_itinerary()

    markdown = render_itinerary_markdown(itinerary)
    html_output = render_itinerary_html(itinerary)
    budget_markdown = render_budget_markdown(itinerary)
    checklist = render_booking_checklist_markdown(itinerary)

    assert "费用：免费" in markdown
    assert "费用：费用待确认" in markdown
    assert "CNY 0.00" not in markdown
    assert "已知费用 CNY 473.00（人均 CNY 236.50） / 上限 CNY 1000.00" in markdown
    assert "已知费用在预算范围内（仍有 1 项待确认）" in markdown
    assert "待确认费用：待确认展馆" in markdown
    assert "已确认" not in markdown
    assert "已预订" not in markdown

    assert "已知费用小计: CNY 473.00" in budget_markdown
    assert "待确认项目数: 1" in budget_markdown
    assert "人均（已知费用）: CNY 236.50" in budget_markdown
    assert "待确认项目: 待确认展馆" in budget_markdown
    assert "当前小计仅统计已知费用与已知免费项目，不含待确认费用。" in budget_markdown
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
    assert "`tickets`" not in budget_markdown
    assert "已确认" not in budget_markdown
    assert "已预订" not in budget_markdown

    assert "免费博物馆" in checklist
    assert "待确认展馆" in checklist
    assert "费用：免费" in checklist
    assert "费用：费用待确认" in checklist
    assert "CNY 0.00" not in checklist
    assert "已确认" not in checklist
    assert "已预订" not in checklist

    assert "费用：免费" in html_output
    assert "费用：费用待确认" in html_output
    assert "已知费用" in html_output
    assert "已知费用在预算范围内（仍有 1 项待确认）" in html_output
    assert "预算使用比例" not in html_output
    assert '<li class="tag is-warning">待确认展馆</li>' in html_output
    visible = visible_html_text(html_output)
    assert "待确认展馆" in visible
    assert "预算明细" in visible
    assert "CNY 0.00" not in html_output
    assert "已确认" not in html_output
    assert "已预订" not in html_output


def test_budget_with_unknown_costs_renders_pending_verdict() -> None:
    itinerary = make_cost_mixed_itinerary()
    budget = itinerary.budget.model_copy(update={"within_budget": None})
    itinerary = itinerary.model_copy(update={"budget": budget})

    markdown = render_itinerary_markdown(itinerary)
    html_output = render_itinerary_html(itinerary)

    assert "预算是否足够待确认（仍有 1 项待确认）" in markdown
    assert "预算是否足够待确认（仍有 1 项待确认）" in html_output
    assert "预算待确认" in html_output
    assert "在预算内" not in html_output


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


def test_booking_and_html_mark_free_items_and_enrich_hotel_transport_ticket_fields() -> None:
    itinerary = make_cost_mixed_itinerary()
    evidence = make_evidence()

    checklist = render_booking_checklist_markdown(itinerary, evidence)
    markdown = render_itinerary_markdown(itinerary, evidence)
    html_output = render_itinerary_html(itinerary, evidence)
    visible = visible_html_text(html_output)

    free_line = next(line for line in checklist.splitlines() if "免费博物馆" in line)
    assert "费用：免费" in free_line
    assert "免费项目（无需购票；如需场馆预约请以官方要求为准）" in free_line
    assert "未预订" not in free_line
    assert "not_booked" not in checklist

    unknown_line = next(line for line in checklist.splitlines() if "待确认展馆" in line)
    assert "费用：费用待确认" in unknown_line
    assert "未预订" in unknown_line
    assert "· 景点 ·" in unknown_line
    assert "not_booked" not in checklist

    assert "免费博物馆" in markdown
    assert "待确认展馆" in markdown
    assert "免费项目（无需购票；如需场馆预约请以官方要求为准）" in checklist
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
    assert f"住宿：{expected_stay}" in checklist
    assert f"住宿：{expected_stay}" in markdown
    assert "酒店提示：查询价，房型/是否含税/取消政策待确认" in checklist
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
        assert "费用：费用待确认" in output
        assert "已确认" not in output
        assert "已预订" not in output
    for output in (updated_checklist, updated_html):
        assert "票价/余票/座席以 12306 或承运方为准" in output
        assert "门票价格/预约规则待确认" in output

    # Missing date_range still reports unprovided stay dates without inventing them.
    without_dates = itinerary.model_copy(update={"date_range": None})
    no_dates_checklist = render_booking_checklist_markdown(without_dates, evidence)
    no_dates_html = visible_html_text(render_itinerary_html(without_dates, evidence))
    assert "住宿：入住日期/离店日期/晚数未提供" in no_dates_checklist
    assert "入住日期/离店日期/晚数未提供" in no_dates_html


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

    assert "## 第 1 天 · 2026-12-20（周日） · 杭州" in markdown
    assert "天气：小雨/中雨" in markdown
    assert "**雨天备选**" in markdown
    assert "浙江省博物馆" in markdown
    assert "杭州市上城区孤山路25号" in markdown
    assert (
        "第 1 天有雨，可优先安排室内备选 浙江省博物馆，"
        "请确认开放时间与预约。" in markdown
    )
    assert "[查看来源](https://example.com/poi/zhejiang-museum)" in markdown
    assert "## 雨天备选" not in markdown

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

    assert "**雨天备选**" in markdown
    assert (
        "- 暂无合适室内备选 · 第 2 天有雨，但当前证据中暂无合适室内备选，"
        "请出行前确认或调整行程。" in markdown
    )
    assert "雨天备选" in visible
    assert "暂无合适室内备选" in visible
    assert "第 2 天有雨，但当前证据中暂无合适室内备选" in visible
    assert "weather-backup-item is-missing" in html_output
    assert "已确认" not in markdown
    assert "已预订" not in markdown
    assert "已确认" not in html_output
    assert "已预订" not in html_output


def test_reminders_dedupe_and_strip_internal_references() -> None:
    itinerary = make_itinerary()
    day_one = itinerary.days[0].model_copy(
        update={
            "notes": ["原计划 amap:B0FFJZ6MMV 调整，详见 fliggy:10818538"],
            "weather_backups": [
                WeatherBackup(
                    day=1,
                    date=date(2026, 12, 20),
                    weather="小雨",
                    backup_name="浙江省博物馆",
                    address="杭州市孤山路25号",
                )
            ],
        }
    )
    itinerary = itinerary.model_copy(
        update={
            "days": [day_one, itinerary.days[1]],
            "risks": [
                "以下 5 项费用待确认，当前预算仅统计已知费用与已知免费项目。",
                "第 1 天有雨，已提供室内备选，请确认开放时间与预约。",
                "预算口径说明：当前 total 为 0 不视为满足预算。",
                "酒店位于 amap:B0FFJZ6MMV 附近，需复核",
            ],
            "pending_confirmations": [
                "第 1 天有雨，已提供室内备选，请确认开放时间与预约。",
                "酒店位于 amap:B0FFJZ6MMV 附近，需复核",
                "请提前预约 fliggy:10818538",
            ],
        }
    )

    markdown = render_itinerary_markdown(itinerary)
    visible = visible_html_text(render_itinerary_html(itinerary))

    for output in (markdown, visible):
        assert "以下 5 项费用待确认" not in output
        assert "预算口径说明" not in output
        assert "amap:" not in output
        assert "fliggy:" not in output
        assert output.count("酒店位于 附近，需复核") == 1
        assert output.count("请提前预约") == 1
    assert "第 1 天有雨，已提供室内备选，请确认开放时间与预约。" not in markdown
    assert "浙江省博物馆" in markdown
    assert "浙江省博物馆" in visible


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
