"""Build template-ready item, day, weather, transit and reminder views."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from markupsafe import Markup

from travel_agent.core.links import is_amap_deeplink
from travel_agent.core.time import date_with_weekday
from travel_agent.domain.enums import InformationStatus, ItineraryItemType
from travel_agent.domain.models import Evidence, Itinerary, ItineraryDay, ItineraryItem
from travel_agent.rendering.common import (
    GuideEntry,
    build_item_insight,
    clean,
    distance_text,
    duration_text,
    format_weather_summary,
    hotel_stay_text,
    info_label_for_line,
    item_cost_text,
    short_time_range,
    unique_clean,
)
from travel_agent.rendering.html.links import safe_link, source_link
from travel_agent.rendering.labels import (
    day_heading_text,
    display_day_title,
    item_kind_label,
    mode_label,
)
from travel_agent.services.transport import ReturnBufferInfo
from travel_agent.services.weather import is_rainy_weather

_KIND_CLASSES: dict[ItineraryItemType, str] = {
    ItineraryItemType.TRANSPORT: "rail",
    ItineraryItemType.ATTRACTION: "sight",
    ItineraryItemType.HOTEL: "stay",
    ItineraryItemType.TICKET: "ticket",
    ItineraryItemType.MEAL: "food",
    ItineraryItemType.FREE_TIME: "free",
    ItineraryItemType.OTHER: "other",
}

_INFO_BADGE_CLASSES: dict[InformationStatus, str] = {
    InformationStatus.LIVE_VERIFIED: "is-live",
    InformationStatus.CACHED_FRESH: "is-live",
    InformationStatus.STALE: "is-warn",
    InformationStatus.CONFLICTING: "is-danger",
    InformationStatus.UNAVAILABLE: "is-danger",
}


def build_item_context(
    itinerary: Itinerary,
    item: ItineraryItem,
    *,
    evidence_by_id: Mapping[str, Evidence] | None = None,
    guides: Sequence[GuideEntry] = (),
) -> dict[str, Any]:
    """Build rich template-ready fields for one itinerary item card."""

    insight = build_item_insight(
        item,
        evidence_by_id or {},
        guides=guides,
    )
    info_label = info_label_for_line(item.information_status)
    show_info_badge = item.information_status is not InformationStatus.LIVE_VERIFIED
    cost_text = clean(item_cost_text(item))
    place_text = (
        clean(item.location)
        if item.location
        else clean(item.city)
        if item.city
        else ""
    )
    stay_text = (
        clean(hotel_stay_text(itinerary))
        if item.kind is ItineraryItemType.HOTEL
        else ""
    )
    notes = unique_clean(item.notes, limit=240)

    action_links: list[Markup] = []
    duplicate_url = bool(
        item.source_url
        and item.action_url
        and item.source_url.strip() == item.action_url.strip()
    )
    if item.source_url and not duplicate_url:
        action_links.append(source_link(item.provider, item.source_url))
    if item.action_url:
        action_label = "高德地图" if is_amap_deeplink(item.action_url) else "查看预订"
        action_links.append(
            safe_link(
                action_label,
                item.action_url,
                css_class="btn btn-sm btn-primary",
                amap_name=item.title,
            )
        )
    if item.map_url:
        action_links.append(
            safe_link(
                "高德地图",
                item.map_url,
                css_class="btn btn-sm btn-ghost",
                amap_name=item.title,
            )
        )

    guide_link: Markup | None = None
    if insight.guide_url:
        guide_link = safe_link(
            "查看攻略原文",
            insight.guide_url,
            css_class="btn btn-sm btn-ghost",
        )

    return {
        "start_iso": item.start_at.isoformat(),
        "short_time": clean(short_time_range(item)),
        "kind_label": clean(item_kind_label(item.kind)),
        "kind_class": _KIND_CLASSES.get(item.kind, "other"),
        "title": clean(item.title),
        "has_place": bool(place_text),
        "place_text": clean(place_text),
        "has_description": bool(insight.description),
        "description": clean(insight.description),
        "has_opening_hours": bool(insight.opening_hours),
        "opening_hours": clean(insight.opening_hours),
        "has_stay": bool(stay_text),
        "stay_text": clean(stay_text),
        "cost_text": cost_text,
        "has_price_reference": bool(insight.price_reference),
        "price_reference": clean(insight.price_reference),
        "has_availability": bool(insight.availability),
        "availability": clean(insight.availability),
        "show_info_badge": show_info_badge,
        "info_badge_class": _INFO_BADGE_CLASSES.get(item.information_status, ""),
        "info_label": clean(info_label),
        "has_guide_mention": bool(insight.guide_excerpt),
        "guide_excerpt": clean(insight.guide_excerpt),
        "guide_title": clean(insight.guide_title),
        "has_guide_link": guide_link is not None,
        "guide_link": guide_link,
        "has_notes": bool(notes),
        "notes": notes,
        "has_links": bool(action_links),
        "action_links": action_links,
    }


def _build_weather_backups_context(day: ItineraryDay) -> list[dict[str, Any]]:
    """Build concise inline weather backup entries for one day."""

    backups: list[dict[str, Any]] = []
    for backup in day.weather_backups:
        missing = backup.is_fallback_missing or not backup.backup_name.strip()
        has_address = not missing and bool(backup.address)
        reason = clean(backup.reason)
        has_source = not missing and bool(backup.source_url)
        backups.append(
            {
                "missing": missing,
                "css_class": (
                    "weather-backup-item is-missing"
                    if missing
                    else "weather-backup-item"
                ),
                "backup_name": (
                    "暂无合适室内备选" if missing else clean(backup.backup_name)
                ),
                "has_address": has_address,
                "address": clean(backup.address) if has_address else "",
                "has_reason": bool(reason),
                "reason": reason,
                "has_source": has_source,
                "source_link": (
                    safe_link(
                        "查看来源",
                        backup.source_url,
                        css_class="btn btn-sm btn-ghost",
                    )
                    if has_source
                    else None
                ),
            }
        )
    return backups


def _build_transit_context(day: ItineraryDay) -> dict[str, Any]:
    """Build compact transit-leg entries for one day."""

    legs: list[dict[str, Any]] = []
    for leg in day.transit_legs:
        legs.append(
            {
                "from_name": clean(leg.from_name),
                "to_name": clean(leg.to_name),
                "mode_label": clean(mode_label(leg.mode)),
                "has_distance": leg.distance_meters is not None,
                "distance_text": clean(distance_text(leg.distance_meters)),
                "has_duration": leg.duration_minutes is not None,
                "duration_text": clean(duration_text(leg.duration_minutes)),
                "taxi_link": (
                    safe_link(
                        "高德路线",
                        leg.taxi_url,
                        css_class="btn btn-sm btn-ghost",
                    )
                    if leg.taxi_url
                    else None
                ),
            }
        )
    return {"legs": legs, "has_legs": bool(legs)}


def _buffer_message_text(message: str, *, tight: bool) -> str:
    """Avoid repeating the buffer label prefix inside the reminder text."""

    cleaned = clean(message)
    if tight:
        return cleaned
    for prefix in ("返程缓冲：", "返程缓冲:"):
        if cleaned.startswith(prefix):
            return cleaned[len(prefix) :].lstrip()
    return cleaned


def _return_buffer_context(
    *,
    day: ItineraryDay,
    is_last_day: bool,
    buffer_info: ReturnBufferInfo | None,
) -> dict[str, Any]:
    """Prepare the optional return-buffer reminder for one day."""

    show = (
        is_last_day
        and buffer_info is not None
        and (bool(day.transit_legs) or buffer_info.is_tight)
    )
    if not show or buffer_info is None:
        return {
            "show_return_buffer": False,
            "buffer_css_class": "",
            "buffer_role": "",
            "buffer_label": "",
            "buffer_message": "",
        }
    tight = buffer_info.is_tight
    return {
        "show_return_buffer": True,
        "buffer_css_class": " is-tight" if tight else "",
        "buffer_role": "alert" if tight else "note",
        "buffer_label": "返程缓冲提醒" if tight else "返程缓冲",
        "buffer_message": _buffer_message_text(buffer_info.message, tight=tight),
    }


def _fallback_weather_detail(weather_text: str) -> dict[str, Any]:
    """Build a minimal weather card when only a backup description exists."""

    raw_summary = clean(weather_text)
    rainy = is_rainy_weather(raw_summary)
    snowy = "雪" in raw_summary
    summary = format_weather_summary(raw_summary)
    if snowy:
        icon = "❄"
        css_class = "is-snow"
    elif rainy:
        icon = "☂"
        css_class = "is-rain"
    elif any(token in summary for token in ("云", "阴", "雾", "霾")):
        icon = "⛅"
        css_class = "is-cloudy"
    elif "晴" in summary:
        icon = "☀"
        css_class = "is-sunny"
    else:
        icon = "◌"
        css_class = "is-cloudy"
    return {
        "summary": summary,
        "high": "",
        "low": "",
        "temp_text": "",
        "wind_text": "",
        "icon": icon,
        "css_class": css_class,
        "rainy": rainy,
        "snowy": snowy,
    }


def build_days_context(
    itinerary: Itinerary,
    buffer_info: ReturnBufferInfo | None,
    weather_details: Mapping[date, dict[str, Any]] | None = None,
    *,
    evidence_by_id: Mapping[str, Evidence] | None = None,
    guides: Sequence[GuideEntry] = (),
) -> list[dict[str, Any]]:
    """Build template-ready day tabs, panels, transit and backup sections."""

    last_day = (
        max(itinerary.days, key=lambda value: (value.day, value.date))
        if itinerary.days
        else None
    )
    weather_map = weather_details or {}
    days: list[dict[str, Any]] = []
    for index, day in enumerate(itinerary.days):
        is_last_day = (
            last_day is not None
            and day.day == last_day.day
            and day.date == last_day.date
        )
        backups = _build_weather_backups_context(day)
        transit = _build_transit_context(day)
        buffer_context = _return_buffer_context(
            day=day,
            is_last_day=is_last_day,
            buffer_info=buffer_info,
        )
        weather = weather_map.get(day.date)
        if weather is None:
            backup_weather = next(
                (
                    clean(backup.weather)
                    for backup in day.weather_backups
                    if backup.weather.strip()
                ),
                "",
            )
            if backup_weather:
                weather = _fallback_weather_detail(backup_weather)
        weather_payload = dict(weather) if weather is not None else {}
        notes = unique_clean(day.notes)
        day_context: dict[str, Any] = {
            "index": index,
            "day": day.day,
            "active_class": " is-active" if index == 0 else "",
            "date_weekday": clean(date_with_weekday(day.date)),
            "display_title": clean(display_day_title(day)),
            "heading_text": clean(day_heading_text(day)),
            "has_weather": weather is not None,
            "weather": weather_payload,
            "notes": notes,
            "has_notes": bool(notes),
            "has_items": bool(day.items),
            "item_cards": [
                build_item_context(
                    itinerary,
                    item,
                    evidence_by_id=evidence_by_id,
                    guides=guides,
                )
                for item in day.items
            ],
            "weather_backups": backups,
            "has_weather_backups": bool(backups),
            "transit_legs": transit["legs"],
            "has_transit_legs": transit["has_legs"],
        }
        day_context.update(buffer_context)
        days.append(day_context)
    return days
