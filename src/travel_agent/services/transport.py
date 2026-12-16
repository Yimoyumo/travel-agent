"""Deterministic transport helpers for daily legs and return-trip buffers."""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from travel_agent.domain.enums import ItineraryItemType
from travel_agent.domain.models import (
    DomainModel,
    Itinerary,
    ItineraryItem,
    TravelLeg,
)
from travel_agent.services.scheduler import ScheduleOptions, normalize_datetime


class ReturnBufferInfo(DomainModel):
    """Computed gap and route duration between last activity and return trip."""

    last_activity_title: str = Field(min_length=1)
    last_activity_end: datetime
    return_item_id: str = Field(min_length=1)
    return_title: str = Field(min_length=1)
    return_departure: datetime
    gap_minutes: float
    buffer_minutes: int = Field(ge=0)
    route_duration_minutes: float | None = Field(default=None, ge=0)
    is_tight: bool = False
    message: str = ""


def _format_minutes(value: float) -> str:
    rounded = round(float(value), 1)
    if abs(rounded - round(rounded)) < 0.05:
        return str(int(round(rounded)))
    return f"{rounded:.1f}"


def _is_return_transport(item: ItineraryItem) -> bool:
    if item.kind is not ItineraryItemType.TRANSPORT:
        return False
    item_id = item.item_id.casefold()
    if "return" in item_id:
        return True
    return any(marker in item.title for marker in ("返程", "回程"))


def _find_return_transport(
    items: list[ItineraryItem],
    *,
    last_day_number: int,
) -> ItineraryItem | None:
    ordered = sorted(
        items,
        key=lambda item: normalize_datetime(item.start_at),
    )
    transports = [
        item for item in ordered if item.kind is ItineraryItemType.TRANSPORT
    ]
    marked = [item for item in transports if _is_return_transport(item)]
    if marked:
        return marked[-1]
    if last_day_number > 1 and transports:
        return transports[-1]
    if len(transports) >= 2:
        return transports[-1]
    return None


def _find_last_activity(
    items: list[ItineraryItem],
    return_departure: datetime,
) -> ItineraryItem | None:
    candidates = [
        item
        for item in items
        if item.kind is not ItineraryItemType.TRANSPORT
        and normalize_datetime(item.start_at) < normalize_datetime(return_departure)
    ]
    if not candidates:
        return None
    return max(
        candidates,
        key=lambda item: normalize_datetime(item.end_at or item.start_at),
    )


def _find_last_station_leg(
    legs: list[TravelLeg],
    return_item: ItineraryItem,
) -> TravelLeg | None:
    matching = [leg for leg in legs if leg.to_item_id == return_item.item_id]
    if matching:
        return matching[-1]
    return legs[-1] if legs else None


def analyze_return_buffer(
    itinerary: Itinerary,
    *,
    options: ScheduleOptions | None = None,
) -> ReturnBufferInfo | None:
    """Analyze the gap between the last activity and the return transport."""

    if not itinerary.days:
        return None
    opts = options or ScheduleOptions()
    last_day = max(itinerary.days, key=lambda day: (day.day, day.date))
    return_item = _find_return_transport(
        list(last_day.items),
        last_day_number=last_day.day,
    )
    if return_item is None:
        return None
    last_activity = _find_last_activity(list(last_day.items), return_item.start_at)
    if last_activity is None:
        return None

    return_departure = normalize_datetime(return_item.start_at)
    last_activity_end = normalize_datetime(
        last_activity.end_at or last_activity.start_at
    )
    gap_minutes = (return_departure - last_activity_end).total_seconds() / 60.0
    buffer_minutes = opts.transport_buffer_minutes
    leg = _find_last_station_leg(list(last_day.transit_legs), return_item)
    route_duration = leg.duration_minutes if leg is not None else None
    is_tight = gap_minutes < buffer_minutes or (
        route_duration is not None and gap_minutes < route_duration + buffer_minutes
    )

    last_time = last_activity_end.strftime("%H:%M")
    return_time = return_departure.strftime("%H:%M")
    gap_text = _format_minutes(gap_minutes)
    if is_tight:
        if route_duration is not None:
            message = (
                f"返程前时间偏紧：最后活动 {last_time} 结束，返程 {return_time} 发车，"
                f"仅间隔 {gap_text} 分钟；预计到站耗时 "
                f"{_format_minutes(route_duration)} 分钟且需预留 {buffer_minutes} 分钟缓冲，"
                "请确认或提前返程。"
            )
        else:
            message = (
                f"返程前时间偏紧：最后活动 {last_time} 结束，返程 {return_time} 发车，"
                f"仅间隔 {gap_text} 分钟；至少需预留 {buffer_minutes} 分钟缓冲，"
                "且到站交通耗时待确认，请确认或提前返程。"
            )
    elif route_duration is not None:
        message = (
            f"返程缓冲：最后活动 {last_time} 结束，返程 {return_time} 发车，"
            f"已预留约 {gap_text} 分钟（预计最后一段到站约 "
            f"{_format_minutes(route_duration)} 分钟，最低缓冲 {buffer_minutes} 分钟），"
            "请以出行当天交通为准。"
        )
    else:
        message = (
            f"返程缓冲：最后活动 {last_time} 结束，返程 {return_time} 发车，"
            f"已预留约 {gap_text} 分钟（最低缓冲 {buffer_minutes} 分钟，"
            "到站交通耗时待确认）。"
        )

    return ReturnBufferInfo(
        last_activity_title=last_activity.title,
        last_activity_end=last_activity_end,
        return_item_id=return_item.item_id,
        return_title=return_item.title,
        return_departure=return_departure,
        gap_minutes=gap_minutes,
        buffer_minutes=buffer_minutes,
        route_duration_minutes=route_duration,
        is_tight=is_tight,
        message=message,
    )


__all__ = ["ReturnBufferInfo", "analyze_return_buffer"]
