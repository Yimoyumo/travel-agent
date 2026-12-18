"""Rainy-day indoor backup selection for Planner itineraries."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from travel_agent.agents.planner.constants import (
    _ADDRESS_KEYS,
    _ATTRACTION_INFO_KEYS,
    _GUIDE_ARTICLE_KEYWORDS,
    _INDOOR_CANDIDATE_CATEGORIES,
    _INDOOR_EVIDENCE_CAPABILITIES,
    _INDOOR_KEYWORDS,
    _INDOOR_MATCH_KEYS,
    _PLACE_LIST_KEYS,
)
from travel_agent.core.links import sanitize_public_url
from travel_agent.core.text import clean_text, dedupe
from travel_agent.domain.enums import EvidenceStatus, ItineraryItemType
from travel_agent.domain.models import (
    Candidate,
    Evidence,
    ItineraryDay,
    ItineraryItem,
    WeatherBackup,
)
from travel_agent.services.weather import (
    extract_weather_forecasts,
    is_rainy_weather,
)


@dataclass(frozen=True)
class _IndoorOption:
    name: str
    address: str | None
    evidence_ids: tuple[str, ...]
    source_url: str | None


def _clean_text(value: object) -> str | None:
    return clean_text(value)


def _collect_text_values(value: object, *, depth: int = 0) -> list[str]:
    if depth > 4:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        collected: list[str] = []
        for entry in value.values():
            collected.extend(_collect_text_values(entry, depth=depth + 1))
        return collected
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        collected = []
        for entry in value:
            collected.extend(_collect_text_values(entry, depth=depth + 1))
        return collected
    return []


def _field_texts(value: object, *, depth: int = 0) -> list[str]:
    if depth > 4:
        return []
    if isinstance(value, Mapping):
        collected: list[str] = []
        for raw_key, entry in value.items():
            key = str(raw_key).strip().casefold()
            if key in _INDOOR_MATCH_KEYS:
                collected.extend(_collect_text_values(entry, depth=depth + 1))
            elif isinstance(entry, Mapping) or (
                isinstance(entry, Sequence) and not isinstance(entry, (str, bytes))
            ):
                collected.extend(_field_texts(entry, depth=depth + 1))
        return collected
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        collected = []
        for entry in value:
            collected.extend(_field_texts(entry, depth=depth + 1))
        return collected
    return []


def _matches_indoor(*values: object) -> bool:
    texts: list[str] = []
    for value in values:
        if isinstance(value, str):
            texts.append(value)
        elif isinstance(value, Mapping):
            texts.extend(_field_texts(value))
        elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            for entry in value:
                if isinstance(entry, str):
                    texts.append(entry)
                elif isinstance(entry, Mapping):
                    texts.extend(_field_texts(entry))
    joined = " ".join(texts)
    return any(keyword in joined for keyword in _INDOOR_KEYWORDS)


def _address_from_data(data: Mapping[str, Any]) -> str | None:
    for key in _ADDRESS_KEYS:
        address = _clean_text(data.get(key))
        if address is not None:
            return address
    return None


def _place_mappings(data: Mapping[str, Any], *, depth: int = 0) -> list[Mapping[str, Any]]:
    if depth > 4:
        return []
    if _clean_text(data.get("name")) or _clean_text(data.get("title")):
        return [data]
    collected: list[Mapping[str, Any]] = []
    for key in _PLACE_LIST_KEYS:
        nested = data.get(key)
        if isinstance(nested, Mapping):
            collected.extend(_place_mappings(nested, depth=depth + 1))
        elif isinstance(nested, Sequence) and not isinstance(nested, (str, bytes)):
            for entry in nested:
                if isinstance(entry, Mapping):
                    collected.extend(_place_mappings(entry, depth=depth + 1))
    return collected


def _looks_like_guide_article(*values: object) -> bool:
    """Return whether text values look like a third-party guide article."""

    texts: list[str] = []
    for value in values:
        if isinstance(value, str):
            texts.append(value)
        elif isinstance(value, Mapping):
            for key in ("name", "title", "summary", "description"):
                item = value.get(key)
                if isinstance(item, str):
                    texts.append(item)
    joined = " ".join(texts).casefold()
    return any(keyword.casefold() in joined for keyword in _GUIDE_ARTICLE_KEYWORDS)


def _indoor_option_from_candidate(
    candidate: Candidate,
    evidence_by_id: Mapping[str, Evidence],
) -> _IndoorOption | None:
    if candidate.category not in _INDOOR_CANDIDATE_CATEGORIES:
        return None
    if candidate.provider.strip().casefold() in {"tavily", "search-web", "web"}:
        return None
    if _looks_like_guide_article(candidate.name, candidate.summary, candidate.data):
        return None
    if not _matches_indoor(candidate.name, candidate.summary, candidate.data):
        return None
    name = candidate.name.strip()
    if not name:
        return None
    linked = [
        evidence_by_id[evidence_id]
        for evidence_id in candidate.evidence_ids
        if evidence_id in evidence_by_id
    ]
    address = _address_from_data(candidate.data)
    if address is None:
        for evidence_item in linked:
            address = _address_from_data(evidence_item.data)
            if address is not None:
                break
    source_url = sanitize_public_url(
        candidate.source_url
        or next(
            (item.source_url for item in linked if item.source_url),
            None,
        )
    )
    return _IndoorOption(
        name=name,
        address=address,
        evidence_ids=tuple(candidate.evidence_ids),
        source_url=source_url,
    )


def _collect_indoor_options(
    candidates: Sequence[Candidate],
    evidence: Sequence[Evidence],
    evidence_by_id: Mapping[str, Evidence],
) -> list[_IndoorOption]:
    options: list[_IndoorOption] = []
    seen_names: set[str] = set()
    for candidate in candidates:
        option = _indoor_option_from_candidate(candidate, evidence_by_id)
        if option is not None and option.name not in seen_names:
            seen_names.add(option.name)
            options.append(option)
    for evidence_item in evidence:
        if evidence_item.capability not in _INDOOR_EVIDENCE_CAPABILITIES:
            continue
        if evidence_item.status in {
            EvidenceStatus.UNAVAILABLE,
            EvidenceStatus.CONFLICTING,
        }:
            continue
        for mapping in _place_mappings(evidence_item.data):
            name = _clean_text(mapping.get("name")) or _clean_text(mapping.get("title"))
            if name is None or name in seen_names:
                continue
            if _looks_like_guide_article(name, mapping):
                continue
            if not _matches_indoor(name, mapping):
                continue
            address = _address_from_data(mapping) or _address_from_data(
                evidence_item.data
            )
            source_url = sanitize_public_url(
                _clean_text(mapping.get("source_url")) or evidence_item.source_url
            )
            seen_names.add(name)
            options.append(
                _IndoorOption(
                    name=name,
                    address=address,
                    evidence_ids=(evidence_item.evidence_id,),
                    source_url=source_url,
                )
            )
    return options


def _day_has_outdoor_activity(day: ItineraryDay) -> bool:
    return any(
        item.kind
        in {
            ItineraryItemType.ATTRACTION,
            ItineraryItemType.TICKET,
            ItineraryItemType.MEAL,
            ItineraryItemType.FREE_TIME,
            ItineraryItemType.OTHER,
        }
        for item in day.items
    )


def _item_address(
    item: ItineraryItem,
    evidence_by_id: Mapping[str, Evidence],
) -> str | None:
    for evidence_id in item.evidence_ids:
        evidence_item = evidence_by_id.get(evidence_id)
        if evidence_item is None:
            continue
        address = _address_from_data(evidence_item.data)
        if address is not None:
            return address
    return item.location or None


def _existing_indoor_item(
    day: ItineraryDay,
    evidence_by_id: Mapping[str, Evidence],
) -> ItineraryItem | None:
    for item in day.items:
        if _looks_like_guide_article(item.title, item.location):
            continue
        linked_data = [
            evidence_by_id[evidence_id].data
            for evidence_id in item.evidence_ids
            if evidence_id in evidence_by_id
        ]
        if any(_looks_like_guide_article(data) for data in linked_data):
            continue
        if _matches_indoor(item.title, item.location, linked_data):
            return item
    return None


def _has_informative_value(value: object) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, Mapping):
        return bool(value)
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return bool(value)
    return True


def _contains_attraction_info(value: object, *, depth: int = 0) -> bool:
    if depth > 4:
        return False
    if isinstance(value, Mapping):
        for raw_key, raw_value in value.items():
            key = str(raw_key).strip()
            key_folded = key.casefold()
            if (
                key in _ATTRACTION_INFO_KEYS
                or key_folded in _ATTRACTION_INFO_KEYS
            ) and _has_informative_value(raw_value):
                return True
            if isinstance(raw_value, (Mapping, Sequence)) and not isinstance(
                raw_value, (str, bytes)
            ):
                if _contains_attraction_info(raw_value, depth=depth + 1):
                    return True
        return False
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return any(
            _contains_attraction_info(entry, depth=depth + 1) for entry in value
        )
    return False


def _evidence_has_attraction_info(item: Evidence) -> bool:
    data: Any = item.data
    return _contains_attraction_info(data)


def _unique_names(names: Sequence[str]) -> list[str]:
    return dedupe(cleaned for name in names if (cleaned := name.strip()))


def _preview_names(names: Sequence[str], *, limit: int = 5) -> str:
    preview = "、".join(names[:limit])
    if len(names) > limit:
        preview += f" 等 {len(names)} 个"
    return preview


def attach_weather_backups(
    days: list[ItineraryDay],
    *,
    evidence: Sequence[Evidence],
    candidates: Sequence[Candidate],
    evidence_by_id: Mapping[str, Evidence],
) -> list[ItineraryDay]:
    """Attach deterministic rainy-day indoor backups to itinerary days."""

    weather_forecasts = extract_weather_forecasts(evidence)
    indoor_options = _collect_indoor_options(candidates, evidence, evidence_by_id)
    used_item_names = {
        item.title.strip()
        for day in days
        for item in day.items
        if item.title.strip()
    }
    available_indoor = [
        option for option in indoor_options if option.name not in used_item_names
    ]
    backup_index = 0
    for day_index, day in enumerate(days):
        weather = weather_forecasts.get(day.date)
        if (
            weather is None
            or not is_rainy_weather(weather)
            or not _day_has_outdoor_activity(day)
        ):
            continue
        backup: WeatherBackup
        if available_indoor:
            option = available_indoor[backup_index % len(available_indoor)]
            backup_index += 1
            backup = WeatherBackup(
                day=day.day,
                date=day.date,
                weather=weather,
                backup_name=option.name,
                address=option.address,
                reason=(
                    f"第 {day.day} 天有雨，可优先安排室内备选 {option.name}，"
                    "请确认开放时间与预约。"
                ),
                evidence_ids=list(option.evidence_ids),
                source_url=option.source_url,
            )
        else:
            existing = _existing_indoor_item(day, evidence_by_id)
            used_same_day = existing is not None
            if existing is None:
                for other_day in days:
                    existing = _existing_indoor_item(other_day, evidence_by_id)
                    if existing is not None:
                        break
            if existing is not None:
                if used_same_day:
                    reason = (
                        f"当天以室内场馆为主，可优先安排 {existing.title}，"
                        "请确认开放时间与预约。"
                    )
                else:
                    reason = (
                        f"行程中已安排室内场馆 {existing.title}，"
                        "雨天可优先安排，请确认开放时间与预约。"
                    )
                backup = WeatherBackup(
                    day=day.day,
                    date=day.date,
                    weather=weather,
                    backup_name=existing.title,
                    address=_item_address(existing, evidence_by_id),
                    reason=reason,
                    evidence_ids=list(existing.evidence_ids),
                    source_url=existing.source_url,
                )
            else:
                backup = WeatherBackup(
                    day=day.day,
                    date=day.date,
                    weather=weather,
                    backup_name="",
                    address=None,
                    reason=(
                        f"第 {day.day} 天有雨，但当前证据中暂无合适室内备选，"
                        "请出行前确认或调整行程。"
                    ),
                    evidence_ids=[],
                    source_url=None,
                    is_fallback_missing=True,
                )
        days[day_index] = day.model_copy(
            update={"weather_backups": [backup]}
        )
    return days
