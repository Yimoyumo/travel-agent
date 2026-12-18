"""Deterministic parsing and enrichment helpers for Research flows."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from travel_agent.core.geo import coordinates_from_mapping, valid_coordinates
from travel_agent.core.mapping import first_float
from travel_agent.core.mapping import first_string as _first_string
from travel_agent.domain.enums import (
    Capability,
    EvidenceStatus,
    InformationStatus,
    ItineraryItemType,
    LinkType,
    LocalTransportPreference,
)
from travel_agent.domain.models import (
    Candidate,
    Evidence,
    Itinerary,
    ItineraryItem,
    TravelRequest,
)
from travel_agent.domain.protocols import ResearchTask


def _add_warning(warnings: list[str], message: str) -> None:
    """Append a warning once while preserving deterministic order."""

    cleaned = message.strip()
    if cleaned and cleaned not in warnings:
        warnings.append(cleaned)


def _append_unique(values: list[str], value: str) -> None:
    """Append a non-empty string to a list if it is not already present."""

    cleaned = value.strip()
    if cleaned and cleaned not in values:
        values.append(cleaned)


def _enrich_destination(
    itinerary: Itinerary,
    task: ResearchTask | None,
    request: TravelRequest | None,
) -> str | None:
    """Resolve the destination city used as a route/geocode fallback."""

    if task is not None and task.destinations:
        return task.destinations[0]
    if request is not None and request.constraints.destinations:
        return request.constraints.destinations[0]
    if itinerary.destinations:
        return itinerary.destinations[0]
    for day in itinerary.days:
        for item in day.items:
            if item.city and item.city.strip():
                return item.city.strip()
    return None


def _enrich_interests(
    task: ResearchTask | None,
    request: TravelRequest | None,
) -> list[str]:
    """Return user interests for nearby search keyword selection."""

    if task is not None and task.interests:
        return list(task.interests)
    if request is not None and request.constraints.interests:
        return list(request.constraints.interests)
    return []


def _enrich_local_transport(
    task: ResearchTask | None,
    request: TravelRequest | None,
) -> LocalTransportPreference:
    """Return the local transport preference for route mode mapping."""

    if task is not None:
        return task.local_transport
    if request is not None and request.constraints.local_transport is not None:
        return request.constraints.local_transport
    return LocalTransportPreference.FLEXIBLE


def _is_amap_poi_item(item: ItineraryItem) -> bool:
    """Return whether an itinerary item represents a real Amap POI."""

    if item.kind is ItineraryItemType.TRANSPORT:
        return False
    if item.provider is None or not item.provider.strip():
        return False
    if item.provider.strip().casefold() not in {"amap", "gaode"}:
        return False
    return bool(item.external_id and item.external_id.strip())


def _is_return_transport_item(item: ItineraryItem) -> bool:
    """Return whether a transport item is an explicit return journey."""

    if item.kind is not ItineraryItemType.TRANSPORT:
        return False
    if "return" in item.item_id.casefold():
        return True
    return any(marker in item.title for marker in ("返程", "回程"))


def _item_coordinates(item: ItineraryItem) -> tuple[float, float] | None:
    """Return item coordinates as (longitude, latitude) when present."""

    if item.longitude is None or item.latitude is None:
        return None
    if not _valid_coordinates(item.longitude, item.latitude):
        return None
    return (item.longitude, item.latitude)


def _apply_coordinates(item: ItineraryItem, coords: tuple[float, float]) -> None:
    """Write validated (longitude, latitude) coordinates to an item."""

    lng, lat = coords
    if _valid_coordinates(lng, lat):
        item.longitude = lng
        item.latitude = lat


def _evidence_coordinates(data: Mapping[str, Any]) -> tuple[float, float] | None:
    """Extract validated coordinates from evidence payload data."""

    return _coordinates_from_mapping(data)


def _first_evidence_coordinates(
    evidence_items: Sequence[Evidence],
) -> tuple[float, float] | None:
    """Return the first coordinates found in normalized evidence payloads."""

    for item in evidence_items:
        coords = _coordinates_from_mapping(item.data)
        if coords is not None:
            return coords
    return None


def _append_evidence_id(item: ItineraryItem, evidence_id: str) -> None:
    """Attach an evidence id to an itinerary item without duplicates."""

    if evidence_id and evidence_id not in item.evidence_ids:
        item.evidence_ids.append(evidence_id)


def _detail_identity_matches(evidence: Evidence, external_id: str) -> bool:
    """Return whether a POI detail evidence record belongs to an id."""

    data = evidence.data
    for key in ("external_id", "id", "poi_id", "poiId"):
        value = data.get(key)
        if isinstance(value, (str, int)) and not isinstance(value, bool):
            if str(value).strip() == external_id:
                return True
    query = evidence.query.strip()
    if query == external_id:
        return True
    return "poi_id" in query and external_id in query


def _find_detail_evidence(
    evidence_items: Iterable[Evidence],
    external_id: str,
) -> list[Evidence]:
    """Find reusable POI detail evidence for an item external id."""

    matches: list[Evidence] = []
    for evidence in evidence_items:
        if evidence.capability is not Capability.POI_DETAIL:
            continue
        if evidence.status in {
            EvidenceStatus.UNAVAILABLE,
            EvidenceStatus.CONFLICTING,
        }:
            continue
        if _detail_identity_matches(evidence, external_id):
            matches.append(evidence)
    return matches


def _looks_like_address(value: str) -> bool:
    """Heuristically detect a structured street address."""

    markers = (
        "省",
        "市",
        "区",
        "县",
        "路",
        "街",
        "巷",
        "弄",
        "大道",
        "广场",
        "大厦",
        "号",
    )
    return any(marker in value for marker in markers)


def _merge_item_location(
    existing: str | None,
    detail_location: str,
    information_status: InformationStatus,
) -> str:
    """Keep existing descriptions unless detail provides a fuller address."""

    if existing is None or not existing.strip():
        return detail_location
    current = existing.strip()
    if current == detail_location:
        return current
    if information_status is InformationStatus.USER_PROVIDED:
        return current
    if any(marker in current for marker in ("→", "->", "—>", "往返")):
        return current
    if _looks_like_address(current) and len(current) >= len(detail_location):
        return current
    if len(detail_location) >= len(current) or _looks_like_address(detail_location):
        return detail_location
    return current


def _apply_detail_evidence(item: ItineraryItem, evidence: Evidence) -> None:
    """Backfill coordinates and location on an item from detail evidence."""

    coords = _coordinates_from_mapping(evidence.data)
    if coords is not None:
        _apply_coordinates(item, coords)
    detail_location = _first_string(
        evidence.data,
        ("address", "formatted_address", "name"),
    )
    if detail_location:
        item.location = _merge_item_location(
            item.location,
            detail_location,
            item.information_status,
        )


_QUERY_ADDRESS_RE = re.compile(r'"address"\s*:\s*"([^"]+)"')
_COARSE_GEOCODE_LEVELS = frozenset({"国家", "省", "市", "区", "县", "乡镇", "街道"})


def _normalize_city_name(value: str) -> str:
    """Normalize administrative city suffixes for geocode comparisons."""

    text = value.strip()
    for suffix in ("特别行政区", "自治州", "地区", "盟", "市", "省"):
        if text.endswith(suffix) and len(text) > len(suffix):
            return text[: -len(suffix)].casefold()
    return text.casefold()


def _city_names_match(data_city: object, requested_city: str | None) -> bool:
    """Return whether geocode evidence belongs to the requested city."""

    if not requested_city or not requested_city.strip():
        return True
    if not isinstance(data_city, str) or not data_city.strip():
        return True
    return _normalize_city_name(data_city) == _normalize_city_name(requested_city)


def _station_alias_match(value: str, target: str) -> bool:
    """Match station names allowing an omitted trailing 站 suffix."""

    left = value.strip()
    right = target.strip()
    if not left or not right:
        return False
    if left == right:
        return True
    if len(left) >= 2 and len(right) >= 2:
        if left.endswith("站") and left[:-1] == right:
            return True
        if right.endswith("站") and right[:-1] == left:
            return True
    return False


def _query_addresses(query: str) -> list[str]:
    """Extract explicit address values from normalized geocode query text."""

    return [
        match.strip()
        for match in _QUERY_ADDRESS_RE.findall(query)
        if isinstance(match, str) and match.strip()
    ]


def _geocode_match_rank(
    evidence: Evidence,
    target: str,
    city: str | None,
) -> int | None:
    """Return match quality rank for reusable geocode evidence."""

    data = evidence.data
    if _coordinates_from_mapping(data) is None:
        return None
    if not _city_names_match(data.get("city"), city):
        return None
    level_raw = data.get("level")
    level = level_raw.strip() if isinstance(level_raw, str) else ""
    names = [
        name
        for key in ("name", "address", "formatted_address")
        if (name := _first_string(data, (key,))) is not None and name.strip()
    ]
    exact_name_match = any(_station_alias_match(name, target) for name in names)
    if level in _COARSE_GEOCODE_LEVELS and not exact_name_match:
        return None
    if exact_name_match:
        return 0
    query_addresses = _query_addresses(evidence.query)
    if any(_station_alias_match(address, target) for address in query_addresses):
        return 1 if level == "兴趣点" else 2
    tokens = [
        token
        for token in re.split(r"[\s,，;；]+", evidence.query.strip())
        if token
    ]
    if any(_station_alias_match(token, target) for token in tokens):
        return 3 if level == "兴趣点" else 4
    return None


def _find_geocode_evidence(
    evidence_items: Iterable[Evidence],
    address: str,
    city: str | None,
) -> Evidence | None:
    """Find reusable geocode evidence matching an address and city."""

    target = address.strip()
    if not target:
        return None
    best_rank: int | None = None
    best_evidence: Evidence | None = None
    for evidence in evidence_items:
        if evidence.capability is not Capability.GEOCODE:
            continue
        if evidence.status in {
            EvidenceStatus.UNAVAILABLE,
            EvidenceStatus.CONFLICTING,
        }:
            continue
        rank = _geocode_match_rank(evidence, target, city)
        if rank is None:
            continue
        if best_rank is None or rank < best_rank:
            best_rank = rank
            best_evidence = evidence
    return best_evidence



def _geocode_params(address: str, city: str | None) -> dict[str, Any]:
    """Build geocode parameters without sending an empty optional city."""

    params: dict[str, Any] = {"address": address}
    if city and city.strip():
        params["city"] = city.strip()
    return params

_COORDINATE_DATA_KEYS: tuple[str, ...] = (
    "lng",
    "lon",
    "longitude",
    "lat",
    "latitude",
    "location",
    "coordinates",
    "coordinate",
    "position",
)
_DETAIL_BACKFILL_KEYS: tuple[str, ...] = (
    "location",
    "lng",
    "lon",
    "longitude",
    "lat",
    "latitude",
    "address",
    "formatted_address",
    "city",
)


def _merge_detail_candidate(original: Candidate, detail: Candidate) -> Candidate:
    """Use detail values while preserving non-conflicting fields from POI search."""

    merged_data = dict(original.data)
    if _coordinates_from_mapping(detail.data) is not None:
        for key in _COORDINATE_DATA_KEYS:
            merged_data.pop(key, None)
    merged_data.update(detail.data)
    return detail.model_copy(
        update={
            "data": merged_data,
            "price": detail.price if detail.price is not None else original.price,
            "summary": detail.summary or original.summary,
            "city": detail.city or original.city,
            "source_url": detail.source_url or original.source_url,
            "action_url": detail.action_url or original.action_url,
            "link_type": (
                detail.link_type if detail.link_type is not LinkType.NONE else original.link_type
            ),
        }
    )


def _backfill_candidate_from_detail_evidence(
    original: Candidate,
    evidence_items: Sequence[Evidence],
) -> Candidate | None:
    """Copy only real detail-returned coordinates/address into a POI candidate."""

    detail_data: dict[str, Any] = {}
    for evidence in evidence_items:
        for key in _DETAIL_BACKFILL_KEYS:
            if key in detail_data or key not in evidence.data:
                continue
            value = evidence.data.get(key)
            if value is None or (isinstance(value, str) and not value.strip()):
                continue
            detail_data[key] = value
    if not detail_data:
        return None
    merged_data = dict(original.data)
    if _coordinates_from_mapping(detail_data) is not None:
        for key in _COORDINATE_DATA_KEYS:
            merged_data.pop(key, None)
    merged_data.update(detail_data)
    return original.model_copy(update={"data": merged_data})


def _candidate_coordinates(candidate: Candidate) -> tuple[float, float] | None:
    """Return validated coordinates stored on a candidate payload."""

    return _coordinates_from_mapping(candidate.data)


def _coordinates_from_mapping(raw: Mapping[str, Any]) -> tuple[float, float] | None:
    """Extract validated (longitude, latitude) from a nested mapping."""

    return coordinates_from_mapping(raw)


def _first_float(raw: Mapping[str, Any], keys: Sequence[str]) -> float | None:
    """Return the first numeric or numeric-string field among keys."""

    return first_float(raw, keys)


def _valid_coordinates(lng: float, lat: float) -> bool:
    """Return whether finite longitude/latitude values are within world bounds."""

    return valid_coordinates(lng, lat)
