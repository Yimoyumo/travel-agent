"""Normalize heterogeneous MCP responses into :class:`Evidence` and :class:`Candidate`.

Normalization never invents live values: missing fields stay missing, prices are
only parsed when the provider returned one, and URLs/defaults are not fabricated.
Every evidence record keeps provider, query, fetch time, TTL, status, source and
action URLs, and a canonical raw response hash.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from pydantic import BaseModel, Field

from travel_agent.domain.enums import (
    BookingStatus,
    CandidateType,
    Capability,
    EvidenceStatus,
    InformationStatus,
    LinkType,
)
from travel_agent.domain.models import Candidate, DomainModel, Evidence, utc_now
from travel_agent.services.idempotency import compute_value_hash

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

_AMAP_URI_RE = re.compile(r"amapuri://[^\s\"'<>]+", re.IGNORECASE)
_AMAP_DEEPLINK_PREFIX = "amapuri://"

_MAP_DOMAINS = ("amap.com", "gaode.com", "uri.amap.com")
_BOOKING_DOMAINS = (
    "12306.cn",
    "fliggy.com",
    "feizhu.com",
    "alitrip.com",
    "taobao.com",
    "trip.com",
    "trip.cn",
    "ctrip.com",
    "qunar.com",
)
_OFFICIAL_DOMAINS = ("mcp.pianam.cn", "12306.cn", "amap.com", "gaode.com")
_GUIDE_DOMAINS = ("tavily.com", "mafengwo.cn")


class NormalizedMCPResult(DomainModel):
    """Normalized MCP response envelope with evidence and selectable candidates."""

    provider: str = Field(min_length=1)
    capability: Capability
    query: str = ""
    fetched_at: datetime
    ttl: int | None = Field(default=None, ge=0)
    status: EvidenceStatus
    source_url: str | None = None
    action_url: str | None = None
    link_type: LinkType = LinkType.NONE
    raw_hash: str = Field(min_length=1)
    evidence: list[Evidence] = Field(default_factory=list)
    candidates: list[Candidate] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    fallback_from: str | None = None


def _jsonable(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _try_parse_json_text(text: str) -> Any:
    stripped = text.strip()
    if not stripped:
        return {"text": ""}
    try:
        return json.loads(stripped)
    except (TypeError, ValueError):
        return {"text": text}


def _parse_content_blocks(blocks: Any) -> Any:
    if isinstance(blocks, str):
        return _try_parse_json_text(blocks)
    if isinstance(blocks, Mapping):
        blocks = [blocks]
    if not isinstance(blocks, Sequence):
        return _jsonable(blocks)

    texts: list[str] = []
    other_blocks: list[Any] = []
    for block in blocks:
        if isinstance(block, Mapping) and block.get("type") in {
            "text",
            "input_text",
            "output_text",
        }:
            text = block.get("text")
            if isinstance(text, str):
                texts.append(text)
                continue
        if isinstance(block, str):
            texts.append(block)
            continue
        other_blocks.append(_jsonable(block))

    if texts and not other_blocks:
        return _try_parse_json_text("\n".join(texts))
    if texts:
        parsed: Any = _try_parse_json_text("\n".join(texts))
        if isinstance(parsed, dict) and "content" not in parsed:
            parsed["content"] = other_blocks
            return parsed
        return {"text": "\n".join(texts), "content": other_blocks}
    return {"content": other_blocks}


def extract_structured_payload(raw: Any) -> Any:
    """Extract a JSON-compatible payload from LangChain/MCP result shapes.

    Supports direct dict/list payloads, JSON strings, LangChain ``ToolMessage``
    content blocks, and artifacts carrying ``structured_content``.
    """

    artifact = getattr(raw, "artifact", None)
    if isinstance(artifact, Mapping):
        structured = artifact.get("structured_content")
        if structured is not None:
            return _jsonable(structured)

    structured_content = getattr(raw, "structuredContent", None)
    if structured_content is not None:
        return _jsonable(structured_content)

    content = getattr(raw, "content", None)
    if content is not None and not isinstance(raw, (Mapping, list, tuple, str, bytes)):
        return _parse_content_blocks(content)

    if isinstance(raw, BaseModel):
        raw = raw.model_dump(mode="json")

    if isinstance(raw, str):
        return _try_parse_json_text(raw)

    if isinstance(raw, Mapping):
        if "structuredContent" in raw and raw["structuredContent"] is not None:
            return _jsonable(raw["structuredContent"])
        if (
            "content" in raw
            and isinstance(raw["content"], (list, tuple, Mapping, str))
            and set(raw) <= {"content", "isError", "structuredContent", "type"}
        ):
            return _parse_content_blocks(raw["content"])
        if raw.get("type") in {"text", "input_text", "output_text"} and "text" in raw:
            return _parse_content_blocks([raw])
        return _jsonable(raw)

    if isinstance(raw, (list, tuple)):
        if raw and all(
            isinstance(item, Mapping)
            and item.get("type") in {"text", "input_text", "output_text", "image", "resource"}
            for item in raw
        ):
            return _parse_content_blocks(list(raw))
        return _jsonable(raw)

    return _jsonable(raw)


def _extract_amap_uri(value: Any, *, depth: int = 0) -> str | None:
    """Extract the first complete ``amapuri://`` deep link from a payload."""

    if depth > 4 or value is None:
        return None
    if isinstance(value, str):
        match = _AMAP_URI_RE.search(value)
        if match is None:
            return None
        return match.group(0).rstrip(".,;，。；）)]}")
    if isinstance(value, Mapping):
        for item in value.values():
            found = _extract_amap_uri(item, depth=depth + 1)
            if found is not None:
                return found
        return None
    if isinstance(value, (list, tuple)):
        for item in value:
            found = _extract_amap_uri(item, depth=depth + 1)
            if found is not None:
                return found
    return None


