"""Chinese display labels and copy shared by Markdown and HTML renderers."""

from __future__ import annotations

import re

from travel_agent.core.text import normalize_whitespace
from travel_agent.core.time import date_with_weekday
from travel_agent.domain.enums import (
    BookingStatus,
    BudgetCategory,
    Capability,
    EvidenceStatus,
    InformationStatus,
    ItineraryItemType,
    LinkType,
)
from travel_agent.domain.models import ItineraryDay

INFORMATION_LABELS: dict[InformationStatus, str] = {
    InformationStatus.LIVE_VERIFIED: "实时核验",
    InformationStatus.CACHED_FRESH: "缓存有效",
    InformationStatus.ESTIMATED: "估算",
    InformationStatus.USER_PROVIDED: "用户提供",
    InformationStatus.STALE: "已过期",
    InformationStatus.UNAVAILABLE: "不可用",
    InformationStatus.CONFLICTING: "来源冲突",
}
BOOKING_LABELS: dict[BookingStatus, str] = {
    BookingStatus.NOT_BOOKED: "未预订",
    BookingStatus.REQUIRES_EXTERNAL_BOOKING: "需外部预订",
    BookingStatus.UNAVAILABLE: "不可预订",
}
LINK_TYPE_LABELS: dict[LinkType, str] = {
    LinkType.OFFICIAL: "官方链接",
    LinkType.BOOKING: "预订链接",
    LinkType.MAP: "地图链接",
    LinkType.GUIDE: "攻略链接",
    LinkType.REFERENCE: "参考链接",
    LinkType.NONE: "无",
}
ITEM_KIND_LABELS: dict[ItineraryItemType, str] = {
    ItineraryItemType.TRANSPORT: "交通",
    ItineraryItemType.ATTRACTION: "景点",
    ItineraryItemType.HOTEL: "住宿",
    ItineraryItemType.TICKET: "门票",
    ItineraryItemType.MEAL: "餐饮",
    ItineraryItemType.FREE_TIME: "自由活动",
    ItineraryItemType.OTHER: "其他",
}
CAPABILITY_LABELS: dict[Capability, str] = {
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
BUDGET_CATEGORY_LABELS: dict[BudgetCategory, str] = {
    BudgetCategory.TRANSPORTATION: "交通",
    BudgetCategory.ACCOMMODATION: "住宿",
    BudgetCategory.TICKETS: "门票",
    BudgetCategory.LOCAL_TRANSPORT: "市内交通",
    BudgetCategory.FOOD: "餐饮",
    BudgetCategory.OTHER: "其他",
}
EVIDENCE_STATUS_LABELS: dict[EvidenceStatus, str] = {
    EvidenceStatus.LIVE: "实时",
    EvidenceStatus.CACHED: "缓存",
    EvidenceStatus.ESTIMATED: "估算",
    EvidenceStatus.UNAVAILABLE: "不可用",
    EvidenceStatus.CONFLICTING: "冲突",
}
PROVIDER_LABELS: dict[str, str] = {
    "amap": "高德",
    "12306": "12306",
    "fliggy": "飞猪",
    "trip.com": "Trip.com",
    "tavily": "Tavily",
}
MODE_LABELS: dict[str, str] = {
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
LEG_STATUS_LABELS: dict[str, str] = {
    "live": "实时",
    "cached": "缓存",
    "estimated": "估算",
    "unavailable": "不可用",
    "conflicting": "冲突",
}
FREE_ITEM_NOTE = "免费项目（无需购票；如需场馆预约请以官方要求为准）"
HOTEL_PRICE_NOTE = "查询价，房型/是否含税/取消政策待确认"
TRANSPORT_NOTE = "票价/余票/座席以 12306 或承运方为准"
TICKET_NOTE = "门票价格/预约规则待确认"
DAY_TITLE_PREFIX_RE = re.compile(r"^第\s*\d+\s*天\s*[：:·\-]?\s*")


def info_status(status: InformationStatus) -> str:
    """Return the Chinese information-status label with a safe fallback."""

    return INFORMATION_LABELS.get(status, status.value)


def booking_label(status: BookingStatus) -> str:
    """Return the Chinese booking-status label with a safe fallback."""

    return BOOKING_LABELS.get(status, status.value)


def item_kind_label(kind: ItineraryItemType) -> str:
    """Return the Chinese itinerary-item kind label."""

    return ITEM_KIND_LABELS.get(kind, kind.value)


def link_type_label(link_type: LinkType) -> str:
    """Return the Chinese link-type label."""

    return LINK_TYPE_LABELS.get(link_type, link_type.value)


def budget_category_label(category: BudgetCategory) -> str:
    """Return the Chinese budget category label."""

    return BUDGET_CATEGORY_LABELS.get(category, category.value)


def capability_label(capability: Capability) -> str:
    """Return the Chinese capability label with its raw value for evidence."""

    label = CAPABILITY_LABELS.get(capability)
    if label is None:
        return capability.value
    return f"{label} ({capability.value})"


def evidence_status_label(status: EvidenceStatus) -> str:
    """Return the Chinese evidence-status label with its raw value."""

    label = EVIDENCE_STATUS_LABELS.get(status)
    if label is None:
        return status.value
    return f"{label} ({status.value})"


def provider_label(provider: str | None) -> str:
    """Return the Chinese provider label or the normalized provider name."""

    if provider is None or not provider.strip():
        return "来源"
    cleaned = normalize_whitespace(provider)
    return PROVIDER_LABELS.get(cleaned.casefold(), cleaned)


def mode_label(mode: str | None) -> str:
    """Return the Chinese transit mode label or ``待确认`` when missing."""

    if mode is None or not mode.strip():
        return "待确认"
    cleaned = normalize_whitespace(mode)
    return MODE_LABELS.get(cleaned.casefold(), cleaned)


def leg_status_label(status: str) -> str:
    """Return the Chinese transit-leg status label."""

    cleaned = normalize_whitespace(status)
    return LEG_STATUS_LABELS.get(cleaned.casefold(), "待确认")


def display_day_title(day: ItineraryDay) -> str:
    """Return a day title without a legacy ``第 N 天`` prefix."""

    cleaned = normalize_whitespace(day.title)
    return DAY_TITLE_PREFIX_RE.sub("", cleaned).strip()


def day_heading_text(day: ItineraryDay) -> str:
    """Return the full day heading including index, date and optional title."""

    heading = f"第 {day.day} 天 · {date_with_weekday(day.date)}"
    title = display_day_title(day)
    if title:
        heading += f" · {title}"
    return heading
