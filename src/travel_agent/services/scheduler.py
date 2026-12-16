"""Deterministic itinerary scheduling checks, sorting, repair and construction."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import Field

from travel_agent.domain.enums import ErrorLayer, ItineraryItemType, Pace
from travel_agent.domain.models import (
    Budget,
    DateRange,
    DomainModel,
    Evidence,
    Itinerary,
    ItineraryDay,
    ItineraryItem,
    ValidationIssue,
)

CHINA_TZ = ZoneInfo("Asia/Shanghai")

_TIME_RANGE_RE = re.compile(
    r"(\d{1,2})[:：](\d{2})\s*[-–—~〜至到]\s*(\d{1,2})[:：](\d{2})"
)
_TIME_RE = re.compile(r"(\d{1,2})[:：](\d{2})")
_LAST_ENTRY_RE = re.compile(
    r"(?:last[\s_]*entry|last[\s_]*admission|最后入场(?:时间)?|停止入场(?:时间)?)"
    r"\s*[:：]?\s*(\d{1,2})[:：](\d{2})",
    re.IGNORECASE,
)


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


def _is_naive(value: datetime) -> bool:
    return value.tzinfo is None or value.utcoffset() is None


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


def _issue(
    code: str,
    message: str,
    layer: ErrorLayer,
    *,
    item_id: str | None = None,
    suggested_fix: str | None = None,
) -> ValidationIssue:
    return ValidationIssue(
        code=code,
        message=message,
        layer=layer,
        item_id=item_id,
        suggested_fix=suggested_fix,
    )


def _local_minute_of_day(
    value: datetime,
    base_date: date,
    tz: str | tzinfo = CHINA_TZ,
) -> float:
    local = normalize_datetime(value, tz)
    day_offset = (local.date() - base_date).days
    minutes = local.hour * 60 + local.minute + local.second / 60 + local.microsecond / 60_000_000
    return minutes + day_offset * 1440


def check_dates(
    itinerary: Itinerary,
    *,
    date_range: DateRange | None = None,
    tz: str | tzinfo = CHINA_TZ,
) -> list[ValidationIssue]:
    """Check trip dates, day numbering and item date alignment."""

    issues: list[ValidationIssue] = []
    if not itinerary.days:
        issues.append(
            _issue(
                "empty_itinerary",
                "行程没有任何一天的安排",
                ErrorLayer.SEMANTIC,
                suggested_fix="至少补充一天的行程安排",
            )
        )
        return issues

    effective_range = date_range or itinerary.date_range
    seen_day_numbers: set[int] = set()
    seen_dates: set[date] = set()
    for index, day in enumerate(itinerary.days, start=1):
        if day.day in seen_day_numbers or day.day != index:
            issues.append(
                _issue(
                    "day_number_mismatch",
                    f"第 {index} 天的 day 编号为 {day.day}，应为连续递增的 {index}",
                    ErrorLayer.PARAMETER,
                    item_id=f"day:{day.day}",
                    suggested_fix="按顺序重新编号每日行程",
                )
            )
        seen_day_numbers.add(day.day)
        if day.date in seen_dates:
            issues.append(
                _issue(
                    "duplicate_day",
                    f"日期 {day.date.isoformat()} 出现了多个日程",
                    ErrorLayer.PARAMETER,
                    item_id=f"day:{day.day}",
                    suggested_fix="合并或删除重复日期的日程",
                )
            )
        seen_dates.add(day.date)
        if effective_range is not None and not (
            effective_range.start_date <= day.date <= effective_range.end_date
        ):
            issues.append(
                _issue(
                    "date_out_of_range",
                    (
                        f"第 {day.day} 天日期 {day.date.isoformat()} 超出行程日期范围 "
                        f"{effective_range.start_date.isoformat()} 至 "
                        f"{effective_range.end_date.isoformat()}"
                    ),
                    ErrorLayer.PARAMETER,
                    item_id=f"day:{day.day}",
                    suggested_fix="将日程日期调整到用户确认的出行日期范围内",
                )
            )
        for item in day.items:
            if _is_naive(item.start_at) or (item.end_at is not None and _is_naive(item.end_at)):
                issues.append(
                    _issue(
                        "naive_datetime",
                        f"行程项 {item.title} 使用了不带时区的时间",
                        ErrorLayer.PARAMETER,
                        item_id=item.item_id,
                        suggested_fix="为所有时间补充时区（中国行程使用 Asia/Shanghai）",
                    )
                )
            local_start = normalize_datetime(item.start_at, tz)
            if local_start.date() != day.date:
                issues.append(
                    _issue(
                        "item_date_mismatch",
                        (
                            f"行程项 {item.title} 的开始日期 {local_start.date().isoformat()} "
                            f"与第 {day.day} 天日期 {day.date.isoformat()} 不一致"
                        ),
                        ErrorLayer.SEMANTIC,
                        item_id=item.item_id,
                        suggested_fix="将行程项移到对应日期的日程中",
                    )
                )
            if item.end_at is not None and item.end_at < item.start_at:
                issues.append(
                    _issue(
                        "invalid_time_range",
                        f"行程项 {item.title} 的结束时间早于开始时间",
                        ErrorLayer.PARAMETER,
                        item_id=item.item_id,
                        suggested_fix="修正行程项的结束时间",
                    )
                )
    return issues


def check_overlaps(
    itinerary: Itinerary,
    *,
    tz: str | tzinfo = CHINA_TZ,
) -> list[ValidationIssue]:
    """Detect overlapping items within each itinerary day."""

    issues: list[ValidationIssue] = []
    for day in itinerary.days:
        ordered = sorted(day.items, key=lambda item: normalize_datetime(item.start_at, tz))
        for left_index, left in enumerate(ordered):
            left_start = normalize_datetime(left.start_at, tz)
            left_end = normalize_datetime(left.end_at, tz) if left.end_at else left_start
            for right in ordered[left_index + 1 :]:
                right_start = normalize_datetime(right.start_at, tz)
                right_end = normalize_datetime(right.end_at, tz) if right.end_at else right_start
                if _intervals_overlap(left_start, left_end, right_start, right_end):
                    issues.append(
                        _issue(
                            "time_overlap",
                            (
                                f"第 {day.day} 天 {left.title} 与 {right.title} 时间重叠："
                                f"{left_start.strftime('%H:%M')}-{left_end.strftime('%H:%M')} "
                                f"与 {right_start.strftime('%H:%M')}-"
                                f"{right_end.strftime('%H:%M')}"
                            ),
                            ErrorLayer.SEMANTIC,
                            item_id=right.item_id,
                            suggested_fix=(
                                f"调整 {right.title} 的时间或顺序，避免与 {left.title} 重叠"
                            ),
                        )
                    )
    return issues


def _intervals_overlap(
    left_start: datetime,
    left_end: datetime,
    right_start: datetime,
    right_end: datetime,
) -> bool:
    if left_start == left_end and right_start == right_end:
        return left_start == right_start
    if left_start == left_end:
        return right_start <= left_start < right_end
    if right_start == right_end:
        return left_start <= right_start < left_end
    return left_start < right_end and right_start < left_end


def check_opening_hours(
    itinerary: Itinerary,
    evidence: Sequence[Evidence] = (),
    *,
    tz: str | tzinfo = CHINA_TZ,
) -> list[ValidationIssue]:
    """Check item time ranges against linked evidence opening hours."""

    issues: list[ValidationIssue] = []
    evidence_by_id = {item.evidence_id: item for item in evidence}
    for day in itinerary.days:
        for item in day.items:
            windows, closed, last_entry = _opening_info(item, evidence_by_id)
            if closed:
                issues.append(
                    _issue(
                        "opening_hours_conflict",
                        f"第 {day.day} 天 {item.title} 在营业时间证据中标记为关闭",
                        ErrorLayer.SEMANTIC,
                        item_id=item.item_id,
                        suggested_fix=f"移除 {item.title} 或改期到开放日期",
                    )
                )
                continue
            if not windows:
                continue
            start_local = normalize_datetime(item.start_at, tz)
            end_local = (
                normalize_datetime(item.end_at, tz)
                if item.end_at is not None
                else start_local
            )
            base_date = day.date
            start_minute = _local_minute_of_day(start_local, base_date, tz)
            end_minute = _local_minute_of_day(end_local, base_date, tz)
            in_window = any(
                start_minute >= window.open_minute - 1e-6
                and end_minute <= window.close_minute + 1e-6
                for window in windows
            )
            if not in_window:
                hours_text = ", ".join(
                    f"{int(window.open_minute) // 60:02d}:{int(window.open_minute) % 60:02d}"
                    f"-{int(window.close_minute % 1440) // 60:02d}:"
                    f"{int(window.close_minute % 1440) % 60:02d}"
                    for window in windows
                )
                issues.append(
                    _issue(
                        "opening_hours_conflict",
                        (
                            f"第 {day.day} 天 {item.title} 的时段 "
                            f"{start_local.strftime('%H:%M')}-{end_local.strftime('%H:%M')} "
                            f"不在营业时间 {hours_text} 内"
                        ),
                        ErrorLayer.SEMANTIC,
                        item_id=item.item_id,
                        suggested_fix=f"将 {item.title} 调整到营业时间内或更换候选",
                    )
                )
                continue
            entry_limit = last_entry
            if entry_limit is None:
                window_entries = [
                    window.last_entry_minute
                    for window in windows
                    if window.last_entry_minute is not None
                ]
                entry_limit = min(window_entries) if window_entries else None
            if entry_limit is not None and start_minute > entry_limit + 1e-6:
                entry_text = f"{int(entry_limit) // 60:02d}:{int(entry_limit) % 60:02d}"
                issues.append(
                    _issue(
                        "opening_hours_conflict",
                        (
                            f"第 {day.day} 天 {item.title} 开始时间 "
                            f"{start_local.strftime('%H:%M')} 晚于最后入场时间 {entry_text}"
                        ),
                        ErrorLayer.SEMANTIC,
                        item_id=item.item_id,
                        suggested_fix=f"将 {item.title} 提前到最后入场时间之前",
                    )
                )
    return issues


def _required_buffer_minutes(
    previous: ItineraryItem,
    current: ItineraryItem,
    options: ScheduleOptions,
) -> int:
    if (
        previous.kind is ItineraryItemType.TRANSPORT
        or current.kind is ItineraryItemType.TRANSPORT
        or (
            previous.city is not None
            and current.city is not None
            and previous.city != current.city
        )
    ):
        return options.transport_buffer_minutes
    return options.min_transition_buffer_minutes


def check_transport_buffers(
    itinerary: Itinerary,
    *,
    tz: str | tzinfo = CHINA_TZ,
    options: ScheduleOptions | None = None,
) -> list[ValidationIssue]:
    """Check transfer/transport buffer between consecutive day items."""

    opts = options or ScheduleOptions()
    issues: list[ValidationIssue] = []
    for day in itinerary.days:
        ordered = sorted(day.items, key=lambda item: normalize_datetime(item.start_at, tz))
        for previous, current in zip(ordered, ordered[1:], strict=False):
            prev_end = (
                normalize_datetime(previous.end_at, tz)
                if previous.end_at is not None
                else normalize_datetime(previous.start_at, tz)
            )
            curr_start = normalize_datetime(current.start_at, tz)
            gap_seconds = (curr_start - prev_end).total_seconds()
            if gap_seconds < 0:
                continue
            required_minutes = _required_buffer_minutes(previous, current, opts)
            if gap_seconds + 1e-6 < required_minutes * 60:
                gap_minutes = int(gap_seconds // 60)
                issues.append(
                    _issue(
                        "insufficient_transport_buffer",
                        (
                            f"第 {day.day} 天 {previous.title} 与 {current.title} 之间仅间隔 "
                            f"{gap_minutes} 分钟，低于要求的 {required_minutes} 分钟缓冲/交通时间"
                        ),
                        ErrorLayer.SEMANTIC,
                        item_id=current.item_id,
                        suggested_fix=(
                            f"将 {current.title} 推迟至少 "
                            f"{required_minutes - gap_minutes} 分钟或调整顺序"
                        ),
                    )
                )
    return issues


def check_daily_intensity(
    itinerary: Itinerary,
    *,
    pace: Pace = Pace.BALANCED,
    options: ScheduleOptions | None = None,
) -> list[ValidationIssue]:
    """Warn when a day is too packed for the requested pace."""

    opts = options or ScheduleOptions()
    max_attractions = opts.max_attractions_per_day.get(pace, 3)
    max_active_minutes = opts.max_active_minutes_per_day.get(pace, 540)
    issues: list[ValidationIssue] = []
    for day in itinerary.days:
        attraction_count = sum(
            1 for item in day.items if item.kind is ItineraryItemType.ATTRACTION
        )
        active_minutes = 0.0
        for item in day.items:
            if item.kind in {ItineraryItemType.FREE_TIME, ItineraryItemType.MEAL}:
                continue
            if item.end_at is not None:
                active_minutes += (item.end_at - item.start_at).total_seconds() / 60
        if attraction_count > max_attractions or active_minutes > max_active_minutes:
            issues.append(
                _issue(
                    "day_too_packed",
                    (
                        f"第 {day.day} 天安排过紧：景点 {attraction_count} 个"
                        f"（建议不超过 {max_attractions}），活动约 {int(active_minutes)} 分钟"
                        f"（建议不超过 {max_active_minutes}）"
                    ),
                    ErrorLayer.SEMANTIC,
                    item_id=f"day:{day.day}",
                    suggested_fix="减少当天景点数量、压缩活动时长或选择更轻松的节奏",
                )
            )
    return issues


def suggest_schedule_fixes(issues: Iterable[ValidationIssue]) -> list[str]:
    """Build deterministic repair suggestions from schedule issues."""

    suggestions: list[str] = []
    for issue in issues:
        if issue.suggested_fix and issue.suggested_fix not in suggestions:
            suggestions.append(issue.suggested_fix)
    return suggestions


def check_schedule(
    itinerary: Itinerary,
    *,
    evidence: Sequence[Evidence] = (),
    pace: Pace = Pace.BALANCED,
    date_range: DateRange | None = None,
    options: ScheduleOptions | None = None,
) -> ScheduleReport:
    """Run all deterministic schedule checks and aggregate the result."""

    opts = options or ScheduleOptions()
    tz = resolve_timezone(opts.timezone)
    hard_errors: list[ValidationIssue] = []
    hard_errors.extend(check_dates(itinerary, date_range=date_range, tz=tz))
    hard_errors.extend(check_overlaps(itinerary, tz=tz))
    hard_errors.extend(check_opening_hours(itinerary, evidence, tz=tz))
    hard_errors.extend(check_transport_buffers(itinerary, tz=tz, options=opts))
    warnings = check_daily_intensity(itinerary, pace=pace, options=opts)
    return ScheduleReport(
        hard_errors=hard_errors,
        warnings=warnings,
        suggested_actions=suggest_schedule_fixes([*hard_errors, *warnings]),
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


# Convenience aliases for callers using alternative naming.
validate_schedule = check_schedule
suggest_fixes = suggest_schedule_fixes
