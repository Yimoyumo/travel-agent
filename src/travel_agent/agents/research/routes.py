"""Route, station and transport anchor helpers for Research enrichment."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from travel_agent.agents.research.helpers import (
    _is_return_transport_item,
    _item_coordinates,
)
from travel_agent.agents.research.models import _EnrichStop
from travel_agent.core.links import extract_amap_uri as _extract_amap_uri
from travel_agent.domain.enums import EvidenceStatus, ItineraryItemType
from travel_agent.domain.models import Evidence, ItineraryDay, ItineraryItem
from travel_agent.services.scheduler import normalize_datetime

_STATION_TIME_RE = re.compile(
    r"([\u4e00-\u9fa5A-Za-z]{2,15})\s*\d{1,2}[:：]\d{2}\s*"
    r"(?:→|->|—>|至|到)\s*([\u4e00-\u9fa5A-Za-z]{2,15})\s*\d{1,2}[:：]\d{2}"
)
_STATION_ARROW_RE = re.compile(
    r"([\u4e00-\u9fa5A-Za-z]{2,15})\s*(?:→|->|—>|至|到)\s*"
    r"([\u4e00-\u9fa5A-Za-z]{2,15})"
)


def _extract_station_names(
    item: ItineraryItem,
) -> tuple[str | None, str | None]:
    """Extract (from_station, to_station) from transport item text."""

    texts = [item.location or "", item.title]
    for text in texts:
        if not text.strip():
            continue
        match = _STATION_TIME_RE.search(text) or _STATION_ARROW_RE.search(text)
        if match is None:
            continue
        origin = match.group(1).strip()
        destination = match.group(2).strip()
        if origin and destination:
            return origin, destination
    location = (item.location or "").strip()
    if (
        location
        and len(location) <= 20
        and not any(marker in location for marker in ("，", ",", "。", ";", "；", "|"))
    ):
        return location, location
    return None, None


def _find_outbound_transport(
    items: Sequence[ItineraryItem],
) -> ItineraryItem | None:
    """Return the first non-return transport item on the first itinerary day."""

    ordered = sorted(items, key=lambda item: normalize_datetime(item.start_at))
    for item in ordered:
        if (
            item.kind is ItineraryItemType.TRANSPORT
            and not _is_return_transport_item(item)
        ):
            return item
    return None


def _find_return_transport_for_days(
    days: Sequence[ItineraryDay],
) -> ItineraryItem | None:
    """Return the explicit or final-day return transport item, if any."""

    if not days:
        return None
    last_day = days[-1]
    ordered = sorted(
        last_day.items,
        key=lambda item: normalize_datetime(item.start_at),
    )
    transports = [
        item for item in ordered if item.kind is ItineraryItemType.TRANSPORT
    ]
    marked = [item for item in transports if _is_return_transport_item(item)]
    if marked:
        return marked[-1]
    if last_day.day > 1 and transports:
        return transports[-1]
    if len(transports) >= 2:
        return transports[-1]
    return None


def _stop_from_item(
    item: ItineraryItem,
    destination: str | None,
) -> _EnrichStop | None:
    """Build a route stop from an itinerary item with coordinates."""

    coords = _item_coordinates(item)
    if coords is None:
        return None
    return _EnrichStop(
        item_id=item.item_id,
        name=item.title,
        city=item.city or destination,
        lng=coords[0],
        lat=coords[1],
    )


def _append_stop(stops: list[_EnrichStop], stop: _EnrichStop) -> None:
    """Append a stop unless it duplicates the immediately previous stop."""

    if (
        stops
        and stops[-1].item_id == stop.item_id
        and stops[-1].lng == stop.lng
        and stops[-1].lat == stop.lat
    ):
        return
    stops.append(stop)


def _find_hotel_anchor(
    days: Sequence[ItineraryDay],
    day_index: int,
    destination: str | None,
) -> _EnrichStop | None:
    """Find today's hotel or the nearest earlier hotel with coordinates."""

    def _hotel_stop(day: ItineraryDay) -> _EnrichStop | None:
        ordered = sorted(
            day.items,
            key=lambda item: normalize_datetime(item.start_at),
        )
        for item in ordered:
            if item.kind is ItineraryItemType.HOTEL:
                stop = _stop_from_item(item, destination)
                if stop is not None:
                    return stop
        return None

    current = _hotel_stop(days[day_index])
    if current is not None:
        return current
    for index in range(day_index - 1, -1, -1):
        previous = _hotel_stop(days[index])
        if previous is not None:
            return previous
    return None


def _first_action_uri(
    evidence_items: Sequence[Evidence],
    data: Any,
) -> str | None:
    """Extract an action or amapuri deep link from evidence or raw data."""

    for evidence in evidence_items:
        if evidence.action_url and evidence.action_url.strip():
            return evidence.action_url.strip()
    uri = _extract_amap_uri(data)
    if uri is not None:
        return uri
    for evidence in evidence_items:
        uri = _extract_amap_uri(evidence.data) or _extract_amap_uri(
            evidence.action_url
        )
        if uri is not None:
            return uri
    return None


