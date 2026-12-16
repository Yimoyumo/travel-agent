"""Build the complete template context for the interactive itinerary HTML."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from travel_agent.core.hashing import sha256_hex
from travel_agent.domain.models import Evidence, Itinerary
from travel_agent.rendering.common import (
    AMAP_DISCLAIMER,
    clean,
    weather_notice,
)
from travel_agent.rendering.html.days import build_days_context
from travel_agent.rendering.html.links import safe_link
from travel_agent.rendering.html.panels import (
    build_amap_context,
    build_booking_context,
    build_budget_context,
    build_insight_cards,
)
from travel_agent.services.transport import analyze_return_buffer


def _booking_scope_token(trip_id: str) -> str:
    """Return a stable, non-revealing local-storage scope token for a trip."""

    return sha256_hex(trip_id)[:12]


def build_itinerary_context(
    itinerary: Itinerary,
    evidence: Sequence[Evidence],
) -> dict[str, Any]:
    """Build the complete Jinja context for the interactive itinerary HTML."""

    title = clean(itinerary.title) if itinerary.title else "旅行行程"
    date_range = (
        f"{itinerary.date_range.start_date.isoformat()} ~ "
        f"{itinerary.date_range.end_date.isoformat()}"
        if itinerary.date_range is not None
        else "未提供"
    )
    destinations = "、".join(clean(dest) for dest in itinerary.destinations) or "未提供"
    buffer_info = analyze_return_buffer(itinerary)
    notice = weather_notice(itinerary, evidence)
    notice_text = clean(notice) if notice is not None else None
    amap_groups = build_amap_context(itinerary, evidence)

    topbar_links: list[tuple[str, str]] = [
        ("行程", "#days"),
        ("预算", "#budget"),
        ("待预订", "#booking"),
        ("提示", "#insights"),
    ]
    if amap_groups:
        topbar_links.append(("高德", "#amap"))

    risk_summary: str | None = None
    if itinerary.risks:
        first_risk = clean(itinerary.risks[0])
        extra = len(itinerary.risks) - 1
        risk_summary = first_risk
        if extra > 0:
            risk_summary += f" 等共 {len(itinerary.risks)} 项"
    pending_summary: str | None = None
    if itinerary.pending_confirmations:
        first_pending = clean(itinerary.pending_confirmations[0])
        extra_pending = len(itinerary.pending_confirmations) - 1
        pending_summary = first_pending
        if extra_pending > 0:
            pending_summary += f" 等共 {len(itinerary.pending_confirmations)} 项"

    buffer_is_tight = buffer_info is not None and buffer_info.is_tight
    buffer_message = clean(buffer_info.message) if buffer_info is not None else ""

    return {
        "title": title,
        "date_range": date_range,
        "origin": clean(itinerary.origin or "未提供"),
        "destinations": destinations,
        "has_change_reason": bool(itinerary.change_reason),
        "change_reason": (
            clean(itinerary.change_reason) if itinerary.change_reason else ""
        ),
        "personal_map_link": (
            safe_link(
                "高德专属地图",
                itinerary.personal_map_url,
                css_class="btn btn-light",
            )
            if itinerary.personal_map_url
            else None
        ),
        "topbar_links": topbar_links,
        "weather_notice": notice_text,
        "buffer_is_tight": buffer_is_tight,
        "buffer_message": buffer_message,
        "risk_summary": risk_summary,
        "pending_summary": pending_summary,
        "budget": build_budget_context(itinerary),
        "day_count": len(itinerary.days),
        "days": build_days_context(itinerary, buffer_info),
        "has_days": bool(itinerary.days),
        "booking_rows": build_booking_context(itinerary),
        "scope_token": _booking_scope_token(itinerary.trip_id),
        "insight_cards": build_insight_cards(itinerary),
        "amap_groups": amap_groups,
        "has_amap": bool(amap_groups),
        "amap_disclaimer": clean(AMAP_DISCLAIMER),
        "revision": str(itinerary.revision),
        "generated_at": clean(itinerary.generated_at.isoformat()),
    }
