"""Build template-ready item, day, weather, transit and reminder views."""

from __future__ import annotations

from typing import Any

from markupsafe import Markup

from travel_agent.core.time import date_with_weekday
from travel_agent.domain.enums import (
    BookingStatus,
    InformationStatus,
)
from travel_agent.domain.models import Itinerary, ItineraryDay, ItineraryItem
from travel_agent.rendering.common import (
    BOOKABLE_KINDS,
    clean,
    distance_text,
    duration_text,
    info_label_for_line,
    is_free_item,
    item_cost_text,
    item_guidance_pairs,
    time_range,
)
from travel_agent.rendering.html.links import (
    notes_html,
    safe_link,
    source_link,
)
from travel_agent.rendering.labels import (
    FREE_ITEM_NOTE,
    booking_label,
    day_heading_text,
    display_day_title,
    item_kind_label,
    leg_status_label,
    mode_label,
)
from travel_agent.services.transport import ReturnBufferInfo

_INFO_BADGE_CLASSES: dict[InformationStatus, str] = {
    InformationStatus.LIVE_VERIFIED: "is-live",
    InformationStatus.CACHED_FRESH: "is-live",
    InformationStatus.STALE: "is-warn",
    InformationStatus.CONFLICTING: "is-danger",
    InformationStatus.UNAVAILABLE: "is-danger",
}


def _item_badge_context(item: ItineraryItem) -> dict[str, Any]:
    """Prepare information and booking badge labels/classes for one item."""

    free_bookable = is_free_item(item) and item.kind in BOOKABLE_KINDS
    status = item.booking_status
    badge_class = (
        "is-warn" if status is BookingStatus.REQUIRES_EXTERNAL_BOOKING else ""
    )
    if status is BookingStatus.UNAVAILABLE:
        badge_class = "is-danger"
    return {
        "info_badge_class": _INFO_BADGE_CLASSES.get(item.information_status, ""),
        "is_free_badge": free_bookable,
        "booking_badge_class": badge_class,
        "booking_label": booking_label(status),
    }


def build_item_context(
    itinerary: Itinerary,
    item: ItineraryItem,
) -> dict[str, Any]:
    """Build all template-ready fields for one itinerary item card."""

    info_label = info_label_for_line(item.information_status)
    cost_text = clean(item_cost_text(item))
    location_parts: list[str] = []
    if item.city:
        location_parts.append(clean(item.city))
    if item.location:
        location_parts.append(clean(item.location))
    place_text = clean(" · ".join(location_parts)) if location_parts else ""

    details: list[dict[str, Any]] = [
        {"label": "时间", "value": clean(time_range(item))},
        {"label": "类型", "value": clean(item_kind_label(item.kind))},
        {"label": "城市", "value": clean(item.city) if item.city else "未提供"},
        {"label": "地点", "value": clean(item.location) if item.location else "未提供"},
        {"label": "信息状态", "value": clean(info_label)},
    ]
    if is_free_item(item) and item.kind in BOOKABLE_KINDS:
        details.append({"label": "预订说明", "value": clean(FREE_ITEM_NOTE)})
    else:
        details.append(
            {"label": "预订状态", "value": clean(booking_label(item.booking_status))}
        )
    details.append({"label": "费用", "value": cost_text})
    for guidance_label, guidance_value in item_guidance_pairs(itinerary, item):
        if guidance_label == "预订说明":
            continue
        details.append(
            {"label": clean(guidance_label), "value": clean(guidance_value)}
        )
    details.append({"label": "备注", "value": notes_html(item.notes)})

    action_links: list[Markup] = []
    if item.source_url:
        action_links.append(source_link(item.provider, item.source_url))
    if item.action_url:
        action_links.append(
            safe_link("查看预订", item.action_url, css_class="btn btn-sm btn-primary")
        )
    if item.map_url:
        action_links.append(
            safe_link("高德导航", item.map_url, css_class="btn btn-sm btn-ghost")
        )

    start_label = item.start_at.strftime("%H:%M")
    end_label = item.end_at.strftime("%H:%M") if item.end_at is not None else None
    short_time = f"{start_label}–{end_label}" if end_label is not None else start_label

    context: dict[str, Any] = {
        "start_iso": item.start_at.isoformat(),
        "short_time": clean(short_time),
        "kind_label": clean(item_kind_label(item.kind)),
        "title": clean(item.title),
        "has_place": bool(location_parts),
        "place_text": place_text,
        "info_label": clean(info_label),
        "is_free_badge": False,
        "booking_badge_class": "",
        "booking_label": "",
        "cost_text": cost_text,
        "details": details,
        "action_links": action_links,
    }
    context.update(_item_badge_context(item))
    return context


def _build_weather_backups_context(day: ItineraryDay) -> list[dict[str, Any]]:
    """Build template-ready weather backup cards for one day."""

    backups: list[dict[str, Any]] = []
    for backup in day.weather_backups:
        missing = backup.is_fallback_missing or not backup.backup_name.strip()
        weather_text = clean(backup.weather) if backup.weather.strip() else ""
        has_address = not missing and bool(backup.address)
        has_reason = bool(backup.reason)
        has_source = not missing and bool(backup.source_url)
        backups.append(
            {
                "missing": missing,
                "css_class": (
                    "weather-backup-item is-missing"
                    if missing
                    else "weather-backup-item"
                ),
                "backup_name": clean(backup.backup_name),
                "date_text": clean(date_with_weekday(backup.date)),
                "weather_text": weather_text,
                "has_address": has_address,
                "address": clean(backup.address) if has_address else "",
                "has_reason": has_reason,
                "reason": clean(backup.reason) if has_reason else "",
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
    """Build transit-leg cards for one day."""

    legs: list[dict[str, Any]] = []
    for leg in day.transit_legs:
        mode_text = clean(mode_label(leg.mode))
        legs.append(
            {
                "from_name": clean(leg.from_name),
                "to_name": clean(leg.to_name),
                "mode_label": mode_text,
                "distance_text": clean(distance_text(leg.distance_meters)),
                "duration_text": clean(duration_text(leg.duration_minutes)),
                "status_label": clean(leg_status_label(leg.status)),
                "taxi_link": (
                    safe_link(
                        "高德打车",
                        leg.taxi_url,
                        css_class="btn btn-sm btn-ghost",
                    )
                    if leg.taxi_url
                    else None
                ),
            }
        )
    return {"legs": legs, "has_legs": bool(legs)}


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
        "buffer_message": clean(buffer_info.message),
    }


def build_days_context(
    itinerary: Itinerary,
    buffer_info: ReturnBufferInfo | None,
) -> list[dict[str, Any]]:
    """Build template-ready day tabs, panels, transit and backup sections."""

    last_day = (
        max(itinerary.days, key=lambda value: (value.day, value.date))
        if itinerary.days
        else None
    )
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
        day_context: dict[str, Any] = {
            "index": index,
            "day": day.day,
            "active_class": " is-active" if index == 0 else "",
            "date_weekday": clean(date_with_weekday(day.date)),
            "display_title": clean(display_day_title(day)),
            "heading_text": clean(day_heading_text(day)),
            "notes": [clean(note) for note in day.notes],
            "has_notes": bool(day.notes),
            "has_items": bool(day.items),
            "item_cards": [
                build_item_context(itinerary, item) for item in day.items
            ],
            "weather_backups": backups,
            "has_weather_backups": bool(backups),
            "transit_legs": transit["legs"],
            "has_transit_legs": transit["has_legs"],
        }
        day_context.update(buffer_context)
        days.append(day_context)
    return days
