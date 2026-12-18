"""Deterministic application of bounded ReAct repair proposals."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, time, timedelta

from travel_agent.agents.planner.common import _candidate_clock, sanitize_agent_note
from travel_agent.agents.planner.reminders import build_risks_and_pending
from travel_agent.agents.planner.repair_models import (
    RepairOperation,
    RepairProposal,
)
from travel_agent.core.geo import coordinates_from_mapping
from travel_agent.core.links import sanitize_public_url
from travel_agent.core.text import clean_text
from travel_agent.core.time import utc_now
from travel_agent.domain.enums import (
    BudgetCategory,
    CandidateType,
    ItineraryItemType,
    PriceBasis,
    RepairOperationType,
)
from travel_agent.domain.models import (
    Budget,
    BudgetLine,
    Candidate,
    Evidence,
    Itinerary,
    ItineraryDay,
    ItineraryItem,
    TravelRequest,
    WeatherBackup,
)
from travel_agent.domain.protocols import ResearchTask
from travel_agent.services.budget import calculate_budget
from travel_agent.services.scheduler import CHINA_TZ, normalize_datetime
from travel_agent.services.weather import extract_weather_forecasts, is_rainy_weather

_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_ADDRESS_KEYS: tuple[str, ...] = (
    "address",
    "formatted_address",
    "addr",
    "address_text",
)

_CATEGORY_FOR_KIND = {
    ItineraryItemType.TRANSPORT: BudgetCategory.TRANSPORTATION,
    ItineraryItemType.HOTEL: BudgetCategory.ACCOMMODATION,
    ItineraryItemType.TICKET: BudgetCategory.TICKETS,
    ItineraryItemType.ATTRACTION: BudgetCategory.TICKETS,
    ItineraryItemType.MEAL: BudgetCategory.FOOD,
}


@dataclass(slots=True)
class RepairApplication:
    """Result of applying one repair proposal deterministically."""

    itinerary: Itinerary
    warnings: list[str]
    applied_operations: int


def _parse_hm(value: str) -> time | None:
    """Parse a flexible HH:MM clock string into a time object."""

    match = _TIME_RE.match(value.strip())
    if match is None:
        return None
    return time(int(match.group(1)), int(match.group(2)))


def _candidate_ref(candidate: Candidate) -> str:
    """Return the stable prompt reference for a candidate."""

    return f"{candidate.provider}:{candidate.external_id}"


def _candidate_index(candidates: Sequence[Candidate]) -> dict[str, Candidate]:
    """Index candidates by stable provider:external_id reference."""

    return {_candidate_ref(candidate): candidate for candidate in candidates}


def _candidate_address(
    candidate: Candidate,
    evidence_by_id: Mapping[str, Evidence],
) -> str | None:
    """Extract the best available address for a candidate."""

    address = clean_text(candidate.data.get("address"))
    if address is not None:
        return address
    for evidence_id in candidate.evidence_ids:
        evidence = evidence_by_id.get(evidence_id)
        if evidence is None:
            continue
        for key in _ADDRESS_KEYS:
            address = clean_text(evidence.data.get(key))
            if address is not None:
                return address
    return None


def _candidate_in_itinerary(
    days: Sequence[ItineraryDay],
    candidate: Candidate,
) -> str | None:
    """Return the title of an itinerary item duplicating this candidate."""

    target_name = clean_text(candidate.name) or ""
    for day in days:
        for item in day.items:
            if (
                item.provider == candidate.provider
                and item.external_id == candidate.external_id
            ):
                return item.title
            if target_name and (clean_text(item.title) or "") == target_name:
                return item.title
    return None


def _kind_for_candidate(candidate: Candidate) -> ItineraryItemType:
    """Infer a sensible itinerary item kind from a candidate category."""

    match candidate.category:
        case CandidateType.HOTEL:
            return ItineraryItemType.HOTEL
        case CandidateType.ATTRACTION:
            return ItineraryItemType.ATTRACTION
        case CandidateType.INTERCITY_TRANSPORT | CandidateType.LOCAL_TRANSPORT:
            return ItineraryItemType.TRANSPORT
        case CandidateType.TICKET:
            return ItineraryItemType.TICKET
        case _:
            return ItineraryItemType.OTHER


def _item_from_candidate(
    candidate: Candidate,
    *,
    item_id: str,
    kind: ItineraryItemType,
    title: str,
    start_at: datetime,
    end_at: datetime | None,
    city: str | None,
) -> ItineraryItem:
    """Create or replace an itinerary item from a normalized candidate."""

    coords = coordinates_from_mapping(candidate.data)
    lowest_room_price = (
        candidate.category is CandidateType.HOTEL
        and candidate.data.get("price_basis") == PriceBasis.LOWEST_ROOM_TYPE.value
    )
    if candidate.price is None or lowest_room_price:
        cost = 0.0
        cost_known = False
    else:
        cost = candidate.price
        cost_known = True
    notes: list[str] = []
    if lowest_room_price and candidate.price is not None:
        notes.append(
            f"平台返回的 {candidate.price:g} 元为最低价房型起价（可能为床位房），"
            "需核实是否整间、可入住人数、是否含税及取消政策后再确认。"
        )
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
        source_url=sanitize_public_url(candidate.source_url),
        action_url=sanitize_public_url(candidate.action_url),
        link_type=candidate.link_type,
        latitude=coords[1] if coords is not None else None,
        longitude=coords[0] if coords is not None else None,
        notes=notes,
    )


def _find_day(days: Sequence[ItineraryDay], day_number: int | None) -> int | None:
    """Return the index of a day by its 1-based day number."""

    if day_number is None:
        return None
    for index, day in enumerate(days):
        if day.day == day_number:
            return index
    return None


def _find_item(days: Sequence[ItineraryDay], item_id: str) -> tuple[int, int] | None:
    """Locate an item by id across all days."""

    for day_index, day in enumerate(days):
        for item_index, item in enumerate(day.items):
            if item.item_id == item_id:
                return day_index, item_index
    return None


def _resolve_item_alias(item_id: str, item_id_map: Mapping[str, str]) -> str:
    """Resolve an item id through replacements already applied in this proposal."""

    seen: set[str] = set()
    resolved = item_id
    while resolved in item_id_map and resolved not in seen:
        seen.add(resolved)
        resolved = item_id_map[resolved]
    return resolved


def _new_item_id(
    days: Sequence[ItineraryDay],
    candidate: Candidate,
    kind: ItineraryItemType,
    *,
    next_revision: int,
    current_item_id: str | None = None,
) -> str:
    """Create a revision-scoped unique item id for an added/replaced item."""

    existing_ids = {
        item.item_id
        for day in days
        for item in day.items
        if item.item_id != current_item_id
    }
    base = f"repair-{next_revision}-{kind.value}-{candidate.external_id}"
    item_id = base
    suffix = 2
    while item_id in existing_ids:
        item_id = f"{base}-{suffix}"
        suffix += 1
    return item_id


def _transport_times(
    day: ItineraryDay,
    item: ItineraryItem,
    candidate: Candidate,
) -> tuple[datetime, datetime | None]:
    """Choose replacement transport times from candidate data or old item."""

    old_start = normalize_datetime(item.start_at, CHINA_TZ)
    old_end = normalize_datetime(item.end_at, CHINA_TZ) if item.end_at is not None else None
    departure = _candidate_clock(candidate, "departure_time")
    arrival = _candidate_clock(candidate, "arrival_time")
    if departure is None and arrival is None:
        return item.start_at, item.end_at
    start_clock = departure if departure is not None else old_start.time()
    start_at = datetime.combine(day.date, start_clock, tzinfo=CHINA_TZ)
    if arrival is not None:
        end_at = datetime.combine(day.date, arrival, tzinfo=CHINA_TZ)
        if end_at < start_at:
            end_at += timedelta(days=1)
    elif old_end is not None:
        end_at = start_at + (old_end - old_start)
    else:
        end_at = None
    return start_at, end_at


def _remap_transit_legs(days: list[ItineraryDay], old_id: str, new_id: str) -> None:
    """Update transit leg item references after an item id replacement."""

    for day_index, day in enumerate(days):
        if not any(
            leg.from_item_id == old_id or leg.to_item_id == old_id
            for leg in day.transit_legs
        ):
            continue
        legs = [
            leg.model_copy(
                update={
                    "from_item_id": new_id if leg.from_item_id == old_id else leg.from_item_id,
                    "to_item_id": new_id if leg.to_item_id == old_id else leg.to_item_id,
                }
            )
            for leg in day.transit_legs
        ]
        days[day_index] = day.model_copy(update={"transit_legs": legs})


def _day_items_with(
    day: ItineraryDay,
    *,
    index: int | None = None,
    item: ItineraryItem | None = None,
) -> list[ItineraryItem]:
    """Return a copy of day items with one item replaced or appended."""

    items = list(day.items)
    if index is None:
        if item is not None:
            items.append(item)
        return items
    if item is None:
        if 0 <= index < len(items):
            items.pop(index)
        return items
    if 0 <= index < len(items):
        items[index] = item
    return items


def _rebuild_budget(
    itinerary: Itinerary,
    request: TravelRequest,
    task: ResearchTask,
) -> Budget:
    """Recompute the budget deterministically after itinerary edits."""

    constraints = request.constraints
    date_range = itinerary.date_range or constraints.date_range or task.date_range
    nights = date_range.nights if date_range is not None else 0
    travelers = constraints.travelers or task.travelers or 1
    lines: list[BudgetLine] = []
    for day in itinerary.days:
        for item in day.items:
            category = _CATEGORY_FOR_KIND.get(item.kind)
            if category is None:
                continue
            quantity = (
                max(1, nights)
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
            lines.append(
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
    if constraints.budget_range is not None:
        limit: float | None = constraints.budget_range.max_amount
        currency = constraints.budget_range.currency
    elif task.budget_range is not None:
        limit = task.budget_range.max_amount
        currency = task.budget_range.currency
    else:
        limit = itinerary.budget.limit
        currency = itinerary.budget.currency
    return calculate_budget(
        lines,
        travelers=travelers,
        limit=limit,
        currency=currency or "CNY",
        notes=itinerary.budget.notes,
    )


def _resolve_candidate(
    op: RepairOperation,
    candidate_by_ref: Mapping[str, Candidate],
    evidence_by_id: Mapping[str, Evidence],
    warnings: list[str],
    *,
    index: int,
) -> Candidate | None:
    """Resolve one operation's candidate reference or record a warning."""

    ref = (op.candidate_ref or "").strip()
    candidate = candidate_by_ref.get(ref)
    if candidate is None:
        warnings.append(f"修复操作 {index} 引用了不存在的候选: {ref or '<empty>'}")
        return None
    if not any(evidence_id in evidence_by_id for evidence_id in candidate.evidence_ids):
        warnings.append(f"修复操作 {index} 的候选缺少可用证据: {ref}")
        return None
    return candidate


