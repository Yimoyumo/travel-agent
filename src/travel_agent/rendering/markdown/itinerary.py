"""Markdown rendering for the rich traveler-facing itinerary."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from travel_agent.core.links import amap_web_url, is_amap_deeplink
from travel_agent.domain.enums import InformationStatus, ItineraryItemType
from travel_agent.domain.models import Evidence, Itinerary, ItineraryDay, ItineraryItem
from travel_agent.rendering.common import (
    GuideEntry,
    actionable_reminders,
    budget_status_text,
    budget_unconfirmed,
    build_guide_entries,
    build_item_insight,
    clean,
    format_weather_summary,
    hotel_stay_text,
    info_label_for_line,
    item_cost_text,
    money,
    short_time_range,
    unique_clean,
    weather_details_by_day,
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
from travel_agent.services.weather import is_rainy_weather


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


def _weather_detail_fallback(weather_text: str) -> dict[str, str | bool]:
    """Build a minimal detail mapping for backup-only weather text."""

    raw_summary = clean(weather_text)
    rainy = is_rainy_weather(raw_summary)
    snowy = "雪" in raw_summary
    summary = format_weather_summary(raw_summary)
    if snowy:
        icon, css_class = "❄", "is-snow"
    elif rainy:
        icon, css_class = "☂", "is-rain"
    elif any(token in raw_summary for token in ("云", "阴", "雾", "霾")):
        icon, css_class = "⛅", "is-cloudy"
    elif "晴" in raw_summary:
        icon, css_class = "☀", "is-sunny"
    else:
        icon, css_class = "◌", "is-cloudy"
    return {
        "summary": summary,
        "temp_text": "",
        "wind_text": "",
        "icon": icon,
        "css_class": css_class,
        "rainy": rainy,
        "snowy": snowy,
    }


def _day_weather_line(details: Mapping[str, object] | None) -> str:
    """Render a visually prominent single-line Markdown weather summary."""

    if not details:
        return ""
    summary = clean(details.get("summary", ""))
    if not summary:
        return ""
    icon = clean(details.get("icon", ""))
    temp = clean(details.get("temp_text", ""))
    wind = clean(details.get("wind_text", ""))
    headline = f"{icon} {summary}".strip()
    parts = [part for part in (headline, temp, wind) if part]
    return "**天气：" + " · ".join(parts) + "**"


def _guide_section(guides: Sequence[GuideEntry]) -> list[str]:
    """Render linked guide excerpts as a compact Markdown section."""

    if not guides:
        return []
    lines = ["## 旅行攻略", ""]
    for guide in guides:
        link = markdown_link("查看原文", guide.url)
        suffix = f" · {link}" if link != "无" else ""
        lines.append(f"- **{clean(guide.title)}**：{clean(guide.excerpt)}{suffix}")
    lines.append("")
    return lines


def render_itinerary_markdown(
    itinerary: Itinerary,
    evidence: Sequence[Evidence] = (),
) -> str:
    """Render a traveler-friendly Markdown itinerary with practical details.

    The card keeps daily plans, weather, attraction descriptions, price or
    availability references, guide excerpts and deduplicated reminders. Full
    raw evidence details stay in ``evidence.json``.
    """

    evidence_by_id = {item.evidence_id: item for item in evidence}
    guides = build_guide_entries(evidence, limit=None)
    weather_details = weather_details_by_day(evidence)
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
    limit_text = money(budget.limit, budget.currency) if budget.limit is not None else "未设置"
    within_text = budget_status_text(budget, unconfirmed_count)
    if budget.estimated_total > 0 and budget.total == 0:
        lines.append(
            f"- 预算：参考费用（含估算） {money(budget.reference_total, budget.currency)}"
            f"（人均 {money(budget.reference_per_person, budget.currency)}） / 上限 {limit_text}"
            f" · {within_text}"
        )
    elif budget.estimated_total > 0:
        lines.append(
            f"- 预算：已知费用 {money(budget.total, budget.currency)}"
            f"（人均 {money(budget.per_person, budget.currency)}）；"
            f"参考费用（含估算） {money(budget.reference_total, budget.currency)}"
            f"（人均 {money(budget.reference_per_person, budget.currency)}） / 上限 {limit_text}"
            f" · {within_text}"
        )
    else:
        lines.append(
            f"- 预算：已知费用 {money(budget.total, budget.currency)}"
            f"（人均 {money(budget.per_person, budget.currency)}） / 上限 {limit_text}"
            f" · {within_text}"
        )
    if unconfirmed_labels:
        lines.append("- 待确认费用：" + "、".join(unconfirmed_labels))
    weather_overview: list[str] = []
    for day in itinerary.days:
        detail = weather_details.get(day.date)
        if detail is None:
            continue
        temp = clean(detail.get("temp_text", ""))
        overview = f"{day.date.month}/{day.date.day} {detail.get('icon', '')} {detail['summary']}"
        if temp:
            overview += f"（{temp}）"
        weather_overview.append(overview)
    if weather_overview:
        lines.append("- 天气预报：" + "；".join(weather_overview))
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
        max(itinerary.days, key=lambda value: (value.day, value.date)) if itinerary.days else None
    )
    buffer_info = analyze_return_buffer(itinerary)
    for day in itinerary.days:
        lines.append(f"## {day_heading_text(day)}")
        lines.append("")
        details = weather_details.get(day.date)
        if details is None:
            backup_weather = next(
                (clean(backup.weather) for backup in day.weather_backups if backup.weather.strip()),
                "",
            )
            if backup_weather:
                details = _weather_detail_fallback(backup_weather)
        weather_line = _day_weather_line(details)
        if weather_line:
            lines.append(weather_line)
            lines.append("")
        for note in unique_clean(day.notes, limit=240):
            lines.append(f"> 当天提示：{note}")
        if day.notes:
            lines.append("")
        if not day.items:
            lines.append("- 当天无安排")
            lines.append("")
        for item in day.items:
            lines.append(
                f"### {short_time_range(item)} · {item_kind_label(item.kind)} · {clean(item.title)}"
            )
            place = clean(item.location) if item.location else clean(item.city) if item.city else ""
            if place:
                lines.append(f"- 地点：{place}")
            insight = build_item_insight(item, evidence_by_id, guides=guides)
            if insight.description:
                lines.append(f"- 简介：{clean(insight.description)}")
            if insight.opening_hours:
                lines.append(f"- 开放时间：{clean(insight.opening_hours)}")
            lines.append(f"- 费用：{item_cost_text(item)}")
            if insight.price_reference:
                lines.append(f"- 价格参考：{clean(insight.price_reference)}")
            if insight.availability:
                lines.append(f"- 余票/历时：{clean(insight.availability)}")
            if item.information_status is not InformationStatus.LIVE_VERIFIED:
                lines.append(f"- 信息状态：{info_label_for_line(item.information_status)}")
            if item.kind is ItineraryItemType.HOTEL:
                lines.append(f"- 住宿：{hotel_stay_text(itinerary)}")
            if insight.guide_excerpt:
                guide_link = (
                    markdown_link("查看攻略原文", insight.guide_url) if insight.guide_url else "无"
                )
                suffix = f"（{clean(insight.guide_title)}）"
                if guide_link != "无":
                    suffix += f" · {guide_link}"
                lines.append(f"- 攻略摘录：{clean(insight.guide_excerpt)}{suffix}")
            links = _item_links_markdown(item)
            if links:
                lines.append("- 链接：" + " · ".join(links))
            notes = unique_clean(item.notes, limit=240)
            if notes:
                lines.append("- 提示：" + "；".join(notes))
            lines.append("")
        is_last_day = last_day is not None and day.day == last_day.day and day.date == last_day.date
        lines.extend(
            render_day_transit_markdown(
                day,
                is_last_day=is_last_day,
                buffer_info=buffer_info,
            )
        )
        lines.extend(_day_backup_markdown(day))

    lines.extend(_guide_section(guides[:3]))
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
