"""Deterministic scheduling validation checks and report aggregation."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date, datetime, tzinfo

from travel_agent.domain.enums import ErrorLayer, ItineraryItemType, Pace
from travel_agent.domain.models import (
    DateRange,
    Evidence,
    Itinerary,
    ItineraryItem,
    ValidationIssue,
)
from travel_agent.services.scheduling.models import (
    CHINA_TZ,
    ScheduleOptions,
    ScheduleReport,
    normalize_datetime,
    resolve_timezone,
)
from travel_agent.services.scheduling.opening_hours import (
    _local_minute_of_day,
    _opening_info,
    parse_opening_hours,
)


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


def _is_naive(value: datetime) -> bool:
    return value.tzinfo is None or value.utcoffset() is None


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


__all__ = [
    "check_daily_intensity",
    "check_dates",
    "check_opening_hours",
    "check_overlaps",
    "check_schedule",
    "check_transport_buffers",
    "parse_opening_hours",
    "suggest_schedule_fixes",
]
