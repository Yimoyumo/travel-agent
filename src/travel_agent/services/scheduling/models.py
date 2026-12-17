"""Models and timezone helpers for deterministic itinerary scheduling."""

from __future__ import annotations

from datetime import datetime, tzinfo
from zoneinfo import ZoneInfo

from pydantic import Field

from travel_agent.domain.enums import Pace
from travel_agent.domain.models import DomainModel, ValidationIssue

CHINA_TZ = ZoneInfo("Asia/Shanghai")


class ScheduleOptions(DomainModel):
    """Configurable deterministic scheduling thresholds."""

    timezone: str = "Asia/Shanghai"
    min_transition_buffer_minutes: int = Field(default=10, ge=0)
    transport_buffer_minutes: int = Field(default=30, ge=0)
    max_attractions_per_day: dict[Pace, int] = Field(
        default_factory=lambda: {
            Pace.RELAXED: 2,
            Pace.BALANCED: 3,
            Pace.PACKED: 5,
        }
    )
    max_active_minutes_per_day: dict[Pace, int] = Field(
        default_factory=lambda: {
            Pace.RELAXED: 360,
            Pace.BALANCED: 540,
            Pace.PACKED: 720,
        }
    )


class ScheduleReport(DomainModel):
    """Deterministic schedule check result."""

    hard_errors: list[ValidationIssue] = Field(default_factory=list)
    warnings: list[ValidationIssue] = Field(default_factory=list)
    suggested_actions: list[str] = Field(default_factory=list)

    @property
    def feasible(self) -> bool:
        """Return whether the schedule has no hard errors."""
        return not self.hard_errors


class OpeningWindow(DomainModel):
    """One daily opening window expressed in minutes from local midnight."""

    open_minute: int = Field(ge=0, lt=1440)
    close_minute: int = Field(gt=0, le=2880)
    last_entry_minute: int | None = Field(default=None, ge=0, le=2880)


def resolve_timezone(value: str | tzinfo) -> tzinfo:
    """Resolve a timezone name or return an existing tzinfo."""

    if isinstance(value, tzinfo):
        return value
    return ZoneInfo(value)


def normalize_datetime(
    value: datetime,
    tz: str | tzinfo = CHINA_TZ,
) -> datetime:
    """Return a timezone-aware datetime converted to the requested timezone.

    Naive datetimes are attached to the requested timezone (Asia/Shanghai for
    China itineraries) so downstream comparisons are deterministic.
    """

    target = resolve_timezone(tz)
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=target)
    return value.astimezone(target)
