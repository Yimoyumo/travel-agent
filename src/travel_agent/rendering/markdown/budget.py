"""Markdown rendering for budget summaries and booking checklists."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from travel_agent.domain.models import Evidence, Itinerary, ItineraryItem
from travel_agent.rendering.common import (
    BOOKABLE_KINDS,
    booking_relevant_items,
    budget_line_cost_text,
    budget_status_text,
    budget_unconfirmed,
    build_item_insight,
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


def _budget_reference_text(
    item: ItineraryItem | None,
    *,
    cost_known: bool,
    evidence_by_id: Mapping[str, Evidence],
) -> str:
    """Derive a useful reference for an unconfirmed budget line."""

    if cost_known or item is None:
        return ""
    insight = build_item_insight(item, evidence_by_id)
    return clean(insight.price_reference or insight.availability or insight.description)


def render_budget_markdown(
    itinerary: Itinerary,
    evidence: Sequence[Evidence] = (),
) -> str:
    """Render a deterministic budget summary with price/availability references."""

    budget = itinerary.budget
    evidence_by_id = {item.evidence_id: item for item in evidence}
    items_by_id = {item.item_id: item for day in itinerary.days for item in day.items}
    limit_text = money(budget.limit, budget.currency) if budget.limit is not None else "未设置"
    unconfirmed_count, unconfirmed_labels = budget_unconfirmed(budget)
    within_text = budget_status_text(budget, unconfirmed_count)
    title = clean(itinerary.title) if itinerary.title else "未命名行程"
    lines: list[str] = [
        f"# 预算汇总 · {title}",
        "",
        f"- 已知费用小计: {money(budget.total, budget.currency)}",
        f"- 人均（已知费用）: {money(budget.per_person, budget.currency)}",
    ]
    if budget.estimated_total > 0:
        lines.extend(
            [
                f"- 估算费用小计（未确认）: {money(budget.estimated_total, budget.currency)}",
                f"- 参考费用合计（含估算）: {money(budget.reference_total, budget.currency)}",
                f"- 参考人均（含估算）: {money(budget.reference_per_person, budget.currency)}",
            ]
        )
    lines.extend(
        [
            f"- 预算上限: {limit_text}",
            f"- 预算判断: {within_text}",
            f"- 待确认项目数: {unconfirmed_count}",
        ]
    )
    if unconfirmed_labels:
        lines.append("- 待确认项目: " + "、".join(unconfirmed_labels))
    lines.extend(["", "## 预算明细", ""])
    if not budget.lines:
        lines.append("- 无预算明细")
    else:
        lines.extend(
            [
                "| 类别 | 项目 | 数量 | 小计 | 参考信息 |",
                "|---|---|---:|---:|---|",
            ]
        )
        for line in budget.lines:
            reference = _budget_reference_text(
                items_by_id.get(line.source_item_id or ""),
                cost_known=line.cost_known,
                evidence_by_id=evidence_by_id,
            )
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
                        md_cell(reference or "—"),
                    ]
                )
                + " |"
            )
    notes = [clean(note) for note in budget.notes if clean(note)]
    if unconfirmed_count > 0:
        notes.append(
            "当前小计仅统计已知费用与已知免费项目，不含待确认费用；参考信息来自查询结果，最终价格以预订时为准。"
        )
    if budget.estimated_total > 0:
        notes.append("参考费用合计包含未确认的估算参考价，仅用于预算参考，不视为已确认价格。")
    if notes:
        lines.extend(["", "## 说明", "", *[f"- {note}" for note in notes]])
    return "\n".join(lines).rstrip() + "\n"


def render_booking_checklist_markdown(
    itinerary: Itinerary,
    evidence: Sequence[Evidence] = (),
) -> str:
    """Render a concise booking checklist grouped by day with explicit links."""

    evidence_by_id = {entry.evidence_id: entry for entry in evidence}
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
                f"费用：{item_cost_text(item)} · 免费项目（无需购票；如需场馆预约请以官方要求为准）"
            )
        else:
            meta = f"费用：{item_cost_text(item)} · {booking_label(item.booking_status)}"
        lines.append(
            f"- [ ] **{short_time_range(item)} · {item_kind_label(item.kind)} · "
            f"{clean(item.title)}** — {meta}"
        )
        insight = build_item_insight(item, evidence_by_id)
        reference = clean(insight.price_reference or insight.availability)
        if reference:
            lines.append(f"  - 参考信息：{reference}")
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
