"""MCP envelope and legacy payload normalization for Research results."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from travel_agent.agents.research.constants import (
    _CANDIDATE_CATEGORY,
    _DEFAULT_TTL,
    _ENVELOPE_KEYS,
    _EVIDENCE_INFO_STATUS,
    _NON_CANDIDATE_CAPABILITIES,
)
from travel_agent.agents.research.models import _PlannedCall
from travel_agent.core.hashing import compute_value_hash
from travel_agent.core.links import extract_amap_uri as _extract_amap_uri
from travel_agent.core.links import is_amap_deeplink, sanitize_public_url
from travel_agent.core.text import scalar_text as _optional_str
from travel_agent.domain.enums import (
    CandidateType,
    Capability,
    EvidenceStatus,
    InformationStatus,
    LinkType,
)
from travel_agent.domain.models import Candidate, Evidence, utc_now
from travel_agent.tools.base import ToolSpec
from travel_agent.tools.normalizers import NormalizedMCPResult


def _parse_mcp_envelope(data: Any) -> NormalizedMCPResult | None:
    if isinstance(data, NormalizedMCPResult):
        return data
    if not isinstance(data, Mapping):
        return None
    if not _ENVELOPE_KEYS.issubset(set(data)):
        return None
    return NormalizedMCPResult.model_validate(dict(data))


def _adapt_params(spec: ToolSpec, desired: dict[str, Any]) -> dict[str, Any]:
    schema = spec.parameters_schema
    properties = schema.get("properties")
    if isinstance(properties, dict) and properties:
        filtered = {key: value for key, value in desired.items() if key in properties}
        committed = schema.get("required")
        if isinstance(committed, list):
            for key in committed:
                if key in desired and key not in filtered:
                    filtered[key] = desired[key]
        return filtered
    if schema.get("additionalProperties") is False:
        return {}
    return dict(desired)


def _extract_items(
    data: Any,
    capability: Capability,
    *,
    depth: int = 0,
) -> list[dict[str, Any]]:
    if data is None:
        return []
    if isinstance(data, list):
        return [item if isinstance(item, dict) else {"value": item} for item in data]
    if isinstance(data, dict):
        if capability is Capability.WEATHER and any(
            key in data for key in ("condition", "alerts", "weather", "temperature")
        ):
            return [dict(data)]
        capability_keys: dict[Capability, tuple[str, ...]] = {
            Capability.GEOCODE: ("results", "geocodes", "result", "data"),
            Capability.REVERSE_GEOCODE: ("results", "regeocode", "result", "data"),
            Capability.POI_DETAIL: ("poi", "pois", "result", "results", "data"),
            Capability.NEARBY: ("pois", "results", "poi_list", "data"),
            Capability.DISTANCE: ("results", "routes", "paths", "result", "data"),
            Capability.NAV_LINK: ("results", "result", "links", "data"),
            Capability.TAXI_LINK: ("results", "result", "links", "data"),
            Capability.PERSONAL_MAP: ("results", "result", "links", "data"),
        }
        if depth < 4:
            for key in capability_keys.get(capability, ()):
                value = data.get(key)
                if isinstance(value, list):
                    return [
                        item if isinstance(item, dict) else {"value": item} for item in value
                    ]
                if isinstance(value, dict):
                    nested = _extract_items(value, capability, depth=depth + 1)
                    if nested:
                        return nested
        for key in (
            "items",
            "results",
            "trains",
            "pois",
            "hotels",
            "tickets",
            "routes",
            "days",
            "list",
        ):
            value = data.get(key)
            if isinstance(value, list):
                return [item if isinstance(item, dict) else {"value": item} for item in value]
        for value in data.values():
            if (
                isinstance(value, list)
                and value
                and all(isinstance(entry, (dict, str, int, float)) for entry in value)
            ):
                return [
                    item if isinstance(item, dict) else {"value": item} for item in value
                ]
        return [dict(data)]
    return [{"value": data}]


def _optional_url(item: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = item.get(key)
        safe = sanitize_public_url(value)
        if safe is not None and (
            safe.casefold().startswith("https://")
            or safe.casefold().startswith("amapuri://")
        ):
            return safe
    return None


def _link_type(
    item: dict[str, Any],
    *,
    source_url: str | None = None,
    action_url: str | None = None,
) -> LinkType:
    raw = item.get("link_type")
    if isinstance(raw, str):
        try:
            return LinkType(raw)
        except ValueError:
            pass
    resolved_action = (
        action_url if action_url is not None else _optional_url(
            item, ("action_url", "booking_url", "deeplink")
        )
    )
    if resolved_action is not None:
        if is_amap_deeplink(resolved_action):
            return LinkType.MAP
        return LinkType.BOOKING
    resolved_source = (
        source_url if source_url is not None else _optional_url(item, ("source_url", "url", "link"))
    )
    if resolved_source is not None:
        return LinkType.REFERENCE
    return LinkType.NONE


def _external_id(
    item: dict[str, Any],
    capability: Capability,
    index: int,
    payload_hash: str,
) -> str:
    for key in (
        "external_id",
        "id",
        "poi_id",
        "hotel_id",
        "train_no",
        "flight_no",
        "code",
    ):
        value = item.get(key)
        if isinstance(value, (str, int)) and not isinstance(value, bool):
            text = str(value).strip()
            if text:
                return text
    suffix = payload_hash.split(":", 1)[-1][:10] if payload_hash else str(index)
    return f"{capability.value}-{index}-{suffix}"


def _item_name(item: dict[str, Any], capability: Capability, index: int) -> str:
    for key in ("name", "title", "hotel_name", "poi_name", "train_no"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return f"{capability.value}-{index + 1}"


def _optional_price(item: dict[str, Any]) -> float | None:
    for key in ("price", "amount", "cost", "ticket_price", "min_price"):
        value = item.get(key)
        if isinstance(value, bool) or value is None:
            continue
        if isinstance(value, (int, float)):
            return max(0.0, float(value))
        if isinstance(value, str):
            cleaned = value.strip().replace("¥", "").replace("￥", "").replace("元", "")
            try:
                return max(0.0, float(cleaned))
            except ValueError:
                continue
    return None



def normalize_result(
    call: _PlannedCall,
    data: Any,
    cache_hit: bool,
    query_text: str,
) -> tuple[list[Evidence], list[Candidate], list[str]]:
    """Normalize a raw tool result into evidence, candidates and warnings."""

    envelope = _parse_mcp_envelope(data)
    if envelope is not None:
        return consume_mcp_envelope(envelope, cache_hit)
    legacy = normalize_legacy_result(call, data, cache_hit, query_text)
    return legacy[0], legacy[1], []


def consume_mcp_envelope(
    envelope: NormalizedMCPResult,
    cache_hit: bool,
) -> tuple[list[Evidence], list[Candidate], list[str]]:
    """Clone a normalized MCP envelope and apply cache-hit status semantics."""

    evidence_items = [item.model_copy(deep=True) for item in envelope.evidence]
    candidate_items = [item.model_copy(deep=True) for item in envelope.candidates]
    if cache_hit:
        evidence_items = [
            item.model_copy(update={"status": EvidenceStatus.CACHED})
            for item in evidence_items
        ]
        candidate_items = [
            item.model_copy(
                update={"information_status": InformationStatus.CACHED_FRESH}
            )
            for item in candidate_items
        ]
    warnings = list(envelope.warnings)
    if envelope.fallback_from is not None and not any(
        envelope.fallback_from in warning for warning in warnings
    ):
        warnings.append(
            f"fallback_from={envelope.fallback_from} -> provider={envelope.provider}"
        )
    return evidence_items, candidate_items, warnings


def normalize_legacy_result(
    call: _PlannedCall,
    data: Any,
    cache_hit: bool,
    query_text: str,
) -> tuple[list[Evidence], list[Candidate]]:
    """Normalize a non-envelope legacy tool payload into evidence and candidates."""

    items = _extract_items(data, call.capability)
    top_level_amap_uri = _extract_amap_uri(data)
    evidence_items: list[Evidence] = []
    candidate_items: list[Candidate] = []
    provider = call.tool_name
    now = utc_now()
    for index, item in enumerate(items):
        item_data = dict(item)
        raw_status = item.get("evidence_status", item.get("status"))
        if cache_hit:
            # Cached tool results are never fresh live data, even if the raw
            # provider payload later claims a live status.
            evidence_status = EvidenceStatus.CACHED
        else:
            evidence_status = EvidenceStatus.LIVE
            if isinstance(raw_status, str):
                try:
                    evidence_status = EvidenceStatus(raw_status)
                except ValueError:
                    pass
        payload_hash = compute_value_hash(item)
        evidence_id = f"ev-{call.capability.value}-{payload_hash.split(':', 1)[1][:12]}"
        source_url = _optional_url(item, ("source_url", "url", "link"))
        action_url = _optional_url(item, ("action_url", "booking_url", "deeplink"))
        if action_url is None:
            action_url = _extract_amap_uri(item) or top_level_amap_uri
        evidence = Evidence(
            evidence_id=evidence_id,
            provider=provider,
            capability=call.capability,
            query=query_text,
            fetched_at=now,
            ttl=_DEFAULT_TTL.get(call.capability),
            status=evidence_status,
            data=item_data,
            title=_optional_str(item.get("title") or item.get("name")),
            source_url=source_url,
            action_url=action_url,
            link_type=_link_type(
                item,
                source_url=source_url,
                action_url=action_url,
            ),
            raw_hash=payload_hash,
        )
        evidence_items.append(evidence)

        if call.capability in _NON_CANDIDATE_CAPABILITIES:
            continue
        category = _CANDIDATE_CATEGORY.get(call.capability, CandidateType.OTHER)
        external_id = _external_id(item, call.capability, index, payload_hash)
        name = _item_name(item, call.capability, index)
        candidate = Candidate(
            provider=provider,
            external_id=external_id,
            category=category,
            name=name,
            city=_optional_str(item.get("city") or item.get("destination")),
            summary=str(item.get("summary") or item.get("description") or ""),
            price=_optional_price(item),
            currency=str(item.get("currency") or "CNY"),
            information_status=_EVIDENCE_INFO_STATUS[evidence_status],
            evidence_ids=[evidence_id],
            source_url=evidence.source_url,
            action_url=evidence.action_url,
            link_type=evidence.link_type,
            data=dict(item_data),
            fetched_at=now,
        )
        candidate_items.append(candidate)
    return evidence_items, candidate_items
