"""Build the complete template context for the interactive itinerary HTML."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from travel_agent.core.hashing import sha256_hex
from travel_agent.core.links import amap_web_url, is_amap_deeplink
from travel_agent.domain.models import Evidence, Itinerary
from travel_agent.rendering.common import (
    actionable_reminders,
    clean,
    unique_clean,
    weather_display_by_day,
    weather_notice,
)
from travel_agent.rendering.html.days import build_days_context
from travel_agent.rendering.html.links import safe_link
from travel_agent.rendering.html.panels import (
    build_booking_context,
    build_budget_context,
)
from travel_agent.services.transport import analyze_return_buffer


def _booking_scope_token(trip_id: str) -> str:
    """Return a stable, non-revealing local-storage scope token for a trip."""

    return sha256_hex(trip_id)[:12]


def _personal_map_link(itinerary: Itinerary) -> Any:
    """Render a personal-map button only when a browser-usable URL exists."""

    raw = itinerary.personal_map_url
    if raw is None or not raw.strip():
        return None
    stripped = raw.strip()
    if is_amap_deeplink(stripped):
        converted = amap_web_url(stripped)
        if converted is None:
            return None
        stripped = converted
    if not stripped.casefold().startswith("https://"):
        return None
    return safe_link("高德专属地图", stripped, css_class="btn btn-light")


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
    weather_by_day = weather_display_by_day(evidence)
    reminders = actionable_reminders(itinerary)
    assumptions = unique_clean(itinerary.assumptions)
    has_tips = bool(reminders or assumptions)

    topbar_links: list[tuple[str, str]] = [
        ("行程", "#days"),
        ("预算", "#budget"),
        ("预订", "#booking"),
    ]
    if has_tips:
        topbar_links.append(("提醒", "#insights"))

    return {
        "title": title,
        "date_range": date_range,
        "origin": clean(itinerary.origin or "未提供"),
        "destinations": destinations,
        "personal_map_link": _personal_map_link(itinerary),
        "topbar_links": topbar_links,
        "weather_notice": notice_text,
        "budget": build_budget_context(itinerary),
        "day_count": len(itinerary.days),
        "days": build_days_context(itinerary, buffer_info, weather_by_day),
        "has_days": bool(itinerary.days),
        "booking_rows": build_booking_context(itinerary),
        "scope_token": _booking_scope_token(itinerary.trip_id),
        "reminders": reminders,
        "has_reminders": bool(reminders),
        "assumptions": assumptions,
        "has_assumptions": bool(assumptions),
        "has_tips": has_tips,
        "revision": str(itinerary.revision),
        "generated_at": clean(itinerary.generated_at.isoformat()),
    }
