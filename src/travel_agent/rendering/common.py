"""Shared formatting, cost, status and Amap data helpers for rendering."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from travel_agent.core.text import dedupe, format_number, normalize_whitespace
from travel_agent.core.time import format_time_text
from travel_agent.domain.enums import (
    BookingStatus,
    Capability,
    InformationStatus,
    ItineraryItemType,
)
from travel_agent.domain.models import (
    Budget,
    BudgetLine,
    Evidence,
    Itinerary,
    ItineraryItem,
)
from travel_agent.rendering.labels import (
    FREE_ITEM_NOTE,
    HOTEL_PRICE_NOTE,
    INFORMATION_LABELS,
    TICKET_NOTE,
    TRANSPORT_NOTE,
)
from travel_agent.services.weather import summarize_weather_dates

BOOKABLE_KINDS: frozenset[ItineraryItemType] = frozenset(
    {
        ItineraryItemType.TRANSPORT,
        ItineraryItemType.ATTRACTION,
        ItineraryItemType.HOTEL,
        ItineraryItemType.TICKET,
        ItineraryItemType.OTHER,
    }
)
AMAP_EVIDENCE_GROUPS: tuple[tuple[str, frozenset[Capability]], ...] = (
    (
        "路线/距离",
        frozenset({Capability.ROUTE, Capability.DISTANCE}),
    ),
    (
        "地理与地点",
        frozenset(
            {
                Capability.GEOCODE,
                Capability.REVERSE_GEOCODE,
                Capability.POI_DETAIL,
                Capability.NEARBY,
            }
        ),
    ),
    ("天气", frozenset({Capability.WEATHER})),
    (
        "高德唤端链接",
        frozenset(
            {
                Capability.NAV_LINK,
                Capability.TAXI_LINK,
                Capability.PERSONAL_MAP,
            }
        ),
    ),
)
AMAP_FACT_FIELDS: tuple[tuple[str, str], ...] = (
    ("name", "名称"),
    ("address", "地址"),
    ("formatted_address", "格式化地址"),
    ("location", "位置"),
    ("city", "城市"),
    ("province", "省份"),
    ("district", "区县"),
    ("distance", "距离"),
    ("duration", "耗时"),
    ("mode", "方式"),
    ("keyword", "关键词"),
    ("radius", "半径"),
    ("date", "日期"),
    ("week", "星期"),
    ("dayweather", "白天天气"),
    ("nightweather", "夜间天气"),
    ("condition", "天气"),
    ("weather", "天气"),
    ("daytemp", "最高温"),
    ("nighttemp", "最低温"),
    ("temperature", "温度"),
    ("daywind", "白天风向"),
    ("nightwind", "夜间风向"),
    ("daypower", "白天风力"),
    ("nightpower", "夜间风力"),
    ("origin", "起点"),
    ("destination", "终点"),
    ("summary", "摘要"),
    ("poi_id", "地点 ID"),
    ("org_name", "地图名称"),
)
AMAP_DISCLAIMER = "仅用于跳转/唤起高德，不自动下单或支付。"
MAX_NEARBY_IN_VIEW = 5


def clean(value: object) -> str:
    """Collapse whitespace in a display value into a single-line string."""

    return normalize_whitespace(value)


def money(amount: float, currency: str) -> str:
    """Format an amount with its currency code and two decimal places."""

    return f"{currency} {amount:.2f}"


def item_cost_text(item: ItineraryItem) -> str:
    """Format one item's cost or an explicit confirmation/free label."""

    if not item.cost_known:
        return "费用待确认"
    if item.cost <= 0:
        return "免费"
    return money(item.cost, item.currency)


def budget_line_cost_text(
    line: BudgetLine,
    currency: str,
    *,
    subtotal: bool = False,
) -> str:
    """Format one budget line's unit price or subtotal with status fallbacks."""

    if not line.cost_known:
        return "待确认"
    if line.amount <= 0:
        return "免费"
    amount = line.amount * line.quantity if subtotal else line.amount
    return money(amount, currency)


