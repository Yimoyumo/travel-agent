"""Deterministic interest matching and hotel siting helpers for Planner."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from statistics import median

from travel_agent.core.geo import coordinates_from_mapping, haversine_distance_km
from travel_agent.core.text import clean_text
from travel_agent.domain.enums import Capability
from travel_agent.domain.models import Candidate, Evidence

HOTEL_CORE_RADIUS_KM = 8.0
HOTEL_ACCEPTABLE_RADIUS_KM = 12.0

_INTEREST_SYNONYMS: dict[str, tuple[str, ...]] = {
    "自然风光": (
        "自然",
        "风景",
        "风光",
        "山水",
        "湖泊",
        "湖",
        "公园",
        "湿地",
        "山",
        "森林",
        "瀑布",
        "海岛",
        "草原",
        "植物园",
        "风景名胜",
    ),
    "自然": (
        "自然风光",
        "风景",
        "山水",
        "湖泊",
        "公园",
        "湿地",
        "森林",
        "植物园",
        "风景名胜",
    ),
    "风光": ("自然风光", "风景", "山水", "湖泊", "公园", "湿地", "森林"),
    "历史人文": (
        "历史",
        "人文",
        "文化",
        "古迹",
        "遗址",
        "博物馆",
        "纪念馆",
        "寺庙",
        "古镇",
        "故居",
        "城墙",
        "文物",
    ),
    "人文": ("历史人文", "历史", "文化", "古迹", "遗址", "博物馆", "纪念馆", "古镇"),
    "历史": ("历史人文", "文化", "古迹", "遗址", "博物馆", "纪念馆", "故居", "古镇"),
    "博物馆": ("博物馆", "纪念馆", "博物院", "美术馆", "展览馆", "科技馆", "陈列馆"),
    "美食": ("美食", "小吃", "餐厅", "餐饮", "菜", "火锅", "夜市"),
    "小吃": ("美食", "小吃", "餐厅", "餐饮", "夜市"),
    "购物": ("购物", "商场", "商业街", "步行街", "市场", "特产"),
    "亲子": ("亲子", "乐园", "动物园", "水族馆", "海洋馆", "科技馆", "儿童"),
    "摄影": ("摄影", "拍照", "打卡", "观景", "夜景", "日落", "日出"),
    "古镇": ("古镇", "古村", "古街", "历史街区", "老街"),
    "寺庙": ("寺庙", "寺", "禅", "佛教", "道观"),
    "夜景": ("夜景", "灯光", "夜游", "观景", "日落", "步行街"),
}

_DATA_TEXT_KEYS: tuple[str, ...] = (
    "keyword",
    "type",
    "typecode",
    "typecode_name",
    "category",
    "name",
    "title",
    "description",
    "summary",
    "tags",
    "interestsPoi",
    "business_area",
)


def _flatten_text(value: object, *, depth: int = 0) -> list[str]:
    """Collect scalar values from nested candidate/evidence payloads."""

    if depth > 3:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return [str(value)]
    if isinstance(value, Mapping):
        collected: list[str] = []
        for entry in value.values():
            collected.extend(_flatten_text(entry, depth=depth + 1))
        return collected
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        collected = []
        for entry in value:
            collected.extend(_flatten_text(entry, depth=depth + 1))
        return collected
    return []


def interest_tokens(interest: str) -> tuple[str, ...]:
    """Return the interest phrase and its deterministic synonym tokens."""

    cleaned = clean_text(interest) or ""
    if not cleaned:
        return ()
    tokens: list[str] = [cleaned]
    tokens.extend(_INTEREST_SYNONYMS.get(cleaned, ()))
    for key, synonyms in _INTEREST_SYNONYMS.items():
        if key != cleaned and key in cleaned:
            tokens.extend(synonyms)
    return tuple(dict.fromkeys(token.casefold() for token in tokens if token))


def _candidate_text(
    candidate: Candidate,
    evidence_by_id: Mapping[str, Evidence] | None = None,
) -> str:
    """Build searchable text for matching candidate interests."""

    address = clean_text(candidate.data.get("address")) or ""
    summary = clean_text(candidate.summary) or ""
    parts: list[str] = [candidate.name]
    if summary and summary != address:
        parts.append(summary)
    for key in _DATA_TEXT_KEYS:
        if key in candidate.data:
            parts.extend(_flatten_text(candidate.data.get(key)))
    if evidence_by_id:
        for evidence_id in candidate.evidence_ids:
            evidence = evidence_by_id.get(evidence_id)
            if evidence is None:
                continue
            for key in _DATA_TEXT_KEYS:
                if key in evidence.data:
                    parts.extend(_flatten_text(evidence.data.get(key)))
            if evidence.title:
                parts.append(evidence.title)
    return " ".join(part for part in parts if isinstance(part, str)).casefold()


def candidate_matches_interest(
    candidate: Candidate,
    interest: str,
    evidence_by_id: Mapping[str, Evidence] | None = None,
) -> bool:
    """Return whether candidate text contains the interest or a synonym."""

    tokens = interest_tokens(interest)
    if not tokens:
        return False
    text = _candidate_text(candidate, evidence_by_id)
    return any(token in text for token in tokens)


def candidate_interest_score(
    candidate: Candidate,
    interests: Sequence[str],
    evidence_by_id: Mapping[str, Evidence] | None = None,
) -> int:
    """Count explicitly requested interests matched by one candidate."""

    return sum(
        1
        for interest in interests
        if interest.strip() and candidate_matches_interest(candidate, interest, evidence_by_id)
    )


def candidate_interest_match_strength(
    candidate: Candidate,
    interests: Sequence[str],
    evidence_by_id: Mapping[str, Evidence] | None = None,
) -> int:
    """Count distinct matched interest tokens for deterministic tie-breaking."""

    tokens = {
        token
        for interest in interests
        if interest.strip()
        for token in interest_tokens(interest)
    }
    if not tokens:
        return 0
    text = _candidate_text(candidate, evidence_by_id)
    return sum(1 for token in tokens if token in text)


_COORDINATE_EVIDENCE_CAPABILITIES: frozenset[Capability] = frozenset(
    {
        Capability.POI_DETAIL,
        Capability.POI,
        Capability.NEARBY,
        Capability.GEOCODE,
    }
)


def _evidence_matches_candidate(evidence: Evidence, candidate: Candidate) -> bool:
    """Return whether an evidence record describes the same candidate."""

    data = evidence.data
    for key in ("external_id", "id", "poi_id", "poiId", "hotel_id", "hotelId"):
        value = data.get(key)
        if isinstance(value, (str, int)) and not isinstance(value, bool):
            if str(value).strip() == candidate.external_id:
                return True
    target_name = clean_text(candidate.name)
    if not target_name:
        return False
    evidence_name = clean_text(
        data.get("name") or data.get("hotel_name") or data.get("title") or evidence.title
    )
    return evidence_name == target_name


def candidate_coordinates(
    candidate: Candidate,
    evidence_by_id: Mapping[str, Evidence] | None = None,
) -> tuple[float, float] | None:
    """Return candidate coordinates from payload, linked or matching evidence."""

    coords = coordinates_from_mapping(candidate.data)
    if coords is not None:
        return coords
    if not evidence_by_id:
        return None
    for evidence_id in candidate.evidence_ids:
        evidence = evidence_by_id.get(evidence_id)
        if evidence is not None:
            coords = coordinates_from_mapping(evidence.data)
            if coords is not None:
                return coords
    for evidence in evidence_by_id.values():
        if evidence.capability not in _COORDINATE_EVIDENCE_CAPABILITIES:
            continue
        if not _evidence_matches_candidate(evidence, candidate):
            continue
        coords = coordinates_from_mapping(evidence.data)
        if coords is not None:
            return coords
    return None


def attraction_core_anchor(
    attractions: Sequence[Candidate],
    evidence_by_id: Mapping[str, Evidence] | None = None,
) -> tuple[float, float] | None:
    """Compute a robust median coordinate for attraction candidates."""

    coords = [
        point
        for candidate in attractions
        if (point := candidate_coordinates(candidate, evidence_by_id)) is not None
    ]
    if not coords:
        return None
    return (
        median(point[0] for point in coords),
        median(point[1] for point in coords),
    )


def _normalized_city_name(value: str) -> str:
    """Normalize administrative city suffixes for fallback comparisons."""

    text = value.strip()
    for suffix in ("特别行政区", "自治州", "地区", "盟", "市", "省"):
        if text.endswith(suffix) and len(text) > len(suffix):
            return text[: -len(suffix)].casefold()
    return text.casefold()


def _query_targets_city(query: str, destination: str) -> bool:
    """Return whether a geocode query explicitly requests the city itself."""

    address_match = re.search(r'"address"\s*:\s*"([^"]+)"', query)
    if address_match is not None:
        return address_match.group(1).strip() == destination
    first_token = query.strip().split()[0] if query.strip() else ""
    return first_token == destination


def city_fallback_anchor(
    evidence_by_id: Mapping[str, Evidence] | None,
    destinations: Sequence[str],
) -> tuple[float, float] | None:
    """Use destination city geocode as a fallback hotel siting anchor."""

    if not evidence_by_id or not destinations:
        return None
    normalized_destinations = {
        _normalized_city_name(destination)
        for destination in destinations
        if destination.strip()
    }
    best_rank: int | None = None
    best_coords: tuple[float, float] | None = None
    for evidence in evidence_by_id.values():
        if evidence.capability is not Capability.GEOCODE:
            continue
        coords = coordinates_from_mapping(evidence.data)
        if coords is None:
            continue
        data_city = evidence.data.get("city")
        if not isinstance(data_city, str) or not data_city.strip():
            continue
        if _normalized_city_name(data_city) not in normalized_destinations:
            continue
        exact = any(
            _query_targets_city(evidence.query, destination)
            for destination in destinations
            if destination.strip()
        )
        rank = 0 if exact else 1
        if best_rank is None or rank < best_rank:
            best_rank = rank
            best_coords = coords
    return best_coords


def hotel_distance_to_anchor_km(
    hotel: Candidate,
    anchor: tuple[float, float] | None,
    evidence_by_id: Mapping[str, Evidence] | None = None,
) -> float | None:
    """Return straight-line distance from a hotel to the attraction anchor."""

    if anchor is None:
        return None
    coords = candidate_coordinates(hotel, evidence_by_id)
    if coords is None:
        return None
    return haversine_distance_km(
        coords[0],
        coords[1],
        anchor[0],
        anchor[1],
    )


def hotel_sort_key(
    hotel: Candidate,
    anchor: tuple[float, float] | None,
    evidence_by_id: Mapping[str, Evidence] | None,
    price_key: tuple[float, str, str],
) -> tuple[float, float, str, str, float]:
    """Prefer hotels near the core attraction area, then price."""

    if anchor is None:
        return (0.0, *price_key, 0.0)
    distance = hotel_distance_to_anchor_km(hotel, anchor, evidence_by_id)
    if distance is None:
        return (3.0, *price_key, float("inf"))
    if distance <= 3.0:
        band = 0.0
    elif distance <= HOTEL_CORE_RADIUS_KM:
        band = 1.0
    elif distance <= HOTEL_ACCEPTABLE_RADIUS_KM:
        band = 2.0
    else:
        band = 3.0
    return (band, *price_key, distance)


def hotel_siting_note(
    hotel: Candidate,
    anchor: tuple[float, float] | None,
    evidence_by_id: Mapping[str, Evidence] | None = None,
) -> tuple[str, str | None]:
    """Return a location note and an optional warning for a far-away hotel."""

    distance = hotel_distance_to_anchor_km(hotel, anchor, evidence_by_id)
    if distance is None:
        return "", None
    note = (
        f"住宿区位说明：{hotel.name} 距主要景点集中区直线约 {distance:.1f} 公里，"
        "通勤时间请以出行日地图规划为准。"
    )
    if distance <= HOTEL_CORE_RADIUS_KM:
        return note, None
    warning = (
        f"酒店选址提示：{hotel.name} 距主要景点集中区直线约 {distance:.1f} 公里，"
        "可能增加通勤时间，建议优先选择核心区附近住宿。"
    )
    return note, warning


def interest_coverage_warning(
    selected_attractions: Sequence[Candidate],
    candidate_attractions: Sequence[Candidate],
    interests: Sequence[str],
    *,
    food_keywords: Sequence[str],
    evidence_by_id: Mapping[str, Evidence] | None = None,
) -> str | None:
    """Warn when requested interests have matching candidates but none selected."""

    missing: list[str] = []
    for raw_interest in interests:
        interest = clean_text(raw_interest)
        if not interest or interest == "景点":
            continue
        if interest in food_keywords:
            continue
        matching = [
            candidate
            for candidate in candidate_attractions
            if candidate_matches_interest(candidate, interest, evidence_by_id)
        ]
        if not matching:
            continue
        if any(
            candidate_matches_interest(candidate, interest, evidence_by_id)
            for candidate in selected_attractions
        ):
            continue
        missing.append(interest)
    if not missing:
        return None
    return (
        f"兴趣覆盖提示：用户偏好 {'、'.join(missing)}，"
        "当前行程未选到匹配候选，建议补充查询或调整安排。"
    )
