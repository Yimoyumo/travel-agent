"""UTC timestamp and Chinese date/time formatting helpers."""

from __future__ import annotations

from datetime import UTC, date, datetime

WEEKDAY_LABELS: tuple[str, ...] = (
    "周一",
    "周二",
    "周三",
    "周四",
    "周五",
    "周六",
    "周日",
)


def utc_now() -> datetime:
    """Return the current timezone-aware UTC timestamp."""

    return datetime.now(UTC)


def weekday_label(value: date) -> str:
    """Return the Chinese weekday label for a date."""

    return WEEKDAY_LABELS[value.weekday()]


def date_with_weekday(value: date) -> str:
    """Return an ISO date followed by its Chinese weekday label."""

    return f"{value.isoformat()}（{weekday_label(value)}）"


def format_time_text(value: datetime) -> str:
    """Return the ISO-8601 representation of a datetime."""

    return value.isoformat()
