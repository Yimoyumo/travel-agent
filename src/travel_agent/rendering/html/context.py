"""Build the complete template context for the interactive itinerary HTML."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from travel_agent.core.hashing import sha256_hex
from travel_agent.core.links import amap_web_url, is_amap_deeplink
from travel_agent.core.time import date_with_weekday
from travel_agent.domain.models import Evidence, Itinerary
from travel_agent.rendering.common import (
    actionable_reminders,
    build_guide_entries,
    clean,
    unique_clean,
    weather_details_by_day,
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
    evidence_by_id = {item.evidence_id: item for item in evidence}
    all_guide_entries = build_guide_entries(evidence, limit=None)
    guide_entries = all_guide_entries[:3]
    guide_cards = [
        {
            "title": clean(guide.title),
            "excerpt": clean(guide.excerpt),
            "link": safe_link(
                "查看原文",
                guide.url,
                css_class="btn btn-sm btn-ghost",
            ),
        }
        for guide in guide_entries
    ]
    weather_details = weather_details_by_day(evidence)
    weather_days: list[dict[str, Any]] = []
    for day in itinerary.days:
        detail = weather_details.get(day.date)
        if detail is None:
            continue
        backup_name = next(
            (
                clean(backup.backup_name)
                for backup in day.weather_backups
                if not backup.is_fallback_missing and backup.backup_name.strip()
            ),
            "",
        )
        weather_days.append(
            {
                "day": day.day,
                "short_date": f"{day.date.month}月{day.date.day}日",
                "weekday": clean(date_with_weekday(day.date).split("（", 1)[-1].rstrip("）")),
                "summary": clean(detail.get("summary", "")),
                "temp_text": clean(detail.get("temp_text", "")),
                "wind_text": clean(detail.get("wind_text", "")),
                "icon": clean(detail.get("icon", "")),
                "css_class": clean(detail.get("css_class", "")),
                "rainy": bool(detail.get("rainy")),
                "backup_name": backup_name,
            }
        )
    reminders = actionable_reminders(itinerary)
    assumptions = unique_clean(itinerary.assumptions)
    has_tips = bool(reminders or assumptions)

    topbar_links: list[tuple[str, str]] = [("行程", "#days")]
    if guide_cards:
        topbar_links.append(("攻略", "#guides"))
    topbar_links.extend([("预算", "#budget"), ("预订", "#booking")])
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
        "weather_days": weather_days,
        "has_weather_days": bool(weather_days),
        "budget": build_budget_context(itinerary, evidence),
        "day_count": len(itinerary.days),
        "days": build_days_context(
            itinerary,
            buffer_info,
            weather_details,
            evidence_by_id=evidence_by_id,
            guides=all_guide_entries,
        ),
        "has_days": bool(itinerary.days),
        "guides": guide_cards,
        "has_guides": bool(guide_cards),
        "booking_rows": build_booking_context(itinerary, evidence),
        "scope_token": _booking_scope_token(itinerary.trip_id),
        "reminders": reminders,
        "has_reminders": bool(reminders),
        "assumptions": assumptions,
        "has_assumptions": bool(assumptions),
        "has_tips": has_tips,
        "revision": str(itinerary.revision),
        "generated_at": clean(itinerary.generated_at.isoformat()),
    }
