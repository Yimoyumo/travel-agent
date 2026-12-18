"""Deterministic risk and pending-confirmation reminders for Planner."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from travel_agent.agents.planner.constants import _MUSEUM_KEYWORDS, _PLANNER_INFO_LABELS
from travel_agent.agents.planner.weather_backups import (
    _evidence_has_attraction_info,
    _preview_names,
    _unique_names,
)
from travel_agent.domain.enums import EvidenceStatus, InformationStatus, ItineraryItemType
from travel_agent.domain.models import (
    Budget,
    DateRange,
    Evidence,
    ItineraryDay,
)
from travel_agent.services.weather import (
    extract_weather_forecasts,
    is_rainy_weather,
    summarize_weather_dates,
    weather_evidence_exists,
)


def build_risks_and_pending(
    days: Sequence[ItineraryDay],
    evidence: Sequence[Evidence],
    evidence_by_id: Mapping[str, Evidence],
    *,
    budget: Budget,
    date_range: DateRange,
) -> tuple[list[str], list[str]]:
    """Build deterministic risk and pending-confirmation lists for an itinerary."""

    risks: list[str] = []
    pending: list[str] = []
    for day in days:
        for item in day.items:
            if item.information_status is not InformationStatus.LIVE_VERIFIED:
                info_label = _PLANNER_INFO_LABELS.get(
                    item.information_status,
                    "待确认",
                )
                pending.append(
                    f"{item.title} 的信息为{info_label}，请出行前确认"
                )
    if any(
        item.status in {EvidenceStatus.CACHED, EvidenceStatus.ESTIMATED}
        for item in evidence
    ):
        risks.append("部分证据来自缓存或估算，请以出行前实时查询为准。")

    reminders: list[str] = []
    existing_reminders = [*risks, *pending]

    def _add_reminder(message: str, marker: str) -> None:
        if any(marker in item for item in existing_reminders) or any(
            marker in item for item in reminders
        ):
            return
        reminders.append(message)

    if budget.unconfirmed_count > 0:
        preview_labels = budget.unconfirmed_labels[:5]
        preview = "、".join(preview_labels)
        if len(budget.unconfirmed_labels) > 5:
            preview += " 等"
        detail = f"：{preview}" if preview else ""
        _add_reminder(
            f"以下 {budget.unconfirmed_count} 项费用待确认，"
            f"当前预算仅统计已知费用与已知免费项目{detail}。",
            "费用待确认，当前预算仅统计",
        )
    if weather_evidence_exists(evidence):
        coverage = summarize_weather_dates(evidence)
        if not coverage.has_dates:
            _add_reminder(
                "天气证据未提供可解析日期，无法确认是否覆盖出行日期，请出行前再次确认。",
                "天气证据未提供可解析日期",
            )
        elif not coverage.overlaps(date_range):
            _add_reminder(
                f"出行日期内暂无天气预报（当前仅有 {coverage.range_text}），"
                "请出行前再次确认。",
                "出行日期内暂无天气预报",
            )
    forecasts = extract_weather_forecasts(evidence)
    for day in days:
        if not day.weather_backups:
            continue
        backup_weathers = [
            backup.weather.strip()
            for backup in day.weather_backups
            if backup.weather.strip()
        ]
        forecast_weather = forecasts.get(day.date)
        weather_values = [
            *backup_weathers,
            *([forecast_weather] if forecast_weather else []),
        ]
        has_rain = any(is_rainy_weather(value) for value in weather_values)
        if has_rain:
            if any(backup.is_fallback_missing for backup in day.weather_backups):
                weather_message = (
                    f"第 {day.day} 天有雨，但当前证据中暂无合适室内备选，"
                    "请出行前确认或调整行程。"
                )
            else:
                weather_message = (
                    f"第 {day.day} 天有雨，已提供室内备选，请确认开放时间与预约。"
                )
            _add_reminder(weather_message, f"第 {day.day} 天有雨")
        elif not forecast_weather:
            if any(backup.is_fallback_missing for backup in day.weather_backups):
                weather_message = (
                    f"第 {day.day} 天天气尚未确认，且暂无合适室内备选，"
                    "请出行前确认天气并决定是否调整行程。"
                )
            else:
                weather_message = (
                    f"第 {day.day} 天天气尚未确认，已预置室内备选，"
                    "出行前请按实际天气决定是否切换并确认开放时间与预约。"
                )
            _add_reminder(weather_message, f"第 {day.day} 天天气尚未确认")

    attraction_names: list[str] = []
    for day in days:
        for item in day.items:
            if item.kind not in {
                ItineraryItemType.ATTRACTION,
                ItineraryItemType.TICKET,
            }:
                continue
            linked = [
                evidence_by_id[evidence_id]
                for evidence_id in item.evidence_ids
                if evidence_id in evidence_by_id
            ]
            if not any(
                _evidence_has_attraction_info(evidence_item)
                for evidence_item in linked
            ):
                attraction_names.append(item.title)
    unique_attractions = _unique_names(attraction_names)
    if unique_attractions:
        attraction_message = (
            "以下景点开放时间/预约要求待确认，请出行前核实："
            f"{_preview_names(unique_attractions)}"
        )
        if any(
            keyword in name
            for name in unique_attractions
            for keyword in _MUSEUM_KEYWORDS
        ):
            attraction_message += (
                "；博物馆/纪念馆等场馆可能需要预约，请以官方要求为准"
            )
        _add_reminder(attraction_message, "开放时间/预约要求待确认")

    hotel_names = _unique_names(
        [
            item.title
            for day in days
            for item in day.items
            if item.kind is ItineraryItemType.HOTEL
        ]
    )
    if hotel_names:
        _add_reminder(
            "酒店房型、是否含税、取消政策与最终价格待确认，"
            f"请通过预订链接核实：{_preview_names(hotel_names)}",
            "酒店房型、是否含税、取消政策与最终价格待确认",
        )

    unknown_transport_names = _unique_names(
        [
            item.title
            for day in days
            for item in day.items
            if item.kind is ItineraryItemType.TRANSPORT and not item.cost_known
        ]
    )
    if unknown_transport_names:
        _add_reminder(
            "城际交通票价、余票及座席信息待确认，"
            f"请以 12306 或承运方为准：{_preview_names(unknown_transport_names)}",
            "城际交通票价、余票及座席信息待确认",
        )

    base_pending: list[str] = []
    for pending_item in pending:
        if pending_item not in base_pending:
            base_pending.append(pending_item)
    final_pending = base_pending[: max(0, 10 - len(reminders))]
    for reminder in reminders:
        if reminder not in final_pending:
            final_pending.append(reminder)
        if reminder not in risks:
            risks.append(reminder)
    pending = final_pending[:10]
    return risks, pending
