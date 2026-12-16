"""Deterministic weather-evidence date coverage helpers.

Weather evidence only describes the dates it explicitly contains. These
helpers extract dates from normalized ``WEATHER`` evidence without inventing
forecast dates from fetch times or query parameters, so callers can tell
whether the available forecast actually covers an itinerary date range.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from travel_agent.domain.enums import Capability
from travel_agent.domain.models import DateRange, Evidence

_DATE_PATTERN = re.compile(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:$|[T\s])")
_DIRECT_DATE_KEYS: tuple[str, ...] = ("date", "forecast_date", "start_date")
_NESTED_DATE_KEYS: tuple[str, ...] = (
    "forecasts",
    "forecast",
    "casts",
    "daily",
    "days",
    "results",
    "items",
)
_MAX_EXPANDED_DAYS = 31


def parse_date_value(value: object) -> date | None:
    """Parse a simple date value (``YYYY-MM-DD`` or ISO datetime) or return None."""

    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    match = _DATE_PATTERN.match(value.strip())
    if match is None:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def _extract_dates(
    data: Mapping[str, Any],
    *,
    depth: int = 0,
) -> list[date]:
    if depth > 4:
        return []
    parsed: list[date] = []
    for key in _DIRECT_DATE_KEYS:
        candidate = parse_date_value(data.get(key))
        if candidate is not None:
            parsed.append(candidate)

    start = next(
        (
            candidate
            for key in _DIRECT_DATE_KEYS
            if (candidate := parse_date_value(data.get(key))) is not None
        ),
        None,
    )
    days_value = data.get("days")
    if days_value is None:
        return parsed

    if isinstance(days_value, Mapping):
        parsed.extend(_extract_dates(days_value, depth=depth + 1))
    elif isinstance(days_value, Sequence) and not isinstance(days_value, (str, bytes)):
        for entry in days_value:
            if isinstance(entry, Mapping):
                parsed.extend(_extract_dates(entry, depth=depth + 1))
            else:
                candidate = parse_date_value(entry)
                if candidate is not None:
                    parsed.append(candidate)
    elif isinstance(days_value, (int, float)) and not isinstance(days_value, bool):
        count = int(days_value)
        if start is not None and 1 <= count <= _MAX_EXPANDED_DAYS:
            parsed.extend(start + timedelta(days=offset) for offset in range(count))
    elif isinstance(days_value, str):
        candidate = parse_date_value(days_value)
        if candidate is not None:
            parsed.append(candidate)
        elif start is not None:
            match = re.fullmatch(r"\s*(\d+)\s*(?:天|d|day|days)?\s*", days_value.casefold())
            if match is not None:
                count = int(match.group(1))
                if 1 <= count <= _MAX_EXPANDED_DAYS:
                    parsed.extend(start + timedelta(days=offset) for offset in range(count))

    for key in _NESTED_DATE_KEYS:
        nested = data.get(key)
        if key == "days" or nested is None:
            continue
        if isinstance(nested, Mapping):
            parsed.extend(_extract_dates(nested, depth=depth + 1))
        elif isinstance(nested, Sequence) and not isinstance(nested, (str, bytes)):
            for entry in nested:
                if isinstance(entry, Mapping):
                    parsed.extend(_extract_dates(entry, depth=depth + 1))
    return parsed


def extract_weather_dates(evidence: Sequence[Evidence]) -> tuple[date, ...]:
    """Return sorted unique forecast dates declared by WEATHER evidence."""

    dates: set[date] = set()
    for item in evidence:
        if item.capability is not Capability.WEATHER:
            continue
        dates.update(_extract_dates(item.data))
    return tuple(sorted(dates))


@dataclass(frozen=True)
class WeatherDateCoverage:
    """Forecast date coverage extracted from weather evidence."""

    dates: tuple[date, ...] = ()

    @property
    def has_dates(self) -> bool:
        """Return whether at least one forecast date could be parsed."""

        return bool(self.dates)

    @property
    def start_date(self) -> date | None:
        """Return the earliest forecast date, if any."""

        return self.dates[0] if self.dates else None

    @property
    def end_date(self) -> date | None:
        """Return the latest forecast date, if any."""

        return self.dates[-1] if self.dates else None

    def overlaps(self, date_range: DateRange | None) -> bool:
        """Return whether any forecast date falls inside ``date_range``."""

        if date_range is None or not self.dates:
            return False
        return any(
            date_range.start_date <= forecast_date <= date_range.end_date
            for forecast_date in self.dates
        )

    @property
    def range_text(self) -> str | None:
        """Return a compact inclusive date range label when dates exist."""

        if not self.dates:
            return None
        assert self.start_date is not None
        assert self.end_date is not None
        if self.start_date == self.end_date:
            return self.start_date.isoformat()
        return f"{self.start_date.isoformat()} ~ {self.end_date.isoformat()}"


def summarize_weather_dates(evidence: Sequence[Evidence]) -> WeatherDateCoverage:
    """Summarize forecast dates from all WEATHER evidence records."""

    return WeatherDateCoverage(dates=extract_weather_dates(evidence))


def weather_evidence_exists(evidence: Sequence[Evidence]) -> bool:
    """Return whether the evidence list contains any WEATHER record."""

    return any(item.capability is Capability.WEATHER for item in evidence)
