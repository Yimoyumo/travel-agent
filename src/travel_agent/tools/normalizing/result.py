"""Normalize heterogeneous MCP responses into evidence and candidates."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from travel_agent.core.hashing import compute_value_hash
from travel_agent.core.links import extract_amap_uri as _extract_amap_uri
from travel_agent.core.links import sanitize_public_url as _sanitize_public_url
from travel_agent.core.mapping import alias_get as _alias_get
from travel_agent.core.mapping import jsonable as _jsonable
from travel_agent.core.text import scalar_text as _clean_str
from travel_agent.domain.enums import (
    BookingStatus,
    Capability,
    EvidenceStatus,
    LinkType,
    PriceBasis,
)
from travel_agent.domain.models import Candidate, Evidence, utc_now
from travel_agent.tools.normalizing.models import NormalizedMCPResult
from travel_agent.tools.normalizing.payload import _find_items, extract_structured_payload
from travel_agent.tools.normalizing.provider_fields import (
    _ACTION_URL_ALIASES,
    _ITEM_ID_ALIASES,
    _NAME_ALIASES,
    _PRICE_ALIASES,
    _SOURCE_URL_ALIASES,
    _SUMMARY_ALIASES,
    _candidate_type,
    _infer_link_type,
    _information_status,
    _parse_price,
    _stable_token,
)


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
    top_source_url = _sanitize_public_url(top_source_url)
    top_action_url = _sanitize_public_url(top_action_url)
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
        item_source_url = _sanitize_public_url(
            _clean_str(_alias_get(item_map, _SOURCE_URL_ALIASES))
        )
        item_action_url = _sanitize_public_url(
            _clean_str(_alias_get(item_map, _ACTION_URL_ALIASES))
        )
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
        if capability is Capability.HOTEL:
            item_data.setdefault("price_basis", PriceBasis.LOWEST_ROOM_TYPE.value)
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
