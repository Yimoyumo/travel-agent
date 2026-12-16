"""Planner itinerary generation, candidate selection and repair planning mixin."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

from travel_agent.agents.planner_common import (
    _FOOD_KEYWORDS,
    PlannerPrivateState,
    _candidate_clock,
    _capabilities_for_feedback,
    trip_id_for_request,
)
from travel_agent.domain.enums import (
    AgentRole,
    AgentStatus,
    ApprovalStatus,
    BudgetCategory,
    CandidateType,
    Capability,
    EvidenceStatus,
    InformationStatus,
    ItineraryItemType,
    Pace,
    ValidationStatus,
)
from travel_agent.domain.models import (
    ApprovalState,
    BudgetLine,
    Candidate,
    Evidence,
    Itinerary,
    ItineraryDay,
    ItineraryItem,
    TravelRequest,
    ValidationReport,
    WeatherBackup,
    utc_now,
)
from travel_agent.domain.protocols import (
    AgentResult,
    ResearchTask,
)
from travel_agent.services.budget import calculate_budget
from travel_agent.services.evidence import is_stale
from travel_agent.services.scheduler import CHINA_TZ, repair_schedule
from travel_agent.services.weather import (
    extract_weather_forecasts,
    is_rainy_weather,
    summarize_weather_dates,
    weather_evidence_exists,
)

_ATTRACTION_INFO_KEYS: frozenset[str] = frozenset(
    {
        "opening_hours",
        "openinghours",
        "opening_time",
        "opening_hours_text",
        "营业时间",
        "business_hours",
        "businesshours",
        "open_hours",
        "openhours",
        "open_time",
        "close_time",
        "hours",
        "reservation",
        "reservation_required",
        "reservation_info",
        "appointment",
        "appointment_required",
        "booking_required",
        "advance_reservation",
        "预约",
        "预约信息",
        "预约要求",
        "是否需要预约",
    }
)
_MUSEUM_KEYWORDS: tuple[str, ...] = (
    "博物馆",
    "纪念馆",
    "博物院",
    "美术馆",
    "展览馆",
    "科技馆",
    "陈列馆",
    "故居",
)
_INDOOR_KEYWORDS: tuple[str, ...] = (
    *_MUSEUM_KEYWORDS,
    "图书馆",
    "剧院",
    "电影院",
    "海洋馆",
    "水族馆",
    "书店",
    "商场",
    "室内",
    "体验馆",
    "艺术馆",
    "展馆",
)
_INDOOR_MATCH_KEYS: frozenset[str] = frozenset(
    {
        "name",
        "title",
        "type",
        "typecode",
        "type_code",
        "summary",
        "address",
        "keyword",
        "category",
        "description",
    }
)
_INDOOR_CANDIDATE_CATEGORIES: frozenset[CandidateType] = frozenset(
    {
        CandidateType.ATTRACTION,
        CandidateType.TICKET,
        CandidateType.OTHER,
    }
)
_INDOOR_EVIDENCE_CAPABILITIES: frozenset[Capability] = frozenset(
    {
        Capability.POI,
        Capability.POI_DETAIL,
        Capability.NEARBY,
        Capability.TICKET,
        Capability.WEB,
    }
)
_PLACE_LIST_KEYS: tuple[str, ...] = (
    "pois",
    "poi_list",
    "places",
    "results",
    "items",
    "list",
    "records",
    "data",
    "poi",
)
_ADDRESS_KEYS: tuple[str, ...] = (
    "address",
    "formatted_address",
    "addr",
    "address_text",
)
_PLANNER_INFO_LABELS: dict[InformationStatus, str] = {
    InformationStatus.LIVE_VERIFIED: "实时核验",
    InformationStatus.CACHED_FRESH: "缓存有效",
    InformationStatus.ESTIMATED: "估算",
    InformationStatus.USER_PROVIDED: "用户提供",
    InformationStatus.STALE: "已过期",
    InformationStatus.UNAVAILABLE: "不可用",
    InformationStatus.CONFLICTING: "来源冲突",
}


@dataclass(frozen=True)
class _IndoorOption:
    name: str
    address: str | None
    evidence_ids: tuple[str, ...]
    source_url: str | None


def _clean_text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split())
    return cleaned or None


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


def _indoor_option_from_candidate(
    candidate: Candidate,
    evidence_by_id: Mapping[str, Evidence],
) -> _IndoorOption | None:
    if candidate.category not in _INDOOR_CANDIDATE_CATEGORIES:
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
    source_url = candidate.source_url or next(
        (item.source_url for item in linked if item.source_url),
        None,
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
            if not _matches_indoor(name, mapping):
                continue
            address = _address_from_data(mapping) or _address_from_data(
                evidence_item.data
            )
            source_url = _clean_text(mapping.get("source_url")) or (
                evidence_item.source_url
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
        linked_data = [
            evidence_by_id[evidence_id].data
            for evidence_id in item.evidence_ids
            if evidence_id in evidence_by_id
        ]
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
    unique: list[str] = []
    for name in names:
        cleaned = name.strip()
        if cleaned and cleaned not in unique:
            unique.append(cleaned)
    return unique


def _preview_names(names: Sequence[str], *, limit: int = 5) -> str:
    preview = "、".join(names[:limit])
    if len(names) > limit:
        preview += f" 等 {len(names)} 个"
    return preview


class PlannerItineraryMixin(ABC):
    """Itinerary assembly, repair planning and candidate selection for PlannerAgent."""

    @abstractmethod
    def plan_research(self, request: TravelRequest) -> AgentResult:
        """Build the structured ResearchTask for the current request."""
        raise NotImplementedError

    def generate_itinerary(
        self,
        request: TravelRequest,
        task: ResearchTask,
        evidence: list[Evidence],
        candidates: list[Candidate],
        *,
        revision: int = 1,
        change_reason: str | None = None,
        feedback: str | None = None,
        repair_actions: list[str] | None = None,
        previous: Itinerary | None = None,
    ) -> AgentResult:
        """Deterministically assemble an itinerary from evidence and candidates."""

        private = PlannerPrivateState(repair_notes=list(repair_actions or []))
        constraints = request.constraints
        date_range = constraints.date_range or task.date_range
        destinations = constraints.destinations or list(task.destinations)
        existing_now = utc_now()
        evidence_by_id = {item.evidence_id: item for item in evidence}
        usable = self._usable_candidates(candidates, evidence_by_id, now=existing_now)
        previous_keys: set[tuple[str, str]] = set()
        for day in previous.days if previous is not None else []:
            for item in day.items:
                if item.provider is not None and item.external_id is not None:
                    previous_keys.add((item.provider, item.external_id))

        def _price_key(item: Candidate) -> tuple[float, str, str]:
            return (
                item.price if item.price is not None else 0.0,
                item.name,
                item.external_id,
            )

        poi_candidates = [item for item in usable if item.category is CandidateType.ATTRACTION]
        foods = sorted(
            (
                item
                for item in poi_candidates
                if str(item.data.get("keyword") or "") in _FOOD_KEYWORDS
            ),
            key=_price_key,
        )
        preferred_keywords = {
            keyword
            for keyword in task.interests
            if keyword not in _FOOD_KEYWORDS
        }

        def _attraction_key(item: Candidate) -> tuple[object, ...]:
            keyword = str(item.data.get("keyword") or "")
            return (0 if keyword in preferred_keywords else 1, *_price_key(item))

        attractions = sorted(
            (item for item in poi_candidates if item not in foods),
            key=_attraction_key,
        )
        transports = sorted(
            (
                item
                for item in usable
                if item.category
                in {CandidateType.INTERCITY_TRANSPORT, CandidateType.LOCAL_TRANSPORT}
            ),
            key=_price_key,
        )
        outbound_transports = [
            item for item in transports if item.data.get("direction") != "return"
        ]
        return_transports = sorted(
            (item for item in transports if item.data.get("direction") == "return"),
            key=lambda item: (
                0
                if (_candidate_clock(item, "departure_time") or time(0, 0)).hour >= 14
                else 1,
                *_price_key(item),
            ),
        )
        hotels = sorted(
            (item for item in usable if item.category is CandidateType.HOTEL),
            key=_price_key,
        )

        transport = self._select_candidate(
            outbound_transports,
            previous_keys=previous_keys,
            feedback=feedback,
            keywords=("交通", "车次", "火车", "高铁", "换"),
        )
        return_transport = self._select_candidate(
            return_transports,
            previous_keys=previous_keys,
            feedback=feedback,
            keywords=("返程", "回程", "交通", "高铁", "换"),
        )
        hotel = self._select_candidate(
            hotels,
            previous_keys=previous_keys,
            feedback=feedback,
            keywords=("酒店", "住宿", "住", "换"),
        )

        day_dates: list[date] = []
        cursor = date_range.start_date
        while cursor <= date_range.end_date:
            day_dates.append(cursor)
            cursor += timedelta(days=1)

        days: list[ItineraryDay] = []
        shift = 1 if feedback and ("换" in feedback or "调整" in feedback) else 0
        for index, day_date in enumerate(day_dates):
            day_number = index + 1
            city = destinations[min(index, len(destinations) - 1)] if destinations else None
            items: list[ItineraryItem] = []
            if day_number == 1 and transport is not None:
                departure = _candidate_clock(transport, "departure_time") or time(7, 30)
                arrival = _candidate_clock(transport, "arrival_time") or time(9, 30)
                items.append(
                    self._item_from_candidate(
                        transport,
                        item_id=f"transport-{revision}-{transport.external_id}",
                        kind=ItineraryItemType.TRANSPORT,
                        title=transport.name,
                        start_at=datetime.combine(day_date, departure, tzinfo=CHINA_TZ),
                        end_at=datetime.combine(day_date, arrival, tzinfo=CHINA_TZ),
                        city=transport.city or city,
                    )
                )

            attraction: Candidate | None = None
            if attractions:
                offset = (index + shift) % len(attractions)
                ordered_attractions = attractions[offset:] + attractions[:offset]
                attraction = self._select_candidate(
                    ordered_attractions,
                    previous_keys=previous_keys,
                    feedback=feedback,
                    keywords=("景点", "换"),
                )
            if attraction is not None:
                start_hour = 10
                minute = 30 if (day_number == 1 and transport is not None) else 0
                start = datetime.combine(day_date, time(start_hour, minute), tzinfo=CHINA_TZ)
                end = start + timedelta(hours=2)
                items.append(
                    self._item_from_candidate(
                        attraction,
                        item_id=f"attraction-{revision}-{day_number}-{attraction.external_id}",
                        kind=ItineraryItemType.ATTRACTION,
                        title=attraction.name,
                        start_at=start,
                        end_at=end,
                        city=attraction.city or city,
                    )
                )
            else:
                fallback_city = city or (destinations[0] if destinations else "目的地")
                start = datetime.combine(day_date, time(9, 30), tzinfo=CHINA_TZ)
                end = datetime.combine(day_date, time(11, 30), tzinfo=CHINA_TZ)
                items.append(
                    ItineraryItem(
                        item_id=f"free-{revision}-{day_number}",
                        kind=ItineraryItemType.FREE_TIME,
                        title=f"{fallback_city}自由活动",
                        start_at=start,
                        end_at=end,
                        city=fallback_city,
                        information_status=InformationStatus.USER_PROVIDED,
                    )
                )

            if foods:
                food = foods[(index + shift) % len(foods)]
                meal_start = datetime.combine(day_date, time(12, 30), tzinfo=CHINA_TZ)
                items.append(
                    self._item_from_candidate(
                        food,
                        item_id=f"meal-{revision}-{day_number}-{food.external_id}",
                        kind=ItineraryItemType.MEAL,
                        title=food.name,
                        start_at=meal_start,
                        end_at=meal_start + timedelta(hours=1),
                        city=food.city or city,
                    )
                )

            if day_number == 1 and hotel is not None:
                items.append(
                    self._item_from_candidate(
                        hotel,
                        item_id=f"hotel-{revision}-{hotel.external_id}",
                        kind=ItineraryItemType.HOTEL,
                        title=hotel.name,
                        start_at=datetime.combine(day_date, time(15, 0), tzinfo=CHINA_TZ),
                        end_at=datetime.combine(day_date, time(15, 30), tzinfo=CHINA_TZ),
                        city=hotel.city or city,
                    )
                )

            if day_number == len(day_dates) and return_transport is not None:
                departure = _candidate_clock(return_transport, "departure_time") or time(16, 0)
                arrival = _candidate_clock(return_transport, "arrival_time") or time(18, 0)
                items.append(
                    self._item_from_candidate(
                        return_transport,
                        item_id=f"return-transport-{revision}-{return_transport.external_id}",
                        kind=ItineraryItemType.TRANSPORT,
                        title=f"返程 {return_transport.name}",
                        start_at=datetime.combine(day_date, departure, tzinfo=CHINA_TZ),
                        end_at=datetime.combine(day_date, arrival, tzinfo=CHINA_TZ),
                        city=return_transport.city or city,
                    )
                )

            title = city or ""
            days.append(
                ItineraryDay(
                    day=day_number,
                    date=day_date,
                    title=title,
                    items=items,
                    notes=[],
                )
            )

        weather_forecasts = extract_weather_forecasts(evidence)
        indoor_options = _collect_indoor_options(usable, evidence, evidence_by_id)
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

        travelers = constraints.travelers or task.travelers or 1
        budget_lines: list[BudgetLine] = []
        category_for_kind = {
            ItineraryItemType.TRANSPORT: BudgetCategory.TRANSPORTATION,
            ItineraryItemType.HOTEL: BudgetCategory.ACCOMMODATION,
            ItineraryItemType.TICKET: BudgetCategory.TICKETS,
            ItineraryItemType.ATTRACTION: BudgetCategory.TICKETS,
            ItineraryItemType.MEAL: BudgetCategory.FOOD,
        }
        for day in days:
            for item in day.items:
                category = category_for_kind.get(item.kind)
                if category is None:
                    continue
                quantity = (
                    max(1, date_range.nights)
                    if item.kind is ItineraryItemType.HOTEL
                    else travelers
                    if item.kind
                    in {
                        ItineraryItemType.TRANSPORT,
                        ItineraryItemType.ATTRACTION,
                        ItineraryItemType.TICKET,
                        ItineraryItemType.MEAL,
                    }
                    else 1
                )
                budget_lines.append(
                    BudgetLine(
                        category=category,
                        label=item.title,
                        amount=item.cost if item.cost_known else 0.0,
                        quantity=quantity,
                        source_item_id=item.item_id,
                        information_status=item.information_status,
                        cost_known=item.cost_known,
                    )
                )

        limit = (
            constraints.budget_range.max_amount
            if constraints.budget_range is not None
            else task.budget_range.max_amount
            if task.budget_range is not None
            else None
        )
        currency = (
            constraints.budget_range.currency
            if constraints.budget_range is not None
            else "CNY"
        )
        budget = calculate_budget(
            budget_lines,
            travelers=travelers,
            limit=limit,
            currency=currency,
        )
        assumptions = list(request.default_assumptions)
        assumptions.append("交通、酒店与门票均未预订，价格为查询结果，出行前需再次确认。")
        risks: list[str] = []
        pending: list[str] = []
        for day in days:
            for item in day.items:
                if item.information_status is not InformationStatus.LIVE_VERIFIED:
                    info_label = _PLANNER_INFO_LABELS.get(
                        item.information_status,
                        "待确认",
                    )
                    pending.append(
                        f"{item.title} 的信息为{info_label}，请出行前确认"
                    )
        if any(
            item.status in {EvidenceStatus.CACHED, EvidenceStatus.ESTIMATED}
            for item in evidence
        ):
            risks.append("部分证据来自缓存或估算，请以出行前实时查询为准。")

        reminders: list[str] = []
        existing_reminders = [*risks, *pending]

        def _add_reminder(message: str, marker: str) -> None:
            if any(marker in item for item in existing_reminders) or any(
                marker in item for item in reminders
            ):
                return
            reminders.append(message)

        if budget.unconfirmed_count > 0:
            preview_labels = budget.unconfirmed_labels[:5]
            preview = "、".join(preview_labels)
            if len(budget.unconfirmed_labels) > 5:
                preview += " 等"
            detail = f"：{preview}" if preview else ""
            _add_reminder(
                f"以下 {budget.unconfirmed_count} 项费用待确认，"
                f"当前预算仅统计已知费用与已知免费项目{detail}。",
                "费用待确认，当前预算仅统计",
            )
        if weather_evidence_exists(evidence):
            coverage = summarize_weather_dates(evidence)
            if not coverage.has_dates:
                _add_reminder(
                    "天气证据未提供可解析日期，无法确认是否覆盖出行日期，请出行前再次确认。",
                    "天气证据未提供可解析日期",
                )
            elif not coverage.overlaps(date_range):
                _add_reminder(
                    f"出行日期内暂无天气预报（当前仅有 {coverage.range_text}），"
                    "请出行前再次确认。",
                    "出行日期内暂无天气预报",
                )
        for day in days:
            if not day.weather_backups:
                continue
            if any(backup.is_fallback_missing for backup in day.weather_backups):
                weather_message = (
                    f"第 {day.day} 天有雨，但当前证据中暂无合适室内备选，"
                    "请出行前确认或调整行程。"
                )
            else:
                weather_message = (
                    f"第 {day.day} 天有雨，已提供室内备选，请确认开放时间与预约。"
                )
            _add_reminder(weather_message, f"第 {day.day} 天有雨")

        attraction_names: list[str] = []
        for day in days:
            for item in day.items:
                if item.kind not in {
                    ItineraryItemType.ATTRACTION,
                    ItineraryItemType.TICKET,
                }:
                    continue
                linked = [
                    evidence_by_id[evidence_id]
                    for evidence_id in item.evidence_ids
                    if evidence_id in evidence_by_id
                ]
                if not any(
                    _evidence_has_attraction_info(evidence_item)
                    for evidence_item in linked
                ):
                    attraction_names.append(item.title)
        unique_attractions = _unique_names(attraction_names)
        if unique_attractions:
            attraction_message = (
                "以下景点开放时间/预约要求待确认，请出行前核实："
                f"{_preview_names(unique_attractions)}"
            )
            if any(
                keyword in name
                for name in unique_attractions
                for keyword in _MUSEUM_KEYWORDS
            ):
                attraction_message += (
                    "；博物馆/纪念馆等场馆可能需要预约，请以官方要求为准"
                )
            _add_reminder(attraction_message, "开放时间/预约要求待确认")

        hotel_names = _unique_names(
            [
                item.title
                for day in days
                for item in day.items
                if item.kind is ItineraryItemType.HOTEL
            ]
        )
        if hotel_names:
            _add_reminder(
                "酒店房型、是否含税、取消政策与最终价格待确认，"
                f"请通过预订链接核实：{_preview_names(hotel_names)}",
                "酒店房型、是否含税、取消政策与最终价格待确认",
            )

        unknown_transport_names = _unique_names(
            [
                item.title
                for day in days
                for item in day.items
                if item.kind is ItineraryItemType.TRANSPORT and not item.cost_known
            ]
        )
        if unknown_transport_names:
            _add_reminder(
                "城际交通票价、余票及座席信息待确认，"
                f"请以 12306 或承运方为准：{_preview_names(unknown_transport_names)}",
                "城际交通票价、余票及座席信息待确认",
            )

        base_pending: list[str] = []
        for pending_item in pending:
            if pending_item not in base_pending:
                base_pending.append(pending_item)
        final_pending = base_pending[: max(0, 10 - len(reminders))]
        for reminder in reminders:
            if reminder not in final_pending:
                final_pending.append(reminder)
            if reminder not in risks:
                risks.append(reminder)
        pending = final_pending[:10]

        notes = list(private.repair_notes)
        if feedback:
            notes.append(f"根据用户反馈调整：{feedback}")
        itinerary = Itinerary(
            trip_id=previous.trip_id if previous is not None else trip_id_for_request(request),
            revision=revision,
            title=f"{'、'.join(destinations)} {len(day_dates)} 日行程",
            origin=constraints.origin or task.origin,
            destinations=list(destinations),
            date_range=date_range,
            days=days,
            budget=budget,
            assumptions=assumptions,
            risks=risks,
            pending_confirmations=pending[:10],
            change_reason=change_reason,
        )
        itinerary = repair_schedule(
            itinerary,
            evidence=evidence,
            pace=constraints.pace or Pace.BALANCED,
        )
        if notes:
            itinerary = itinerary.model_copy(update={"risks": [*itinerary.risks, *notes]})
        private.draft_itinerary = itinerary
        return AgentResult(
            agent=AgentRole.PLANNER,
            status=AgentStatus.SUCCESS,
            itinerary=itinerary,
            next_node="validate",
            warnings=list(private.repair_notes),
        )

    def prepare_repair(
        self,
        request: TravelRequest,
        task: ResearchTask | None,
        validation: ValidationReport | None,
        approval: ApprovalState | None,
        evidence: list[Evidence],
        candidates: list[Candidate],
        *,
        next_revision: int,
    ) -> AgentResult:
        """Plan a targeted repair and decide which capabilities need re-querying."""

        del evidence, candidates, next_revision
        base_result = self.plan_research(request)
        base_task = base_result.research_task
        if base_task is None:
            return AgentResult(
                agent=AgentRole.PLANNER,
                status=AgentStatus.NEEDS_INPUT,
                clarification_questions=base_result.clarification_questions,
                next_node="clarify",
            )

        rejection = (
            approval is not None
            and approval.status is ApprovalStatus.REJECTED
            and bool(approval.feedback)
        )
        missing_capabilities: list[Capability] = []
        if (
            not rejection
            and validation is not None
            and validation.status is not ValidationStatus.PASS
        ):
            for gap in validation.evidence_gaps:
                if gap.capability is not None and gap.capability not in missing_capabilities:
                    missing_capabilities.append(gap.capability)
            for issue in validation.hard_errors:
                if issue.code in {"weather_missing", "weather_stale", "weather_unavailable"}:
                    if Capability.WEATHER not in missing_capabilities:
                        missing_capabilities.append(Capability.WEATHER)
        if rejection and approval is not None and approval.feedback:
            for capability in _capabilities_for_feedback(approval.feedback):
                if capability not in missing_capabilities:
                    missing_capabilities.append(capability)

        repair_task = base_task.model_copy(
            update={"required_capabilities": missing_capabilities}
        )
        warnings: list[str] = []
        if rejection and approval is not None and approval.feedback:
            warnings.append(approval.feedback)
        elif validation is not None:
            warnings.extend(validation.suggested_actions)
        if task is not None:
            warnings.append(f"修复基于原查询计划 {task.task_id}")
        return AgentResult(
            agent=AgentRole.PLANNER,
            status=AgentStatus.SUCCESS,
            research_task=repair_task,
            next_node="research" if missing_capabilities else "plan",
            warnings=warnings,
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _usable_candidates(
        self,
        candidates: Sequence[Candidate],
        evidence_by_id: dict[str, Evidence],
        *,
        now: datetime,
    ) -> list[Candidate]:
        usable: list[Candidate] = []
        for candidate in candidates:
            if not candidate.evidence_ids:
                continue
            linked: list[Evidence] = []
            missing = False
            for evidence_id in candidate.evidence_ids:
                referenced = evidence_by_id.get(evidence_id)
                if referenced is None:
                    missing = True
                    break
                linked.append(referenced)
            if missing or not linked:
                continue
            if any(
                item.status in {EvidenceStatus.UNAVAILABLE, EvidenceStatus.CONFLICTING}
                or is_stale(item, now=now)
                or item.data.get("closed") is True
                or item.data.get("open") is False
                for item in linked
            ):
                continue
            usable.append(candidate)
        return usable

    def _select_candidate(
        self,
        ordered: Sequence[Candidate],
        *,
        previous_keys: set[tuple[str, str]],
        feedback: str | None,
        keywords: tuple[str, ...],
    ) -> Candidate | None:
        if not ordered:
            return None
        if feedback and any(keyword in feedback for keyword in keywords):
            for candidate in ordered:
                if (candidate.provider, candidate.external_id) not in previous_keys:
                    return candidate
            if len(ordered) > 1:
                return ordered[1]
        return ordered[0]

    def _item_from_candidate(
        self,
        candidate: Candidate,
        *,
        item_id: str,
        kind: ItineraryItemType,
        title: str,
        start_at: datetime,
        end_at: datetime,
        city: str | None,
    ) -> ItineraryItem:
        if candidate.price is None:
            cost = 0.0
            cost_known = False
        else:
            cost = candidate.price
            cost_known = True
        return ItineraryItem(
            item_id=item_id,
            kind=kind,
            title=title or candidate.name,
            start_at=start_at,
            end_at=end_at,
            city=city or candidate.city,
            location=candidate.summary or None,
            provider=candidate.provider,
            external_id=candidate.external_id,
            evidence_ids=list(candidate.evidence_ids),
            information_status=candidate.information_status,
            booking_status=candidate.booking_status,
            cost=cost,
            cost_known=cost_known,
            currency=candidate.currency,
            source_url=candidate.source_url,
            action_url=candidate.action_url,
            link_type=candidate.link_type,
        )
