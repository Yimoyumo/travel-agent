"""Markdown rendering for the concise traveler-facing itinerary."""

from __future__ import annotations

from collections.abc import Sequence

from travel_agent.core.links import amap_web_url, is_amap_deeplink
from travel_agent.domain.enums import InformationStatus, ItineraryItemType
from travel_agent.domain.models import Evidence, Itinerary, ItineraryDay, ItineraryItem
from travel_agent.rendering.common import (
    actionable_reminders,
    budget_status_text,
    budget_unconfirmed,
    clean,
    hotel_stay_text,
    info_label_for_line,
    item_cost_text,
    money,
    short_time_range,
    unique_clean,
    weather_display_by_day,
    weather_notice,
)
from travel_agent.rendering.labels import (
    day_heading_text,
    item_kind_label,
)
from travel_agent.rendering.markdown.sections import (
    markdown_link,
    render_day_transit_markdown,
)
from travel_agent.services.transport import analyze_return_buffer


def _item_links_markdown(item: ItineraryItem) -> list[str]:
    """Return compact Markdown link labels for one item."""

    links: list[str] = []
    duplicate_url = bool(
        item.source_url and item.action_url and item.source_url.strip() == item.action_url.strip()
    )
    if item.source_url and not duplicate_url:
        link = markdown_link("查看来源", item.source_url)
        if link != "无":
            links.append(link)
    if item.action_url:
        label = "高德地图" if is_amap_deeplink(item.action_url) else "查看预订"
        link = markdown_link(label, item.action_url, amap_name=item.title)
        if link != "无":
            links.append(link)
    if item.map_url:
        link = markdown_link("高德地图", item.map_url, amap_name=item.title)
        if link != "无":
            links.append(link)
    return links


def _day_backup_markdown(day: ItineraryDay) -> list[str]:
    """Render one day's weather backup entries inline and compactly."""

    if not day.weather_backups:
        return []
    lines = ["**雨天备选**", ""]
    for backup in day.weather_backups:
        missing = backup.is_fallback_missing or not backup.backup_name.strip()
        name = "暂无合适室内备选" if missing else clean(backup.backup_name)
        parts = [name]
        if not missing and backup.address:
            parts.append(clean(backup.address))
        if backup.reason:
            parts.append(clean(backup.reason))
        if not missing and backup.source_url:
            parts.append(markdown_link("查看来源", backup.source_url))
        lines.append("- " + " · ".join(parts))
    lines.append("")
    return lines


def render_itinerary_markdown(
    itinerary: Itinerary,
    evidence: Sequence[Evidence] = (),
) -> str:
    """Render a concise Markdown itinerary card using only model facts.

    The card keeps traveler-facing plans, weather, links and reminders compact.
    Detailed budget, booking and raw evidence data live in their dedicated
    package files (``budget.md``, ``booking-checklist.md`` and ``evidence.json``)
    instead of being repeated in the main itinerary.
    """

    weather_by_day = weather_display_by_day(evidence)
    title = clean(itinerary.title) if itinerary.title else "旅行行程"
    lines: list[str] = [f"# {title}", ""]

    route = ""
    if itinerary.origin or itinerary.destinations:
        origin = clean(itinerary.origin) if itinerary.origin else "出发地待确认"
        destinations = "、".join(clean(dest) for dest in itinerary.destinations)
        route = f"{origin} → {destinations}" if destinations else origin
    date_range = (
        f"{itinerary.date_range.start_date.isoformat()} ~ "
        f"{itinerary.date_range.end_date.isoformat()}"
        if itinerary.date_range is not None
        else "日期待确认"
    )
    meta_parts = [part for part in (f"**{route}**" if route else "", date_range) if part]
    lines.append(" · ".join(meta_parts))
    lines.append("")

    budget = itinerary.budget
    unconfirmed_count, unconfirmed_labels = budget_unconfirmed(budget)
    limit_text = (
        money(budget.limit, budget.currency) if budget.limit is not None else "未设置"
    )
    within_text = budget_status_text(budget, unconfirmed_count)
    lines.append(
        f"- 预算：已知费用 {money(budget.total, budget.currency)}"
        f"（人均 {money(budget.per_person, budget.currency)}） / 上限 {limit_text}"
        f" · {within_text}"
    )
    if unconfirmed_labels:
        lines.append("- 待确认费用：" + "、".join(unconfirmed_labels))
    if itinerary.personal_map_url:
        web_map = amap_web_url(itinerary.personal_map_url)
        if web_map is not None:
            lines.append(f"- 专属地图：{markdown_link('高德专属地图', web_map)}")
    notice = weather_notice(itinerary, evidence)
    if notice:
        lines.append(f"- 天气提醒：{clean(notice)}")
    lines.extend(
        [
            "",
            "> 本行程仅作规划参考，不代表已完成预订或支付；"
            "预算明细见 `budget.md`，预订清单见 `booking-checklist.md`，"
            "完整证据见 `evidence.json`。",
            "",
        ]
    )

    if not itinerary.days:
        lines.append("- 无每日行程安排")
        lines.append("")
    last_day = (
        max(itinerary.days, key=lambda value: (value.day, value.date))
        if itinerary.days
        else None
    )
    buffer_info = analyze_return_buffer(itinerary)
    for day in itinerary.days:
        lines.append(f"## {day_heading_text(day)}")
        lines.append("")
        day_weather = clean(weather_by_day.get(day.date, ""))
        if not day_weather:
            day_weather = next(
                (
                    clean(backup.weather)
                    for backup in day.weather_backups
                    if backup.weather.strip()
                ),
                "",
            )
        if day_weather:
            lines.append(f"天气：{day_weather}")
            lines.append("")
        for note in unique_clean(day.notes):
            lines.append(f"> 当天提示：{note}")
        if day.notes:
            lines.append("")
        if not day.items:
            lines.append("- 当天无安排")
            lines.append("")
        for item in day.items:
            lines.append(
                f"### {short_time_range(item)} · {item_kind_label(item.kind)} · "
                f"{clean(item.title)}"
            )
            place = (
                clean(item.location)
                if item.location
                else clean(item.city)
                if item.city
                else ""
            )
            if place:
                lines.append(f"- 地点：{place}")
            lines.append(f"- 费用：{item_cost_text(item)}")
            if item.information_status is not InformationStatus.LIVE_VERIFIED:
                lines.append(
                    f"- 信息状态：{info_label_for_line(item.information_status)}"
                )
            if item.kind is ItineraryItemType.HOTEL:
                lines.append(f"- 住宿：{hotel_stay_text(itinerary)}")
            links = _item_links_markdown(item)
            if links:
                lines.append("- 链接：" + " · ".join(links))
            notes = unique_clean(item.notes)
            if notes:
                lines.append("- 提示：" + "；".join(notes))
            lines.append("")
        is_last_day = (
            last_day is not None
            and day.day == last_day.day
            and day.date == last_day.date
        )
        lines.extend(
            render_day_transit_markdown(
                day,
                is_last_day=is_last_day,
                buffer_info=buffer_info,
            )
        )
        lines.extend(_day_backup_markdown(day))

    reminders = actionable_reminders(itinerary)
    if reminders:
        lines.extend(
            [
                "## 出发前确认",
                "",
                *[f"- {reminder}" for reminder in reminders],
                "",
            ]
        )
    assumptions = unique_clean(itinerary.assumptions)
    if assumptions:
        lines.extend(
            [
                "## 默认假设",
                "",
                *[f"- {assumption}" for assumption in assumptions],
                "",
            ]
        )
    return "\n".join(lines).rstrip() + "\n"
