"""Deterministic query rendering for evidence provenance."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from travel_agent.domain.enums import Capability


def build_query(capability: Capability, params: Mapping[str, Any]) -> str:
    """Build a deterministic, human-readable query string for evidence provenance."""

    if capability is Capability.TRAIN:
        return (
            f"{params.get('origin', '')}->{params.get('destination', '')} "
            f"{params.get('date', '')}"
        )
    if capability is Capability.ROUTE:
        return (
            f"{params.get('mode', '')}: "
            f"{json.dumps(params.get('origin'), ensure_ascii=False, sort_keys=True)}->"
            f"{json.dumps(params.get('destination'), ensure_ascii=False, sort_keys=True)}"
        )
    if capability is Capability.WEATHER:
        return f"{params.get('city', '')} {params.get('start_date', '')} {params.get('days', '')}d"
    if capability is Capability.POI:
        return f"{params.get('city', '')} {params.get('keyword', '')}".strip()
    if capability is Capability.HOTEL:
        base = (
            f"{params.get('city', '')} {params.get('check_in', '')}~"
            f"{params.get('check_out', '')} {params.get('guests', '')}guests"
        )
        filters = [
            f"{key}={params[key]}"
            for key in (
                "key_words",
                "poi_name",
                "hotel_types",
                "hotel_bed_types",
                "hotel_stars",
                "sort",
                "max_price",
            )
            if params.get(key) not in (None, "")
        ]
        return " ".join([base, *filters])
    if capability is Capability.TICKET:
        return f"{params.get('poi_id', '')} {params.get('date', '')} x{params.get('quantity', '')}"
    if capability is Capability.GEOCODE:
        return f"{params.get('address', '')} {params.get('city', '')}".strip()
    if capability is Capability.REVERSE_GEOCODE:
        return str(params.get("location", ""))
    if capability is Capability.POI_DETAIL:
        return str(params.get("poi_id", ""))
    if capability is Capability.NEARBY:
        return f"{params.get('keyword', '')} @{params.get('location', '')}"
    if capability is Capability.DISTANCE:
        return (
            f"{params.get('mode', 'straight')}: "
            f"{json.dumps(params.get('origin'), ensure_ascii=False, sort_keys=True)}->"
            f"{json.dumps(params.get('destination'), ensure_ascii=False, sort_keys=True)}"
        )
    if capability is Capability.NAV_LINK:
        return f"navi {params.get('lon', '')},{params.get('lat', '')}"
    if capability is Capability.TAXI_LINK:
        return (
            f"taxi {params.get('slon', '')},{params.get('slat', '')}->"
            f"{params.get('dlon', '')},{params.get('dlat', '')}"
        )
    if capability is Capability.PERSONAL_MAP:
        line_list = params.get("line_list")
        line_count = len(line_list) if isinstance(line_list, (list, tuple)) else 0
        return f"personal_map {params.get('org_name', '')} lines={line_count}"
    return str(params.get("query", ""))