def dedupe_labels(labels: Iterable[str]) -> list[str]:
    """Clean and deduplicate display labels while preserving order."""

    return dedupe(cleaned for label in labels if (cleaned := clean(label)))


def budget_unconfirmed(budget: Budget) -> tuple[int, list[str]]:
    """Return the unconfirmed-item count and display labels for a budget."""

    line_labels = dedupe_labels(
        line.label for line in budget.lines if not line.cost_known
    )
    line_count = sum(1 for line in budget.lines if not line.cost_known)
    labels = dedupe_labels(budget.unconfirmed_labels)
    if not labels:
        labels = line_labels
    count = budget.unconfirmed_count if budget.unconfirmed_count > 0 else line_count
    if count == 0 and labels:
        count = len(labels)
    return count, labels


def budget_status_text(budget: Budget, unconfirmed_count: int) -> str:
    """Return the rendered budget judgment text including pending caveats."""

    if unconfirmed_count > 0:
        if budget.limit is None:
            return f"未设置预算上限（仍有 {unconfirmed_count} 项待确认）"
        if budget.within_budget is None:
            return f"预算是否足够待确认（仍有 {unconfirmed_count} 项待确认）"
        if budget.within_budget:
            return f"已知费用在预算范围内（仍有 {unconfirmed_count} 项待确认）"
        return f"已知费用超出预算（仍有 {unconfirmed_count} 项待确认）"
    if budget.within_budget is None:
        return "未设置预算上限"
    if budget.within_budget:
        return "在预算范围内"
    return "超出预算"


def weather_notice(itinerary: Itinerary, evidence: Sequence[Evidence]) -> str | None:
    """Return a weather-coverage warning when forecast dates miss the trip."""

    weather_items = [
        item for item in evidence if item.capability is Capability.WEATHER
    ]
    if not weather_items:
        return None
    coverage = summarize_weather_dates(weather_items)
    if not coverage.has_dates:
        return "天气日期未提供，请确认是否覆盖行程日期。"
    if itinerary.date_range is None:
        return "行程日期未提供，无法确认天气是否覆盖行程日期，请确认。"
    if coverage.overlaps(itinerary.date_range):
        return None
    trip_range = (
        f"{itinerary.date_range.start_date.isoformat()} ~ "
        f"{itinerary.date_range.end_date.isoformat()}"
    )
    return (
        f"注意：以下为近期天气预报（{coverage.range_text}），"
        f"不覆盖本次行程日期（{trip_range}），请出行前重新确认。"
    )


def is_free_item(item: ItineraryItem) -> bool:
    """Return whether an item has a known zero cost."""

    return item.cost_known and item.cost <= 0


def hotel_stay_text(itinerary: Itinerary) -> str:
    """Describe stay dates and nights from the itinerary date range only."""

    date_range = itinerary.date_range
    if date_range is None:
        return "入住日期/离店日期/晚数未提供"
    return (
        f"入住日期 {date_range.start_date.isoformat()} · "
        f"离店日期 {date_range.end_date.isoformat()} · "
        f"共 {date_range.nights} 晚"
    )


def item_guidance_lines(itinerary: Itinerary, item: ItineraryItem) -> list[str]:
    """Return Markdown guidance lines derived from an item's kind."""

    lines: list[str] = []
    if item.kind is ItineraryItemType.HOTEL:
        lines.append(f"- 住宿信息: {hotel_stay_text(itinerary)}")
        lines.append(f"- 预订提示: {HOTEL_PRICE_NOTE}")
    elif item.kind is ItineraryItemType.TRANSPORT:
        lines.append(f"- 预订提示: {TRANSPORT_NOTE}")
    elif item.kind is ItineraryItemType.TICKET:
        lines.append(f"- 预订提示: {TICKET_NOTE}")
    return lines


