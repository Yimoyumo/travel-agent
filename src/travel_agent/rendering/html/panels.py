"""Build template-ready budget, booking, Amap and insight panel views."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from markupsafe import Markup

from travel_agent.core.hashing import sha256_hex
from travel_agent.core.links import is_amap_deeplink
from travel_agent.domain.models import Evidence, Itinerary
from travel_agent.rendering.common import (
    BOOKABLE_KINDS,
    amap_evidence_groups,
    amap_fact_pairs,
    booking_relevant_items,
    budget_line_cost_text,
    budget_status_text,
    budget_unconfirmed,
    clean,
    info_label_for_line,
    is_free_item,
    item_cost_text,
    item_guidance_pairs,
    limit_amap_group_items,
    money,
    quantized_percentage,
    weather_notice,
)
from travel_agent.rendering.html.links import safe_link, source_link
from travel_agent.rendering.labels import (
    BOOKING_LABELS,
    FREE_ITEM_NOTE,
    INFORMATION_LABELS,
    budget_category_label,
    item_kind_label,
    provider_label,
)


def _booking_item_token(trip_id: str, item_id: str) -> str:
    """Return a stable, non-revealing local-storage key for one checklist row."""

    return sha256_hex(f"{trip_id}:{item_id}")[:16]


def build_budget_context(itinerary: Itinerary) -> dict[str, Any]:
    """Build budget summary, meter and per-line view models."""

    budget = itinerary.budget
    limit_text = (
        money(budget.limit, budget.currency) if budget.limit is not None else "未设置"
    )
    unconfirmed_count, unconfirmed_labels = budget_unconfirmed(budget)
    within_text = budget_status_text(budget, unconfirmed_count)
    within_class = " is-over" if budget.within_budget is False else ""
    if budget.within_budget is None:
        verdict_pill_text = "未设置上限" if budget.limit is None else "预算待确认"
    elif budget.within_budget:
        verdict_pill_text = "在预算内"
    else:
        verdict_pill_text = "超出预算"

    total_dec = Decimal(str(budget.total))
    meter: dict[str, Any] | None = None
    if budget.limit is not None and budget.limit > 0:
        limit_dec = Decimal(str(budget.limit))
        usage_pct = quantized_percentage(total_dec, limit_dec)
        bar_pct = min(usage_pct, Decimal("100.00"))
        meter_class = " is-over" if usage_pct > 100 else ""
        if unconfirmed_count > 0:
            meter_class += " has-pending"
        meter = {
            "css_class": meter_class,
            "bar_pct": f"{bar_pct:.2f}",
            "usage_pct": f"{usage_pct:.2f}",
            "show_caveat": unconfirmed_count > 0,
        }

    lines: list[dict[str, Any]] = []
    for line in budget.lines:
        subtotal = Decimal(str(line.amount)) * Decimal(line.quantity)
        line_pct = quantized_percentage(subtotal, total_dec)
        bar_width = min(line_pct, Decimal("100.00"))
        lines.append(
            {
                "category_label": clean(budget_category_label(line.category)),
                "label": clean(line.label),
                "quantity": line.quantity,
                "unit_text": clean(budget_line_cost_text(line, budget.currency)),
                "subtotal_text": clean(
                    budget_line_cost_text(line, budget.currency, subtotal=True)
                ),
                "status_label": clean(info_label_for_line(line.information_status)),
                "pct_text": f"{line_pct:.2f}",
                "bar_width_text": f"{bar_width:.2f}",
            }
        )

    return {
        "currency": clean(budget.currency),
        "total_text": clean(money(budget.total, budget.currency)),
        "per_person_text": clean(money(budget.per_person, budget.currency)),
        "limit_text": clean(limit_text),
        "unconfirmed_count": unconfirmed_count,
        "unconfirmed_labels": [clean(label) for label in unconfirmed_labels],
        "has_unconfirmed_labels": bool(unconfirmed_labels),
        "within_text": clean(within_text),
        "within_class": within_class,
        "verdict_pill_text": clean(verdict_pill_text),
        "meter": meter,
        "lines": lines,
        "has_lines": bool(budget.lines),
        "notes": [clean(note) for note in budget.notes],
        "has_notes": bool(budget.notes),
    }


def build_booking_context(itinerary: Itinerary) -> list[dict[str, Any]]:
    """Build hashed, local-only booking checklist rows."""

    rows: list[dict[str, Any]] = []
    for index, (day_number, day_date, item) in enumerate(
        booking_relevant_items(itinerary)
    ):
        checkbox_id = f"booking-check-{index}"
        item_key = _booking_item_token(itinerary.trip_id, item.item_id)
        item_is_free = is_free_item(item) and item.kind in BOOKABLE_KINDS
        booking_label_text = BOOKING_LABELS.get(
            item.booking_status, item.booking_status.value
        )
        info_label = INFORMATION_LABELS.get(
            item.information_status, item.information_status.value
        )
        if item_is_free:
            status_text = clean(f"预订说明：{FREE_ITEM_NOTE}")
        else:
            status_text = clean(f"预订状态：{booking_label_text}")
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
        rows.append(
            {
                "checkbox_id": checkbox_id,
                "item_key": item_key,
                "item_class": (
                    "booking-item is-free"
                    if item_is_free
                    else "booking-item is-bookable"
                ),
                "day_number": day_number,
                "day_date": clean(day_date),
                "kind_label": clean(item_kind_label(item.kind)),
                "title": clean(item.title),
                "status_text": status_text,
                "info_label": clean(info_label),
                "cost_text": clean(item_cost_text(item)),
                "guidance": guidance,
                "source_link": (
                    source_link(item.provider, item.source_url)
                    if item.source_url
                    else None
                ),
                "action_link": (
                    safe_link(
                        "查看预订",
                        item.action_url,
                        css_class="btn btn-sm btn-primary",
                    )
                    if item.action_url
                    else None
                ),
                "map_link": (
                    safe_link(
                        "高德导航",
                        item.map_url,
                        css_class="btn btn-sm btn-ghost",
                    )
                    if item.map_url
                    else None
                ),
            }
        )
    return rows


def build_amap_context(
    itinerary: Itinerary,
    evidence: Sequence[Evidence],
) -> list[dict[str, Any]]:
    """Build grouped Amap evidence cards with limited nearby items."""

    notice = weather_notice(itinerary, evidence)
    notice_text = clean(notice) if notice is not None else None
    groups_context: list[dict[str, Any]] = []
    for group_title, group_items in amap_evidence_groups(evidence):
        visible_items, hidden_nearby = limit_amap_group_items(group_items)
        cards: list[dict[str, Any]] = []
        for evidence_item in visible_items:
            facts: list[dict[str, str]] = []
            for fact_label, fact_value in amap_fact_pairs(evidence_item.data):
                if fact_label == "地点 ID":
                    continue
                facts.append(
                    {
                        "label": clean(fact_label),
                        "value": clean(fact_value),
                    }
                )
            links: list[Markup] = []
            if evidence_item.source_url:
                links.append(
                    source_link(evidence_item.provider, evidence_item.source_url)
                )
            if evidence_item.action_url:
                action_label = (
                    "唤起高德"
                    if is_amap_deeplink(evidence_item.action_url)
                    else "查看预订"
                )
                links.append(
                    safe_link(
                        action_label,
                        evidence_item.action_url,
                        css_class="btn btn-sm btn-primary",
                    )
                )
            if evidence_item.title:
                card_title = clean(evidence_item.title)
            else:
                card_title = clean(
                    next(
                        (
                            value
                            for label, value in amap_fact_pairs(evidence_item.data)
                            if label in {"名称", "地址", "格式化地址", "摘要"}
                        ),
                        group_title,
                    )
                )
            cards.append(
                {
                    "title": card_title,
                    "provider_label": clean(
                        provider_label(evidence_item.provider)
                    ),
                    "facts": facts,
                    "has_facts": bool(facts),
                    "links": links,
                    "has_links": bool(links),
                }
            )
        groups_context.append(
            {
                "title": clean(group_title),
                "weather_warning": (
                    notice_text if group_title == "天气" and notice_text else None
                ),
                "show_disclaimer_hint": group_title == "高德唤端链接",
                "cards": cards,
                "hidden_nearby": hidden_nearby,
            }
        )
    return groups_context


def build_insight_cards(itinerary: Itinerary) -> list[dict[str, Any]]:
    """Build the three assumption/risk/pending insight cards."""

    cards: tuple[tuple[str, str, str, Sequence[str]], ...] = (
        ("假设", "assumptions-heading", "is-neutral", itinerary.assumptions),
        ("风险", "risks-heading", "is-warning", itinerary.risks),
        ("待确认项", "pending-heading", "is-info", itinerary.pending_confirmations),
    )
    return [
        {
            "heading": heading,
            "heading_id": heading_id,
            "css_class": css_class,
            "has_values": bool(values),
            "value_items": [clean(value) for value in values],
        }
        for heading, heading_id, css_class, values in cards
    ]
