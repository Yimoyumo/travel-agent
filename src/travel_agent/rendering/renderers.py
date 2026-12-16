"""Render itinerary, evidence, budget and booking facts into delivery files.

Every rendered line comes from an :class:`Itinerary` or :class:`Evidence`
record. Renderers never infer availability, prices, booking confirmations or
other facts that are not present in those models.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from travel_agent.domain.enums import (
    BookingStatus,
    BudgetCategory,
    Capability,
    EvidenceStatus,
    InformationStatus,
    ItineraryItemType,
    LinkType,
)
from travel_agent.domain.models import (
    Budget,
    BudgetLine,
    Evidence,
    Itinerary,
    ItineraryDay,
    ItineraryItem,
)
from travel_agent.rendering.calendar import render_itinerary_ics
from travel_agent.services.idempotency import canonical_json
from travel_agent.services.transport import ReturnBufferInfo, analyze_return_buffer
from travel_agent.services.weather import summarize_weather_dates

DEFAULT_PACKAGE_FORMATS: tuple[str, ...] = ("md", "json", "html", "ics")
CORE_PACKAGE_FILES: tuple[str, ...] = (
    "itinerary.md",
    "itinerary.html",
    "itinerary.ics",
    "trip.json",
    "evidence.json",
    "budget.md",
    "booking-checklist.md",
    "manifest.json",
)
SUPPORTED_FORMATS: tuple[str, ...] = ("md", "json", "html", "ics")
_FORMAT_ALIASES: dict[str, str] = {
    "md": "md",
    "markdown": "md",
    "json": "json",
    "html": "html",
    "ics": "ics",
    "ical": "ics",
    "icalendar": "ics",
}
_BOOKABLE_KINDS: frozenset[ItineraryItemType] = frozenset(
    {
        ItineraryItemType.TRANSPORT,
        ItineraryItemType.ATTRACTION,
        ItineraryItemType.HOTEL,
        ItineraryItemType.TICKET,
        ItineraryItemType.OTHER,
    }
)

_INFORMATION_LABELS: dict[InformationStatus, str] = {
    InformationStatus.LIVE_VERIFIED: "实时核验",
    InformationStatus.CACHED_FRESH: "缓存有效",
    InformationStatus.ESTIMATED: "估算",
    InformationStatus.USER_PROVIDED: "用户提供",
    InformationStatus.STALE: "已过期",
    InformationStatus.UNAVAILABLE: "不可用",
    InformationStatus.CONFLICTING: "来源冲突",
}
_BOOKING_LABELS: dict[BookingStatus, str] = {
    BookingStatus.NOT_BOOKED: "未预订",
    BookingStatus.REQUIRES_EXTERNAL_BOOKING: "需外部预订",
    BookingStatus.UNAVAILABLE: "不可预订",
}
_LINK_TYPE_LABELS: dict[LinkType, str] = {
    LinkType.OFFICIAL: "官方链接",
    LinkType.BOOKING: "预订链接",
    LinkType.MAP: "地图链接",
    LinkType.GUIDE: "攻略链接",
    LinkType.REFERENCE: "参考链接",
    LinkType.NONE: "无",
}
_WEEKDAY_LABELS: tuple[str, ...] = (
    "周一",
    "周二",
    "周三",
    "周四",
    "周五",
    "周六",
    "周日",
)
_DAY_TITLE_PREFIX_RE = re.compile(r"^第\s*\d+\s*天\s*[：:·\-]?\s*")

_AMAP_EVIDENCE_GROUPS: tuple[tuple[str, frozenset[Capability]], ...] = (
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
_AMAP_FACT_FIELDS: tuple[tuple[str, str], ...] = (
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
_AMAP_DISCLAIMER = "仅用于跳转/唤起高德，不自动下单或支付。"

_ITEM_KIND_LABELS: dict[ItineraryItemType, str] = {
    ItineraryItemType.TRANSPORT: "交通",
    ItineraryItemType.ATTRACTION: "景点",
    ItineraryItemType.HOTEL: "住宿",
    ItineraryItemType.TICKET: "门票",
    ItineraryItemType.MEAL: "餐饮",
    ItineraryItemType.FREE_TIME: "自由活动",
    ItineraryItemType.OTHER: "其他",
}
_CAPABILITY_LABELS: dict[Capability, str] = {
    Capability.TRAIN: "火车",
    Capability.ROUTE: "路线",
    Capability.WEATHER: "天气",
    Capability.POI: "地点",
    Capability.HOTEL: "酒店",
    Capability.TICKET: "门票",
    Capability.WEB: "网页",
    Capability.GEOCODE: "地理编码",
    Capability.REVERSE_GEOCODE: "逆地理编码",
    Capability.POI_DETAIL: "地点详情",
    Capability.NEARBY: "周边",
    Capability.DISTANCE: "距离",
    Capability.NAV_LINK: "导航链接",
    Capability.TAXI_LINK: "打车链接",
    Capability.PERSONAL_MAP: "专属地图",
}
_BUDGET_CATEGORY_LABELS: dict[BudgetCategory, str] = {
    BudgetCategory.TRANSPORTATION: "交通",
    BudgetCategory.ACCOMMODATION: "住宿",
    BudgetCategory.TICKETS: "门票",
    BudgetCategory.LOCAL_TRANSPORT: "市内交通",
    BudgetCategory.FOOD: "餐饮",
    BudgetCategory.OTHER: "其他",
}
_EVIDENCE_STATUS_LABELS: dict[EvidenceStatus, str] = {
    EvidenceStatus.LIVE: "实时",
    EvidenceStatus.CACHED: "缓存",
    EvidenceStatus.ESTIMATED: "估算",
    EvidenceStatus.UNAVAILABLE: "不可用",
    EvidenceStatus.CONFLICTING: "冲突",
}
_PROVIDER_LABELS: dict[str, str] = {
    "amap": "高德",
    "12306": "12306",
    "fliggy": "飞猪",
    "trip.com": "Trip.com",
    "tavily": "Tavily",
}
_MODE_LABELS: dict[str, str] = {
    "bus": "公交",
    "公交": "公交",
    "subway": "地铁",
    "metro": "地铁",
    "地铁": "地铁",
    "walk": "步行",
    "walking": "步行",
    "步行": "步行",
    "drive": "驾车",
    "driving": "驾车",
    "car": "驾车",
    "驾车": "驾车",
    "taxi": "打车",
    "打车": "打车",
    "bike": "骑行",
    "bicycle": "骑行",
    "cycling": "骑行",
    "骑行": "骑行",
    "train": "火车",
    "rail": "火车",
    "火车": "火车",
    "flight": "飞机",
    "飞机": "飞机",
}
_LEG_STATUS_LABELS: dict[str, str] = {
    "live": "实时",
    "cached": "缓存",
    "estimated": "估算",
    "unavailable": "不可用",
    "conflicting": "冲突",
}
_FREE_ITEM_NOTE = "免费项目（无需购票；如需场馆预约请以官方要求为准）"
_HOTEL_PRICE_NOTE = "查询价，房型/是否含税/取消政策待确认"
_TRANSPORT_NOTE = "票价/余票/座席以 12306 或承运方为准"
_TICKET_NOTE = "门票价格/预约规则待确认"
_MAX_NEARBY_IN_VIEW = 5


def normalize_formats(formats: Iterable[str]) -> list[str]:
    """Validate and normalize requested output formats, preserving order."""

    normalized: list[str] = []
    for raw in formats:
        key = str(raw).strip().casefold()
        mapped = _FORMAT_ALIASES.get(key)
        if mapped is None:
            supported = ", ".join(SUPPORTED_FORMATS)
            raise ValueError(f"unsupported format {raw!r}; supported: {supported}")
        if mapped not in normalized:
            normalized.append(mapped)
    if not normalized:
        raise ValueError("at least one output format is required")
    return normalized


def compute_render_content_hash(itinerary: Itinerary) -> str:
    """Return the stable ``sha256:...`` digest used for approved content."""

    payload = canonical_json(itinerary.model_dump(mode="json"))
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def _clean(value: object) -> str:
    text = str(value).replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    return " ".join(text.split())


def _md_cell(value: object) -> str:
    return _clean(value).replace("|", "\\|")


def _money(amount: float, currency: str) -> str:
    return f"{currency} {amount:.2f}"


def _item_cost_text(item: ItineraryItem) -> str:
    if not item.cost_known:
        return "费用待确认"
    if item.cost <= 0:
        return "免费"
    return _money(item.cost, item.currency)


def _budget_line_cost_text(
    line: BudgetLine,
    currency: str,
    *,
    subtotal: bool = False,
) -> str:
    if not line.cost_known:
        return "待确认"
    if line.amount <= 0:
        return "免费"
    amount = line.amount * line.quantity if subtotal else line.amount
    return _money(amount, currency)


def _dedupe_labels(labels: Iterable[str]) -> list[str]:
    unique: list[str] = []
    for label in labels:
        cleaned = _clean(label)
        if cleaned and cleaned not in unique:
            unique.append(cleaned)
    return unique


def _budget_unconfirmed(budget: Budget) -> tuple[int, list[str]]:
    line_labels = _dedupe_labels(
        line.label for line in budget.lines if not line.cost_known
    )
    line_count = sum(1 for line in budget.lines if not line.cost_known)
    labels = _dedupe_labels(budget.unconfirmed_labels)
    if not labels:
        labels = line_labels
    count = budget.unconfirmed_count if budget.unconfirmed_count > 0 else line_count
    if count == 0 and labels:
        count = len(labels)
    return count, labels


def _budget_status_text(budget: Budget, unconfirmed_count: int) -> str:
    if unconfirmed_count > 0:
        if budget.within_budget is None:
            return f"未设置预算上限（仍有 {unconfirmed_count} 项待确认）"
        if budget.within_budget:
            return f"已知费用在预算范围内（仍有 {unconfirmed_count} 项待确认）"
        return f"已知费用超出预算（仍有 {unconfirmed_count} 项待确认）"
    if budget.within_budget is None:
        return "未设置预算上限"
    if budget.within_budget:
        return "在预算范围内"
    return "超出预算"


def _weather_notice(itinerary: Itinerary, evidence: Sequence[Evidence]) -> str | None:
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


def _info_status(status: InformationStatus) -> str:
    return _INFORMATION_LABELS.get(status, status.value)


def _booking_status(status: BookingStatus) -> str:
    label = _BOOKING_LABELS.get(status, status.value)
    return label


def _booking_label(status: BookingStatus) -> str:
    return _BOOKING_LABELS.get(status, status.value)


def _item_kind_label(kind: ItineraryItemType) -> str:
    return _ITEM_KIND_LABELS.get(kind, kind.value)


def _link_type_label(link_type: LinkType) -> str:
    return _LINK_TYPE_LABELS.get(link_type, link_type.value)


def _weekday_label(value: date) -> str:
    return _WEEKDAY_LABELS[value.weekday()]


def _date_with_weekday(value: date) -> str:
    return f"{value.isoformat()}（{_weekday_label(value)}）"


def _display_day_title(day: ItineraryDay) -> str:
    cleaned = _clean(day.title)
    stripped = _DAY_TITLE_PREFIX_RE.sub("", cleaned).strip()
    return stripped


def _day_heading_text(day: ItineraryDay) -> str:
    heading = f"第 {day.day} 天 · {_date_with_weekday(day.date)}"
    title = _display_day_title(day)
    if title:
        heading += f" · {title}"
    return heading


def _budget_category_label(category: BudgetCategory) -> str:
    return _BUDGET_CATEGORY_LABELS.get(category, category.value)


def _capability_label(capability: Capability) -> str:
    label = _CAPABILITY_LABELS.get(capability)
    if label is None:
        return capability.value
    return f"{label} ({capability.value})"


def _evidence_status_label(status: EvidenceStatus) -> str:
    label = _EVIDENCE_STATUS_LABELS.get(status)
    if label is None:
        return status.value
    return f"{label} ({status.value})"


def _provider_label(provider: str | None) -> str:
    if provider is None or not provider.strip():
        return "来源"
    cleaned = _clean(provider)
    return _PROVIDER_LABELS.get(cleaned.casefold(), cleaned)


def _mode_label(mode: str | None) -> str:
    if mode is None or not mode.strip():
        return "待确认"
    cleaned = _clean(mode)
    return _MODE_LABELS.get(cleaned.casefold(), cleaned)


def _leg_status_label(status: str) -> str:
    cleaned = _clean(status)
    return _LEG_STATUS_LABELS.get(cleaned.casefold(), "待确认")


def _is_free_item(item: ItineraryItem) -> bool:
    return item.cost_known and item.cost <= 0


def _hotel_stay_text(itinerary: Itinerary) -> str:
    date_range = itinerary.date_range
    if date_range is None:
        return "入住日期/离店日期/晚数未提供"
    return (
        f"入住日期 {date_range.start_date.isoformat()} · "
        f"离店日期 {date_range.end_date.isoformat()} · "
        f"共 {date_range.nights} 晚"
    )


def _item_booking_line_markdown(item: ItineraryItem) -> str:
    if _is_free_item(item) and item.kind in _BOOKABLE_KINDS:
        return f"- 预订说明: {_FREE_ITEM_NOTE}"
    return f"- 预订状态: {_booking_status(item.booking_status)}"


def _item_guidance_lines(itinerary: Itinerary, item: ItineraryItem) -> list[str]:
    lines: list[str] = []
    if item.kind is ItineraryItemType.HOTEL:
        lines.append(f"- 住宿信息: {_hotel_stay_text(itinerary)}")
        lines.append(f"- 预订提示: {_HOTEL_PRICE_NOTE}")
    elif item.kind is ItineraryItemType.TRANSPORT:
        lines.append(f"- 预订提示: {_TRANSPORT_NOTE}")
    elif item.kind is ItineraryItemType.TICKET:
        lines.append(f"- 预订提示: {_TICKET_NOTE}")
    return lines


def _item_guidance_pairs(
    itinerary: Itinerary,
    item: ItineraryItem,
) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    if _is_free_item(item) and item.kind in _BOOKABLE_KINDS:
        pairs.append(("预订说明", _FREE_ITEM_NOTE))
    if item.kind is ItineraryItemType.HOTEL:
        pairs.append(("住宿信息", _hotel_stay_text(itinerary)))
        pairs.append(("酒店提示", _HOTEL_PRICE_NOTE))
    elif item.kind is ItineraryItemType.TRANSPORT:
        pairs.append(("交通提示", _TRANSPORT_NOTE))
    elif item.kind is ItineraryItemType.TICKET:
        pairs.append(("门票提示", _TICKET_NOTE))
    return pairs


def _markdown_link(label: str, url: str | None) -> str:
    if url is None or not url.strip():
        return "无"
    return f"[{_clean(label)}]({url.strip()})"


def _time_text(value: datetime) -> str:
    return value.isoformat()


def _time_range(item: ItineraryItem) -> str:
    start = _time_text(item.start_at)
    if item.end_at is None:
        return start
    return f"{start} → {_time_text(item.end_at)}"


def _evidence_index(evidence: Sequence[Evidence]) -> dict[str, Evidence]:
    return {item.evidence_id: item for item in evidence}


def _bullet_items(values: Sequence[str]) -> list[str]:
    if not values:
        return ["- 无"]
    return [f"- {_clean(value)}" for value in values]


def _item_link_lines(
    item: ItineraryItem,
    evidence_by_id: Mapping[str, Evidence] | None = None,
) -> list[str]:
    lines = [
        f"  - 来源链接: {_markdown_link(item.provider or '来源', item.source_url)}",
        f"  - 跳转链接: {_markdown_link(item.action_url or '跳转', item.action_url)}",
        f"  - 链接类型: {_link_type_label(item.link_type)}",
    ]
    if item.map_url:
        lines.append(f"  - 导航链接: {_markdown_link('高德导航', item.map_url)}")
    if evidence_by_id is not None:
        for evidence_id in item.evidence_ids:
            evidence = evidence_by_id.get(evidence_id)
            if evidence is None:
                continue
            if evidence.source_url or evidence.action_url:
                lines.append(
                    "  - 证据链接 "
                    f"`{evidence_id}`: "
                    f"来源={_markdown_link(evidence.provider, evidence.source_url)}; "
                    f"跳转={_markdown_link(evidence.action_url or '跳转', evidence.action_url)}"
                )
    return lines


def _format_number(value: float) -> str:
    rounded = round(float(value), 1)
    if abs(rounded - round(rounded)) < 0.05:
        return str(int(round(rounded)))
    return f"{rounded:.1f}"


def _distance_text(value: float | None) -> str:
    if value is None:
        return "待确认"
    return f"{_format_number(value)} 米"


def _duration_text(value: float | None) -> str:
    if value is None:
        return "待确认"
    return f"{_format_number(value)} 分钟"


def _render_day_transit_markdown(
    day: ItineraryDay,
    *,
    is_last_day: bool,
    buffer_info: ReturnBufferInfo | None,
) -> list[str]:
    if not day.transit_legs:
        if is_last_day and buffer_info is not None and buffer_info.is_tight:
            return ["### 返程缓冲提醒", "", f"- {_clean(buffer_info.message)}", ""]
        return []
    lines = ["### 每日交通衔接", ""]
    for leg in day.transit_legs:
        mode = _clean(leg.mode) if leg.mode else "待确认"
        evidence_text = (
            ", ".join(f"`{evidence_id}`" for evidence_id in leg.evidence_ids)
            if leg.evidence_ids
            else "无"
        )
        parts = [
            f"{_clean(leg.from_name)} → {_clean(leg.to_name)}",
            f"方式: {mode}",
            f"距离: {_distance_text(leg.distance_meters)}",
            f"耗时: {_duration_text(leg.duration_minutes)}",
            f"状态: {_clean(leg.status)}",
            f"证据: {evidence_text}",
        ]
        line = "- " + " · ".join(parts)
        if leg.taxi_url:
            line += f" · 打车: {_markdown_link('高德打车', leg.taxi_url)}"
        lines.append(line)
    if is_last_day and buffer_info is not None:
        if buffer_info.is_tight:
            lines.append(f"- 返程缓冲提醒: {_clean(buffer_info.message)}")
        else:
            lines.append(f"- 返程缓冲: {_clean(buffer_info.message)}")
    lines.append("")
    return lines


def _render_evidence_block(evidence: Sequence[Evidence]) -> list[str]:
    if not evidence:
        return ["- 无"]
    lines: list[str] = []
    for item in evidence:
        parts: list[str] = [
            f"`{_clean(item.evidence_id)}`",
            f"来源: {_clean(item.provider)}",
            f"能力: {_clean(_capability_label(item.capability))}",
            f"状态: {_clean(_evidence_status_label(item.status))}",
        ]
        if item.title:
            parts.append(f"标题: {_clean(item.title)}")
        query_text = _readable_query(item)
        if query_text:
            parts.append(f"查询: {query_text}")
        if item.source_url:
            parts.append(
                f"来源链接: {_markdown_link(item.provider or '来源', item.source_url)}"
            )
        if item.action_url:
            parts.append(f"跳转链接: {_markdown_link('跳转', item.action_url)}")
        lines.append("- " + " · ".join(parts))
    return lines


def _booking_relevant_items(
    itinerary: Itinerary,
) -> list[tuple[int, str, ItineraryItem]]:
    rows: list[tuple[int, str, ItineraryItem]] = []
    for day in itinerary.days:
        for item in day.items:
            if item.kind in _BOOKABLE_KINDS or (
                item.booking_status is BookingStatus.REQUIRES_EXTERNAL_BOOKING
            ):
                rows.append((day.day, day.date.isoformat(), item))
    return rows


def _amap_evidence_groups(
    evidence: Sequence[Evidence],
) -> list[tuple[str, list[Evidence]]]:
    groups: list[tuple[str, list[Evidence]]] = []
    for title, capabilities in _AMAP_EVIDENCE_GROUPS:
        items = [item for item in evidence if item.capability in capabilities]
        if items:
            groups.append((title, items))
    return groups


def _amap_scalar_text(value: object) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (str, int, float)):
        cleaned = _clean(value)
        return cleaned or None
    return None


def _amap_fact_pairs(data: Mapping[str, Any]) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    seen_labels: set[str] = set()
    for key, label in _AMAP_FACT_FIELDS:
        if key not in data or label in seen_labels:
            continue
        value = _amap_scalar_text(data.get(key))
        if value is None:
            continue
        seen_labels.add(label)
        pairs.append((label, value))
    return pairs


def _is_amap_deeplink(url: str | None) -> bool:
    return bool(url and url.strip().casefold().startswith("amapuri://"))


def _point_text(value: object) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        cleaned = _clean(value)
        if not cleaned:
            return None
        if cleaned.startswith(("{", "[")):
            try:
                parsed = json.loads(cleaned)
            except (json.JSONDecodeError, TypeError):
                return cleaned
            return _point_text(parsed) or cleaned
        return cleaned
    if isinstance(value, Mapping):
        name: str | None = None
        for key in ("name", "title", "address", "keyword"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                name = _clean(candidate)
                break
        location: str | None = None
        for key in ("location", "coordinate", "coordinates", "coords"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                location = _clean(candidate)
                break
        if location is None:
            lon = value.get("lon", value.get("lng", value.get("longitude")))
            lat = value.get("lat", value.get("latitude"))
            if isinstance(lon, (str, int, float)) and not isinstance(lon, bool) and isinstance(
                lat, (str, int, float)
            ) and not isinstance(lat, bool):
                location = f"{_clean(lon)},{_clean(lat)}"
        if name and location:
            return f"{name}（{location}）"
        return name or location
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        if len(value) == 2 and all(
            isinstance(entry, (int, float)) and not isinstance(entry, bool)
            for entry in value
        ):
            return f"{_clean(value[0])},{_clean(value[1])}"
        parts = [part for entry in value if (part := _point_text(entry))]
        return "、".join(parts) or None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _clean(value)
    return None


def _route_endpoints_text(*sources: Mapping[str, Any]) -> str | None:
    origin: str | None = None
    destination: str | None = None
    for source in sources:
        if origin is None:
            for key in ("origin", "from", "start"):
                candidate = _point_text(source.get(key))
                if candidate:
                    origin = candidate
                    break
        if destination is None:
            for key in ("destination", "to", "end"):
                candidate = _point_text(source.get(key))
                if candidate:
                    destination = candidate
                    break
    if origin and destination:
        return f"{origin} → {destination}"
    return None


def _query_scalar_parts(source: Mapping[str, Any]) -> list[str]:
    parts: list[str] = []
    for key in (
        "keyword",
        "city",
        "name",
        "address",
        "location",
        "date",
        "start_date",
        "end_date",
        "mode",
        "type",
    ):
        value = _amap_scalar_text(source.get(key))
        if value and value not in parts:
            parts.append(value)
    return parts


def _readable_query(item: Evidence) -> str:
    raw = item.query.strip()
    if not raw:
        return ""
    if not raw.startswith(("{", "[")):
        return raw if len(raw) <= 120 else f"{raw[:117]}…"
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return _clean(item.title) if item.title else "已提供查询参数"
    if isinstance(parsed, Mapping):
        endpoints = _route_endpoints_text(parsed, item.data)
        if endpoints:
            return endpoints
        parts = _query_scalar_parts(parsed)
        if parts:
            joined = " · ".join(parts)
            return joined if len(joined) <= 120 else f"{joined[:117]}…"
        if item.title:
            return _clean(item.title)
        return "已提供查询参数"
    if isinstance(parsed, Sequence) and not isinstance(parsed, (str, bytes)):
        coordinates = _point_text(parsed)
        if coordinates:
            return coordinates
    return _clean(item.title) if item.title else "已提供查询参数"


def _limit_amap_group_items(
    items: Sequence[Evidence],
) -> tuple[list[Evidence], int]:
    visible: list[Evidence] = []
    nearby_shown = 0
    hidden = 0
    for item in items:
        if item.capability is Capability.NEARBY:
            if nearby_shown >= _MAX_NEARBY_IN_VIEW:
                hidden += 1
                continue
            nearby_shown += 1
        visible.append(item)
    return visible, hidden


def _associated_evidence_ids(itinerary: Itinerary) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for day in itinerary.days:
        for item in day.items:
            for evidence_id in item.evidence_ids:
                if evidence_id not in seen:
                    seen.add(evidence_id)
                    ordered.append(evidence_id)
        for leg in day.transit_legs:
            for evidence_id in leg.evidence_ids:
                if evidence_id not in seen:
                    seen.add(evidence_id)
                    ordered.append(evidence_id)
    return ordered


def _render_amap_evidence_markdown(
    itinerary: Itinerary,
    evidence: Sequence[Evidence],
) -> list[str]:
    groups = _amap_evidence_groups(evidence)
    if not groups:
        return []
    weather_notice = _weather_notice(itinerary, evidence)
    lines: list[str] = [
        "## 高德出行增强",
        "",
        f"> 提示：{_AMAP_DISCLAIMER}",
        "",
    ]
    for title, items in groups:
        lines.append(f"### {title}")
        lines.append("")
        if title == "天气" and weather_notice:
            lines.append(f"> {_clean(weather_notice)}")
            lines.append("")
        if title == "高德唤端链接":
            lines.append(f"- 提示：{_AMAP_DISCLAIMER}")
        visible_items, hidden_nearby = _limit_amap_group_items(items)
        for item in visible_items:
            heading = (
                f"- 证据 `{_clean(item.evidence_id)}` · 供应商 `{_clean(item.provider)}` · "
                f"能力 `{item.capability.value}` · 状态 `{item.status.value}`"
            )
            if item.title:
                heading += f" · 标题: {_clean(item.title)}"
            lines.append(heading)
            query_text = _readable_query(item)
            if query_text:
                lines.append(f"  - 查询: {query_text}")
            facts = _amap_fact_pairs(item.data)
            if facts:
                lines.append(
                    "  - 关键事实: " + "；".join(f"{label}: {value}" for label, value in facts)
                )
            lines.append(
                "  - 来源链接: "
                + _markdown_link(item.provider or "来源", item.source_url)
            )
            action_label = "唤起高德" if _is_amap_deeplink(item.action_url) else "跳转"
            lines.append(
                f"  - 跳转链接: {_markdown_link(action_label, item.action_url)}"
            )
        if hidden_nearby > 0:
            lines.append(f"- 其余 {hidden_nearby} 条见 evidence.json")
        lines.append("")
    return lines


def _render_weather_backups_markdown(itinerary: Itinerary) -> list[str]:
    days = [day for day in itinerary.days if day.weather_backups]
    if not days:
        return []
    lines: list[str] = ["## 雨天备选", ""]
    for day in days:
        for backup in day.weather_backups:
            heading = f"### 第 {backup.day} 天 · {_date_with_weekday(backup.date)}"
            title = _display_day_title(day)
            if title:
                heading += f" · {title}"
            lines.append(heading)
            lines.append("")
            lines.append(f"- 日期: {_date_with_weekday(backup.date)}")
            weather_text = _clean(backup.weather) if backup.weather else "未提供"
            lines.append(f"- 天气: {weather_text}")
            missing = backup.is_fallback_missing or not backup.backup_name.strip()
            if missing:
                lines.append("- 备选: 暂无合适室内备选")
                if backup.reason:
                    lines.append(f"- 提醒: {_clean(backup.reason)}")
            else:
                lines.append(f"- 备选: {_clean(backup.backup_name)}")
                if backup.address:
                    lines.append(f"- 地址: {_clean(backup.address)}")
                if backup.reason:
                    lines.append(f"- 原因: {_clean(backup.reason)}")
                lines.append(
                    f"- 来源链接: {_markdown_link('查看来源', backup.source_url)}"
                )
            lines.append("")
    return lines


def render_itinerary_markdown(
    itinerary: Itinerary,
    evidence: Sequence[Evidence] = (),
) -> str:
    """Render the full itinerary card as Markdown using only model facts."""

    evidence_by_id = _evidence_index(evidence)
    title = _clean(itinerary.title) if itinerary.title else f"行程 {itinerary.trip_id}"
    date_range = (
        f"{itinerary.date_range.start_date.isoformat()} ~ "
        f"{itinerary.date_range.end_date.isoformat()}"
        if itinerary.date_range is not None
        else "未提供"
    )
    destinations = "、".join(_clean(dest) for dest in itinerary.destinations) or "未提供"

    lines: list[str] = [
        f"# {title}",
        "",
        f"- 行程 ID: `{itinerary.trip_id}`",
        f"- 版本: {itinerary.revision}",
        f"- 出发地: {_clean(itinerary.origin) if itinerary.origin else '未提供'}",
        f"- 目的地: {destinations}",
        f"- 日期范围: {date_range}",
        f"- 生成时间: {_time_text(itinerary.generated_at)}",
    ]
    if itinerary.change_reason:
        lines.append(f"- 修改原因: {_clean(itinerary.change_reason)}")
    if itinerary.personal_map_url:
        lines.append(
            f"- 专属地图: {_markdown_link('高德专属地图', itinerary.personal_map_url)}"
        )
    lines.extend(
        [
            "",
            "> 说明：信息状态反映查询结果，预订状态以实际为准；本交付包不代表已完成预订或支付。",
            "",
            "## 每日行程",
            "",
        ]
    )

    if not itinerary.days:
        lines.append("- 无每日行程安排")
    last_day = (
        max(itinerary.days, key=lambda value: (value.day, value.date))
        if itinerary.days
        else None
    )
    buffer_info = analyze_return_buffer(itinerary)
    for day in itinerary.days:
        lines.append(f"## {_day_heading_text(day)}")
        lines.append("")
        if day.notes:
            lines.extend(_bullet_items(day.notes))
            lines.append("")
        if not day.items:
            lines.append("- 当天无安排")
            lines.append("")
        else:
            for item in day.items:
                start_label = item.start_at.strftime("%H:%M")
                end_label = (
                    item.end_at.strftime("%H:%M") if item.end_at is not None else None
                )
                time_label = (
                    f"{start_label}–{end_label}" if end_label is not None else start_label
                )
                lines.append(
                    f"### {time_label} · {_item_kind_label(item.kind)} · "
                    f"{_clean(item.title)}"
                )
                lines.append(f"- 项目 ID: `{item.item_id}`")
                lines.append(f"- 时间: {_time_range(item)}")
                lines.append(f"- 信息状态: {_info_status(item.information_status)}")
                lines.append(_item_booking_line_markdown(item))
                if item.city:
                    lines.append(f"- 城市: {_clean(item.city)}")
                if item.location:
                    lines.append(f"- 地点: {_clean(item.location)}")
                if item.provider or item.external_id:
                    provider = _clean(item.provider) if item.provider else "未提供"
                    external = _clean(item.external_id) if item.external_id else "未提供"
                    lines.append(f"- 供应商/外部 ID: {provider} / {external}")
                lines.append(f"- 费用: {_item_cost_text(item)}")
                lines.extend(_item_guidance_lines(itinerary, item))
                evidence_text = (
                    ", ".join(f"`{eid}`" for eid in item.evidence_ids)
                    if item.evidence_ids
                    else "无"
                )
                lines.append(f"- 证据: {evidence_text}")
                lines.extend(_item_link_lines(item, evidence_by_id))
                if item.notes:
                    lines.append(
                        "- 备注: " + "；".join(_clean(note) for note in item.notes)
                    )
                lines.append("")
        is_last_day = (
            last_day is not None
            and day.day == last_day.day
            and day.date == last_day.date
        )
        lines.extend(
            _render_day_transit_markdown(
                day,
                is_last_day=is_last_day,
                buffer_info=buffer_info,
            )
        )

    weather_backup_lines = _render_weather_backups_markdown(itinerary)
    if weather_backup_lines:
        if lines and lines[-1] != "":
            lines.append("")
        lines.extend(weather_backup_lines)
    amap_lines = _render_amap_evidence_markdown(itinerary, evidence)
    if amap_lines:
        if lines and lines[-1] != "":
            lines.append("")
        lines.extend(amap_lines)

    budget = itinerary.budget
    limit_text = (
        _money(budget.limit, budget.currency) if budget.limit is not None else "未设置"
    )
    unconfirmed_count, unconfirmed_labels = _budget_unconfirmed(budget)
    within_text = _budget_status_text(budget, unconfirmed_count)
    budget_summary_lines = [
        f"- 币种: {budget.currency}",
        f"- 已知费用小计: {_money(budget.total, budget.currency)}",
        f"- 待确认项目: {unconfirmed_count} 项",
        f"- 人均（已知费用）: {_money(budget.per_person, budget.currency)}",
        f"- 预算上限: {limit_text}",
        f"- 预算判断: {within_text}",
        f"- 明细行数: {len(budget.lines)}",
    ]
    if unconfirmed_labels:
        budget_summary_lines.append(
            "- 待确认项目列表: " + "、".join(unconfirmed_labels)
        )
    lines.extend(
        [
            "## 预算汇总",
            "",
            *budget_summary_lines,
            "",
            "## 假设",
            "",
            *_bullet_items(itinerary.assumptions),
            "",
            "## 风险",
            "",
            *_bullet_items(itinerary.risks),
            "",
            "## 待确认项",
            "",
            *_bullet_items(itinerary.pending_confirmations),
            "",
            "## 待预订清单",
            "",
        ]
    )
    booking_items = _booking_relevant_items(itinerary)
    if not booking_items:
        lines.append("- 无待预订项")
    else:
        for day_number, day_date, item in booking_items:
            if _is_free_item(item) and item.kind in _BOOKABLE_KINDS:
                booking_text = _FREE_ITEM_NOTE
            else:
                booking_text = _booking_status(item.booking_status)
            guidance = "；".join(
                _item_guidance_lines(itinerary, item)
            )
            extra = f"; {guidance}" if guidance else ""
            lines.append(
                f"- 第 {day_number} 天（{day_date}）{_item_kind_label(item.kind)} "
                f"{_clean(item.title)} — {booking_text}{extra}; "
                f"跳转={_markdown_link(item.action_url or '跳转', item.action_url)}"
            )
    associated_ids = _associated_evidence_ids(itinerary)
    associated_evidence = [
        evidence_by_id[evidence_id]
        for evidence_id in associated_ids
        if evidence_id in evidence_by_id
    ]
    lines.extend(["", "## 证据与来源", ""])
    if associated_evidence:
        lines.extend(_render_evidence_block(associated_evidence))
    else:
        lines.append("- 当前行程暂无关联证据。")
    lines.append(
        f"- 完整检索证据共 {len(evidence)} 条，已保存在 `evidence.json`。"
    )
    return "\n".join(lines).rstrip() + "\n"


def render_trip_json(itinerary: Itinerary) -> str:
    """Render the itinerary as deterministic JSON without invented fields."""

    payload = itinerary.model_dump(mode="json")
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def render_evidence_json(evidence: Sequence[Evidence]) -> str:
    """Render all evidence records as deterministic JSON."""

    payload = [item.model_dump(mode="json") for item in evidence]
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def render_budget_markdown(itinerary: Itinerary) -> str:
    """Render deterministic budget summary and lines as Markdown."""

    budget = itinerary.budget
    limit_text = (
        _money(budget.limit, budget.currency) if budget.limit is not None else "未设置"
    )
    unconfirmed_count, unconfirmed_labels = _budget_unconfirmed(budget)
    within_text = _budget_status_text(budget, unconfirmed_count)
    lines: list[str] = [
        f"# 预算汇总 · {_clean(itinerary.title) if itinerary.title else itinerary.trip_id}",
        "",
        f"- 行程 ID: `{itinerary.trip_id}`",
        f"- 版本: {itinerary.revision}",
        f"- 币种: {budget.currency}",
        f"- 已知费用小计: {_money(budget.total, budget.currency)}",
        f"- 待确认项目数: {unconfirmed_count}",
        f"- 人均（已知费用）: {_money(budget.per_person, budget.currency)}",
        f"- 预算上限: {limit_text}",
        f"- 预算判断: {within_text}",
    ]
    if unconfirmed_labels:
        lines.append("- 待确认项目列表: " + "、".join(unconfirmed_labels))
    lines.extend(["", "## 预算明细", ""])
    if not budget.lines:
        lines.append("- 无预算明细")
    else:
        lines.extend(
            [
                "| 类别 | 项目 | 数量 | 单价 | 小计 | 信息状态 |",
                "|---|---|---:|---:|---:|---|",
            ]
        )
        for line in budget.lines:
            status = (
                _info_status(line.information_status)
                if line.information_status is not None
                else "未提供"
            )
            lines.append(
                "| "
                + " | ".join(
                    [
                        _md_cell(_budget_category_label(line.category)),
                        _md_cell(line.label),
                        str(line.quantity),
                        _md_cell(
                            _budget_line_cost_text(line, budget.currency)
                        ),
                        _md_cell(
                            _budget_line_cost_text(
                                line,
                                budget.currency,
                                subtotal=True,
                            )
                        ),
                        _md_cell(status),
                    ]
                )
                + " |"
            )
    notes = list(budget.notes)
    if unconfirmed_count > 0:
        labels_text = (
            "：" + "、".join(unconfirmed_labels) if unconfirmed_labels else ""
        )
        notes.append(
            f"待确认项目 {unconfirmed_count} 项{labels_text}，"
            "当前小计仅统计已知费用与已知免费项目，不含待确认项目。"
        )
    lines.extend(["", "## 预算说明", "", *_bullet_items(notes)])
    return "\n".join(lines).rstrip() + "\n"


def render_booking_checklist_markdown(
    itinerary: Itinerary,
    evidence: Sequence[Evidence] = (),
) -> str:
    """Render the booking checklist with explicit booking status and links."""

    evidence_by_id = _evidence_index(evidence)
    lines: list[str] = [
        "# 待预订清单",
        "",
        f"- 行程 ID: `{itinerary.trip_id}`",
        f"- 版本: {itinerary.revision}",
        "",
        "> 说明：查询到的可售信息只代表信息状态，不代表已完成预订；"
        "请通过来源或跳转链接自行完成预订与支付。",
        "",
    ]
    rows = _booking_relevant_items(itinerary)
    if not rows:
        lines.append("- 无待预订项")
        return "\n".join(lines).rstrip() + "\n"

    for day_number, day_date, item in rows:
        lines.append(
            f"## 第 {day_number} 天 · {day_date} · {_clean(item.title)}"
        )
        lines.append(f"- 项目 ID: `{item.item_id}`")
        lines.append(f"- 类型: {_item_kind_label(item.kind)}")
        lines.append(f"- 时间: {_time_range(item)}")
        lines.append(_item_booking_line_markdown(item))
        lines.append(f"- 信息状态: {_info_status(item.information_status)}")
        lines.append(f"- 费用: {_item_cost_text(item)}")
        lines.extend(_item_guidance_lines(itinerary, item))
        if item.provider or item.external_id:
            provider = _clean(item.provider) if item.provider else "未提供"
            external = _clean(item.external_id) if item.external_id else "未提供"
            lines.append(f"- 供应商/外部 ID: {provider} / {external}")
        evidence_text = (
            ", ".join(f"`{eid}`" for eid in item.evidence_ids)
            if item.evidence_ids
            else "无"
        )
        lines.append(f"- 证据: {evidence_text}")
        lines.extend(_item_link_lines(item, evidence_by_id))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_manifest_json(
    itinerary: Itinerary,
    evidence: Sequence[Evidence] = (),
    files: Mapping[str, str] | None = None,
    *,
    content_hash: str | None = None,
) -> str:
    """Render the package manifest with per-file hashes and byte sizes."""

    if files is None:
        files = {
            name: content
            for name, content in _render_content_files(
                itinerary,
                evidence,
                formats=DEFAULT_PACKAGE_FORMATS,
            ).items()
        }
    resolved_hash = (
        content_hash
        if content_hash is not None
        else compute_render_content_hash(itinerary)
    )
    file_entries: list[dict[str, object]] = []
    for name in sorted(files):
        if name == "manifest.json":
            continue
        content = files[name]
        encoded = content.encode("utf-8")
        file_entries.append(
            {
                "path": name,
                "sha256": f"sha256:{hashlib.sha256(encoded).hexdigest()}",
                "size_bytes": len(encoded),
            }
        )
    payload: dict[str, object] = {
        "schema_version": "1.0",
        "trip_id": itinerary.trip_id,
        "revision": itinerary.revision,
        "content_hash": resolved_hash,
        "generated_at": itinerary.generated_at.isoformat(),
        "evidence_count": len(evidence),
        "evidence_ids": [item.evidence_id for item in evidence],
        "files": file_entries,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _render_content_files(
    itinerary: Itinerary,
    evidence: Sequence[Evidence],
    *,
    formats: Sequence[str],
) -> dict[str, str]:
    normalized = normalize_formats(formats)
    files: dict[str, str] = {}
    if "md" in normalized:
        files["itinerary.md"] = render_itinerary_markdown(itinerary, evidence)
    if "json" in normalized:
        files["trip.json"] = render_trip_json(itinerary)
        files["evidence.json"] = render_evidence_json(evidence)
    if "md" in normalized:
        files["budget.md"] = render_budget_markdown(itinerary)
        files["booking-checklist.md"] = render_booking_checklist_markdown(
            itinerary,
            evidence,
        )
    if "html" in normalized:
        files["itinerary.html"] = render_itinerary_html(itinerary, evidence)
    if "ics" in normalized:
        files["itinerary.ics"] = render_itinerary_ics(itinerary)
    return files


def render_package(
    itinerary: Itinerary,
    evidence: Sequence[Evidence] = (),
    *,
    formats: Sequence[str] = DEFAULT_PACKAGE_FORMATS,
    content_hash: str | None = None,
) -> dict[str, str]:
    """Render all requested package files plus ``manifest.json``.

    The returned mapping preserves a deterministic file order and maps file
    names relative to the package directory to UTF-8 text content.
    """

    files = _render_content_files(itinerary, evidence, formats=formats)
    files["manifest.json"] = render_manifest_json(
        itinerary,
        evidence,
        files,
        content_hash=content_hash,
    )
    return files


_HTML_CSS = """
:root {
  color-scheme: light;
  --bg: #f5f1e8;
  --surface: #fffdf9;
  --surface-soft: #faf6ee;
  --ink: #17212b;
  --muted: #596675;
  --line: #e1d9ca;
  --line-soft: #eee7da;
  --accent: #0b6e65;
  --accent-strong: #07504a;
  --accent-soft: #e1f2ee;
  --info: #2f6ca8;
  --info-soft: #eaf2fc;
  --warn: #855000;
  --warn-soft: #fff3dc;
  --warn-line: #efd09a;
  --danger: #a3212f;
  --danger-soft: #fdecef;
  --danger-line: #f0c1c8;
  --focus: #0b6e65;
  --radius-sm: 10px;
  --radius: 15px;
  --radius-lg: 24px;
  --shadow-sm: 0 2px 8px rgba(23, 33, 43, 0.05);
  --shadow-md: 0 10px 26px rgba(23, 33, 43, 0.09);
  --shadow-lg: 0 20px 46px rgba(8, 58, 55, 0.22);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC",
    "Hiragino Sans GB", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif;
}
*,
*::before,
*::after {
  box-sizing: border-box;
}
html {
  scroll-behavior: smooth;
  -webkit-text-size-adjust: 100%;
}
body {
  margin: 0;
  background: var(--bg);
  color: var(--ink);
  font-size: 16px;
  line-height: 1.65;
  -webkit-font-smoothing: antialiased;
}
h1, h2, h3, h4, p, li, dd, dt, a, strong {
  overflow-wrap: anywhere;
}
a {
  color: var(--accent-strong);
  text-decoration-thickness: 1px;
  text-underline-offset: 2px;
}
a:hover {
  color: var(--accent);
}
:focus-visible {
  outline: 3px solid var(--focus);
  outline-offset: 2px;
  border-radius: 6px;
}
.hero :focus-visible {
  outline-color: #ffe08a;
}
.skip-link {
  position: fixed;
  top: 0;
  left: -9999px;
  z-index: 60;
  padding: 10px 16px;
  color: #fff;
  background: var(--ink);
  border-radius: 0 0 10px 0;
}
.skip-link:focus {
  left: 0;
}
.topbar {
  position: sticky;
  top: 0;
  z-index: 40;
  background: rgba(255, 253, 249, 0.94);
  border-bottom: 1px solid var(--line);
}
.topbar-inner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  width: min(1160px, calc(100% - 28px));
  margin: 0 auto;
  padding: 9px 0;
}
.brand {
  flex: 0 1 auto;
  min-width: 0;
  max-width: 38vw;
  overflow: hidden;
  color: var(--ink);
  font-size: 0.94rem;
  font-weight: 700;
  text-decoration: none;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.brand:hover {
  color: var(--accent-strong);
}
.quick-nav {
  display: flex;
  flex: 1 1 auto;
  justify-content: flex-end;
  gap: 4px;
  min-width: 0;
  overflow-x: auto;
  scrollbar-width: none;
}
.quick-nav::-webkit-scrollbar {
  display: none;
}
.quick-nav a {
  flex: 0 0 auto;
  padding: 5px 10px;
  color: var(--muted);
  font-size: 0.84rem;
  font-weight: 600;
  text-decoration: none;
  white-space: nowrap;
  border-radius: 999px;
}
.quick-nav a:hover {
  color: var(--accent-strong);
  background: var(--accent-soft);
}
.wrap {
  width: min(1160px, calc(100% - 32px));
  margin: 0 auto;
}
.hero {
  position: relative;
  margin: 22px auto 8px;
  padding: clamp(22px, 3.4vw, 38px);
  color: #fff;
  background:
    radial-gradient(circle at 88% 10%, rgba(255, 255, 255, 0.17), transparent 34%),
    linear-gradient(135deg, #074b47 0%, #0c6a63 55%, #1f9184 100%);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-lg);
  overflow: hidden;
}
.hero-top {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px 22px;
}
.hero-intro {
  flex: 1 1 430px;
  min-width: 0;
}
.hero .eyebrow {
  margin: 0 0 8px;
  color: rgba(255, 255, 255, 0.82);
  font-size: 0.78rem;
  font-weight: 600;
  letter-spacing: 0.1em;
}
.hero h1 {
  margin: 0;
  font-size: clamp(1.7rem, 4vw, 2.65rem);
  line-height: 1.2;
  letter-spacing: -0.01em;
}
.hero-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin: 16px 0 0;
  padding: 0;
  list-style: none;
}
.hero-meta li {
  min-width: 0;
  padding: 5px 12px;
  font-size: 0.88rem;
  background: rgba(255, 255, 255, 0.13);
  border: 1px solid rgba(255, 255, 255, 0.22);
  border-radius: 999px;
}
.hero-meta .meta-label {
  margin-right: 0.45em;
  color: rgba(255, 255, 255, 0.78);
  font-size: 0.76rem;
}
.hero-change {
  margin: 10px 0 0;
  color: rgba(255, 255, 255, 0.9);
  font-size: 0.88rem;
}
.hero-change .meta-label {
  display: inline-block;
  margin-right: 0.5em;
  padding: 2px 8px;
  font-size: 0.76rem;
  background: rgba(255, 255, 255, 0.16);
  border-radius: 999px;
}
.hero-actions {
  display: flex;
  flex: 0 0 auto;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}
.hero-kpis {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(155px, 1fr));
  gap: 10px;
  margin-top: 20px;
}
.hero-stat {
  min-width: 0;
  padding: 12px 14px;
  background: rgba(255, 255, 255, 0.13);
  border: 1px solid rgba(255, 255, 255, 0.22);
  border-radius: 14px;
}
.hero-stat-label {
  display: block;
  color: rgba(255, 255, 255, 0.82);
  font-size: 0.76rem;
}
.hero-stat-value {
  display: block;
  margin-top: 3px;
  font-size: 1.02rem;
  font-weight: 700;
  line-height: 1.45;
}
.hero-stat.is-judgment .hero-stat-value {
  font-size: 0.88rem;
}
.status-pill {
  display: inline-block;
  margin-top: 6px;
  padding: 2px 9px;
  color: var(--accent-strong);
  font-size: 0.76rem;
  font-weight: 700;
  background: rgba(255, 255, 255, 0.94);
  border-radius: 999px;
}
.status-pill.is-over {
  color: var(--danger);
  background: #fff0f1;
}
.hero-alerts {
  display: grid;
  gap: 8px;
  margin-top: 16px;
}
.hero-alert {
  margin: 0;
  padding: 10px 14px;
  color: #1b2733;
  font-size: 0.88rem;
  line-height: 1.55;
  background: rgba(255, 255, 255, 0.96);
  border-left: 4px solid var(--accent);
  border-radius: 12px;
}
.hero-alert.is-warning {
  border-left-color: #c47a00;
}
.hero-alert.is-info {
  border-left-color: var(--info);
}
.hero-alert .alert-label {
  margin-right: 0.45em;
  font-weight: 700;
}
.hero-alert a {
  color: var(--accent-strong);
  font-weight: 600;
}
.hero .disclaimer {
  margin: 15px 0 0;
  padding: 10px 12px;
  color: #fff;
  font-size: 0.82rem;
  background: rgba(0, 0, 0, 0.16);
  border-radius: var(--radius-sm);
}
main {
  padding-bottom: 16px;
}
.section {
  margin-top: 34px;
  scroll-margin-top: 88px;
}
.section-head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  justify-content: space-between;
  gap: 6px 12px;
  margin-bottom: 14px;
}
.section-head h2 {
  margin: 0;
  font-size: clamp(1.3rem, 2.4vw, 1.55rem);
  line-height: 1.25;
}
.section-sub {
  color: var(--muted);
  font-size: 0.84rem;
}
.section-hint,
.hint {
  margin: 0 0 12px;
  color: var(--muted);
  font-size: 0.86rem;
}
.empty {
  margin: 0;
  padding: 15px 16px;
  color: var(--muted);
  font-size: 0.9rem;
  background: var(--surface);
  border: 1px dashed var(--line);
  border-radius: var(--radius);
}
.empty-inline {
  margin: 0;
  color: var(--muted);
  font-size: 0.86rem;
}
.btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  max-width: 100%;
  padding: 8px 13px;
  color: #fff;
  font-size: 0.84rem;
  font-weight: 600;
  line-height: 1.4;
  text-align: center;
  text-decoration: none;
  background: var(--accent);
  border: 1px solid var(--accent);
  border-radius: var(--radius-sm);
  transition: background 0.15s ease, border-color 0.15s ease, color 0.15s ease;
}
.btn:hover {
  color: #fff;
  background: var(--accent-strong);
  border-color: var(--accent-strong);
}
.btn-ghost {
  color: var(--accent-strong);
  background: var(--surface);
  border-color: var(--line);
}
.btn-ghost:hover {
  color: var(--accent-strong);
  background: var(--accent-soft);
  border-color: var(--accent);
}
.btn-light,
.hero a.btn-light {
  color: var(--accent-strong);
  background: #fff;
  border-color: transparent;
  box-shadow: 0 4px 14px rgba(0, 0, 0, 0.12);
}
.btn-light:hover,
.hero a.btn-light:hover {
  color: var(--accent-strong);
  background: #f1fffc;
  border-color: transparent;
}
.btn-sm {
  padding: 6px 10px;
  font-size: 0.8rem;
  border-radius: 8px;
}
.blocked-link {
  color: var(--muted);
  font-size: 0.8rem;
}
.muted {
  color: var(--muted);
}
.day-tabs {
  position: sticky;
  top: 54px;
  z-index: 20;
  display: flex;
  gap: 6px;
  margin: 0 0 8px;
  padding: 6px;
  overflow-x: auto;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 16px;
  box-shadow: var(--shadow-sm);
  scrollbar-width: thin;
  -webkit-overflow-scrolling: touch;
}
.day-tab {
  display: flex;
  flex: 1 0 auto;
  flex-direction: column;
  align-items: flex-start;
  min-width: 140px;
  padding: 9px 14px;
  color: var(--ink);
  font: inherit;
  text-align: left;
  background: transparent;
  border: 1px solid transparent;
  border-radius: 12px;
  cursor: pointer;
  transition: background 0.15s ease, color 0.15s ease, box-shadow 0.15s ease;
}
.day-tab:hover {
  background: var(--surface-soft);
}
.day-tab[aria-selected="true"] {
  color: #fff;
  background: linear-gradient(135deg, var(--accent-strong), var(--accent));
  box-shadow: 0 4px 12px rgba(11, 110, 101, 0.24);
}
.day-tab .tab-day {
  font-size: 0.94rem;
  font-weight: 700;
}
.day-tab .tab-date {
  color: var(--muted);
  font-size: 0.78rem;
}
.day-tab .tab-title {
  max-width: 190px;
  overflow: hidden;
  color: var(--ink);
  font-size: 0.8rem;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.day-tab[aria-selected="true"] .tab-date,
.day-tab[aria-selected="true"] .tab-title {
  color: rgba(255, 255, 255, 0.88);
}
.day-panel {
  padding-top: 8px;
}
.js .day-panel:not(.is-active) {
  display: none;
}
.day-panel + .day-panel {
  margin-top: 28px;
}
.day-header {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 8px 14px;
  margin-bottom: 12px;
}
.day-header h3 {
  margin: 0;
  font-size: clamp(1.12rem, 2vw, 1.32rem);
  line-height: 1.35;
}
.day-notes {
  margin: 0 0 14px;
  padding: 11px 14px;
  color: var(--ink);
  font-size: 0.88rem;
  background: var(--info-soft);
  border: 1px solid #cfe0f5;
  border-left: 4px solid var(--info);
  border-radius: 12px;
}
.day-notes-label {
  display: block;
  margin-bottom: 3px;
  color: #1f4f80;
  font-size: 0.8rem;
}
.day-notes ul {
  margin: 0;
  padding-left: 18px;
}
.timeline {
  position: relative;
  display: grid;
  gap: 15px;
  margin: 0;
  padding: 0 0 0 26px;
  list-style: none;
}
.timeline::before {
  position: absolute;
  top: 12px;
  bottom: 12px;
  left: 8px;
  width: 2px;
  background: linear-gradient(180deg, var(--accent), var(--line));
  border-radius: 999px;
  content: "";
}
.timeline-item {
  position: relative;
  min-width: 0;
}
.timeline-item::before {
  position: absolute;
  top: 22px;
  left: -24px;
  width: 12px;
  height: 12px;
  background: var(--accent);
  border: 2px solid var(--bg);
  border-radius: 50%;
  box-shadow: 0 0 0 2px var(--accent-soft);
  content: "";
}
.card {
  min-width: 0;
  padding: 16px 18px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  box-shadow: var(--shadow-sm);
  transition: box-shadow 0.15s ease;
}
@media (hover: hover) {
  .timeline-item:hover .card {
    box-shadow: var(--shadow-md);
  }
}
.card-head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  gap: 10px 14px;
}
.time-chip {
  flex: 0 0 auto;
  min-width: 94px;
  padding: 6px 10px;
  color: var(--accent-strong);
  font-size: 0.84rem;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  text-align: center;
  background: var(--accent-soft);
  border-radius: 10px;
}
.card-title-wrap {
  flex: 1 1 260px;
  min-width: 0;
}
.card-eyebrow {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin: 0 0 3px;
}
.kind-tag {
  display: inline-flex;
  padding: 2px 8px;
  color: var(--accent-strong);
  font-size: 0.76rem;
  font-weight: 700;
  background: var(--accent-soft);
  border-radius: 999px;
}
.card h4 {
  margin: 0;
  font-size: 1.08rem;
  line-height: 1.35;
}
.place-line {
  margin: 5px 0 0;
  color: var(--muted);
  font-size: 0.88rem;
}
.badges {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 12px;
}
.badge {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  max-width: 100%;
  padding: 3px 9px;
  color: var(--ink);
  font-size: 0.78rem;
  font-weight: 600;
  line-height: 1.5;
  background: var(--surface-soft);
  border: 1px solid var(--line);
  border-radius: 999px;
}
.badge.is-live {
  color: #075e55;
  background: #e6f6f1;
  border-color: #bfe3d8;
}
.badge.is-warn {
  color: #7a4c00;
  background: var(--warn-soft);
  border-color: var(--warn-line);
}
.badge.is-danger {
  color: #8f1f2b;
  background: var(--danger-soft);
  border-color: var(--danger-line);
}
.badge.is-free {
  color: #075e55;
  background: #e6f6f1;
  border-color: #bfe3d8;
}
.badge.is-cost {
  background: #f4f0e7;
}
.card-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 14px;
}
.item-details {
  margin-top: 14px;
  padding-top: 10px;
  border-top: 1px solid var(--line);
}
.item-details > summary {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--accent-strong);
  font-size: 0.88rem;
  font-weight: 600;
  cursor: pointer;
  list-style: none;
}
.item-details > summary::-webkit-details-marker {
  display: none;
}
.item-details > summary::before {
  display: inline-block;
  content: "▸";
  transition: transform 0.15s ease;
}
.item-details[open] > summary::before {
  transform: rotate(90deg);
}
.facts {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
  gap: 8px 12px;
  margin: 12px 0 0;
}
.facts > div {
  min-width: 0;
  padding: 8px 10px;
  background: var(--surface-soft);
  border: 1px solid var(--line-soft);
  border-radius: var(--radius-sm);
}
.facts dt {
  margin: 0;
  color: var(--muted);
  font-size: 0.74rem;
}
.facts dd {
  margin: 2px 0 0;
  font-size: 0.88rem;
}
.note-list {
  margin: 4px 0 0;
  padding-left: 18px;
}
.subcard-title {
  display: flex;
  align-items: center;
  gap: 7px;
  margin: 0 0 10px;
  font-size: 0.98rem;
}
.weather-backups,
.transit-legs {
  margin-top: 16px;
  padding: 14px 16px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  box-shadow: var(--shadow-sm);
}
.weather-backups {
  border-left: 4px solid var(--accent);
}
.transit-legs {
  border-left: 4px solid var(--info);
}
.weather-backup-list,
.transit-list {
  display: grid;
  gap: 8px;
  margin: 0;
  padding: 0;
  list-style: none;
}
.weather-backup-item,
.transit-leg {
  min-width: 0;
  padding: 10px 12px;
  background: var(--surface-soft);
  border: 1px solid var(--line-soft);
  border-radius: 12px;
}
.weather-backup-item.is-missing {
  background: var(--warn-soft);
  border-color: var(--warn-line);
}
.weather-backup-meta,
.transit-meta {
  display: block;
  margin-top: 4px;
  color: var(--muted);
  font-size: 0.86rem;
}
.weather-backup-item.is-missing .weather-backup-meta {
  color: #6d4400;
}
.transit-route {
  display: block;
  font-size: 0.94rem;
}
.transit-actions {
  margin-top: 8px;
}
.return-buffer {
  margin: 12px 0 0;
  padding: 11px 14px;
  color: #1f4166;
  font-size: 0.88rem;
  background: var(--info-soft);
  border: 1px solid #cfe0f5;
  border-left: 4px solid var(--info);
  border-radius: 12px;
}
.return-buffer.is-tight {
  color: #6d4400;
  font-weight: 600;
  background: var(--warn-soft);
  border-color: var(--warn-line);
  border-left-color: #c47a00;
}
.budget-summary {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(165px, 1fr));
  gap: 12px;
  margin-bottom: 16px;
}
.budget-stat {
  min-width: 0;
  padding: 13px 15px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  box-shadow: var(--shadow-sm);
}
.budget-stat .budget-stat-label {
  display: block;
  color: var(--muted);
  font-size: 0.78rem;
}
.budget-stat .budget-stat-value {
  display: block;
  margin-top: 3px;
  font-size: 1.04rem;
  font-weight: 700;
}
.budget-stat.is-judgment .budget-stat-value {
  font-size: 0.9rem;
  line-height: 1.5;
}
.pending-tags {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin: 0 0 14px;
}
.pending-label {
  margin: 0;
  color: var(--muted);
  font-size: 0.84rem;
}
.tag-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin: 0;
  padding: 0;
  list-style: none;
}
.tag {
  display: inline-flex;
  align-items: center;
  max-width: 100%;
  padding: 3px 9px;
  color: var(--ink);
  font-size: 0.78rem;
  font-weight: 600;
  background: var(--surface-soft);
  border: 1px solid var(--line);
  border-radius: 999px;
}
.tag.is-warning {
  color: #7a4c00;
  background: var(--warn-soft);
  border-color: var(--warn-line);
}
.tag.is-category {
  color: var(--accent-strong);
  background: var(--accent-soft);
  border-color: #bfe0dc;
}
.meter {
  height: 14px;
  margin: 8px 0 4px;
  overflow: hidden;
  background: #e8e1d4;
  border-radius: 999px;
  box-shadow: inset 0 1px 2px rgba(0, 0, 0, 0.06);
}
.meter > span {
  display: block;
  height: 100%;
  background: linear-gradient(90deg, #0f6f68, #3aa79b);
  border-radius: 999px;
}
.meter.has-pending > span {
  background:
    repeating-linear-gradient(
      45deg,
      rgba(255, 255, 255, 0.18) 0 6px,
      transparent 6px 12px
    ),
    linear-gradient(90deg, #0f6f68, #3aa79b);
}
.meter.is-over > span {
  background: linear-gradient(90deg, #a3212f, #d25360);
}
.budget-caveat {
  margin: 6px 0 14px;
  padding: 8px 11px;
  color: #6d4400;
  font-size: 0.84rem;
  background: var(--warn-soft);
  border: 1px solid var(--warn-line);
  border-radius: var(--radius-sm);
}
.budget-meta {
  margin: 7px 0 0;
  color: var(--muted);
  font-size: 0.82rem;
}
.budget-lines {
  display: grid;
  gap: 12px;
  margin: 16px 0 0;
  padding: 0;
  list-style: none;
}
.budget-line {
  min-width: 0;
  padding: 14px 16px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  box-shadow: var(--shadow-sm);
}
.budget-line-head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 6px 12px;
}
.budget-line-title {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  min-width: 0;
}
.budget-label {
  font-weight: 600;
}
.budget-amount {
  color: var(--accent-strong);
  font-weight: 700;
  white-space: nowrap;
}
.bar-row {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 10px;
}
.bar-track {
  flex: 1;
  height: 8px;
  overflow: hidden;
  background: #ece6da;
  border-radius: 999px;
}
.bar-fill {
  display: block;
  height: 100%;
  background: linear-gradient(90deg, #0f6f68, #4bb3a5);
  border-radius: 999px;
}
.bar-pct {
  min-width: 58px;
  color: var(--muted);
  font-size: 0.78rem;
  font-variant-numeric: tabular-nums;
  text-align: right;
}
.note-card {
  min-width: 0;
  padding: 14px 16px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  box-shadow: var(--shadow-sm);
}
.note-card ul {
  margin: 0;
  padding-left: 18px;
}
.note-card li + li {
  margin-top: 4px;
}
.insight-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(250px, 1fr));
  gap: 14px;
}
.insight-card {
  min-width: 0;
  padding: 15px 16px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-top: 4px solid var(--accent);
  border-radius: var(--radius);
  box-shadow: var(--shadow-sm);
}
.insight-card.is-neutral {
  border-top-color: #7a8694;
}
.insight-card.is-warning {
  background: #fffdf8;
  border-top-color: #c47a00;
}
.insight-card.is-info {
  border-top-color: var(--info);
}
.insight-card h3 {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin: 0 0 8px;
  font-size: 1.02rem;
}
.insight-card ul {
  margin: 0;
  padding-left: 18px;
  font-size: 0.9rem;
}
.insight-card li + li {
  margin-top: 4px;
}
.booking-list {
  display: grid;
  gap: 10px;
}
.booking-list > ul {
  display: grid;
  gap: 10px;
  margin: 0;
  padding: 0;
  list-style: none;
}
.booking-item {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  gap: 10px 12px;
  min-width: 0;
  padding: 14px 16px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  box-shadow: var(--shadow-sm);
}
.booking-item.is-free {
  background: linear-gradient(90deg, rgba(225, 242, 238, 0.7), var(--surface) 38%);
  border-left: 4px solid var(--accent);
}
.booking-item.is-bookable {
  border-left: 4px solid #c47a00;
}
.booking-item.is-checked {
  background: #f1f8f6;
}
.booking-check {
  flex: 0 0 auto;
  width: 20px;
  height: 20px;
  margin: 2px 0 0;
  accent-color: var(--accent);
  cursor: pointer;
}
.booking-body {
  flex: 1 1 280px;
  min-width: 0;
}
.booking-title {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-weight: 600;
  cursor: pointer;
}
.booking-day {
  color: var(--muted);
  font-size: 0.82rem;
  font-weight: 600;
}
.booking-name {
  font-weight: 700;
}
.booking-meta {
  display: block;
  margin-top: 4px;
  color: var(--muted);
  font-size: 0.84rem;
}
.booking-links {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin-top: 10px;
}
.booking-link-group {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
  color: var(--muted);
  font-size: 0.82rem;
}
.amap-section {
  margin-top: 34px;
}
.amap-group {
  margin-top: 18px;
}
.amap-group h3 {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin: 0 0 10px;
  font-size: 1.05rem;
}
.amap-list {
  display: grid;
  gap: 10px;
}
.amap-card {
  min-width: 0;
  padding: 14px 16px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  box-shadow: var(--shadow-sm);
}
.amap-card-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 6px 10px;
}
.amap-card-head strong {
  font-size: 1rem;
}
.amap-card .facts {
  margin-top: 10px;
}
.amap-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 12px;
}
.weather-warning {
  margin: 10px 0 12px;
  padding: 11px 14px;
  color: #6d4400;
  font-size: 0.88rem;
  font-weight: 600;
  line-height: 1.55;
  background: var(--warn-soft);
  border: 1px solid var(--warn-line);
  border-left: 4px solid #c47a00;
  border-radius: 12px;
}
.site-footer {
  margin-top: 42px;
  padding: 20px 0 34px;
  color: var(--muted);
  font-size: 0.82rem;
  border-top: 1px solid var(--line);
}
.footer-inner {
  display: grid;
  gap: 4px;
}
.site-footer p {
  margin: 0;
}
@media (max-width: 720px) {
  .wrap {
    width: min(100% - 20px, 1160px);
  }
  .topbar-inner {
    width: min(100% - 18px, 1160px);
  }
  .brand {
    max-width: 34vw;
    font-size: 0.86rem;
  }
  .hero {
    margin-top: 12px;
    padding: 22px 16px;
    border-radius: 20px;
  }
  .hero-intro {
    flex-basis: 100%;
  }
  .hero-actions {
    width: 100%;
  }
  .hero-kpis {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .day-tabs {
    top: 50px;
    border-radius: 14px;
  }
  .day-tab {
    min-width: 124px;
    padding: 9px 11px;
  }
  .card {
    padding: 14px;
  }
  .timeline {
    padding-left: 20px;
  }
  .timeline-item::before {
    left: -18px;
  }
  .facts {
    grid-template-columns: 1fr;
  }
  .booking-item {
    padding: 13px;
  }
  .section {
    scroll-margin-top: 76px;
  }
}
@media (max-width: 480px) {
  .brand {
    display: none;
  }
  .quick-nav {
    justify-content: flex-start;
  }
  .hero-kpis {
    grid-template-columns: 1fr 1fr;
  }
  .hero-stat {
    padding: 10px 12px;
  }
}
@media (prefers-reduced-motion: reduce) {
  html {
    scroll-behavior: auto;
  }
  *,
  *::before,
  *::after {
    transition: none !important;
    animation: none !important;
  }
}
@media print {
  :root {
    --bg: #fff;
    --surface: #fff;
    --surface-soft: #fff;
    --ink: #000;
    --muted: #333;
    --line: #888;
    --line-soft: #aaa;
    --accent: #000;
    --accent-strong: #000;
    --accent-soft: #fff;
    --info: #000;
    --info-soft: #fff;
    --warn: #000;
    --warn-soft: #fff;
    --warn-line: #777;
    --danger: #000;
    --danger-soft: #fff;
    --danger-line: #777;
    --shadow-sm: none;
    --shadow-md: none;
    --shadow-lg: none;
  }
  body {
    color: #000;
    font-size: 10.5pt;
    background: #fff;
  }
  .wrap {
    width: 100%;
  }
  .topbar,
  .skip-link,
  .day-tabs,
  .no-print {
    display: none !important;
  }
  .hero {
    margin: 0 0 12pt;
    padding: 12pt;
    color: #000;
    background: #fff;
    border: 1.5pt solid #333;
    border-radius: 0;
    box-shadow: none;
  }
  .hero a,
  .hero .meta-label,
  .hero .eyebrow,
  .hero .hero-stat-label,
  .hero .hero-stat-value {
    color: #000;
  }
  .hero .disclaimer,
  .hero-stat,
  .hero-meta li,
  .hero-alert,
  .status-pill {
    color: #000;
    background: #fff;
    border: 1px solid #777;
  }
  .js .day-panel:not(.is-active) {
    display: block !important;
  }
  .day-panel {
    display: block !important;
  }
  .day-panel + .day-panel {
    margin-top: 14pt;
  }
  .card,
  .budget-line,
  .budget-stat,
  .booking-item,
  .amap-card,
  .note-card,
  .insight-card,
  .weather-backups,
  .weather-backup-item,
  .transit-legs,
  .transit-leg,
  .return-buffer,
  .weather-warning {
    box-shadow: none;
    break-inside: avoid;
    page-break-inside: avoid;
  }
  .timeline {
    padding-left: 0;
  }
  .timeline::before,
  .timeline-item::before {
    display: none;
  }
  .btn,
  .hero a.btn-light {
    color: #000;
    background: #fff;
    border: 1px solid #555;
    box-shadow: none;
  }
  details {
    display: block;
  }
  details > summary {
    display: none;
  }
  details > *:not(summary) {
    display: block !important;
  }
  details::details-content {
    display: block !important;
    content-visibility: visible !important;
  }
  a {
    color: #000;
  }
  a[href]::after {
    content: " (" attr(href) ")";
    font-size: 0.85em;
    word-break: break-all;
  }
}
"""

_HTML_JS = """
(function () {
  "use strict";
  document.documentElement.classList.add("js");

  var tabs = Array.prototype.slice.call(
    document.querySelectorAll('[role="tab"][data-day-target]')
  );
  var panels = Array.prototype.slice.call(
    document.querySelectorAll('[role="tabpanel"]')
  );

  function activateTab(tab, focusTab) {
    var targetId = tab.getAttribute("data-day-target");
    tabs.forEach(function (candidate) {
      var selected = candidate === tab;
      candidate.setAttribute("aria-selected", selected ? "true" : "false");
      candidate.setAttribute("tabindex", selected ? "0" : "-1");
    });
    panels.forEach(function (panel) {
      panel.classList.toggle("is-active", panel.id === targetId);
    });
    if (focusTab) {
      tab.focus();
    }
  }

  if (tabs.length > 0) {
    var initialTab = tabs.filter(function (tab) {
      return tab.getAttribute("aria-selected") === "true";
    })[0] || tabs[0];
    activateTab(initialTab, false);
    tabs.forEach(function (tab, index) {
      tab.addEventListener("click", function () {
        activateTab(tab, false);
      });
      tab.addEventListener("keydown", function (event) {
        var nextIndex = null;
        if (event.key === "ArrowRight" || event.key === "ArrowDown") {
          nextIndex = (index + 1) % tabs.length;
        } else if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
          nextIndex = (index - 1 + tabs.length) % tabs.length;
        } else if (event.key === "Home") {
          nextIndex = 0;
        } else if (event.key === "End") {
          nextIndex = tabs.length - 1;
        }
        if (nextIndex !== null) {
          event.preventDefault();
          activateTab(tabs[nextIndex], true);
        }
      });
    });
  }

  function readChecked(key) {
    try {
      var raw = window.localStorage.getItem(key);
      if (raw === null) {
        return false;
      }
      return JSON.parse(raw) === true;
    } catch (error) {
      return false;
    }
  }

  function writeChecked(key, checked) {
    try {
      window.localStorage.setItem(key, JSON.stringify(checked === true));
    } catch (error) {
      return;
    }
  }

  var bookingRoot = document.querySelector("[data-booking-scope]");
  if (bookingRoot) {
    var scope = bookingRoot.getAttribute("data-booking-scope") || "";
    var checks = bookingRoot.querySelectorAll(
      "input.booking-check[data-booking-key]"
    );
    Array.prototype.forEach.call(checks, function (box) {
      var itemKey = box.getAttribute("data-booking-key") || "";
      var storageKey = "travel-agent:booking:" + scope + ":" + itemKey;
      box.checked = readChecked(storageKey);
      var row = box.closest ? box.closest(".booking-item") : null;
      if (row) {
        row.classList.toggle("is-checked", box.checked === true);
      }
      box.addEventListener("change", function () {
        writeChecked(storageKey, box.checked);
        if (row) {
          row.classList.toggle("is-checked", box.checked === true);
        }
      });
    });
  }
})();
"""


def _booking_scope_token(trip_id: str) -> str:
    """Return a stable, non-revealing local-storage scope token for a trip."""

    return hashlib.sha256(trip_id.encode("utf-8")).hexdigest()[:12]


def _booking_item_token(trip_id: str, item_id: str) -> str:
    """Return a stable, non-revealing local-storage key for one checklist row."""

    payload = f"{trip_id}:{item_id}".encode()
    return hashlib.sha256(payload).hexdigest()[:16]


def render_itinerary_html(
    itinerary: Itinerary,
    evidence: Sequence[Evidence] = (),
) -> str:
    """Render a self-contained, interactive HTML guide using only model facts."""

    escape = html.escape

    def text(value: object) -> str:
        return escape(_clean(value), quote=True)

    attr = escape

    def is_unsafe_url(raw: str) -> bool:
        normalized = re.sub(r"[\x00-\x20]+", "", raw).casefold()
        return normalized.startswith(("javascript:", "data:", "vbscript:"))

    def link(
        label: str,
        url: str | None,
        *,
        css_class: str = "",
    ) -> str:
        if url is None or not url.strip():
            return '<span class="muted">无</span>'
        raw = url.strip()
        if is_unsafe_url(raw):
            return f'<span class="blocked-link">{escape(raw, quote=True)}</span>'
        href = escape(raw, quote=True)
        class_attr = f' class="{attr(css_class, quote=True)}"' if css_class else ""
        return (
            f'<a href="{href}"{class_attr} rel="noopener noreferrer" '
            f'target="_blank">{text(label)}</a>'
        )

    def source_link(
        provider: str | None,
        url: str | None,
        *,
        css_class: str = "btn btn-sm btn-ghost",
    ) -> str:
        if url is None or not url.strip():
            return '<span class="muted">无</span>'
        return link(
            f"查看来源（{_provider_label(provider)}）",
            url,
            css_class=css_class,
        )

    def info_badge(status: InformationStatus) -> str:
        label = _INFORMATION_LABELS.get(status, status.value)
        css_class = {
            InformationStatus.LIVE_VERIFIED: "is-live",
            InformationStatus.CACHED_FRESH: "is-live",
            InformationStatus.STALE: "is-warn",
            InformationStatus.CONFLICTING: "is-danger",
            InformationStatus.UNAVAILABLE: "is-danger",
        }.get(status, "")
        return (
            f'<span class="badge {css_class}">信息状态 {text(label)}</span>'
        )

    def booking_badge(item: ItineraryItem) -> str:
        if _is_free_item(item) and item.kind in _BOOKABLE_KINDS:
            return '<span class="badge is-free">免费项目</span>'
        status = item.booking_status
        label = _BOOKING_LABELS.get(status, status.value)
        css_class = "is-warn" if status is BookingStatus.REQUIRES_EXTERNAL_BOOKING else ""
        if status is BookingStatus.UNAVAILABLE:
            css_class = "is-danger"
        return (
            f'<span class="badge {css_class}">预订状态 {text(label)}</span>'
        )

    def fact_row(label: str, value_html: str) -> str:
        return f"<div><dt>{text(label)}</dt><dd>{value_html}</dd></div>"

    title = _clean(itinerary.title) if itinerary.title else "旅行行程"
    date_range = (
        f"{itinerary.date_range.start_date.isoformat()} ~ "
        f"{itinerary.date_range.end_date.isoformat()}"
        if itinerary.date_range is not None
        else "未提供"
    )
    destinations = "、".join(_clean(dest) for dest in itinerary.destinations) or "未提供"
    budget = itinerary.budget
    budget_limit = (
        _money(budget.limit, budget.currency) if budget.limit is not None else "未设置"
    )
    unconfirmed_count, unconfirmed_labels = _budget_unconfirmed(budget)
    within_text = _budget_status_text(budget, unconfirmed_count)
    within_class = " is-over" if budget.within_budget is False else ""
    if budget.within_budget is None:
        verdict_pill_text = "未设置上限"
    elif budget.within_budget:
        verdict_pill_text = "在预算内"
    else:
        verdict_pill_text = "超出预算"
    buffer_info = analyze_return_buffer(itinerary)
    weather_notice = _weather_notice(itinerary, evidence)
    amap_groups = _amap_evidence_groups(evidence)
    scope_token = _booking_scope_token(itinerary.trip_id)
    last_day = (
        max(itinerary.days, key=lambda value: (value.day, value.date))
        if itinerary.days
        else None
    )

    def transit_html(day: ItineraryDay, is_last_day: bool) -> list[str]:
        blocks: list[str] = []
        if day.transit_legs:
            blocks.append('<div class="transit-legs">')
            blocks.append('<h4 class="subcard-title">每日交通衔接</h4>')
            blocks.append('<ul class="transit-list">')
            for leg in day.transit_legs:
                meta_parts = [
                    f"方式：{text(_mode_label(leg.mode))}",
                    f"距离：{text(_distance_text(leg.distance_meters))}",
                    f"耗时：{text(_duration_text(leg.duration_minutes))}",
                    f"状态：{text(_leg_status_label(leg.status))}",
                ]
                parts = [
                    '<li class="transit-leg">',
                    f'<strong class="transit-route">'
                    f"{text(leg.from_name)} → {text(leg.to_name)}</strong>",
                    f'<span class="transit-meta">{" · ".join(meta_parts)}</span>',
                ]
                if leg.taxi_url:
                    parts.append(
                        '<div class="transit-actions">'
                        f'{link("高德打车", leg.taxi_url, css_class="btn btn-sm btn-ghost")}'
                        "</div>"
                    )
                parts.append("</li>")
                blocks.append("".join(parts))
            blocks.extend(["</ul>", "</div>"])
        if (
            is_last_day
            and buffer_info is not None
            and (day.transit_legs or buffer_info.is_tight)
        ):
            css = " is-tight" if buffer_info.is_tight else ""
            role = "alert" if buffer_info.is_tight else "note"
            label = "返程缓冲提醒" if buffer_info.is_tight else "返程缓冲"
            blocks.append(
                f'<p class="return-buffer{css}" role="{role}">'
                f"<strong>{label}</strong>：{text(buffer_info.message)}</p>"
            )
        return blocks

    def weather_backup_html(day: ItineraryDay) -> list[str]:
        if not day.weather_backups:
            return []
        blocks = [
            '<div class="weather-backups" role="note" aria-label="雨天备选">',
            '<h4 class="subcard-title">雨天备选</h4>',
            '<ul class="weather-backup-list">',
        ]
        for backup in day.weather_backups:
            missing = backup.is_fallback_missing or not backup.backup_name.strip()
            css_class = "weather-backup-item is-missing" if missing else "weather-backup-item"
            blocks.append(f'<li class="{css_class}">')
            if missing:
                blocks.append("<strong>暂无合适室内备选</strong>")
            else:
                blocks.append(f"<strong>{text(backup.backup_name)}</strong>")
            meta_parts = [text(_date_with_weekday(backup.date))]
            if backup.weather.strip():
                meta_parts.append(f"天气：{text(backup.weather)}")
            blocks.append(
                f'<span class="weather-backup-meta">{" · ".join(meta_parts)}</span>'
            )
            if not missing and backup.address:
                blocks.append(
                    f'<span class="weather-backup-meta">地址：{text(backup.address)}</span>'
                )
            if backup.reason:
                blocks.append(
                    f'<span class="weather-backup-meta">原因：{text(backup.reason)}</span>'
                )
            if not missing and backup.source_url:
                blocks.append(
                    '<span class="weather-backup-meta">来源：'
                    f'{link("查看来源", backup.source_url, css_class="btn btn-sm btn-ghost")}'
                    "</span>"
                )
            blocks.append("</li>")
        blocks.extend(["</ul>", "</div>"])
        return blocks

    topbar_nav_links: list[tuple[str, str]] = [
        ("行程", "#days"),
        ("预算", "#budget"),
        ("待预订", "#booking"),
        ("提示", "#insights"),
    ]
    if amap_groups:
        topbar_nav_links.append(("高德", "#amap"))

    hero_alerts: list[str] = []
    if weather_notice:
        hero_alerts.append(
            '<p class="hero-alert is-warning" role="alert">'
            f'<span class="alert-label">天气提醒</span>{text(weather_notice)}</p>'
        )
    if buffer_info is not None and buffer_info.is_tight:
        hero_alerts.append(
            '<p class="hero-alert is-warning" role="alert">'
            f'<span class="alert-label">返程提醒</span>{text(buffer_info.message)}</p>'
        )
    if itinerary.risks:
        first_risk = _clean(itinerary.risks[0])
        extra = len(itinerary.risks) - 1
        risk_summary = first_risk
        if extra > 0:
            risk_summary += f" 等共 {len(itinerary.risks)} 项"
        hero_alerts.append(
            '<p class="hero-alert is-warning">'
            f'<span class="alert-label">风险提示</span>{text(risk_summary)} '
            '<a href="#risks-heading">查看全部</a></p>'
        )
    if itinerary.pending_confirmations:
        first_pending = _clean(itinerary.pending_confirmations[0])
        extra_pending = len(itinerary.pending_confirmations) - 1
        pending_summary = first_pending
        if extra_pending > 0:
            pending_summary += f" 等共 {len(itinerary.pending_confirmations)} 项"
        hero_alerts.append(
            '<p class="hero-alert is-info">'
            f'<span class="alert-label">待确认提示</span>{text(pending_summary)} '
            '<a href="#pending-heading">查看全部</a></p>'
        )

    parts: list[str] = [
        "<!DOCTYPE html>",
        '<html lang="zh-CN">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{escape(title, quote=True)}</title>",
        "<style>",
        _HTML_CSS.strip(),
        "</style>",
        "</head>",
        '<body id="top">',
        '<a class="skip-link" href="#main">跳到主要内容</a>',
        '<header class="topbar">',
        '<div class="topbar-inner">',
        f'<a class="brand" href="#top">{text(title)}</a>',
        '<nav class="quick-nav" aria-label="快速跳转">',
        *[
            f'<a href="{href}">{text(label)}</a>'
            for label, href in topbar_nav_links
        ],
        "</nav>",
        "</div>",
        "</header>",
        '<div class="wrap">',
        '<header class="hero" aria-labelledby="trip-title">',
        '<div class="hero-top">',
        '<div class="hero-intro">',
        '<p class="eyebrow">可复核旅行规划 · 行程指南</p>',
        f'<h1 id="trip-title">{text(title)}</h1>',
        '<ul class="hero-meta">',
        f'<li><span class="meta-label">日期范围</span>{text(date_range)}</li>',
        f'<li><span class="meta-label">出发地</span>'
        f"{text(itinerary.origin or '未提供')}</li>",
        f'<li><span class="meta-label">目的地</span>{text(destinations)}</li>',
        "</ul>",
    ]
    if itinerary.change_reason:
        parts.append(
            '<p class="hero-change"><span class="meta-label">修改原因</span>'
            f"{text(itinerary.change_reason)}</p>"
        )
    parts.append("</div>")
    if itinerary.personal_map_url:
        parts.extend(
            [
                '<div class="hero-actions">',
                link(
                    "高德专属地图",
                    itinerary.personal_map_url,
                    css_class="btn btn-light",
                ),
                "</div>",
            ]
        )
    parts.extend(
        [
            "</div>",
            '<div class="hero-kpis" aria-label="预算概览">',
            '<div class="hero-stat"><span class="hero-stat-label">已知费用小计</span>'
            f'<span class="hero-stat-value">{text(_money(budget.total, budget.currency))}'
            "</span></div>",
            '<div class="hero-stat"><span class="hero-stat-label">人均（已知费用）</span>'
            f'<span class="hero-stat-value">{text(_money(budget.per_person, budget.currency))}'
            "</span></div>",
            '<div class="hero-stat"><span class="hero-stat-label">待确认项</span>'
            f'<span class="hero-stat-value">{text(unconfirmed_count)} 项</span></div>',
            '<div class="hero-stat"><span class="hero-stat-label">预算上限</span>'
            f'<span class="hero-stat-value">{text(budget_limit)}</span></div>',
            '<div class="hero-stat is-judgment">'
            '<span class="hero-stat-label">预算判断</span>'
            f'<span class="hero-stat-value">{text(within_text)}</span>'
            f'<span class="status-pill{within_class}">{text(verdict_pill_text)}</span>'
            "</div>",
            "</div>",
        ]
    )
    if hero_alerts:
        parts.extend(['<div class="hero-alerts">', *hero_alerts, "</div>"])
    parts.extend(
        [
            '<p class="disclaimer">说明：信息状态反映查询结果，预订状态以实际为准；'
            "本交付包不代表已完成预订或支付。</p>",
            "</header>",
            '<main id="main">',
            '<section id="days" class="section" aria-labelledby="days-heading">',
            '<div class="section-head">',
            '<h2 id="days-heading">每日行程</h2>',
            f'<span class="section-sub">共 {len(itinerary.days)} 天</span>',
            "</div>",
        ]
    )

    if not itinerary.days:
        parts.append('<p class="empty">无每日行程安排</p>')
    else:
        parts.append('<div class="day-tabs" role="tablist" aria-label="按天切换行程">')
        for index, day in enumerate(itinerary.days):
            selected = index == 0
            day_title = _display_day_title(day)
            parts.append(
                f'<button type="button" class="day-tab" role="tab" id="day-tab-{index}" '
                f'aria-controls="day-panel-{index}" '
                f'aria-selected="{"true" if selected else "false"}" '
                f'tabindex="{"0" if selected else "-1"}" '
                f'data-day-target="day-panel-{index}">'
                f'<span class="tab-day">第 {day.day} 天</span>'
                f'<span class="tab-date">{text(_date_with_weekday(day.date))}</span>'
                + (
                    f'<span class="tab-title">{text(day_title)}</span>'
                    if day_title
                    else ""
                )
                + "</button>"
            )
        parts.append("</div>")
        parts.append('<div class="day-panels">')
        for index, day in enumerate(itinerary.days):
            active = " is-active" if index == 0 else ""
            parts.append(
                f'<section class="day-panel{active}" id="day-panel-{index}" '
                f'role="tabpanel" aria-labelledby="day-tab-{index}" tabindex="0">'
            )
            parts.append(
                '<header class="day-header">'
                f"<h3>{text(_day_heading_text(day))}</h3>"
                "</header>"
            )
            if day.notes:
                parts.append('<div class="day-notes" role="note">')
                parts.append('<strong class="day-notes-label">当天提示</strong>')
                parts.append("<ul>")
                parts.extend(f"<li>{text(note)}</li>" for note in day.notes)
                parts.append("</ul></div>")
            is_last_day = (
                last_day is not None
                and day.day == last_day.day
                and day.date == last_day.date
            )
            if not day.items:
                parts.append('<p class="empty">当天无安排</p>')
                parts.extend(weather_backup_html(day))
                parts.extend(transit_html(day, is_last_day))
                parts.append("</section>")
                continue
            parts.append('<ol class="timeline">')
            for item in day.items:
                start_label = item.start_at.strftime("%H:%M")
                end_label = (
                    item.end_at.strftime("%H:%M") if item.end_at is not None else None
                )
                short_time = (
                    f"{start_label}–{end_label}" if end_label is not None else start_label
                )
                location_parts: list[str] = []
                if item.city:
                    location_parts.append(_clean(item.city))
                if item.location:
                    location_parts.append(_clean(item.location))
                place_line = ""
                if location_parts:
                    place_line = (
                        f'<p class="place-line">{text(" · ".join(location_parts))}</p>'
                    )
                info_label = _INFORMATION_LABELS.get(
                    item.information_status, item.information_status.value
                )
                notes_html = (
                    '<ul class="note-list">'
                    + "".join(f"<li>{text(note)}</li>" for note in item.notes)
                    + "</ul>"
                    if item.notes
                    else '<span class="muted">无</span>'
                )
                item_cost_text = _item_cost_text(item)
                detail_html = [
                    fact_row("时间", text(_time_range(item))),
                    fact_row("类型", text(_item_kind_label(item.kind))),
                    fact_row("城市", text(item.city or "未提供")),
                    fact_row("地点", text(item.location or "未提供")),
                    fact_row("信息状态", text(info_label)),
                ]
                if _is_free_item(item) and item.kind in _BOOKABLE_KINDS:
                    detail_html.append(fact_row("预订说明", text(_FREE_ITEM_NOTE)))
                else:
                    detail_html.append(
                        fact_row("预订状态", text(_booking_label(item.booking_status)))
                    )
                detail_html.append(fact_row("费用", text(item_cost_text)))
                for guidance_label, guidance_value in _item_guidance_pairs(
                    itinerary, item
                ):
                    if guidance_label == "预订说明":
                        continue
                    detail_html.append(
                        fact_row(guidance_label, text(guidance_value))
                    )
                detail_html.append(fact_row("备注", notes_html))
                action_links: list[str] = []
                if item.source_url:
                    action_links.append(source_link(item.provider, item.source_url))
                if item.action_url:
                    action_links.append(
                        link(
                            "查看预订",
                            item.action_url,
                            css_class="btn btn-sm btn-primary",
                        )
                    )
                if item.map_url:
                    action_links.append(
                        link(
                            "高德导航",
                            item.map_url,
                            css_class="btn btn-sm btn-ghost",
                        )
                    )
                actions_html = (
                    '<div class="card-actions">' + "".join(action_links) + "</div>"
                    if action_links
                    else ""
                )
                parts.extend(
                    [
                        '<li class="timeline-item">',
                        '<article class="card itinerary-card">',
                        '<header class="card-head">',
                        f'<div class="time-chip"><time datetime="'
                        f'{escape(item.start_at.isoformat(), quote=True)}">'
                        f"{text(short_time)}</time></div>",
                        '<div class="card-title-wrap">',
                        '<p class="card-eyebrow">'
                        f'<span class="kind-tag">{text(_item_kind_label(item.kind))}</span>'
                        "</p>",
                        f"<h4>{text(item.title)}</h4>",
                        place_line,
                        "</div>",
                        "</header>",
                        '<div class="badges">',
                        info_badge(item.information_status),
                        booking_badge(item),
                        f'<span class="badge is-cost">费用 {text(item_cost_text)}</span>',
                        "</div>",
                        actions_html,
                        '<details class="item-details">',
                        "<summary>展开详情</summary>",
                        '<dl class="facts">',
                        *detail_html,
                        "</dl>",
                        "</details>",
                        "</article>",
                        "</li>",
                    ]
                )
            parts.append("</ol>")
            parts.extend(weather_backup_html(day))
            parts.extend(transit_html(day, is_last_day))
            parts.append("</section>")
        parts.append("</div>")
    parts.append("</section>")

    parts.extend(
        [
            '<section id="budget" class="section" aria-labelledby="budget-heading">',
            '<div class="section-head">',
            '<h2 id="budget-heading">预算汇总</h2>',
            f'<span class="section-sub">币种 {text(budget.currency)}</span>',
            "</div>",
            '<div class="budget-summary">',
            '<div class="budget-stat"><span class="budget-stat-label">币种</span>'
            f'<span class="budget-stat-value">{text(budget.currency)}</span></div>',
            '<div class="budget-stat"><span class="budget-stat-label">已知费用小计</span>'
            f'<span class="budget-stat-value">{text(_money(budget.total, budget.currency))}'
            "</span></div>",
            '<div class="budget-stat"><span class="budget-stat-label">人均（已知费用）</span>'
            f'<span class="budget-stat-value">{text(_money(budget.per_person, budget.currency))}'
            "</span></div>",
            '<div class="budget-stat"><span class="budget-stat-label">待确认项</span>'
            f'<span class="budget-stat-value">{text(unconfirmed_count)} 项</span></div>',
            '<div class="budget-stat"><span class="budget-stat-label">预算上限</span>'
            f'<span class="budget-stat-value">{text(budget_limit)}</span></div>',
            '<div class="budget-stat is-judgment">'
            '<span class="budget-stat-label">预算判断</span>'
            f'<span class="budget-stat-value">{text(within_text)}</span></div>',
            "</div>",
        ]
    )
    if unconfirmed_labels:
        parts.extend(
            [
                '<div class="pending-tags">',
                '<p class="pending-label">待确认项目：</p>',
                '<ul class="tag-list" aria-label="待确认项目列表">',
                *[
                    f'<li class="tag is-warning">{text(label)}</li>'
                    for label in unconfirmed_labels
                ],
                "</ul>",
                "</div>",
            ]
        )

    total_dec = Decimal(str(budget.total))
    if budget.limit is not None and budget.limit > 0:
        limit_dec = Decimal(str(budget.limit))
        usage_pct = (total_dec / limit_dec * Decimal("100")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        if usage_pct < 0:
            usage_pct = Decimal("0.00")
        bar_pct = min(usage_pct, Decimal("100.00"))
        meter_class = " is-over" if usage_pct > 100 else ""
        if unconfirmed_count > 0:
            meter_class += " has-pending"
        parts.extend(
            [
                f'<div class="meter{meter_class}" role="progressbar" '
                'aria-label="预算使用比例（按已知费用）" aria-valuemin="0" '
                'aria-valuemax="100" '
                f'aria-valuenow="{bar_pct:.2f}">'
                f'<span style="width: {bar_pct:.2f}%"></span></div>',
                f'<p class="budget-meta">预算使用比例（按已知费用）：{usage_pct:.2f}%</p>',
            ]
        )
        if unconfirmed_count > 0:
            parts.append(
                '<p class="budget-caveat">'
                f"仍有 {text(unconfirmed_count)} 项费用待确认，"
                "以上进度仅按已知费用计算，未包含待确认费用，实际占比可能更高。</p>"
            )

    if not budget.lines:
        parts.append('<p class="empty">无预算明细</p>')
    else:
        parts.append('<ul class="budget-lines">')
        for line in budget.lines:
            subtotal = Decimal(str(line.amount)) * Decimal(line.quantity)
            if total_dec > 0:
                line_pct = (subtotal / total_dec * Decimal("100")).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
            else:
                line_pct = Decimal("0.00")
            if line_pct < 0:
                line_pct = Decimal("0.00")
            bar_width = min(line_pct, Decimal("100.00"))
            subtotal_text = _budget_line_cost_text(
                line, budget.currency, subtotal=True
            )
            unit_text = _budget_line_cost_text(line, budget.currency)
            line_status = (
                _INFORMATION_LABELS.get(
                    line.information_status, line.information_status.value
                )
                if line.information_status is not None
                else "未提供"
            )
            parts.extend(
                [
                    '<li class="budget-line">',
                    '<div class="budget-line-head">',
                    '<div class="budget-line-title">'
                    f'<span class="tag is-category">{text(_budget_category_label(line.category))}'
                    "</span>"
                    f'<span class="budget-label">{text(line.label)}</span>'
                    "</div>",
                    f'<span class="budget-amount">{text(subtotal_text)}</span>',
                    "</div>",
                    '<div class="bar-row">',
                    f'<div class="bar-track" role="img" '
                    f'aria-label="{text(line.label)} 占总预算 {line_pct:.2f}%">'
                    f'<span class="bar-fill" style="width: {bar_width:.2f}%"></span></div>',
                    f'<span class="bar-pct">{line_pct:.2f}%</span>',
                    "</div>",
                    f'<p class="budget-meta">数量 {line.quantity} · 单价 '
                    f"{text(unit_text)} · 小计 {text(subtotal_text)} · "
                    f"信息状态 {text(line_status)}</p>",
                    "</li>",
                ]
            )
        parts.append("</ul>")
    if budget.notes:
        parts.append('<div class="note-card"><ul>')
        parts.extend(f"<li>{text(note)}</li>" for note in budget.notes)
        parts.append("</ul></div>")
    parts.append("</section>")

    parts.extend(
        [
            '<section id="booking" class="section" aria-labelledby="booking-heading">',
            '<div class="section-head">',
            '<h2 id="booking-heading">待预订清单</h2>',
            "</div>",
            '<p class="section-hint">勾选仅作为当前浏览器本地标记，'
            "不代表已完成预订或支付。</p>",
        ]
    )
    booking_rows = _booking_relevant_items(itinerary)
    if not booking_rows:
        parts.append('<p class="empty">无待预订项</p>')
    else:
        parts.append(
            f'<div class="booking-list" data-booking-scope="{attr(scope_token, quote=True)}">'
        )
        parts.append("<ul>")
        for index, (day_number, day_date, item) in enumerate(booking_rows):
            checkbox_id = f"booking-check-{index}"
            item_key = _booking_item_token(itinerary.trip_id, item.item_id)
            item_is_free = _is_free_item(item) and item.kind in _BOOKABLE_KINDS
            item_class = "booking-item is-free" if item_is_free else "booking-item is-bookable"
            booking_label = _BOOKING_LABELS.get(
                item.booking_status, item.booking_status.value
            )
            info_label = _INFORMATION_LABELS.get(
                item.information_status, item.information_status.value
            )
            if item_is_free:
                status_text = f"预订说明：{_FREE_ITEM_NOTE}"
            else:
                status_text = f"预订状态：{booking_label}"
            booking_meta = [
                f'<span class="booking-meta">{text(status_text)}</span>',
                '<span class="booking-meta">'
                f"信息状态：{text(info_label)} · 费用：{text(_item_cost_text(item))}</span>",
            ]
            for guidance_label, guidance_value in _item_guidance_pairs(
                itinerary, item
            ):
                if guidance_label == "预订说明":
                    continue
                booking_meta.append(
                    f'<span class="booking-meta">{text(guidance_label)}：'
                    f"{text(guidance_value)}</span>"
                )
            booking_links: list[str] = []
            if item.source_url:
                booking_links.append(
                    '<span class="booking-link-group">来源：'
                    f"{source_link(item.provider, item.source_url)}</span>"
                )
            if item.action_url:
                booking_links.append(
                    '<span class="booking-link-group">预订：'
                    f"{link('查看预订', item.action_url, css_class='btn btn-sm btn-primary')}"
                    "</span>"
                )
            if item.map_url:
                booking_links.append(
                    '<span class="booking-link-group">导航：'
                    f"{link('高德导航', item.map_url, css_class='btn btn-sm btn-ghost')}"
                    "</span>"
                )
            links_html = (
                '<div class="booking-links">' + "".join(booking_links) + "</div>"
                if booking_links
                else ""
            )
            parts.extend(
                [
                    f'<li class="{item_class}">',
                    f'<input class="booking-check" type="checkbox" id="{checkbox_id}" '
                    f'data-booking-key="{attr(item_key, quote=True)}">',
                    '<div class="booking-body">',
                    f'<label class="booking-title" for="{checkbox_id}">'
                    f'<span class="booking-day">第 {day_number} 天（{text(day_date)}）</span>'
                    f'<span class="tag is-category">{text(_item_kind_label(item.kind))}</span>'
                    f'<span class="booking-name">{text(item.title)}</span>'
                    "</label>",
                    *booking_meta,
                    links_html,
                    "</div>",
                    "</li>",
                ]
            )
        parts.append("</ul>")
        parts.append("</div>")
    parts.append("</section>")

    parts.extend(
        [
            '<section id="insights" class="section" aria-labelledby="insights-heading">',
            '<div class="section-head">',
            '<h2 id="insights-heading">出行提示</h2>',
            "</div>",
            '<div class="insight-grid">',
        ]
    )
    insight_cards: tuple[tuple[str, str, str, Sequence[str]], ...] = (
        ("假设", "assumptions-heading", "is-neutral", itinerary.assumptions),
        ("风险", "risks-heading", "is-warning", itinerary.risks),
        ("待确认项", "pending-heading", "is-info", itinerary.pending_confirmations),
    )
    for heading, heading_id, css_class, values in insight_cards:
        parts.append(f'<article class="insight-card {css_class}">')
        parts.append(f'<h3 id="{heading_id}">{text(heading)}</h3>')
        if not values:
            parts.append('<p class="empty-inline">暂无</p>')
        else:
            parts.append("<ul>")
            parts.extend(f"<li>{text(value)}</li>" for value in values)
            parts.append("</ul>")
        parts.append("</article>")
    parts.extend(["</div>", "</section>"])

    if amap_groups:
        parts.extend(
            [
                '<section id="amap" class="section amap-section" '
                'aria-labelledby="amap-heading">',
                '<div class="section-head">',
                '<h2 id="amap-heading">高德出行增强</h2>',
                "</div>",
                f'<p class="section-hint">提示：{text(_AMAP_DISCLAIMER)}</p>',
            ]
        )
        for group_title, group_items in amap_groups:
            visible_items, hidden_nearby = _limit_amap_group_items(group_items)
            parts.append('<div class="amap-group">')
            parts.append(f"<h3>{text(group_title)}</h3>")
            if group_title == "天气" and weather_notice:
                parts.append(
                    f'<p class="weather-warning" role="alert">{text(weather_notice)}</p>'
                )
            if group_title == "高德唤端链接":
                parts.append(
                    f'<p class="section-hint">提示：{text(_AMAP_DISCLAIMER)}</p>'
                )
            parts.append('<div class="amap-list">')
            for evidence_item in visible_items:
                card_facts: list[str] = []
                for fact_label, fact_value in _amap_fact_pairs(evidence_item.data):
                    if fact_label == "地点 ID":
                        continue
                    card_facts.append(
                        f"<div><dt>{text(fact_label)}</dt>"
                        f"<dd>{text(fact_value)}</dd></div>"
                    )
                card_links: list[str] = []
                if evidence_item.source_url:
                    card_links.append(
                        source_link(evidence_item.provider, evidence_item.source_url)
                    )
                if evidence_item.action_url:
                    action_label = (
                        "唤起高德"
                        if _is_amap_deeplink(evidence_item.action_url)
                        else "查看预订"
                    )
                    card_links.append(
                        link(
                            action_label,
                            evidence_item.action_url,
                            css_class="btn btn-sm btn-primary",
                        )
                    )
                card_title = (
                    _clean(evidence_item.title)
                    if evidence_item.title
                    else next(
                        (
                            value
                            for label, value in _amap_fact_pairs(evidence_item.data)
                            if label in {"名称", "地址", "格式化地址", "摘要"}
                        ),
                        group_title,
                    )
                )
                parts.extend(
                    [
                        '<article class="amap-card">',
                        '<div class="amap-card-head">'
                        f"<strong>{text(card_title)}</strong>"
                        f'<span class="badge">来源：'
                        f"{text(_provider_label(evidence_item.provider))}</span>"
                        "</div>",
                    ]
                )
                if card_facts:
                    parts.extend(['<dl class="facts">', *card_facts, "</dl>"])
                if card_links:
                    parts.append(
                        '<div class="amap-actions">' + "".join(card_links) + "</div>"
                    )
                parts.append("</article>")
            parts.append("</div>")
            if hidden_nearby > 0:
                parts.append(
                    f'<p class="hint">其余 {hidden_nearby} 条周边地点已省略。</p>'
                )
            parts.append("</div>")
        parts.append("</section>")

    parts.extend(
        [
            "</main>",
            '<footer class="site-footer">',
            '<div class="footer-inner">',
            f"<p>版本 {escape(str(itinerary.revision), quote=True)} · 生成时间 "
            f"{text(itinerary.generated_at.isoformat())}</p>",
            "<p>本页为离线自包含行程指南，不发起网络请求；"
            "信息状态反映查询结果，不代表已完成预订或支付。</p>",
            "</div>",
            "</footer>",
            "</div>",
            "<script>",
            _HTML_JS.strip(),
            "</script>",
            "</body>",
            "</html>",
        ]
    )
    return "\n".join(parts) + "\n"