def _apply_operation(
    op: RepairOperation,
    *,
    index: int,
    days: list[ItineraryDay],
    candidate_by_ref: Mapping[str, Candidate],
    evidence_by_id: Mapping[str, Evidence],
    pending_notes: list[str],
    warnings: list[str],
    item_id_map: dict[str, str],
    next_revision: int,
) -> bool:
    """Apply one repair operation to ``days`` in place and report success."""

    if op.action is RepairOperationType.SHIFT_TIME:
        item_id = _resolve_item_alias(op.item_id or "", item_id_map)
        found = _find_item(days, item_id)
        if found is None:
            warnings.append(f"修复操作 {index} 找不到行程项: {item_id}")
            return False
        day_index, item_index = found
        day = days[day_index]
        item = day.items[item_index]
        start_time = _parse_hm(op.start_time or "")
        if start_time is None:
            warnings.append(f"修复操作 {index} 的 start_time 无效: {op.start_time}")
            return False
        old_start = normalize_datetime(item.start_at, CHINA_TZ)
        old_end = normalize_datetime(item.end_at, CHINA_TZ) if item.end_at is not None else None
        start_at = datetime.combine(day.date, start_time, tzinfo=CHINA_TZ)
        end_at: datetime | None
        if op.end_time:
            end_clock = _parse_hm(op.end_time)
            if end_clock is None:
                warnings.append(f"修复操作 {index} 的 end_time 无效: {op.end_time}")
                return False
            end_at = datetime.combine(day.date, end_clock, tzinfo=CHINA_TZ)
            if end_at < start_at:
                warnings.append(f"修复操作 {index} 的结束时间早于开始时间")
                return False
        elif old_end is not None:
            end_at = start_at + (old_end - old_start)
        else:
            end_at = None
        updated = item.model_copy(update={"start_at": start_at, "end_at": end_at})
        days[day_index] = day.model_copy(
            update={"items": _day_items_with(day, index=item_index, item=updated)}
        )
        return True

    if op.action is RepairOperationType.REPLACE_ITEM:
        candidate = _resolve_candidate(
            op,
            candidate_by_ref,
            evidence_by_id,
            warnings,
            index=index,
        )
        if candidate is None:
            return False
        original_item_id = op.item_id or ""
        item_id = _resolve_item_alias(original_item_id, item_id_map)
        found = _find_item(days, item_id)
        if found is None:
            warnings.append(f"修复操作 {index} 找不到行程项: {original_item_id}")
            return False
        day_index, item_index = found
        day = days[day_index]
        item = day.items[item_index]
        start_at = item.start_at
        end_at = item.end_at
        if item.kind is ItineraryItemType.TRANSPORT:
            start_at, end_at = _transport_times(day, item, candidate)
        new_item_id = _new_item_id(
            days,
            candidate,
            item.kind,
            next_revision=next_revision,
            current_item_id=item.item_id,
        )
        replacement = _item_from_candidate(
            candidate,
            item_id=new_item_id,
            kind=item.kind,
            title=candidate.name,
            start_at=start_at,
            end_at=end_at,
            city=(
                item.city or candidate.city
                if item.kind is ItineraryItemType.TRANSPORT
                else candidate.city or item.city
            ),
        )
        updated = replacement.model_copy(update={"notes": list(replacement.notes)})
        days[day_index] = day.model_copy(
            update={"items": _day_items_with(day, index=item_index, item=updated)}
        )
        item_id_map[original_item_id] = new_item_id
        item_id_map[item_id] = new_item_id
        _remap_transit_legs(days, item_id, new_item_id)
        return True

    if op.action is RepairOperationType.ADD_ITEM:
        target_day_index = _find_day(days, op.day)
        if target_day_index is None:
            warnings.append(f"修复操作 {index} 找不到第 {op.day} 天")
            return False
        candidate = _resolve_candidate(
            op,
            candidate_by_ref,
            evidence_by_id,
            warnings,
            index=index,
        )
        if candidate is None:
            return False
        start_time = _parse_hm(op.start_time or "")
        if start_time is None:
            warnings.append(f"修复操作 {index} 的 start_time 无效: {op.start_time}")
            return False
        day = days[target_day_index]
        start_at = datetime.combine(day.date, start_time, tzinfo=CHINA_TZ)
        if op.end_time:
            end_clock = _parse_hm(op.end_time)
            if end_clock is None:
                warnings.append(f"修复操作 {index} 的 end_time 无效: {op.end_time}")
                return False
            end_at = datetime.combine(day.date, end_clock, tzinfo=CHINA_TZ)
        else:
            end_at = start_at + timedelta(hours=1)
        if end_at < start_at:
            warnings.append(f"修复操作 {index} 的结束时间早于开始时间")
            return False
        kind = op.kind or _kind_for_candidate(candidate)
        item_id = _new_item_id(
            days,
            candidate,
            kind,
            next_revision=next_revision,
        )
        added = _item_from_candidate(
            candidate,
            item_id=item_id,
            kind=kind,
            title=candidate.name,
            start_at=start_at,
            end_at=end_at,
            city=candidate.city or day.title or None,
        )
        days[target_day_index] = day.model_copy(
            update={"items": _day_items_with(day, item=added)}
        )
        return True

    if op.action is RepairOperationType.REMOVE_ITEM:
        item_id = _resolve_item_alias(op.item_id or "", item_id_map)
        found = _find_item(days, item_id)
        if found is None:
            warnings.append(f"修复操作 {index} 找不到行程项: {item_id}")
            return False
        day_index, item_index = found
        day = days[day_index]
        days[day_index] = day.model_copy(
            update={
                "items": _day_items_with(day, index=item_index, item=None),
                "transit_legs": [
                    leg
                    for leg in day.transit_legs
                    if leg.from_item_id != item_id and leg.to_item_id != item_id
                ],
            }
        )
        return True

    if op.action is RepairOperationType.ADD_WEATHER_BACKUP:
        backup_day_index = _find_day(days, op.day)
        if backup_day_index is None:
            warnings.append(f"修复操作 {index} 找不到第 {op.day} 天")
            return False
        candidate = _resolve_candidate(
            op,
            candidate_by_ref,
            evidence_by_id,
            warnings,
            index=index,
        )
        if candidate is None:
            return False
        duplicate_title = _candidate_in_itinerary(days, candidate)
        if duplicate_title is not None:
            warnings.append(
                f"修复操作 {index} 忽略天气备选：候选 {candidate.name} "
                f"已在主行程中（{duplicate_title}），天气备选不能与主行程重复"
            )
            return False
        evidence_ids = [
            evidence_id
            for evidence_id in candidate.evidence_ids
            if evidence_id in evidence_by_id
        ]
        day = days[backup_day_index]
        forecast_weather = extract_weather_forecasts(list(evidence_by_id.values())).get(
            day.date
        )
        existing_weather = next(
            (backup.weather.strip() for backup in day.weather_backups if backup.weather.strip()),
            "",
        )
        weather_text = (forecast_weather or existing_weather).strip()
        if weather_text and not is_rainy_weather(weather_text):
            warnings.append(
                f"修复操作 {index} 忽略天气备选：第 {day.day} 天预报为 {weather_text}，非雨天"
            )
            return False
        if weather_text:
            reason = (
                f"第 {day.day} 天有雨，可优先安排室内备选 {candidate.name}，"
                "请确认开放时间与预约。"
            )
        else:
            reason = (
                f"第 {day.day} 天天气尚未确认，已预置室内备选 {candidate.name}，"
                "出行前按实际天气决定是否切换，请确认开放时间与预约。"
            )
        backup = WeatherBackup(
            day=day.day,
            date=day.date,
            weather=weather_text,
            backup_name=candidate.name,
            address=_candidate_address(candidate, evidence_by_id),
            reason=reason,
            evidence_ids=evidence_ids,
            source_url=candidate.source_url,
            is_fallback_missing=False,
        )
        backups = [
            existing
            for existing in day.weather_backups
            if not existing.is_fallback_missing and existing.backup_name != candidate.name
        ]
        backups.append(backup)
        days[backup_day_index] = day.model_copy(update={"weather_backups": backups})
        return True

    if op.action is RepairOperationType.ADD_NOTE:
        note = sanitize_agent_note(op.note or "")
        if not note:
            return False
        if op.item_id:
            resolved_item_id = _resolve_item_alias(op.item_id, item_id_map)
            found = _find_item(days, resolved_item_id)
            if found is None:
                warnings.append(f"修复操作 {index} 找不到行程项: {op.item_id}")
                return False
            day_index, item_index = found
            day = days[day_index]
            item = day.items[item_index]
            if note not in item.notes:
                updated = item.model_copy(update={"notes": [*item.notes, note]})
                days[day_index] = day.model_copy(
                    update={"items": _day_items_with(day, index=item_index, item=updated)}
                )
            return True
        if op.day is not None:
            note_day_index = _find_day(days, op.day)
            if note_day_index is None:
                warnings.append(f"修复操作 {index} 找不到第 {op.day} 天")
                return False
            day = days[note_day_index]
            if note not in day.notes:
                days[note_day_index] = day.model_copy(
                    update={"notes": [*day.notes, note]}
                )
            return True
        if note not in pending_notes:
            pending_notes.append(note)
        return True
    warnings.append(f"修复操作 {index} 使用了不支持的操作类型: {op.action}")
    return False


