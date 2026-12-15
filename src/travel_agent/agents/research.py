"""Research Agent: plan-bounded parallel tool calls through the ToolGateway."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from pydantic import Field

from travel_agent.domain.enums import (
    CandidateType,
    Capability,
    EvidenceStatus,
    InformationStatus,
    LinkType,
    ResearchStatus,
)
from travel_agent.domain.models import (
    Candidate,
    DomainModel,
    Evidence,
    utc_now,
)
from travel_agent.domain.protocols import ResearchResult, ResearchTask
from travel_agent.services.idempotency import (
    canonical_json_params,
    compute_value_hash,
)
from travel_agent.tools.base import ToolContext, ToolSpec
from travel_agent.tools.gateway import ToolGateway


class ResearchPrivateState(DomainModel):
    """Research-only execution trace; never persisted into ParentState."""

    planned_calls: int = Field(default=0, ge=0)
    executed_calls: int = Field(default=0, ge=0)
    tool_trace: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _PlannedCall:
    capability: Capability
    tool_name: str
    params: dict[str, Any]


_CANDIDATE_CATEGORY: dict[Capability, CandidateType] = {
    Capability.TRAIN: CandidateType.INTERCITY_TRANSPORT,
    Capability.ROUTE: CandidateType.LOCAL_TRANSPORT,
    Capability.POI: CandidateType.ATTRACTION,
    Capability.HOTEL: CandidateType.HOTEL,
    Capability.TICKET: CandidateType.TICKET,
    Capability.WEB: CandidateType.OTHER,
}

_EVIDENCE_INFO_STATUS: dict[EvidenceStatus, InformationStatus] = {
    EvidenceStatus.LIVE: InformationStatus.LIVE_VERIFIED,
    EvidenceStatus.CACHED: InformationStatus.CACHED_FRESH,
    EvidenceStatus.ESTIMATED: InformationStatus.ESTIMATED,
    EvidenceStatus.UNAVAILABLE: InformationStatus.UNAVAILABLE,
    EvidenceStatus.CONFLICTING: InformationStatus.CONFLICTING,
}

_DEFAULT_TTL: dict[Capability, int] = {
    Capability.TRAIN: 900,
    Capability.ROUTE: 3600,
    Capability.WEATHER: 3600,
    Capability.POI: 86400,
    Capability.HOTEL: 3600,
    Capability.TICKET: 3600,
    Capability.WEB: 86400,
}


class ResearchAgent:
    """Execute a ResearchTask with parallel gateway calls and normalization."""

    def __init__(self, gateway: ToolGateway) -> None:
        self.gateway = gateway

    async def run(
        self,
        task: ResearchTask,
        context: ToolContext | None = None,
    ) -> ResearchResult:
        private = ResearchPrivateState()
        tool_context = context or ToolContext(scopes=["travel:read"], node="research")
        calls, missing_capabilities = self._plan_calls(task)

        if len(calls) > task.tool_budget:
            private.warnings.append(
                f"查询计划共 {len(calls)} 次调用，已按工具预算裁剪为 {task.tool_budget} 次"
            )
            calls = calls[: task.tool_budget]
        private.planned_calls = len(calls)

        failures: list[Capability] = list(missing_capabilities)
        failed_capabilities: list[Capability] = list(missing_capabilities)
        for capability in missing_capabilities:
            private.warnings.append(f"能力 {capability.value} 没有已注册的只读工具")

        if calls:
            results = await asyncio.gather(
                *(
                    self.gateway.execute(call.tool_name, call.params, tool_context)
                    for call in calls
                )
            )
        else:
            results = []

        evidence_by_id: dict[str, Evidence] = {}
        candidates_by_key: dict[tuple[str, str], Candidate] = {}
        success_count = 0

        for call, result in zip(calls, results, strict=True):
            private.executed_calls += 1
            private.tool_trace.append(
                f"{call.tool_name}:{call.capability.value}:{'ok' if result.success else 'error'}"
            )
            if not result.success:
                failures.append(call.capability)
                if call.capability not in failed_capabilities:
                    failed_capabilities.append(call.capability)
                error = result.error
                code = error.code if error is not None else "unknown_error"
                message = error.message if error is not None else "工具调用失败"
                private.warnings.append(f"{call.tool_name} 查询失败 [{code}]: {message}")
                continue

            success_count += 1
            query_text = canonical_json_params(call.params)
            normalized_evidence, normalized_candidates = self._normalize_result(
                call,
                result.data,
                result.cache_hit,
                query_text,
            )
            for item in normalized_evidence:
                evidence_by_id[item.evidence_id] = item
            for candidate in normalized_candidates:
                candidates_by_key[candidate.key] = candidate

        if failures:
            if success_count == 0:
                status = ResearchStatus.FAILED
            else:
                status = ResearchStatus.PARTIAL
        else:
            status = ResearchStatus.SUCCESS

        return ResearchResult(
            task_id=task.task_id,
            status=status,
            candidates=list(candidates_by_key.values()),
            evidence=list(evidence_by_id.values()),
            warnings=list(dict.fromkeys(private.warnings)),
            failed_capabilities=list(dict.fromkeys(failed_capabilities)),
            fetched_at=utc_now(),
        )

    def _plan_calls(self, task: ResearchTask) -> tuple[list[_PlannedCall], list[Capability]]:
        calls: list[_PlannedCall] = []
        missing: list[Capability] = []
        for capability in task.required_capabilities:
            registered = self.gateway.registry.find_by_capability(capability)
            if not registered:
                if capability not in missing:
                    missing.append(capability)
                continue
            tool = registered[0]
            for params in self._desired_params(capability, task):
                adapted = _adapt_params(tool.spec, params)
                calls.append(
                    _PlannedCall(
                        capability=capability,
                        tool_name=tool.spec.name,
                        params=adapted,
                    )
                )
        return calls, missing

    def _desired_params(self, capability: Capability, task: ResearchTask) -> list[dict[str, Any]]:
        destinations = list(task.destinations)
        start = task.date_range.start_date.isoformat()
        end = task.date_range.end_date.isoformat()
        days = max(1, min(7, (task.date_range.end_date - task.date_range.start_date).days + 1))
        travelers = task.travelers
        if capability is Capability.TRAIN:
            return [
                {
                    "origin": task.origin,
                    "destination": destinations[0],
                    "date": start,
                }
            ]
        if capability is Capability.POI:
            keyword = task.interests[0] if task.interests else "景点"
            return [{"city": city, "keyword": keyword} for city in destinations]
        if capability is Capability.WEATHER:
            return [
                {"city": city, "start_date": start, "days": days}
                for city in destinations
            ]
        if capability is Capability.HOTEL:
            return [
                {
                    "city": city,
                    "check_in": start,
                    "check_out": end,
                    "guests": travelers,
                }
                for city in destinations
            ]
        if capability is Capability.ROUTE:
            return [
                {
                    "origin": {"name": task.origin},
                    "destination": {"name": city},
                    "mode": "driving",
                }
                for city in destinations
            ]
        if capability is Capability.TICKET:
            return [
                {
                    "poi_id": city,
                    "date": start,
                    "quantity": travelers,
                }
                for city in destinations
            ]
        if capability is Capability.WEB:
            query = " ".join(destinations) + " 旅游攻略"
            return [{"query": query, "max_results": 5}]
        return []

    def _normalize_result(
        self,
        call: _PlannedCall,
        data: Any,
        cache_hit: bool,
        query_text: str,
    ) -> tuple[list[Evidence], list[Candidate]]:
        items = _extract_items(data, call.capability)
        evidence_items: list[Evidence] = []
        candidate_items: list[Candidate] = []
        provider = call.tool_name
        now = utc_now()
        for index, item in enumerate(items):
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
            evidence = Evidence(
                evidence_id=evidence_id,
                provider=provider,
                capability=call.capability,
                query=query_text,
                fetched_at=now,
                ttl=_DEFAULT_TTL.get(call.capability),
                status=evidence_status,
                data=item,
                title=_optional_str(item.get("title") or item.get("name")),
                source_url=_optional_url(item, ("source_url", "url", "link")),
                action_url=_optional_url(item, ("action_url", "booking_url", "deeplink")),
                link_type=_link_type(item),
                raw_hash=payload_hash,
            )
            evidence_items.append(evidence)

            if call.capability in {Capability.WEATHER, Capability.WEB}:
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
                data=dict(item),
                fetched_at=now,
            )
            candidate_items.append(candidate)
        return evidence_items, candidate_items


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


def _extract_items(data: Any, capability: Capability) -> list[dict[str, Any]]:
    if data is None:
        return []
    if isinstance(data, list):
        return [item if isinstance(item, dict) else {"value": item} for item in data]
    if isinstance(data, dict):
        if capability is Capability.WEATHER and any(
            key in data for key in ("condition", "alerts", "weather", "temperature")
        ):
            return [dict(data)]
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


def _optional_str(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None


def _optional_url(item: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = item.get(key)
        if isinstance(value, str) and value.strip().startswith(("http://", "https://")):
            return value.strip()
    return None


def _link_type(item: dict[str, Any]) -> LinkType:
    raw = item.get("link_type")
    if isinstance(raw, str):
        try:
            return LinkType(raw)
        except ValueError:
            pass
    action = _optional_url(item, ("action_url", "booking_url", "deeplink"))
    if action is not None:
        return LinkType.BOOKING
    source = _optional_url(item, ("source_url", "url", "link"))
    if source is not None:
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


__all__ = ["ResearchAgent", "ResearchPrivateState"]
