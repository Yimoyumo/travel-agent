"""Opening-hours parsing and evidence extraction helpers."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date, datetime, tzinfo
from typing import Any

from travel_agent.domain.models import Evidence, ItineraryItem
from travel_agent.services.scheduling.models import (
    CHINA_TZ,
    OpeningWindow,
    normalize_datetime,
)

_TIME_RANGE_RE = re.compile(
    r"(\d{1,2})[:：](\d{2})\s*[-–—~〜至到]\s*(\d{1,2})[:：](\d{2})"
)
_TIME_RE = re.compile(r"(\d{1,2})[:：](\d{2})")
_LAST_ENTRY_RE = re.compile(
    r"(?:last[\s_]*entry|last[\s_]*admission|最后入场(?:时间)?|停止入场(?:时间)?)"
    r"\s*[:：]?\s*(\d{1,2})[:：](\d{2})",
    re.IGNORECASE,
)


def _parse_time_text(value: str) -> int | None:
    match = _TIME_RE.search(value)
    if match is None:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour * 60 + minute


def _extract_last_entry(raw: Any) -> int | None:
    if isinstance(raw, Mapping):
        for key in (
            "last_entry",
            "last_admission",
            "last_entry_time",
            "last_admission_time",
            "last_entry_minute",
        ):
            if key in raw:
                value = raw[key]
                if isinstance(value, str):
                    parsed = _parse_time_text(value)
                    if parsed is not None:
                        return parsed
                elif isinstance(value, int) and 0 <= value < 1440:
                    return value
        for value in raw.values():
            if isinstance(value, (str, Mapping, list, tuple)):
                parsed = _extract_last_entry(value)
                if parsed is not None:
                    return parsed
        return None
    if isinstance(raw, str):
        match = _LAST_ENTRY_RE.search(raw)
        if match is not None:
            hour = int(match.group(1))
            minute = int(match.group(2))
            if 0 <= hour <= 23 and 0 <= minute <= 59:
                return hour * 60 + minute
    return None


def _make_window(
    open_minute: int,
    close_minute: int,
    last_entry_minute: int | None = None,
) -> OpeningWindow:
    if close_minute <= open_minute:
        close_minute += 1440
    if last_entry_minute is not None and last_entry_minute < open_minute:
        last_entry_minute += 1440
    return OpeningWindow(
        open_minute=open_minute,
        close_minute=close_minute,
        last_entry_minute=last_entry_minute,
    )


def parse_opening_hours(raw: Any) -> list[OpeningWindow]:
    """Parse common opening-hours representations into deterministic windows."""

    if raw is None:
        return []
    if isinstance(raw, OpeningWindow):
        return [raw]
    if isinstance(raw, bool):
        return []
    if isinstance(raw, (list, tuple)):
        windows: list[OpeningWindow] = []
        for item in raw:
            windows.extend(parse_opening_hours(item))
        return windows
    if isinstance(raw, Mapping):
        nested: list[OpeningWindow] = []
        for key in ("periods", "windows", "hours", "opening_hours"):
            if key in raw:
                nested.extend(parse_opening_hours(raw[key]))
        if nested:
            entry = _extract_last_entry(raw)
            if entry is not None:
                return [
                    window.model_copy(
                        update={
                            "last_entry_minute": (
                                window.last_entry_minute
                                if window.last_entry_minute is not None
                                else entry
                            )
                        }
                    )
                    for window in nested
                ]
            return nested

        last_entry = _extract_last_entry(raw)
        open_value: Any = None
        close_value: Any = None
        for key in ("open", "open_time", "start"):
            if key in raw:
                open_value = raw[key]
                break
        for key in ("close", "close_time", "end"):
            if key in raw:
                close_value = raw[key]
                break
        if isinstance(open_value, str) and "-" in open_value and close_value is None:
            parsed = parse_opening_hours(open_value)
            if last_entry is not None:
                parsed = [
                    window.model_copy(update={"last_entry_minute": last_entry})
                    for window in parsed
                ]
            return parsed
        if isinstance(open_value, str) and isinstance(close_value, str):
            open_minute = _parse_time_text(open_value)
            close_minute = _parse_time_text(close_value)
            if open_minute is not None and close_minute is not None:
                return [_make_window(open_minute, close_minute, last_entry)]
        if isinstance(open_value, (list, tuple, Mapping)):
            return parse_opening_hours(open_value)
        return []
    if isinstance(raw, str):
        windows = []
        parts = re.split(r"[;；,，|/\n]+", raw)
        for part in parts:
            for match in _TIME_RANGE_RE.finditer(part):
                open_minute = int(match.group(1)) * 60 + int(match.group(2))
                close_minute = int(match.group(3)) * 60 + int(match.group(4))
                if (
                    0 <= int(match.group(1)) <= 23
                    and 0 <= int(match.group(2)) <= 59
                    and 0 <= int(match.group(3)) <= 23
                    and 0 <= int(match.group(4)) <= 59
                ):
                    windows.append(_make_window(open_minute, close_minute))
        last_entry = _extract_last_entry(raw)
        if last_entry is not None and windows:
            windows = [
                window.model_copy(update={"last_entry_minute": last_entry})
                if window.last_entry_minute is None
                else window
                for window in windows
            ]
        return windows
    return []


def _close_value_is_time(value: Any) -> bool:
    return isinstance(value, str) and _parse_time_text(value) is not None


def _opening_info(
    item: ItineraryItem,
    evidence_by_id: Mapping[str, Evidence],
) -> tuple[list[OpeningWindow], bool, int | None]:
    windows: list[OpeningWindow] = []
    closed = False
    last_entry: int | None = None
    for evidence_id in item.evidence_ids:
        evidence = evidence_by_id.get(evidence_id)
        if evidence is None:
            continue
        data = evidence.data
        if data.get("closed") is True or data.get("open") is False:
            closed = True
        raw_value: Any = None
        if "open" in data and "close" in data and _close_value_is_time(data["close"]):
            raw_value = {"open": data["open"], "close": data["close"]}
        else:
            for key in (
                "opening_hours",
                "open_hours",
                "business_hours",
                "hours",
                "open",
            ):
                if key in data and not isinstance(data[key], bool):
                    raw_value = data[key]
                    break
        if raw_value is None and "open_time" in data and "close_time" in data:
            raw_value = {"open": data["open_time"], "close": data["close_time"]}
        if raw_value is not None:
            windows.extend(parse_opening_hours(raw_value))
        entry = _extract_last_entry(data)
        if entry is not None:
            last_entry = entry
        if raw_value is not None:
            parsed_entry = _extract_last_entry(raw_value)
            if parsed_entry is not None:
                last_entry = parsed_entry
    return windows, closed, last_entry


def _local_minute_of_day(
    value: datetime,
    base_date: date,
    tz: str | tzinfo = CHINA_TZ,
) -> float:
    local = normalize_datetime(value, tz)
    day_offset = (local.date() - base_date).days
    minutes = local.hour * 60 + local.minute + local.second / 60 + local.microsecond / 60_000_000
    return minutes + day_offset * 1440