def item_guidance_pairs(
    itinerary: Itinerary,
    item: ItineraryItem,
) -> list[tuple[str, str]]:
    """Return label/value guidance pairs shared by Markdown and HTML."""

    pairs: list[tuple[str, str]] = []
    if is_free_item(item) and item.kind in BOOKABLE_KINDS:
        pairs.append(("预订说明", FREE_ITEM_NOTE))
    if item.kind is ItineraryItemType.HOTEL:
        pairs.append(("住宿信息", hotel_stay_text(itinerary)))
        pairs.append(("酒店提示", HOTEL_PRICE_NOTE))
    elif item.kind is ItineraryItemType.TRANSPORT:
        pairs.append(("交通提示", TRANSPORT_NOTE))
    elif item.kind is ItineraryItemType.TICKET:
        pairs.append(("门票提示", TICKET_NOTE))
    return pairs


def time_range(item: ItineraryItem) -> str:
    """Format an item's start and optional end timestamps as ISO text."""

    start = format_time_text(item.start_at)
    if item.end_at is None:
        return start
    return f"{start} → {format_time_text(item.end_at)}"


def distance_text(value: float | None) -> str:
    """Format a distance in meters or a pending-confirmation fallback."""

    if value is None:
        return "待确认"
    return f"{format_number(value)} 米"


def duration_text(value: float | None) -> str:
    """Format a duration in minutes or a pending-confirmation fallback."""

    if value is None:
        return "待确认"
    return f"{format_number(value)} 分钟"


def booking_relevant_items(
    itinerary: Itinerary,
) -> list[tuple[int, str, ItineraryItem]]:
    """List items that are bookable-kinds or require external booking."""

    rows: list[tuple[int, str, ItineraryItem]] = []
    for day in itinerary.days:
        for item in day.items:
            if item.kind in BOOKABLE_KINDS or (
                item.booking_status is BookingStatus.REQUIRES_EXTERNAL_BOOKING
            ):
                rows.append((day.day, day.date.isoformat(), item))
    return rows


def amap_evidence_groups(
    evidence: Sequence[Evidence],
) -> list[tuple[str, list[Evidence]]]:
    """Group Amap evidence into the display sections shared by both formats."""

    groups: list[tuple[str, list[Evidence]]] = []
    for title, capabilities in AMAP_EVIDENCE_GROUPS:
        items = [item for item in evidence if item.capability in capabilities]
        if items:
            groups.append((title, items))
    return groups


def amap_scalar_text(value: object) -> str | None:
    """Return cleaned scalar text for an Amap fact value."""

    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (str, int, float)):
        cleaned = clean(value)
        return cleaned or None
    return None


def amap_fact_pairs(data: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Return ordered, de-duplicated Chinese label/value Amap facts."""

    pairs: list[tuple[str, str]] = []
    seen_labels: set[str] = set()
    for key, label in AMAP_FACT_FIELDS:
        if key not in data or label in seen_labels:
            continue
        value = amap_scalar_text(data.get(key))
        if value is None:
            continue
        seen_labels.add(label)
        pairs.append((label, value))
    return pairs


def limit_amap_group_items(
    items: Sequence[Evidence],
) -> tuple[list[Evidence], int]:
    """Limit nearby items shown in a group and return (visible, hidden count)."""

    visible: list[Evidence] = []
    nearby_shown = 0
    hidden = 0
    for item in items:
        if item.capability is Capability.NEARBY:
            if nearby_shown >= MAX_NEARBY_IN_VIEW:
                hidden += 1
                continue
            nearby_shown += 1
        visible.append(item)
    return visible, hidden


def info_label_for_line(status: InformationStatus | None) -> str:
    """Return an information-status label or the explicit not-provided text."""

    if status is None:
        return "未提供"
    return INFORMATION_LABELS.get(status, status.value)


def quantized_percentage(numerator: Decimal, denominator: Decimal) -> Decimal:
    """Return a non-negative two-decimal percentage rounded half up."""

    if denominator <= 0:
        return Decimal("0.00")
    pct = (numerator / denominator * Decimal("100")).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    if pct < 0:
        return Decimal("0.00")
    return pct
