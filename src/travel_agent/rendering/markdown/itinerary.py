"""Markdown rendering for the full itinerary, budget summary and evidence."""

from __future__ import annotations

from collections.abc import Sequence

from travel_agent.core.time import format_time_text
from travel_agent.domain.models import Evidence, Itinerary
from travel_agent.rendering.common import (
    BOOKABLE_KINDS,
    booking_relevant_items,
    budget_status_text,
    budget_unconfirmed,
    clean,
    is_free_item,
    item_cost_text,
    item_guidance_lines,
    money,
    time_range,
)
from travel_agent.rendering.labels import (
    FREE_ITEM_NOTE,
    booking_label,
    day_heading_text,
    info_status,
    item_kind_label,
)
from travel_agent.rendering.markdown.amap import render_amap_evidence_markdown
from travel_agent.rendering.markdown.sections import (
    associated_evidence_ids,
    bullet_items,
    evidence_index,
    item_booking_line_markdown,
    item_link_lines,
    markdown_link,
    render_day_transit_markdown,
    render_evidence_block,
    render_weather_backups_markdown,
)
from travel_agent.services.transport import analyze_return_buffer


def render_itinerary_markdown(
    itinerary: Itinerary,
    evidence: Sequence[Evidence] = (),
) -> str:
    """Render the full itinerary card as Markdown using only model facts."""

    evidence_by_id = evidence_index(evidence)
    title = clean(itinerary.title) if itinerary.title else f"行程 {itinerary.trip_id}"
    date_range = (
        f"{itinerary.date_range.start_date.isoformat()} ~ "
        f"{itinerary.date_range.end_date.isoformat()}"
        if itinerary.date_range is not None
        else "未提供"
    )
    destinations = "、".join(clean(dest) for dest in itinerary.destinations) or "未提供"

    lines: list[str] = [
        f"# {title}",
        "",
        f"- 行程 ID: `{itinerary.trip_id}`",
        f"- 版本: {itinerary.revision}",
        f"- 出发地: {clean(itinerary.origin) if itinerary.origin else '未提供'}",
        f"- 目的地: {destinations}",
        f"- 日期范围: {date_range}",
        f"- 生成时间: {format_time_text(itinerary.generated_at)}",
    ]
    if itinerary.change_reason:
        lines.append(f"- 修改原因: {clean(itinerary.change_reason)}")
    if itinerary.personal_map_url:
        lines.append(
            f"- 专属地图: {markdown_link('高德专属地图', itinerary.personal_map_url)}"
        )
    lines.extend(
        [
            "",
            "> 说明：信息状态反映查询结果，预订状态以实际为准；本交付包不代表已完成预订或支付。",
            "",
            "## 每日行程",
            "",
        ]
    )

    if not itinerary.days:
        lines.append("- 无每日行程安排")
    last_day = (
        max(itinerary.days, key=lambda value: (value.day, value.date))
        if itinerary.days
        else None
    )
    buffer_info = analyze_return_buffer(itinerary)
    for day in itinerary.days:
        lines.append(f"## {day_heading_text(day)}")
        lines.append("")
        if day.notes:
            lines.extend(bullet_items(day.notes))
            lines.append("")
        if not day.items:
            lines.append("- 当天无安排")
            lines.append("")
        else:
            for item in day.items:
                start_label = item.start_at.strftime("%H:%M")
                end_label = (
                    item.end_at.strftime("%H:%M") if item.end_at is not None else None
                )
                time_label = (
                    f"{start_label}–{end_label}" if end_label is not None else start_label
                )
                lines.append(
                    f"### {time_label} · {item_kind_label(item.kind)} · "
                    f"{clean(item.title)}"
                )
                lines.append(f"- 项目 ID: `{item.item_id}`")
                lines.append(f"- 时间: {time_range(item)}")
                lines.append(f"- 信息状态: {info_status(item.information_status)}")
                lines.append(item_booking_line_markdown(item))
                if item.city:
                    lines.append(f"- 城市: {clean(item.city)}")
                if item.location:
                    lines.append(f"- 地点: {clean(item.location)}")
                if item.provider or item.external_id:
                    provider = clean(item.provider) if item.provider else "未提供"
                    external = clean(item.external_id) if item.external_id else "未提供"
                    lines.append(f"- 供应商/外部 ID: {provider} / {external}")
                lines.append(f"- 费用: {item_cost_text(item)}")
                lines.extend(item_guidance_lines(itinerary, item))
                evidence_text = (
                    ", ".join(f"`{eid}`" for eid in item.evidence_ids)
                    if item.evidence_ids
                    else "无"
                )
                lines.append(f"- 证据: {evidence_text}")
                lines.extend(item_link_lines(item, evidence_by_id))
                if item.notes:
                    lines.append(
                        "- 备注: " + "；".join(clean(note) for note in item.notes)
                    )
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

    weather_backup_lines = render_weather_backups_markdown(itinerary)
    if weather_backup_lines:
        if lines and lines[-1] != "":
            lines.append("")
        lines.extend(weather_backup_lines)
    amap_lines = render_amap_evidence_markdown(itinerary, evidence)
    if amap_lines:
        if lines and lines[-1] != "":
            lines.append("")
        lines.extend(amap_lines)

    budget = itinerary.budget
    limit_text = (
        money(budget.limit, budget.currency) if budget.limit is not None else "未设置"
    )
    unconfirmed_count, unconfirmed_labels = budget_unconfirmed(budget)
    within_text = budget_status_text(budget, unconfirmed_count)
    budget_summary_lines = [
        f"- 币种: {budget.currency}",
        f"- 已知费用小计: {money(budget.total, budget.currency)}",
        f"- 待确认项目: {unconfirmed_count} 项",
        f"- 人均（已知费用）: {money(budget.per_person, budget.currency)}",
        f"- 预算上限: {limit_text}",
        f"- 预算判断: {within_text}",
        f"- 明细行数: {len(budget.lines)}",
    ]
    if unconfirmed_labels:
        budget_summary_lines.append(
            "- 待确认项目列表: " + "、".join(unconfirmed_labels)
        )
    lines.extend(
        [
            "## 预算汇总",
            "",
            *budget_summary_lines,
            "",
            "## 假设",
            "",
            *bullet_items(itinerary.assumptions),
            "",
            "## 风险",
            "",
            *bullet_items(itinerary.risks),
            "",
            "## 待确认项",
            "",
            *bullet_items(itinerary.pending_confirmations),
            "",
            "## 待预订清单",
            "",
        ]
    )
    booking_items = booking_relevant_items(itinerary)
    if not booking_items:
        lines.append("- 无待预订项")
    else:
        for day_number, day_date, item in booking_items:
            if is_free_item(item) and item.kind in BOOKABLE_KINDS:
                booking_text = FREE_ITEM_NOTE
            else:
                booking_text = booking_label(item.booking_status)
            guidance = "；".join(item_guidance_lines(itinerary, item))
            extra = f"; {guidance}" if guidance else ""
            lines.append(
                f"- 第 {day_number} 天（{day_date}）{item_kind_label(item.kind)} "
                f"{clean(item.title)} — {booking_text}{extra}; "
                f"跳转={markdown_link(item.action_url or '跳转', item.action_url)}"
            )
    associated_ids = associated_evidence_ids(itinerary)
    associated_evidence = [
        evidence_by_id[evidence_id]
        for evidence_id in associated_ids
        if evidence_id in evidence_by_id
    ]
    lines.extend(["", "## 证据与来源", ""])
    if associated_evidence:
        lines.extend(render_evidence_block(associated_evidence))
    else:
        lines.append("- 当前行程暂无关联证据。")
    lines.append(
        f"- 完整检索证据共 {len(evidence)} 条，已保存在 `evidence.json`。"
    )
    return "\n".join(lines).rstrip() + "\n"
