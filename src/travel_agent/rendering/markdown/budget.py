"""Markdown rendering for budget summaries and booking checklists."""

from __future__ import annotations

from collections.abc import Sequence

from travel_agent.domain.models import Evidence, Itinerary
from travel_agent.rendering.common import (
    booking_relevant_items,
    budget_line_cost_text,
    budget_status_text,
    budget_unconfirmed,
    clean,
    info_label_for_line,
    item_cost_text,
    item_guidance_lines,
    money,
    time_range,
)
from travel_agent.rendering.labels import budget_category_label, item_kind_label
from travel_agent.rendering.markdown.sections import (
    bullet_items,
    evidence_index,
    item_booking_line_markdown,
    item_link_lines,
    md_cell,
)


def render_budget_markdown(itinerary: Itinerary) -> str:
    """Render deterministic budget summary and lines as Markdown."""

    budget = itinerary.budget
    limit_text = (
        money(budget.limit, budget.currency) if budget.limit is not None else "未设置"
    )
    unconfirmed_count, unconfirmed_labels = budget_unconfirmed(budget)
    within_text = budget_status_text(budget, unconfirmed_count)
    lines: list[str] = [
        f"# 预算汇总 · {clean(itinerary.title) if itinerary.title else itinerary.trip_id}",
        "",
        f"- 行程 ID: `{itinerary.trip_id}`",
        f"- 版本: {itinerary.revision}",
        f"- 币种: {budget.currency}",
        f"- 已知费用小计: {money(budget.total, budget.currency)}",
        f"- 待确认项目数: {unconfirmed_count}",
        f"- 人均（已知费用）: {money(budget.per_person, budget.currency)}",
        f"- 预算上限: {limit_text}",
        f"- 预算判断: {within_text}",
    ]
    if unconfirmed_labels:
        lines.append("- 待确认项目列表: " + "、".join(unconfirmed_labels))
    lines.extend(["", "## 预算明细", ""])
    if not budget.lines:
        lines.append("- 无预算明细")
    else:
        lines.extend(
            [
                "| 类别 | 项目 | 数量 | 单价 | 小计 | 信息状态 |",
                "|---|---|---:|---:|---:|---|",
            ]
        )
        for line in budget.lines:
            status = info_label_for_line(line.information_status)
            lines.append(
                "| "
                + " | ".join(
                    [
                        md_cell(budget_category_label(line.category)),
                        md_cell(line.label),
                        str(line.quantity),
                        md_cell(budget_line_cost_text(line, budget.currency)),
                        md_cell(
                            budget_line_cost_text(
                                line,
                                budget.currency,
                                subtotal=True,
                            )
                        ),
                        md_cell(status),
                    ]
                )
                + " |"
            )
    notes = list(budget.notes)
    if unconfirmed_count > 0:
        labels_text = (
            "：" + "、".join(unconfirmed_labels) if unconfirmed_labels else ""
        )
        notes.append(
            f"待确认项目 {unconfirmed_count} 项{labels_text}，"
            "当前小计仅统计已知费用与已知免费项目，不含待确认项目。"
        )
    lines.extend(["", "## 预算说明", "", *bullet_items(notes)])
    return "\n".join(lines).rstrip() + "\n"


def render_booking_checklist_markdown(
    itinerary: Itinerary,
    evidence: Sequence[Evidence] = (),
) -> str:
    """Render the booking checklist with explicit booking status and links."""

    evidence_by_id = evidence_index(evidence)
    lines: list[str] = [
        "# 待预订清单",
        "",
        f"- 行程 ID: `{itinerary.trip_id}`",
        f"- 版本: {itinerary.revision}",
        "",
        "> 说明：查询到的可售信息只代表信息状态，不代表已完成预订；"
        "请通过来源或跳转链接自行完成预订与支付。",
        "",
    ]
    rows = booking_relevant_items(itinerary)
    if not rows:
        lines.append("- 无待预订项")
        return "\n".join(lines).rstrip() + "\n"

    for day_number, day_date, item in rows:
        lines.append(
            f"## 第 {day_number} 天 · {day_date} · {clean(item.title)}"
        )
        lines.append(f"- 项目 ID: `{item.item_id}`")
        lines.append(f"- 类型: {item_kind_label(item.kind)}")
        lines.append(f"- 时间: {time_range(item)}")
        lines.append(item_booking_line_markdown(item))
        lines.append(f"- 信息状态: {info_label_for_line(item.information_status)}")
        lines.append(f"- 费用: {item_cost_text(item)}")
        lines.extend(item_guidance_lines(itinerary, item))
        if item.provider or item.external_id:
            provider = clean(item.provider) if item.provider else "未提供"
            external = clean(item.external_id) if item.external_id else "未提供"
            lines.append(f"- 供应商/外部 ID: {provider} / {external}")
        evidence_text = (
            ", ".join(f"`{eid}`" for eid in item.evidence_ids)
            if item.evidence_ids
            else "无"
        )
        lines.append(f"- 证据: {evidence_text}")
        lines.extend(item_link_lines(item, evidence_by_id))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
