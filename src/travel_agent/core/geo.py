"""Shared coordinate parsing, validation and formatting helpers."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from travel_agent.core.mapping import first_float

_COORDINATE_CONTAINER_KEYS = ("location", "coordinates", "coordinate", "position")


def valid_coordinates(lng: float, lat: float) -> bool:
    """Return whether finite longitude/latitude values are within world bounds."""

    return (
        math.isfinite(lng)
        and math.isfinite(lat)
        and -180.0 <= lng <= 180.0
        and -90.0 <= lat <= 90.0
    )


def parse_coordinates(value: Any) -> tuple[float, float] | None:
    """Parse a mapping, comma string or two-item sequence into (lng, lat)."""

    if isinstance(value, Mapping):
        return coordinates_from_mapping(value)
    if isinstance(value, str):
        parts = [part.strip() for part in value.split(",")]
        if len(parts) != 2:
            return None
        try:
            pair = (float(parts[0]), float(parts[1]))
        except ValueError:
            return None
        return pair if valid_coordinates(*pair) else None
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        if len(value) != 2:
            return None
        try:
            pair = (float(value[0]), float(value[1]))
        except (TypeError, ValueError):
            return None
        return pair if valid_coordinates(*pair) else None
    return None


def coordinates_from_mapping(raw: Mapping[str, Any]) -> tuple[float, float] | None:
    """Extract validated (longitude, latitude) from a nested mapping."""

    lng = first_float(raw, ("lng", "lon", "longitude"))
    lat = first_float(raw, ("lat", "latitude"))
    if lng is not None and lat is not None and valid_coordinates(lng, lat):
        return (lng, lat)
    for key in _COORDINATE_CONTAINER_KEYS:
        value = raw.get(key)
        if isinstance(value, Mapping):
            nested = coordinates_from_mapping(value)
            if nested is not None:
                return nested
        elif isinstance(value, str):
            pair = parse_coordinates(value)
            if pair is not None:
                return pair
        elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            pair = parse_coordinates(value)
            if pair is not None:
                return pair
    return None


def format_coordinates(coords: tuple[float, float]) -> str:
    """Format (longitude, latitude) as the ``lng,lat`` query string form."""

    return f"{coords[0]},{coords[1]}"


def haversine_distance_km(
    origin_lng: float,
    origin_lat: float,
    target_lng: float,
    target_lat: float,
) -> float:
    """Return great-circle distance between two coordinates in kilometers."""

    radius_km = 6371.0088
    lng1, lat1, lng2, lat2 = map(
        math.radians,
        (origin_lng, origin_lat, target_lng, target_lat),
    )
    delta_lng = lng2 - lng1
    delta_lat = lat2 - lat1
    a = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(delta_lng / 2) ** 2
    )
    return 2 * radius_km * math.asin(min(1.0, math.sqrt(a)))
