"""Build template-ready budget and booking checklist panel views."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from travel_agent.core.hashing import sha256_hex
from travel_agent.domain.enums import InformationStatus
from travel_agent.domain.models import Evidence, Itinerary, ItineraryItem
from travel_agent.rendering.common import (
    BOOKABLE_KINDS,
    booking_relevant_items,
    budget_line_cost_text,
    budget_status_text,
    budget_unconfirmed,
    build_item_insight,
    clean,
    info_label_for_line,
    is_free_item,
    item_cost_text,
    item_guidance_pairs,
    money,
    short_time_range,
)
from travel_agent.rendering.html.links import safe_link, source_link
from travel_agent.rendering.labels import (
    booking_label,
    budget_category_label,
    item_kind_label,
)


def _booking_item_token(trip_id: str, item_id: str) -> str:
    """Return a stable, non-revealing local-storage key for one checklist row."""

    return sha256_hex(f"{trip_id}:{item_id}")[:16]


def _budget_line_reference(
    line_item: ItineraryItem | None,
    *,
    cost_known: bool,
    evidence_by_id: Mapping[str, Evidence],
) -> str:
    """Derive one unconfirmed budget line's price/availability reference."""

    if cost_known or line_item is None:
        return ""
    insight = build_item_insight(line_item, evidence_by_id)
    return clean(insight.price_reference or insight.availability or insight.description)


def build_budget_context(
    itinerary: Itinerary,
    evidence: Sequence[Evidence] = (),
) -> dict[str, Any]:
    """Build a concise budget summary and per-line view models."""

    budget = itinerary.budget
    evidence_by_id = {item.evidence_id: item for item in evidence}
    items_by_id = {item.item_id: item for day in itinerary.days for item in day.items}
    limit_text = money(budget.limit, budget.currency) if budget.limit is not None else "未设置"
    unconfirmed_count, unconfirmed_labels = budget_unconfirmed(budget)
    within_text = budget_status_text(budget, unconfirmed_count)
    within_class = " is-over" if budget.within_budget is False else ""
    if budget.within_budget is None:
        verdict_pill_text = "未设置上限" if budget.limit is None else "预算待确认"
    elif budget.within_budget:
        verdict_pill_text = "在预算内"
    else:
        verdict_pill_text = "超出预算"

    lines: list[dict[str, Any]] = []
    for line in budget.lines:
        reference = _budget_line_reference(
            items_by_id.get(line.source_item_id or ""),
            cost_known=line.cost_known,
            evidence_by_id=evidence_by_id,
        )
        lines.append(
            {
                "category_label": clean(budget_category_label(line.category)),
                "label": clean(line.label),
                "quantity": line.quantity,
                "show_quantity": line.quantity > 1,
                "subtotal_text": clean(budget_line_cost_text(line, budget.currency, subtotal=True)),
                "reference_text": reference,
                "has_reference": bool(reference),
            }
        )

    if budget.estimated_total > 0:
        total_label = "参考费用（含估算）"
        per_person_label = "人均参考（含估算）"
        total_text = money(budget.reference_total, budget.currency)
        per_person_text = money(budget.reference_per_person, budget.currency)
    elif budget.total == 0 and unconfirmed_count > 0:
        total_label = "已知费用"
        per_person_label = "人均"
        total_text = "待确认"
        per_person_text = "待确认"
    else:
        total_label = "已知费用"
        per_person_label = "人均"
        total_text = money(budget.total, budget.currency)
        per_person_text = money(budget.per_person, budget.currency)

    return {
        "total_label": clean(total_label),
        "per_person_label": clean(per_person_label),
        "total_text": clean(total_text),
        "per_person_text": clean(per_person_text),
        "limit_text": clean(limit_text),
        "unconfirmed_count": unconfirmed_count,
        "unconfirmed_labels": [clean(label) for label in unconfirmed_labels],
        "has_unconfirmed_labels": bool(unconfirmed_labels),
        "within_text": clean(within_text),
        "within_class": within_class,
        "verdict_pill_text": clean(verdict_pill_text),
        "lines": lines,
        "has_lines": bool(budget.lines),
        "notes": [clean(note) for note in budget.notes],
        "has_notes": bool(budget.notes),
    }


def build_booking_context(
    itinerary: Itinerary,
    evidence: Sequence[Evidence] = (),
) -> list[dict[str, Any]]:
    """Build concise, local-only booking checklist rows."""

    evidence_by_id = {entry.evidence_id: entry for entry in evidence}
    rows: list[dict[str, Any]] = []
    for index, (day_number, day_date, item) in enumerate(booking_relevant_items(itinerary)):
        checkbox_id = f"booking-check-{index}"
        item_key = _booking_item_token(itinerary.trip_id, item.item_id)
        item_is_free = is_free_item(item) and item.kind in BOOKABLE_KINDS
        show_info = item.information_status is not InformationStatus.LIVE_VERIFIED
        insight = build_item_insight(item, evidence_by_id)
        reference = clean(insight.price_reference or insight.availability)
        guidance: list[dict[str, str]] = []
        for guidance_label, guidance_value in item_guidance_pairs(itinerary, item):
            if guidance_label == "预订说明":
                continue
            guidance.append(
                {
                    "label": clean(guidance_label),
                    "value": clean(guidance_value),
                }
            )
        duplicate_url = bool(
            item.source_url
            and item.action_url
            and item.source_url.strip() == item.action_url.strip()
        )
        rows.append(
            {
                "checkbox_id": checkbox_id,
                "item_key": item_key,
                "item_class": (
                    "booking-item is-free" if item_is_free else "booking-item is-bookable"
                ),
                "day_number": day_number,
                "day_date": clean(day_date),
                "kind_label": clean(item_kind_label(item.kind)),
                "time_text": clean(short_time_range(item)),
                "title": clean(item.title),
                "is_free": item_is_free,
                "status_text": (
                    "免费项目（无需购票；如需场馆预约请以官方要求为准）"
                    if item_is_free
                    else clean(booking_label(item.booking_status))
                ),
                "show_info": show_info,
                "info_label": clean(info_label_for_line(item.information_status)),
                "cost_text": clean(item_cost_text(item)),
                "reference_text": reference,
                "has_reference": bool(reference),
                "guidance": guidance,
                "source_link": (
                    source_link(item.provider, item.source_url)
                    if item.source_url and not duplicate_url
                    else None
                ),
                "action_link": (
                    safe_link(
                        "查看预订",
                        item.action_url,
                        css_class="btn btn-sm btn-primary",
                        amap_name=item.title,
                    )
                    if item.action_url
                    else None
                ),
                "map_link": (
                    safe_link(
                        "高德地图",
                        item.map_url,
                        css_class="btn btn-sm btn-ghost",
                        amap_name=item.title,
                    )
                    if item.map_url
                    else None
                ),
            }
        )
    return rows
