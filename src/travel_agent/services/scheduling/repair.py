"""Deterministic itinerary sorting, repair and schedule construction."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, time, timedelta, tzinfo

from travel_agent.domain.enums import Pace
from travel_agent.domain.models import (
    Budget,
    Evidence,
    Itinerary,
    ItineraryDay,
    ItineraryItem,
)
from travel_agent.services.scheduling.models import (
    CHINA_TZ,
    OpeningWindow,
    ScheduleOptions,
    normalize_datetime,
    resolve_timezone,
)
from travel_agent.services.scheduling.opening_hours import (
    _local_minute_of_day,
    _opening_info,
)


def sort_itinerary_items(itinerary: Itinerary) -> Itinerary:
    """Return a copy with days sorted by day number and items by start time."""

    sorted_days: list[ItineraryDay] = []
    for day in sorted(itinerary.days, key=lambda item: (item.day, item.date)):
        items = sorted(
            day.items,
            key=lambda item: (normalize_datetime(item.start_at, CHINA_TZ), item.item_id),
        )
        sorted_days.append(day.model_copy(update={"items": items}))
    return itinerary.model_copy(update={"days": sorted_days})


def _next_opening_start(
    earliest: datetime,
    duration: timedelta,
    windows: Sequence[OpeningWindow],
    last_entry: int | None,
    tz: tzinfo,
) -> datetime:
    local_earliest = normalize_datetime(earliest, tz)
    base_date = local_earliest.date()
    day_start = datetime.combine(base_date, time.min).replace(tzinfo=tz)
    earliest_minute = _local_minute_of_day(local_earliest, base_date, tz)
    duration_minutes = duration.total_seconds() / 60
    for window in sorted(windows, key=lambda item: item.open_minute):
        candidate_minute = max(earliest_minute, float(window.open_minute))
        max_start = window.close_minute - duration_minutes
        if candidate_minute > max_start + 1e-6:
            continue
        entry_limit = last_entry
        if entry_limit is None:
            entry_limit = window.last_entry_minute
        if entry_limit is not None and candidate_minute > entry_limit + 1e-6:
            continue
        return day_start + timedelta(minutes=candidate_minute)
    return local_earliest


def repair_schedule(
    itinerary: Itinerary,
    *,
    evidence: Sequence[Evidence] = (),
    pace: Pace = Pace.BALANCED,
    options: ScheduleOptions | None = None,
) -> Itinerary:
    """Produce a simple deterministic repair by sorting and shifting items.

    Items are sorted by start time, overlaps are removed by shifting later items
    after the previous item plus buffer padding, and opening-hour gaps are
    moved to the next feasible opening window on the same day.
    """

    opts = options or ScheduleOptions()
    tz = resolve_timezone(opts.timezone)
    evidence_by_id = {item.evidence_id: item for item in evidence}
    padding = timedelta(
        minutes=max(opts.min_transition_buffer_minutes, opts.transport_buffer_minutes)
    )
    repaired_days: list[ItineraryDay] = []
    for day in sorted(itinerary.days, key=lambda item: (item.day, item.date)):
        ordered = sorted(
            day.items,
            key=lambda item: (normalize_datetime(item.start_at, tz), item.item_id),
        )
        new_items: list[ItineraryItem] = []
        cursor: datetime | None = None
        for item in ordered:
            start = normalize_datetime(item.start_at, tz)
            if item.end_at is not None:
                end = normalize_datetime(item.end_at, tz)
                duration = max(end - start, timedelta(0))
                has_end = True
            else:
                duration = timedelta(0)
                has_end = False
            earliest = start if cursor is None or start >= cursor else cursor
            windows, closed, last_entry = _opening_info(item, evidence_by_id)
            if windows and not closed:
                earliest = _next_opening_start(
                    earliest,
                    duration,
                    windows,
                    last_entry,
                    tz,
                )
            if cursor is not None and earliest < cursor:
                earliest = cursor
            new_end = earliest + duration if has_end else None
            new_items.append(
                item.model_copy(
                    update={
                        "start_at": earliest,
                        "end_at": new_end,
                    }
                )
            )
            active_end = new_end if new_end is not None else earliest
            cursor = active_end + padding
        repaired_days.append(day.model_copy(update={"items": new_items}))
    repaired = itinerary.model_copy(update={"days": repaired_days})
    _ = pace  # Pace is accepted for API symmetry with schedule validation.
    return repaired


def _align_to_day(item: ItineraryItem, day_date: date, tz: tzinfo) -> ItineraryItem:
    start = normalize_datetime(item.start_at, tz)
    aligned_start = datetime(
        day_date.year,
        day_date.month,
        day_date.day,
        start.hour,
        start.minute,
        start.second,
        start.microsecond,
        tzinfo=tz,
    )
    aligned_end: datetime | None = None
    if item.end_at is not None:
        end = normalize_datetime(item.end_at, tz)
        aligned_end = aligned_start + (end - start)
    return item.model_copy(update={"start_at": aligned_start, "end_at": aligned_end})


def build_daily_schedule(
    day_date: date,
    items: Sequence[ItineraryItem],
    *,
    day: int = 1,
    title: str = "",
    evidence: Sequence[Evidence] = (),
    pace: Pace = Pace.BALANCED,
    options: ScheduleOptions | None = None,
) -> ItineraryDay:
    """Construct a feasible day schedule from items on a given calendar date."""

    opts = options or ScheduleOptions()
    tz = resolve_timezone(opts.timezone)
    aligned = [_align_to_day(item, day_date, tz) for item in items]
    draft = Itinerary(
        trip_id="schedule-preview",
        days=[
            ItineraryDay(
                day=day,
                date=day_date,
                title=title,
                items=aligned,
            )
        ],
        budget=Budget(),
    )
    repaired = repair_schedule(draft, evidence=evidence, pace=pace, options=opts)
    return repaired.days[0]


def build_schedule(
    day_date: date,
    items: Sequence[ItineraryItem],
    *,
    day: int = 1,
    title: str = "",
    evidence: Sequence[Evidence] = (),
    pace: Pace = Pace.BALANCED,
    options: ScheduleOptions | None = None,
) -> ItineraryDay:
    """Alias wrapper for :func:`build_daily_schedule`."""

    return build_daily_schedule(
        day_date,
        items,
        day=day,
        title=title,
        evidence=evidence,
        pace=pace,
        options=options,
    )