def _route_leg_status(evidence_items: Sequence[Evidence]) -> str:
    """Map route evidence statuses to a leg status label."""

    statuses = {item.status for item in evidence_items}
    if EvidenceStatus.LIVE in statuses:
        return EvidenceStatus.LIVE.value
    if EvidenceStatus.CACHED in statuses:
        return EvidenceStatus.CACHED.value
    if EvidenceStatus.ESTIMATED in statuses:
        return EvidenceStatus.ESTIMATED.value
    if evidence_items:
        return evidence_items[0].status.value
    return EvidenceStatus.ESTIMATED.value


_DISTANCE_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")


def _parse_distance(value: Any) -> float | None:
    """Parse a distance value into meters without inventing a value."""

    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return max(0.0, float(value))
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        match = _DISTANCE_NUMBER_RE.search(text.replace(",", ""))
        if match is None:
            return None
        amount = max(0.0, float(match.group(0)))
        lowered = text.casefold()
        if "公里" in text or lowered.endswith("km"):
            return amount * 1000.0
        return amount
    return None


def _parse_duration_minutes(value: Any) -> float | None:
    """Parse a duration value in seconds/minutes into minutes."""

    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return max(0.0, float(value)) / 60.0
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        match = _DISTANCE_NUMBER_RE.search(text.replace(",", ""))
        if match is None:
            return None
        amount = max(0.0, float(match.group(0)))
        lowered = text.casefold()
        if "小时" in text or lowered.endswith("h") or "hour" in lowered:
            return amount * 60.0
        if "分钟" in text or "min" in lowered:
            return amount
        if "秒" in text or lowered.endswith("s") or "sec" in lowered:
            return amount / 60.0
        return amount / 60.0
    return None


def _recursive_distance(value: Any, *, depth: int = 0) -> float | None:
    """Recursively find the first route distance in a payload."""

    if depth > 5:
        return None
    if isinstance(value, Mapping):
        for key in ("distance", "distance_meters", "distance_m", "total_distance"):
            if key in value:
                parsed = _parse_distance(value[key])
                if parsed is not None:
                    return parsed
        for key in (
            "routes",
            "paths",
            "route",
            "result",
            "results",
            "transits",
            "transit",
            "segments",
            "steps",
            "data",
        ):
            if key in value:
                parsed = _recursive_distance(value[key], depth=depth + 1)
                if parsed is not None:
                    return parsed
        for item in value.values():
            if isinstance(item, (Mapping, list, tuple)):
                parsed = _recursive_distance(item, depth=depth + 1)
                if parsed is not None:
                    return parsed
        return None
    if isinstance(value, (list, tuple)):
        for item in value:
            parsed = _recursive_distance(item, depth=depth + 1)
            if parsed is not None:
                return parsed
    return None


def _recursive_duration(value: Any, *, depth: int = 0) -> float | None:
    """Recursively find the first route duration and convert to minutes."""

    if depth > 5:
        return None
    if isinstance(value, Mapping):
        for key in ("duration_minutes", "duration_min", "travel_time_minutes"):
            if key in value:
                parsed = _parse_distance(value[key])
                if parsed is not None:
                    return parsed
        for key in ("duration_seconds", "duration_sec"):
            if key in value:
                parsed = _parse_distance(value[key])
                if parsed is not None:
                    return parsed / 60.0
        for key in ("duration", "travel_time"):
            if key in value:
                parsed = _parse_duration_minutes(value[key])
                if parsed is not None:
                    return parsed
        for key in (
            "routes",
            "paths",
            "route",
            "result",
            "results",
            "transits",
            "transit",
            "segments",
            "steps",
            "data",
        ):
            if key in value:
                parsed = _recursive_duration(value[key], depth=depth + 1)
                if parsed is not None:
                    return parsed
        for item in value.values():
            if isinstance(item, (Mapping, list, tuple)):
                parsed = _recursive_duration(item, depth=depth + 1)
                if parsed is not None:
                    return parsed
        return None
    if isinstance(value, (list, tuple)):
        for item in value:
            parsed = _recursive_duration(item, depth=depth + 1)
            if parsed is not None:
                return parsed
    return None


def _extract_route_distance_meters(
    data_values: Sequence[Mapping[str, Any]],
) -> float | None:
    """Return route distance in meters from normalized evidence data."""

    for data in data_values:
        parsed = _recursive_distance(data)
        if parsed is not None:
            return parsed
    return None


def _extract_route_duration_minutes(
    data_values: Sequence[Mapping[str, Any]],
) -> float | None:
    """Return route duration in minutes from normalized evidence data."""

    for data in data_values:
        parsed = _recursive_duration(data)
        if parsed is not None:
            return parsed
    return None

