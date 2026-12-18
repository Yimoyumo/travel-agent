"""Markdown rendering for concise budget summaries and booking checklists."""

from __future__ import annotations

from collections.abc import Sequence

from travel_agent.domain.models import Evidence, Itinerary, ItineraryItem
from travel_agent.rendering.common import (
    BOOKABLE_KINDS,
    booking_relevant_items,
    budget_line_cost_text,
    budget_status_text,
    budget_unconfirmed,
    clean,
    is_free_item,
    item_cost_text,
    item_guidance_pairs,
    money,
    short_time_range,
)
from travel_agent.rendering.labels import (
    booking_label,
    budget_category_label,
    item_kind_label,
)
from travel_agent.rendering.markdown.sections import markdown_link, md_cell


def render_budget_markdown(itinerary: Itinerary) -> str:
    """Render a concise deterministic budget summary and line table."""

    budget = itinerary.budget
    limit_text = (
        money(budget.limit, budget.currency) if budget.limit is not None else "未设置"
    )
    unconfirmed_count, unconfirmed_labels = budget_unconfirmed(budget)
    within_text = budget_status_text(budget, unconfirmed_count)
    title = clean(itinerary.title) if itinerary.title else "未命名行程"
    lines: list[str] = [
        f"# 预算汇总 · {title}",
        "",
        f"- 已知费用小计: {money(budget.total, budget.currency)}",
        f"- 人均（已知费用）: {money(budget.per_person, budget.currency)}",
        f"- 预算上限: {limit_text}",
        f"- 预算判断: {within_text}",
        f"- 待确认项目数: {unconfirmed_count}",
    ]
    if unconfirmed_labels:
        lines.append("- 待确认项目: " + "、".join(unconfirmed_labels))
    lines.extend(["", "## 预算明细", ""])
    if not budget.lines:
        lines.append("- 无预算明细")
    else:
        lines.extend(
            [
                "| 类别 | 项目 | 数量 | 小计 |",
                "|---|---|---:|---:|",
            ]
        )
        for line in budget.lines:
            lines.append(
                "| "
                + " | ".join(
                    [
                        md_cell(budget_category_label(line.category)),
                        md_cell(line.label),
                        str(line.quantity),
                        md_cell(
                            budget_line_cost_text(
                                line,
                                budget.currency,
                                subtotal=True,
                            )
                        ),
                    ]
                )
                + " |"
            )
    notes = [clean(note) for note in budget.notes if clean(note)]
    if unconfirmed_count > 0:
        notes.append(
            "当前小计仅统计已知费用与已知免费项目，不含待确认费用。"
        )
    if notes:
        lines.extend(["", "## 说明", "", *[f"- {note}" for note in notes]])
    return "\n".join(lines).rstrip() + "\n"


def _booking_links_markdown(item: ItineraryItem) -> list[str]:
    """Render compact links for one checklist item."""

    links: list[str] = []
    if item.action_url:
        link = markdown_link("查看预订", item.action_url, amap_name=item.title)
        if link != "无":
            links.append(link)
    duplicate_url = bool(
        item.source_url and item.action_url and item.source_url.strip() == item.action_url.strip()
    )
    if item.source_url and not duplicate_url:
        link = markdown_link("查看来源", item.source_url)
        if link != "无":
            links.append(link)
    if item.map_url:
        link = markdown_link("高德地图", item.map_url, amap_name=item.title)
        if link != "无":
            links.append(link)
    return links


def render_booking_checklist_markdown(
    itinerary: Itinerary,
    evidence: Sequence[Evidence] = (),
) -> str:
    """Render a concise booking checklist grouped by day with explicit links."""

    del evidence
    lines: list[str] = [
        "# 待预订清单",
        "",
        "> 下方仅列出需要预订或提前确认的项目；本清单不代表已完成预订或支付，"
        "请通过链接自行预订并核实。",
        "",
    ]
    rows = booking_relevant_items(itinerary)
    if not rows:
        lines.append("- 无待预订项")
        return "\n".join(lines).rstrip() + "\n"

    current_day: int | None = None
    for day_number, day_date, item in rows:
        if day_number != current_day:
            if current_day is not None and lines and lines[-1] != "":
                lines.append("")
            lines.append(f"## 第 {day_number} 天 · {day_date}")
            lines.append("")
            current_day = day_number
        item_is_free = is_free_item(item) and item.kind in BOOKABLE_KINDS
        if item_is_free:
            meta = (
                f"费用：{item_cost_text(item)} · "
                "免费项目（无需购票；如需场馆预约请以官方要求为准）"
            )
        else:
            meta = f"费用：{item_cost_text(item)} · {booking_label(item.booking_status)}"
        lines.append(
            f"- [ ] **{short_time_range(item)} · {item_kind_label(item.kind)} · "
            f"{clean(item.title)}** — {meta}"
        )
        for guidance_label, guidance_value in item_guidance_pairs(itinerary, item):
            if guidance_label == "预订说明":
                continue
            if guidance_label == "住宿信息":
                guidance_label = "住宿"
            lines.append(f"  - {guidance_label}：{clean(guidance_value)}")
        links = _booking_links_markdown(item)
        if links:
            lines.append("  - 链接：" + " · ".join(links))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