def _find_items(payload: Any, capability: Capability, depth: int = 0) -> list[Any]:
    if depth > 3:
        return []
    if isinstance(payload, list):
        return list(payload)
    if not isinstance(payload, Mapping):
        return []

    keys = _CAPABILITY_LIST_KEYS[capability]
    for key in keys:
        if key not in payload:
            continue
        value = payload[key]
        if isinstance(value, list):
            return list(value)
        if isinstance(value, Mapping):
            nested = _find_items(value, capability, depth + 1)
            if nested:
                return nested
            if key in {"weather", "route", "result", "poi", "data"} and key != "data":
                return [value]
    for value in payload.values():
        if isinstance(value, Mapping):
            nested = _find_items(value, capability, depth + 1)
            if nested:
                return nested

    item_like_keys = {
        "id",
        "name",
        "title",
        "origin",
        "destination",
        "city",
        "date",
        "train_no",
        "hotel_id",
        "poi_id",
    }
    if any(key in payload for key in item_like_keys):
        return [payload]
    return []


def _alias_get(mapping: Mapping[str, Any], aliases: Sequence[str]) -> Any:
    for alias in aliases:
        if alias in mapping and mapping[alias] not in (None, ""):
            return mapping[alias]
    lowered = {str(key).casefold(): value for key, value in mapping.items()}
    for alias in aliases:
        value = lowered.get(alias.casefold())
        if value not in (None, ""):
            return value
    return None


