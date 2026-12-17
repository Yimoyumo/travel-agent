"""Compatibility facade for deterministic itinerary scheduling.

The implementation is organized under :mod:`travel_agent.services.scheduling`.
"""

from __future__ import annotations

from travel_agent.services.scheduling import (
    CHINA_TZ,
    OpeningWindow,
    ScheduleOptions,
    ScheduleReport,
    build_daily_schedule,
    build_schedule,
    check_daily_intensity,
    check_dates,
    check_opening_hours,
    check_overlaps,
    check_schedule,
    check_transport_buffers,
    normalize_datetime,
    parse_opening_hours,
    repair_schedule,
    resolve_timezone,
    sort_itinerary_items,
    suggest_schedule_fixes,
)

# Convenience aliases for callers using alternative naming.
validate_schedule = check_schedule
suggest_fixes = suggest_schedule_fixes

__all__ = [
    "CHINA_TZ",
    "OpeningWindow",
    "ScheduleOptions",
    "ScheduleReport",
    "build_daily_schedule",
    "build_schedule",
    "check_daily_intensity",
    "check_dates",
    "check_opening_hours",
    "check_overlaps",
    "check_schedule",
    "check_transport_buffers",
    "normalize_datetime",
    "parse_opening_hours",
    "repair_schedule",
    "resolve_timezone",
    "sort_itinerary_items",
    "suggest_fixes",
    "suggest_schedule_fixes",
    "validate_schedule",
]