def apply_repair_proposal(
    proposal: RepairProposal,
    *,
    itinerary: Itinerary,
    evidence: Sequence[Evidence],
    candidates: Sequence[Candidate],
    request: TravelRequest,
    task: ResearchTask,
    next_revision: int,
    change_reason: str | None = None,
) -> RepairApplication:
    """Apply a repair proposal with strict reference checks and budget recompute."""

    days = [day.model_copy(deep=True) for day in itinerary.days]
    evidence_by_id = {item.evidence_id: item for item in evidence}
    candidate_by_ref = _candidate_index(candidates)
    pending_notes: list[str] = []
    warnings: list[str] = []
    item_id_map: dict[str, str] = {}
    applied = 0
    for index, operation in enumerate(proposal.operations, start=1):
        try:
            if _apply_operation(
                operation,
                index=index,
                days=days,
                candidate_by_ref=candidate_by_ref,
                evidence_by_id=evidence_by_id,
                pending_notes=pending_notes,
                warnings=warnings,
                item_id_map=item_id_map,
                next_revision=next_revision,
            ):
                applied += 1
        except Exception as exc:  # noqa: BLE001 - invalid proposal must not crash graph
            warnings.append(f"修复操作 {index} 应用异常: {exc}")
    if applied == 0:
        return RepairApplication(
            itinerary=itinerary,
            warnings=warnings,
            applied_operations=0,
        )
    draft = itinerary.model_copy(update={"days": days})
    budget = _rebuild_budget(draft, request, task)
    date_range = draft.date_range or request.constraints.date_range or task.date_range
    risks, pending = build_risks_and_pending(
        days,
        evidence,
        evidence_by_id,
        budget=budget,
        date_range=date_range,
    )
    for note in pending_notes:
        if note not in risks:
            risks.append(note)
        if note not in pending:
            pending.append(note)
    updated = itinerary.model_copy(
        update={
            "revision": next_revision,
            "days": days,
            "budget": budget,
            "risks": risks,
            "pending_confirmations": pending[:10],
            "change_reason": change_reason or proposal.summary or "ReAct 定向修复",
            "generated_at": utc_now(),
        }
    )
    validated = Itinerary.model_validate(updated.model_dump(mode="python"))
    return RepairApplication(
        itinerary=validated,
        warnings=warnings,
        applied_operations=applied,
    )


__all__ = ["RepairApplication", "apply_repair_proposal"]
