"""Provider field aliases, link inference and value extraction helpers."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from travel_agent.core.hashing import sha256_hex
from travel_agent.core.links import (
    AMAP_DEEPLINK_PREFIX,
    AMAP_URI_RE,
    BOOKING_DOMAINS,
    GUIDE_DOMAINS,
    MAP_DOMAINS,
    OFFICIAL_DOMAINS,
)
from travel_agent.core.links import infer_link_type as _infer_link_type_value
from travel_agent.domain.enums import (
    CandidateType,
    Capability,
    EvidenceStatus,
    InformationStatus,
    LinkType,
)

_TRAIN_KEYS = ("trains", "train_list", "trains_list", "车次", "results", "items", "data", "list")
_ROUTE_KEYS = ("routes", "paths", "route", "result", "results", "items", "data", "list")
_WEATHER_KEYS = (
    "forecasts",
    "forecast",
    "weather",
    "daily",
    "days",
    "casts",
    "results",
    "data",
    "items",
)
_POI_KEYS = (
    "pois",
    "poi_list",
    "places",
    "attractions",
    "results",
    "items",
    "data",
    "list",
    "records",
)
_HOTEL_KEYS = (
    "hotels",
    "hotel_list",
    "itemList",
    "results",
    "items",
    "data",
    "list",
    "records",
)
_TICKET_KEYS = ("tickets", "ticket_list", "products", "skus", "results", "items", "data", "list")
_WEB_KEYS = ("results", "items", "web_results", "pages", "data", "list", "records")
_GEOCODE_KEYS = ("results", "geocodes", "result", "data", "items", "list")
_REVERSE_GEOCODE_KEYS = ("results", "regeocode", "result", "data", "items", "list")
_POI_DETAIL_KEYS = ("poi", "pois", "result", "results", "data", "items", "list")
_NEARBY_KEYS = ("pois", "results", "poi_list", "data", "items", "list")
_DISTANCE_KEYS = ("results", "routes", "paths", "result", "data", "items", "list")
_DEEPLINK_KEYS = ("results", "result", "links", "data", "items", "list")

_CAPABILITY_LIST_KEYS: dict[Capability, tuple[str, ...]] = {
    Capability.TRAIN: _TRAIN_KEYS,
    Capability.ROUTE: _ROUTE_KEYS,
    Capability.WEATHER: _WEATHER_KEYS,
    Capability.POI: _POI_KEYS,
    Capability.HOTEL: _HOTEL_KEYS,
    Capability.TICKET: _TICKET_KEYS,
    Capability.WEB: _WEB_KEYS,
    Capability.GEOCODE: _GEOCODE_KEYS,
    Capability.REVERSE_GEOCODE: _REVERSE_GEOCODE_KEYS,
    Capability.POI_DETAIL: _POI_DETAIL_KEYS,
    Capability.NEARBY: _NEARBY_KEYS,
    Capability.DISTANCE: _DISTANCE_KEYS,
    Capability.NAV_LINK: _DEEPLINK_KEYS,
    Capability.TAXI_LINK: _DEEPLINK_KEYS,
    Capability.PERSONAL_MAP: _DEEPLINK_KEYS,
}

_ITEM_ID_ALIASES = (
    "external_id",
    "id",
    "poi_id",
    "poiId",
    "hotel_id",
    "hotelId",
    "train_no",
    "trainNo",
    "车次",
    "shId",
    "ticket_id",
    "ticketId",
    "product_id",
    "productId",
    "sku_id",
    "skuId",
    "scenic_id",
    "scenicId",
    "code",
)
_NAME_ALIASES = (
    "name",
    "title",
    "hotel_name",
    "hotelName",
    "poi_name",
    "poiName",
    "train_no",
    "trainNo",
    "车次",
    "ticket_name",
    "ticketName",
    "product_name",
    "productName",
)
_SUMMARY_ALIASES = (
    "summary",
    "description",
    "desc",
    "snippet",
    "content",
    "intro",
    "address",
    "snippet_text",
)
_PRICE_ALIASES = (
    "price",
    "min_price",
    "minPrice",
    "lowest_price",
    "lowestPrice",
    "amount",
    "cost",
    "price_cny",
    "starting_price",
)
_SOURCE_URL_ALIASES = (
    "source_url",
    "sourceUrl",
    "url",
    "link",
    "detail_url",
    "detailUrl",
    "page_url",
    "pageUrl",
    "official_url",
    "officialUrl",
)
_ACTION_URL_ALIASES = (
    "action_url",
    "actionUrl",
    "booking_url",
    "bookingUrl",
    "book_url",
    "bookUrl",
    "order_url",
    "orderUrl",
    "detail_url",
    "detailUrl",
    "deeplink",
    "jump_url",
    "jumpUrl",
    "purchase_url",
    "purchaseUrl",
)

_AMAP_URI_RE = AMAP_URI_RE
_AMAP_DEEPLINK_PREFIX = AMAP_DEEPLINK_PREFIX
_MAP_DOMAINS = MAP_DOMAINS
_BOOKING_DOMAINS = BOOKING_DOMAINS
_OFFICIAL_DOMAINS = OFFICIAL_DOMAINS
_GUIDE_DOMAINS = GUIDE_DOMAINS


def _parse_price(value: Any) -> float | None:
    """Parse a provider price value into a non-negative float when possible."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if value >= 0 else None
    if isinstance(value, str):
        cleaned = value.replace(",", "").strip()
        if re.fullmatch(r"[¥￥]?\s*\d+(?:\.\d+)?\s*[xX]+", cleaned):
            return None
        match = re.search(r"-?\d+(?:\.\d+)?", cleaned)
        if match is None:
            return None
        parsed = float(match.group(0))
        return parsed if parsed >= 0 else None
    if isinstance(value, Mapping):
        for key in ("amount", "value", "price", "total"):
            if key in value:
                return _parse_price(value[key])
    return None


def _infer_link_type(
    capability: Capability,
    source_url: str | None,
    action_url: str | None,
    explicit: LinkType | None,
) -> LinkType:
    """Infer the provider link type using shared link classification."""
    value = _infer_link_type_value(
        capability.value,
        source_url,
        action_url,
        explicit.value if explicit is not None else None,
    )
    return LinkType(value)


def _candidate_type(capability: Capability) -> CandidateType | None:
    """Map a capability to the candidate category it produces."""
    mapping = {
        Capability.POI: CandidateType.ATTRACTION,
        Capability.POI_DETAIL: CandidateType.ATTRACTION,
        Capability.NEARBY: CandidateType.ATTRACTION,
        Capability.TRAIN: CandidateType.INTERCITY_TRANSPORT,
        Capability.ROUTE: CandidateType.LOCAL_TRANSPORT,
        Capability.HOTEL: CandidateType.HOTEL,
        Capability.TICKET: CandidateType.TICKET,
        Capability.WEB: CandidateType.OTHER,
    }
    return mapping.get(capability)


def _stable_token(value: Any) -> str:
    """Hash a JSON-compatible value into a stable token."""
    return sha256_hex(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str))


def _information_status(status: EvidenceStatus) -> InformationStatus:
    """Map evidence status to the candidate information status."""
    mapping = {
        EvidenceStatus.LIVE: InformationStatus.LIVE_VERIFIED,
        EvidenceStatus.CACHED: InformationStatus.CACHED_FRESH,
        EvidenceStatus.ESTIMATED: InformationStatus.ESTIMATED,
        EvidenceStatus.UNAVAILABLE: InformationStatus.UNAVAILABLE,
        EvidenceStatus.CONFLICTING: InformationStatus.CONFLICTING,
    }
    return mapping[status]