def _clean_str(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None


def _parse_price(value: Any) -> float | None:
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
    if explicit is not None:
        return explicit
    urls = [url for url in (source_url, action_url) if url]
    if not urls:
        return LinkType.NONE
    for url in urls:
        if url.strip().casefold().startswith(_AMAP_DEEPLINK_PREFIX):
            return LinkType.MAP
        host = (urlparse(url).hostname or "").casefold()
        if not host:
            continue
        if any(host == domain or host.endswith(f".{domain}") for domain in _MAP_DOMAINS):
            if capability is Capability.ROUTE or capability is Capability.POI:
                return LinkType.MAP
        if action_url and capability in {Capability.HOTEL, Capability.TICKET, Capability.TRAIN}:
            if any(host == domain or host.endswith(f".{domain}") for domain in _BOOKING_DOMAINS):
                return LinkType.BOOKING
        if any(host == domain or host.endswith(f".{domain}") for domain in _GUIDE_DOMAINS):
            return LinkType.GUIDE if capability is Capability.WEB else LinkType.REFERENCE
        if any(host == domain or host.endswith(f".{domain}") for domain in _OFFICIAL_DOMAINS):
            return LinkType.OFFICIAL
    return LinkType.REFERENCE if capability is not Capability.WEB else LinkType.GUIDE


def _candidate_type(capability: Capability) -> CandidateType | None:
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
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()


def _information_status(status: EvidenceStatus) -> InformationStatus:
    mapping = {
        EvidenceStatus.LIVE: InformationStatus.LIVE_VERIFIED,
        EvidenceStatus.CACHED: InformationStatus.CACHED_FRESH,
        EvidenceStatus.ESTIMATED: InformationStatus.ESTIMATED,
        EvidenceStatus.UNAVAILABLE: InformationStatus.UNAVAILABLE,
        EvidenceStatus.CONFLICTING: InformationStatus.CONFLICTING,
    }
    return mapping[status]


def normalize_mcp_result(
    raw: Any,
    *,
    provider: str,
    capability: Capability,
    query: str = "",
    fetched_at: datetime | None = None,
    ttl: int | None = None,
    status: EvidenceStatus = EvidenceStatus.LIVE,
    source_url: str | None = None,
    action_url: str | None = None,
    link_type: LinkType | None = None,
    city: str | None = None,
    warnings: Sequence[str] | None = None,
    fallback_from: str | None = None,
) -> NormalizedMCPResult:
    """Convert an MCP tool result into normalized evidence and candidates."""

    if not provider.strip():
        raise ValueError("provider must not be empty")
    resolved_fetched_at = fetched_at if fetched_at is not None else utc_now()
    payload = extract_structured_payload(raw)
    jsonable_payload = _jsonable(payload)
    raw_hash = compute_value_hash(jsonable_payload)

    top_source_url = source_url
    top_action_url = action_url
    if isinstance(payload, Mapping):
        if top_source_url is None:
            top_source_url = _clean_str(_alias_get(payload, _SOURCE_URL_ALIASES))
        if top_action_url is None:
            top_action_url = _clean_str(_alias_get(payload, _ACTION_URL_ALIASES))
    if top_action_url is None:
        top_action_url = _extract_amap_uri(jsonable_payload)

    items = _find_items(payload, capability)
    evidence_list: list[Evidence] = []
    candidate_list: list[Candidate] = []
    normalized_warnings = list(warnings or [])

    if not items:
        summary_data: dict[str, Any] = {"items": [], "count": 0}
        if isinstance(payload, Mapping):
            for key in ("text", "content"):
                if key in payload:
                    summary_data[key] = jsonable_payload.get(key)
        elif isinstance(payload, list):
            summary_data["result"] = jsonable_payload
        else:
            summary_data["result"] = jsonable_payload
        resolved_link_type = _infer_link_type(
            capability,
            top_source_url,
            top_action_url,
            link_type,
        )
        evidence_id = (
            "ev-"
            + _stable_token(
                [provider, capability.value, query, raw_hash, "empty"]
            )[:16]
        )
        evidence_list.append(
            Evidence(
                evidence_id=evidence_id,
                provider=provider,
                capability=capability,
                query=query,
                fetched_at=resolved_fetched_at,
                ttl=ttl,
                status=status,
                data=summary_data,
                source_url=top_source_url,
                action_url=top_action_url,
                link_type=resolved_link_type,
                raw_hash=raw_hash,
            )
        )
        return NormalizedMCPResult(
            provider=provider,
            capability=capability,
            query=query,
            fetched_at=resolved_fetched_at,
            ttl=ttl,
            status=status,
            source_url=top_source_url,
            action_url=top_action_url,
            link_type=resolved_link_type,
            raw_hash=raw_hash,
            evidence=evidence_list,
            candidates=candidate_list,
            warnings=normalized_warnings,
            fallback_from=fallback_from,
        )

    top_link_type = _infer_link_type(capability, top_source_url, top_action_url, link_type)
    first_source_url = top_source_url
    first_action_url = top_action_url

    for index, item in enumerate(items):
        if isinstance(item, Mapping):
            item_map = dict(item)
        else:
            item_map = {"value": item}
        jsonable_item = _jsonable(item_map)
        if not isinstance(jsonable_item, dict):
            jsonable_item = {"value": jsonable_item}
        item_data: dict[str, Any] = dict(jsonable_item)

        external_id = _clean_str(_alias_get(item_map, _ITEM_ID_ALIASES))
        name = _clean_str(_alias_get(item_map, _NAME_ALIASES))
        summary = _clean_str(_alias_get(item_map, _SUMMARY_ALIASES)) or ""
        chinese_train_no = (
            _clean_str(item_map.get("车次")) if capability is Capability.TRAIN else None
        )
        if chinese_train_no is not None:
            from_station = _clean_str(item_map.get("出发站"))
            to_station = _clean_str(item_map.get("到达站"))
            departure_time = _clean_str(item_map.get("出发时间"))
            arrival_time = _clean_str(item_map.get("到达时间"))
            external_id = "-".join(
                part
                for part in (
                    chinese_train_no,
                    from_station,
                    to_station,
                    departure_time,
                )
                if part
            )
            name = chinese_train_no
            summary = " ".join(
                part
                for part in (
                    f"{from_station} {departure_time}" if from_station else None,
                    f"→ {to_station} {arrival_time}" if to_station else None,
                )
                if part
            )
            item_data.update(
                {
                    "train_no": chinese_train_no,
                    "from_station": from_station,
                    "to_station": to_station,
                    "departure_time": departure_time,
                    "arrival_time": arrival_time,
                }
            )
        if external_id is None:
            external_id = (
                "derived-"
                + _stable_token([provider, raw_hash, index, jsonable_item])[:16]
            )

        price = _parse_price(_alias_get(item_map, _PRICE_ALIASES))
        item_city = _clean_str(_alias_get(item_map, ("city", "city_name", "cityName"))) or city
        item_source_url = _clean_str(_alias_get(item_map, _SOURCE_URL_ALIASES))
        item_action_url = _clean_str(_alias_get(item_map, _ACTION_URL_ALIASES))
        if item_action_url is None:
            item_action_url = _extract_amap_uri(jsonable_item)
        resolved_source_url = item_source_url or top_source_url
        resolved_action_url = item_action_url or top_action_url
        resolved_link_type = (
            _infer_link_type(capability, resolved_source_url, resolved_action_url, link_type)
            if (resolved_source_url or resolved_action_url)
            else top_link_type
        )
        currency = _clean_str(_alias_get(item_map, ("currency", "currency_code"))) or "CNY"

        item_data.setdefault("external_id", external_id)
        if name is not None:
            item_data.setdefault("name", name)
        if price is not None:
            item_data.setdefault("price", price)
        if item_city is not None:
            item_data.setdefault("city", item_city)

        evidence_id = (
            "ev-"
            + _stable_token(
                [
                    provider,
                    capability.value,
                    query,
                    external_id,
                    _stable_token(jsonable_item),
                ]
            )[:16]
        )
        evidence = Evidence(
            evidence_id=evidence_id,
            provider=provider,
            capability=capability,
            query=query,
            fetched_at=resolved_fetched_at,
            ttl=ttl,
            status=status,
            data=item_data,
            title=name,
            source_url=resolved_source_url,
            action_url=resolved_action_url,
            link_type=resolved_link_type,
            raw_hash=raw_hash,
        )
        evidence_list.append(evidence)
        if first_source_url is None and resolved_source_url is not None:
            first_source_url = resolved_source_url
        if first_action_url is None and resolved_action_url is not None:
            first_action_url = resolved_action_url

        candidate_kind = _candidate_type(capability)
        if candidate_kind is None or name is None:
            continue
        candidate_data = dict(item_data)
        candidate_data.update(
            {
                "raw_hash": raw_hash,
                "query": query,
                "ttl": ttl,
                "evidence_status": status.value,
            }
        )
        information_status = _information_status(status)
        booking_status = (
            BookingStatus.UNAVAILABLE
            if status is EvidenceStatus.UNAVAILABLE
            else BookingStatus.NOT_BOOKED
        )
        candidate_list.append(
            Candidate(
                provider=provider,
                external_id=external_id,
                category=candidate_kind,
                name=name,
                city=item_city,
                summary=summary,
                price=price,
                currency=currency,
                information_status=information_status,
                booking_status=booking_status,
                evidence_ids=[evidence_id],
                source_url=resolved_source_url,
                action_url=resolved_action_url,
                link_type=resolved_link_type,
                data=candidate_data,
                fetched_at=resolved_fetched_at,
            )
        )

    resolved_link_type = (
        _infer_link_type(capability, first_source_url, first_action_url, link_type)
        if (first_source_url or first_action_url)
        else top_link_type
    )
    return NormalizedMCPResult(
        provider=provider,
        capability=capability,
        query=query,
        fetched_at=resolved_fetched_at,
        ttl=ttl,
        status=status,
        source_url=first_source_url,
        action_url=first_action_url,
        link_type=resolved_link_type,
        raw_hash=raw_hash,
        evidence=evidence_list,
        candidates=candidate_list,
        warnings=normalized_warnings,
        fallback_from=fallback_from,
    )


# Short alias used by adapter code and tests.
normalize_result = normalize_mcp_result

__all__ = [
    "NormalizedMCPResult",
    "extract_structured_payload",
    "normalize_mcp_result",
    "normalize_result",
]
