"""Constants used by Planner itinerary weather backups and reminders."""

from __future__ import annotations

from travel_agent.domain.enums import CandidateType, Capability, InformationStatus

_ATTRACTION_INFO_KEYS: frozenset[str] = frozenset(
    {
        "opening_hours",
        "openinghours",
        "opening_time",
        "opening_hours_text",
        "营业时间",
        "business_hours",
        "businesshours",
        "open_hours",
        "openhours",
        "open_time",
        "close_time",
        "hours",
        "reservation",
        "reservation_required",
        "reservation_info",
        "appointment",
        "appointment_required",
        "booking_required",
        "advance_reservation",
        "预约",
        "预约信息",
        "预约要求",
        "是否需要预约",
    }
)
_MUSEUM_KEYWORDS: tuple[str, ...] = (
    "博物馆",
    "纪念馆",
    "博物院",
    "美术馆",
    "展览馆",
    "科技馆",
    "陈列馆",
    "故居",
)
_INDOOR_KEYWORDS: tuple[str, ...] = (
    *_MUSEUM_KEYWORDS,
    "图书馆",
    "剧院",
    "电影院",
    "海洋馆",
    "水族馆",
    "书店",
    "商场",
    "室内",
    "体验馆",
    "艺术馆",
    "展馆",
)
_INDOOR_MATCH_KEYS: frozenset[str] = frozenset(
    {
        "name",
        "title",
        "type",
        "typecode",
        "type_code",
        "summary",
        "address",
        "keyword",
        "category",
        "description",
    }
)
_INDOOR_CANDIDATE_CATEGORIES: frozenset[CandidateType] = frozenset(
    {
        CandidateType.ATTRACTION,
        CandidateType.TICKET,
    }
)
_INDOOR_EVIDENCE_CAPABILITIES: frozenset[Capability] = frozenset(
    {
        Capability.POI,
        Capability.POI_DETAIL,
        Capability.NEARBY,
        Capability.TICKET,
    }
)
_GUIDE_ARTICLE_KEYWORDS: tuple[str, ...] = (
    "攻略",
    "游记",
    "旅游指南",
    "行程推荐",
    "必去景点",
    "排行榜",
    "避坑指南",
)
_PLACE_LIST_KEYS: tuple[str, ...] = (
    "pois",
    "poi_list",
    "places",
    "results",
    "items",
    "list",
    "records",
    "data",
    "poi",
)
_ADDRESS_KEYS: tuple[str, ...] = (
    "address",
    "formatted_address",
    "addr",
    "address_text",
)
_PLANNER_INFO_LABELS: dict[InformationStatus, str] = {
    InformationStatus.LIVE_VERIFIED: "实时核验",
    InformationStatus.CACHED_FRESH: "缓存有效",
    InformationStatus.ESTIMATED: "估算",
    InformationStatus.USER_PROVIDED: "用户提供",
    InformationStatus.STALE: "已过期",
    InformationStatus.UNAVAILABLE: "不可用",
    InformationStatus.CONFLICTING: "来源冲突",
}
