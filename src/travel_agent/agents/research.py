"""Research Agent: two-phase, plan-bounded parallel tool calls via ToolGateway."""

from __future__ import annotations

import asyncio
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import Field

from travel_agent.domain.enums import (
    CandidateType,
    Capability,
    EvidenceStatus,
    InformationStatus,
    IntercityTransportPreference,
    ItineraryItemType,
    LinkType,
    LocalTransportPreference,
    ResearchStatus,
)
from travel_agent.domain.models import (
    Candidate,
    DomainModel,
    Evidence,
    Itinerary,
    ItineraryDay,
    ItineraryItem,
    TravelLeg,
    TravelRequest,
    utc_now,
)
from travel_agent.domain.protocols import (
    ItineraryEnrichmentResult,
    ResearchResult,
    ResearchTask,
)
from travel_agent.services.idempotency import (
    canonical_json_params,
    compute_value_hash,
)
from travel_agent.services.scheduler import normalize_datetime
from travel_agent.services.transport import analyze_return_buffer
from travel_agent.tools.base import ToolContext, ToolSpec
from travel_agent.tools.gateway import ToolGateway
from travel_agent.tools.normalizers import NormalizedMCPResult
from travel_agent.tools.registry import RegisteredTool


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


@dataclass(frozen=True, slots=True)
class _EnrichStop:
    item_id: str | None
    name: str
    city: str | None
    lng: float
    lat: float


@dataclass(slots=True)
class _EnrichCallOutcome:
    evidence: list[Evidence]
    data: Any
    warnings: list[str]
    error: str | None


_CANDIDATE_CATEGORY: dict[Capability, CandidateType] = {
    Capability.TRAIN: CandidateType.INTERCITY_TRANSPORT,
    Capability.ROUTE: CandidateType.LOCAL_TRANSPORT,
    Capability.POI: CandidateType.ATTRACTION,
    Capability.POI_DETAIL: CandidateType.ATTRACTION,
    Capability.NEARBY: CandidateType.ATTRACTION,
    Capability.HOTEL: CandidateType.HOTEL,
    Capability.TICKET: CandidateType.TICKET,
    Capability.WEB: CandidateType.OTHER,
}

_NON_CANDIDATE_CAPABILITIES: frozenset[Capability] = frozenset(
    {
        Capability.WEATHER,
        Capability.WEB,
        Capability.GEOCODE,
        Capability.REVERSE_GEOCODE,
        Capability.DISTANCE,
        Capability.NAV_LINK,
        Capability.TAXI_LINK,
        Capability.PERSONAL_MAP,
    }
)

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
    Capability.POI_DETAIL: 3600,
    Capability.NEARBY: 3600,
    Capability.HOTEL: 3600,
    Capability.TICKET: 3600,
    Capability.WEB: 86400,
    Capability.GEOCODE: 86400,
    Capability.REVERSE_GEOCODE: 86400,
    Capability.DISTANCE: 600,
    Capability.NAV_LINK: 600,
    Capability.TAXI_LINK: 600,
    Capability.PERSONAL_MAP: 600,
}

_SECOND_PHASE_CAPABILITIES: frozenset[Capability] = frozenset(
    {
        Capability.ROUTE,
        Capability.TICKET,
        Capability.POI_DETAIL,
        Capability.NEARBY,
        Capability.DISTANCE,
        Capability.NAV_LINK,
        Capability.TAXI_LINK,
        Capability.PERSONAL_MAP,
    }
)
_ENVELOPE_KEYS: frozenset[str] = frozenset(
    {"provider", "capability", "evidence", "candidates"}
)
_MAX_POIS_FOR_SECOND_PHASE = 2
_INTERCITY_FALLBACK_WARNING = (
    "当前城际实时工具仅覆盖 12306 铁路，已按铁路查询，其他交通偏好需人工确认"
)
_ROUTE_MODES: dict[LocalTransportPreference, str] = {
    LocalTransportPreference.PUBLIC_TRANSIT: "bus",
    LocalTransportPreference.WALKING: "walk",
    LocalTransportPreference.CYCLING: "bike",
    LocalTransportPreference.DRIVING: "driving",
    LocalTransportPreference.FLEXIBLE: "driving",
}


class ResearchAgent:
    """Execute a ResearchTask with two-phase parallel gateway calls."""

    def __init__(self, gateway: ToolGateway) -> None:
        self.gateway = gateway

    async def run(
        self,
        task: ResearchTask,
        context: ToolContext | None = None,
    ) -> ResearchResult:
        """Execute the research task in two phases and aggregate evidence."""
        private = ResearchPrivateState()
        tool_context = context or ToolContext(scopes=["travel:read"], node="research")
        if task.intercity_transport not in {
            IntercityTransportPreference.TRAIN,
            IntercityTransportPreference.FLEXIBLE,
        }:
            private.warnings.append(_INTERCITY_FALLBACK_WARNING)
        requested = list(dict.fromkeys(task.required_capabilities))
        first_phase_caps = [
            capability
            for capability in requested
            if capability not in _SECOND_PHASE_CAPABILITIES
        ]
        second_phase_caps = [
            capability
            for capability in requested
            if capability in _SECOND_PHASE_CAPABILITIES
        ]

        failures: list[Capability] = []
        failed_capabilities: list[Capability] = []
        evidence_by_id: dict[str, Evidence] = {}
        candidates_by_key: dict[tuple[str, str], Candidate] = {}
        poi_candidates: list[Candidate] = []
        detail_candidates_by_key: dict[tuple[str, str], Candidate] = {}
        detail_candidates_by_request: dict[str, Candidate] = {}
        detail_evidence_by_request: dict[str, list[Evidence]] = {}
        success_count = 0

        first_calls, missing_first = self._plan_calls_for_capabilities(
            first_phase_caps,
            task,
        )
        for capability in missing_first:
            self._record_failure(
                capability,
                failures,
                failed_capabilities,
                private,
                f"能力 {capability.value} 没有已注册的只读工具",
            )

        if len(first_calls) > task.tool_budget:
            private.warnings.append(
                f"第一阶段查询共 {len(first_calls)} 次调用，已按工具预算裁剪为 "
                f"{task.tool_budget} 次"
            )
            first_calls = first_calls[: task.tool_budget]
        remaining_budget = max(0, task.tool_budget - len(first_calls))

        def consume(call: _PlannedCall, result: Any) -> None:
            nonlocal success_count
            private.executed_calls += 1
            private.tool_trace.append(
                f"{call.tool_name}:{call.capability.value}:"
                f"{'ok' if result.success else 'error'}"
            )
            if not result.success:
                error = result.error
                code = error.code if error is not None else "unknown_error"
                message = error.message if error is not None else "工具调用失败"
                self._record_failure(
                    call.capability,
                    failures,
                    failed_capabilities,
                    private,
                    f"{call.tool_name} 查询失败 [{code}]: {message}",
                )
                return

            query_text = canonical_json_params(call.params)
            try:
                normalized_evidence, normalized_candidates, result_warnings = (
                    self._normalize_result(
                        call,
                        result.data,
                        result.cache_hit,
                        query_text,
                    )
                )
            except Exception as exc:  # pragma: no cover - defensive result boundary
                self._record_failure(
                    call.capability,
                    failures,
                    failed_capabilities,
                    private,
                    f"{call.tool_name} 结果归一化失败: {exc}",
                )
                return

            success_count += 1
            private.warnings.extend(result_warnings)
            if call.capability is Capability.TRAIN:
                is_return = (
                    call.params.get("origin") in task.destinations
                    and call.params.get("destination") == task.origin
                )
                preferred = [
                    candidate
                    for candidate in normalized_candidates
                    if isinstance(candidate.data.get("departure_time"), str)
                    and (
                        candidate.data["departure_time"] >= "14:00"
                        if is_return
                        else candidate.data["departure_time"] < "12:00"
                    )
                ]
                normalized_candidates = (preferred or normalized_candidates)[:50]
                for candidate in normalized_candidates:
                    candidate.data["direction"] = "return" if is_return else "outbound"
                    if is_return:
                        candidate.external_id = f"return:{candidate.external_id}"
            elif call.capability is Capability.POI:
                keyword = call.params.get("keyword")
                for candidate in normalized_candidates:
                    if isinstance(keyword, str):
                        candidate.data["keyword"] = keyword
            if call.capability is Capability.POI_DETAIL:
                requested_id = call.params.get("poi_id")
                request_key = requested_id if isinstance(requested_id, str) else None
                if request_key is not None:
                    detail_evidence_by_request.setdefault(request_key, []).extend(
                        normalized_evidence
                    )
                for candidate in normalized_candidates:
                    detail_candidates_by_key[candidate.key] = candidate
                    if (
                        request_key is not None
                        and request_key not in detail_candidates_by_request
                    ):
                        detail_candidates_by_request[request_key] = candidate
            for item in normalized_evidence:
                evidence_by_id[item.evidence_id] = item
            for candidate in normalized_candidates:
                candidates_by_key[candidate.key] = candidate
                if (
                    call.capability is Capability.POI
                    and candidate.key not in {
                        existing.key for existing in poi_candidates
                    }
                ):
                    poi_candidates.append(candidate)

        if first_calls:
            first_results = await asyncio.gather(
                *(
                    self.gateway.execute(call.tool_name, call.params, tool_context)
                    for call in first_calls
                )
            )
        else:
            first_results = []
        for call, result in zip(first_calls, first_results, strict=True):
            consume(call, result)
        private.planned_calls = len(first_calls)

        has_poi_detail = Capability.POI_DETAIL in second_phase_caps
        other_second_phase_caps = [
            capability
            for capability in second_phase_caps
            if capability is not Capability.POI_DETAIL
        ]
        if has_poi_detail:
            detail_calls = self._plan_second_phase_calls(
                [Capability.POI_DETAIL],
                task,
                poi_candidates,
                failures,
                failed_capabilities,
                private,
            )
            if len(detail_calls) > remaining_budget:
                private.warnings.append(
                    f"POI 详情查询共 {len(detail_calls)} 次调用，已按剩余工具预算裁剪为 "
                    f"{remaining_budget} 次"
                )
                detail_calls = detail_calls[:remaining_budget]
            remaining_budget -= len(detail_calls)
            private.planned_calls += len(detail_calls)

            if detail_calls:
                detail_results = await asyncio.gather(
                    *(
                        self.gateway.execute(call.tool_name, call.params, tool_context)
                        for call in detail_calls
                    )
                )
            else:
                detail_results = []
            for call, result in zip(detail_calls, detail_results, strict=True):
                consume(call, result)

            refreshed_pois = self._refresh_poi_candidates(
                poi_candidates,
                detail_candidates_by_key,
                detail_candidates_by_request,
                detail_evidence_by_request,
            )
            poi_candidates = refreshed_pois
            for poi in refreshed_pois:
                candidates_by_key[poi.key] = poi

        second_calls = self._plan_second_phase_calls(
            other_second_phase_caps,
            task,
            poi_candidates,
            failures,
            failed_capabilities,
            private,
        )
        if len(second_calls) > remaining_budget:
            private.warnings.append(
                f"第二阶段查询共 {len(second_calls)} 次调用，已按剩余工具预算裁剪为 "
                f"{remaining_budget} 次"
            )
            second_calls = second_calls[:remaining_budget]

        if second_calls:
            second_results = await asyncio.gather(
                *(
                    self.gateway.execute(call.tool_name, call.params, tool_context)
                    for call in second_calls
                )
            )
        else:
            second_results = []
        for call, result in zip(second_calls, second_results, strict=True):
            consume(call, result)
        private.planned_calls += len(second_calls)

        if failures:
            status = ResearchStatus.FAILED if success_count == 0 else ResearchStatus.PARTIAL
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

    async def enrich_itinerary(
        self,
        itinerary: Itinerary,
        task: ResearchTask | None = None,
        evidence: Sequence[Evidence] | None = None,
        candidates: Sequence[Candidate] | None = None,
        context: ToolContext | None = None,
        *,
        request: TravelRequest | None = None,
    ) -> ItineraryEnrichmentResult:
        """Enrich final itinerary items with Amap details, links and transit legs."""

        del candidates
        enriched = itinerary.model_copy(deep=True)
        tool_context = context or ToolContext(scopes=["travel:read"], node="enrich")
        warnings: list[str] = []
        evidence_by_id = {item.evidence_id: item for item in (evidence or [])}
        destination = _enrich_destination(enriched, task, request)
        interests = _enrich_interests(task, request)
        local_transport = _enrich_local_transport(task, request)
        route_mode = _ROUTE_MODES.get(local_transport, "driving")
        all_items = [item for day in enriched.days for item in day.items]

        await self._backfill_poi_details(
            all_items,
            evidence_by_id,
            tool_context,
            warnings,
        )
        transport_anchors = await self._resolve_transport_anchors(
            enriched,
            destination,
            evidence_by_id,
            tool_context,
            warnings,
        )
        await self._resolve_hotel_coordinates(
            all_items,
            destination,
            evidence_by_id,
            tool_context,
            warnings,
        )
        await self._fill_navigation_links(
            all_items,
            evidence_by_id,
            tool_context,
            warnings,
        )
        await self._build_daily_transit_legs(
            enriched,
            transport_anchors,
            destination,
            route_mode,
            evidence_by_id,
            tool_context,
            warnings,
        )
        await self._create_personal_map(
            enriched,
            destination,
            evidence_by_id,
            tool_context,
            warnings,
        )
        await self._search_nearby_poi(
            enriched,
            interests,
            evidence_by_id,
            tool_context,
            warnings,
        )
        buffer_info = analyze_return_buffer(enriched)
        if buffer_info is not None and buffer_info.is_tight:
            _append_unique(enriched.risks, buffer_info.message)
            _append_unique(enriched.pending_confirmations, buffer_info.message)
        for warning in warnings:
            _append_unique(enriched.risks, warning)
            _append_unique(enriched.pending_confirmations, warning)
        return ItineraryEnrichmentResult(
            itinerary=enriched,
            evidence=list(evidence_by_id.values()),
            warnings=list(dict.fromkeys(warnings)),
        )

    def _registered_tool(self, capability: Capability) -> RegisteredTool | None:
        """Return the first registered tool for a capability, if any."""

        registered = self.gateway.registry.find_by_capability(capability)
        return registered[0] if registered else None

    async def _call_registered(
        self,
        registered: RegisteredTool,
        capability: Capability,
        desired: Mapping[str, Any],
        context: ToolContext,
    ) -> _EnrichCallOutcome:
        """Call one registered tool and normalize its returned evidence."""

        params = _adapt_params(registered.spec, dict(desired))
        result = await self.gateway.execute(registered.spec.name, params, context)
        if not result.success:
            error = result.error
            code = error.code if error is not None else "unknown_error"
            message = error.message if error is not None else "工具调用失败"
            return _EnrichCallOutcome(
                evidence=[],
                data=None,
                warnings=[],
                error=f"{registered.spec.name} [{code}]: {message}",
            )
        call = _PlannedCall(
            capability=capability,
            tool_name=registered.spec.name,
            params=params,
        )
        query_text = canonical_json_params(params)
        try:
            evidence_items, _candidates, result_warnings = self._normalize_result(
                call,
                result.data,
                result.cache_hit,
                query_text,
            )
        except Exception as exc:  # pragma: no cover - defensive result boundary
            return _EnrichCallOutcome(
                evidence=[],
                data=result.data,
                warnings=[],
                error=f"{registered.spec.name} 结果归一化失败: {exc}",
            )
        return _EnrichCallOutcome(
            evidence=evidence_items,
            data=result.data,
            warnings=result_warnings,
            error=None,
        )

    def _absorb_outcome(
        self,
        outcome: _EnrichCallOutcome,
        evidence_by_id: dict[str, Evidence],
        warnings: list[str],
    ) -> None:
        """Merge newly returned evidence and warnings into the enrich context."""

        for item in outcome.evidence:
            evidence_by_id[item.evidence_id] = item
        for warning in outcome.warnings:
            _add_warning(warnings, warning)

    async def _backfill_poi_details(
        self,
        items: Sequence[ItineraryItem],
        evidence_by_id: dict[str, Evidence],
        context: ToolContext,
        warnings: list[str],
    ) -> None:
        """Fetch Amap POI detail for real itinerary items and backfill fields."""

        detail_tool = self._registered_tool(Capability.POI_DETAIL)
        missing_warned = False
        for item in items:
            if not _is_amap_poi_item(item) or item.external_id is None:
                continue
            external_id = item.external_id
            reusable = _find_detail_evidence(evidence_by_id.values(), external_id)
            if reusable:
                for evidence_item in reusable:
                    _apply_detail_evidence(item, evidence_item)
                    _append_evidence_id(item, evidence_item.evidence_id)
                continue
            if _item_coordinates(item) is not None and item.location:
                continue
            if detail_tool is None:
                if not missing_warned:
                    _add_warning(
                        warnings,
                        "未注册 get-poi-detail 工具，跳过高德 POI 详情回填。",
                    )
                    missing_warned = True
                continue
            outcome = await self._call_registered(
                detail_tool,
                Capability.POI_DETAIL,
                {"poi_id": external_id},
                context,
            )
            self._absorb_outcome(outcome, evidence_by_id, warnings)
            if outcome.error is not None:
                _add_warning(
                    warnings,
                    f"高德 POI 详情获取失败（{item.title}）：{outcome.error}",
                )
                continue
            if not outcome.evidence:
                _add_warning(
                    warnings,
                    f"高德 POI 详情未返回证据（{item.title}）。",
                )
                continue
            for evidence_item in outcome.evidence:
                _apply_detail_evidence(item, evidence_item)
                _append_evidence_id(item, evidence_item.evidence_id)

    async def _resolve_transport_anchors(
        self,
        itinerary: Itinerary,
        destination: str | None,
        evidence_by_id: dict[str, Evidence],
        context: ToolContext,
        warnings: list[str],
    ) -> dict[str, _EnrichStop]:
        """Resolve station coordinates for outbound and return transport items."""

        anchors: dict[str, _EnrichStop] = {}
        geocode_tool = self._registered_tool(Capability.GEOCODE)
        missing_warned = False
        for day in sorted(itinerary.days, key=lambda value: (value.day, value.date)):
            ordered = sorted(
                day.items,
                key=lambda item: normalize_datetime(item.start_at),
            )
            for item in ordered:
                if item.kind is not ItineraryItemType.TRANSPORT:
                    continue
                from_station, to_station = _extract_station_names(item)
                is_return = _is_return_transport_item(item)
                target = from_station if is_return else to_station
                coords = _item_coordinates(item)
                station_name = target or from_station or to_station
                city = item.city or destination
                if coords is None:
                    if not target:
                        _add_warning(
                            warnings,
                            f"未能解析交通站点名称，跳过站点坐标查询：{item.title}",
                        )
                        continue
                    reusable = _find_geocode_evidence(
                        evidence_by_id.values(),
                        target,
                        city,
                    )
                    if reusable is not None:
                        coords = _evidence_coordinates(reusable.data)
                        if coords is not None:
                            _apply_coordinates(item, coords)
                            _append_evidence_id(item, reusable.evidence_id)
                    else:
                        if geocode_tool is None:
                            if not missing_warned:
                                _add_warning(
                                    warnings,
                                    "未注册 geocode-address 工具，跳过站点/酒店坐标解析。",
                                )
                                missing_warned = True
                            continue
                        outcome = await self._call_registered(
                            geocode_tool,
                            Capability.GEOCODE,
                            _geocode_params(target, city),
                            context,
                        )
                        self._absorb_outcome(outcome, evidence_by_id, warnings)
                        if outcome.error is not None:
                            _add_warning(
                                warnings,
                                f"交通站点坐标解析失败（{item.title} / {target}）："
                                f"{outcome.error}",
                            )
                            continue
                        coords = _first_evidence_coordinates(outcome.evidence)
                        if coords is None:
                            _add_warning(
                                warnings,
                                f"交通站点坐标解析失败（{item.title} / {target}）："
                                "未返回坐标",
                            )
                            continue
                        _apply_coordinates(item, coords)
                        for evidence_item in outcome.evidence:
                            _append_evidence_id(item, evidence_item.evidence_id)
                    if coords is None:
                        continue
                    if not item.location:
                        item.location = station_name
                if coords is None:
                    continue
                anchors[item.item_id] = _EnrichStop(
                    item_id=item.item_id,
                    name=station_name or item.title,
                    city=city,
                    lng=coords[0],
                    lat=coords[1],
                )
        return anchors

    async def _resolve_hotel_coordinates(
        self,
        items: Sequence[ItineraryItem],
        destination: str | None,
        evidence_by_id: dict[str, Evidence],
        context: ToolContext,
        warnings: list[str],
    ) -> None:
        """Geocode hotel items that still lack coordinates."""

        geocode_tool = self._registered_tool(Capability.GEOCODE)
        missing_warned = False
        for item in items:
            if item.kind is not ItineraryItemType.HOTEL:
                continue
            if _item_coordinates(item) is not None:
                continue
            address = (item.location or item.title).strip()
            if not address:
                _add_warning(warnings, f"酒店缺少可用于坐标解析的地址：{item.title}")
                continue
            city = item.city or destination
            reusable = _find_geocode_evidence(evidence_by_id.values(), address, city)
            if reusable is not None:
                coords = _evidence_coordinates(reusable.data)
                if coords is not None:
                    _apply_coordinates(item, coords)
                    _append_evidence_id(item, reusable.evidence_id)
                    continue
            if geocode_tool is None:
                if not missing_warned:
                    _add_warning(
                        warnings,
                        "未注册 geocode-address 工具，跳过站点/酒店坐标解析。",
                    )
                    missing_warned = True
                continue
            outcome = await self._call_registered(
                geocode_tool,
                Capability.GEOCODE,
                _geocode_params(address, city),
                context,
            )
            self._absorb_outcome(outcome, evidence_by_id, warnings)
            if outcome.error is not None:
                _add_warning(
                    warnings,
                    f"酒店坐标解析失败（{item.title}）：{outcome.error}",
                )
                continue
            coords = _first_evidence_coordinates(outcome.evidence)
            if coords is None:
                _add_warning(
                    warnings,
                    f"酒店坐标解析失败（{item.title}）：未返回坐标",
                )
                continue
            _apply_coordinates(item, coords)
            for evidence_item in outcome.evidence:
                _append_evidence_id(item, evidence_item.evidence_id)
            if not item.location:
                item.location = address

    async def _fill_navigation_links(
        self,
        items: Sequence[ItineraryItem],
        evidence_by_id: dict[str, Evidence],
        context: ToolContext,
        warnings: list[str],
    ) -> None:
        """Generate Amap navigation deep links for every located item."""

        nav_tool = self._registered_tool(Capability.NAV_LINK)
        missing_warned = False
        for item in items:
            coords = _item_coordinates(item)
            if coords is None:
                continue
            if item.map_url and item.map_url.strip().casefold().startswith("amapuri://"):
                continue
            if nav_tool is None:
                if not missing_warned:
                    _add_warning(
                        warnings,
                        "未注册 create-nav-link 工具，跳过高德导航链接生成。",
                    )
                    missing_warned = True
                continue
            outcome = await self._call_registered(
                nav_tool,
                Capability.NAV_LINK,
                {"lon": coords[0], "lat": coords[1]},
                context,
            )
            self._absorb_outcome(outcome, evidence_by_id, warnings)
            if outcome.error is not None:
                _add_warning(
                    warnings,
                    f"高德导航链接生成失败（{item.title}）：{outcome.error}",
                )
                continue
            uri = _first_action_uri(outcome.evidence, outcome.data)
            if uri is None:
                _add_warning(
                    warnings,
                    f"高德导航链接生成失败（{item.title}）：未返回有效导航链接",
                )
                continue
            item.map_url = uri
            for evidence_item in outcome.evidence:
                _append_evidence_id(item, evidence_item.evidence_id)

    async def _build_daily_transit_legs(
        self,
        itinerary: Itinerary,
        transport_anchors: Mapping[str, _EnrichStop],
        destination: str | None,
        route_mode: str,
        evidence_by_id: dict[str, Evidence],
        context: ToolContext,
        warnings: list[str],
    ) -> None:
        """Build per-day route and taxi legs between actual itinerary stops."""

        route_tool = self._registered_tool(Capability.ROUTE)
        taxi_tool = self._registered_tool(Capability.TAXI_LINK)
        days = sorted(itinerary.days, key=lambda day: (day.day, day.date))
        if not days:
            return
        outbound_item = _find_outbound_transport(days[0].items)
        outbound_anchor = (
            transport_anchors.get(outbound_item.item_id)
            if outbound_item is not None
            else None
        )
        return_item = _find_return_transport_for_days(days)
        return_anchor = (
            transport_anchors.get(return_item.item_id)
            if return_item is not None
            else None
        )
        route_missing_warned = False
        taxi_missing_warned = False
        for day_index, day in enumerate(days):
            is_first = day_index == 0
            is_last = day_index == len(days) - 1
            ordered_items = sorted(
                day.items,
                key=lambda item: normalize_datetime(item.start_at),
            )
            hotel_anchor = _find_hotel_anchor(days, day_index, destination)
            stops: list[_EnrichStop] = []
            if is_first and outbound_anchor is not None:
                stops.append(outbound_anchor)
            if not is_first and hotel_anchor is not None:
                stops.append(hotel_anchor)
            for item in ordered_items:
                if item.kind is ItineraryItemType.TRANSPORT:
                    continue
                if (
                    not is_first
                    and hotel_anchor is not None
                    and item.item_id == hotel_anchor.item_id
                ):
                    continue
                stop = _stop_from_item(item, destination)
                if stop is not None:
                    _append_stop(stops, stop)
            if is_last:
                if return_anchor is not None:
                    _append_stop(stops, return_anchor)
            elif hotel_anchor is not None:
                _append_stop(stops, hotel_anchor)

            legs: list[TravelLeg] = []
            for origin, target in zip(stops, stops[1:], strict=False):
                if (
                    origin.item_id == target.item_id
                    and origin.lng == target.lng
                    and origin.lat == target.lat
                ):
                    continue
                if route_tool is None:
                    if not route_missing_warned:
                        _add_warning(
                            warnings,
                            "未注册 search-route 工具，跳过每日交通衔接路线查询。",
                        )
                        route_missing_warned = True
                    continue
                params: dict[str, Any] = {
                    "origin": {
                        "name": origin.name,
                        "lng": origin.lng,
                        "lat": origin.lat,
                    },
                    "destination": {
                        "name": target.name,
                        "lng": target.lng,
                        "lat": target.lat,
                    },
                    "mode": route_mode,
                }
                origin_city = origin.city or destination
                destination_city = target.city or destination
                if origin_city:
                    params["origin_city"] = origin_city
                if destination_city:
                    params["destination_city"] = destination_city
                outcome = await self._call_registered(
                    route_tool,
                    Capability.ROUTE,
                    params,
                    context,
                )
                self._absorb_outcome(outcome, evidence_by_id, warnings)
                if outcome.error is not None:
                    _add_warning(
                        warnings,
                        f"路线查询失败（{origin.name} → {target.name}）：{outcome.error}",
                    )
                    continue
                if not outcome.evidence:
                    _add_warning(
                        warnings,
                        f"路线查询未返回证据（{origin.name} → {target.name}）",
                    )
                    continue
                distance = _extract_route_distance_meters(
                    [item.data for item in outcome.evidence]
                )
                duration = _extract_route_duration_minutes(
                    [item.data for item in outcome.evidence]
                )
                leg = TravelLeg(
                    from_item_id=origin.item_id,
                    to_item_id=target.item_id,
                    from_name=origin.name,
                    to_name=target.name,
                    mode=route_mode,
                    distance_meters=distance,
                    duration_minutes=duration,
                    evidence_ids=[item.evidence_id for item in outcome.evidence],
                    status=_route_leg_status(outcome.evidence),
                )
                if taxi_tool is not None:
                    taxi_outcome = await self._call_registered(
                        taxi_tool,
                        Capability.TAXI_LINK,
                        {
                            "slon": origin.lng,
                            "slat": origin.lat,
                            "sname": origin.name,
                            "dlon": target.lng,
                            "dlat": target.lat,
                            "dname": target.name,
                        },
                        context,
                    )
                    self._absorb_outcome(taxi_outcome, evidence_by_id, warnings)
                    taxi_uri = _first_action_uri(
                        taxi_outcome.evidence,
                        taxi_outcome.data,
                    )
                    if taxi_outcome.error is not None:
                        _add_warning(
                            warnings,
                            f"打车唤端链接生成失败（{origin.name} → {target.name}）："
                            f"{taxi_outcome.error}",
                        )
                    elif taxi_uri is None:
                        _add_warning(
                            warnings,
                            f"打车唤端链接生成失败（{origin.name} → {target.name}）："
                            "未返回链接",
                        )
                    else:
                        leg.taxi_url = taxi_uri
                        for evidence_item in taxi_outcome.evidence:
                            if evidence_item.evidence_id not in leg.evidence_ids:
                                leg.evidence_ids.append(evidence_item.evidence_id)
                elif not taxi_missing_warned:
                    _add_warning(
                        warnings,
                        "未注册 create-taxi-link 工具，跳过打车唤端链接生成。",
                    )
                    taxi_missing_warned = True
                legs.append(leg)
            day.transit_legs = legs

    async def _create_personal_map(
        self,
        itinerary: Itinerary,
        destination: str | None,
        evidence_by_id: dict[str, Evidence],
        context: ToolContext,
        warnings: list[str],
    ) -> None:
        """Create a personal Amap map from the final itinerary POI points."""

        line_list: list[dict[str, Any]] = []
        for day in sorted(itinerary.days, key=lambda value: (value.day, value.date)):
            points: list[dict[str, Any]] = []
            for item in day.items:
                if not _is_amap_poi_item(item):
                    continue
                coords = _item_coordinates(item)
                if coords is None or item.external_id is None:
                    continue
                points.append(
                    {
                        "name": item.title,
                        "lon": coords[0],
                        "lat": coords[1],
                        "poiId": item.external_id,
                    }
                )
            if points:
                line_list.append(
                    {
                        "title": day.title or f"第 {day.day} 天",
                        "pointInfoList": points,
                    }
                )
        if not line_list:
            _add_warning(warnings, "行程缺少可用的高德 POI 点位，跳过专属地图生成。")
            return
        tool = self._registered_tool(Capability.PERSONAL_MAP)
        if tool is None:
            _add_warning(warnings, "未注册 create-personal-map 工具，跳过高德专属地图生成。")
            return
        org_name = itinerary.title.strip()
        if not org_name:
            destinations = "、".join(
                dest.strip() for dest in itinerary.destinations if dest.strip()
            )
            org_name = f"{destinations or destination or '行程'}行程"
        outcome = await self._call_registered(
            tool,
            Capability.PERSONAL_MAP,
            {"org_name": org_name, "line_list": line_list},
            context,
        )
        self._absorb_outcome(outcome, evidence_by_id, warnings)
        if outcome.error is not None:
            _add_warning(warnings, f"高德专属地图生成失败：{outcome.error}")
            return
        uri = _first_action_uri(outcome.evidence, outcome.data)
        if uri is None:
            _add_warning(warnings, "高德专属地图生成失败：未返回有效链接。")
            return
        itinerary.personal_map_url = uri

    async def _search_nearby_poi(
        self,
        itinerary: Itinerary,
        interests: Sequence[str],
        evidence_by_id: dict[str, Evidence],
        context: ToolContext,
        warnings: list[str],
    ) -> None:
        """Search nearby Amap POIs around the final hotel or first POI."""

        days = sorted(itinerary.days, key=lambda value: (value.day, value.date))
        chosen: ItineraryItem | None = None
        for day in days:
            for item in sorted(
                day.items,
                key=lambda value: normalize_datetime(value.start_at),
            ):
                if (
                    item.kind is ItineraryItemType.HOTEL
                    and _item_coordinates(item) is not None
                ):
                    chosen = item
                    break
            if chosen is not None:
                break
        if chosen is None:
            for day in days:
                for item in sorted(
                    day.items,
                    key=lambda value: normalize_datetime(value.start_at),
                ):
                    if (
                        item.kind in {ItineraryItemType.ATTRACTION, ItineraryItemType.MEAL}
                        and _item_coordinates(item) is not None
                    ):
                        chosen = item
                        break
                if chosen is not None:
                    break
        if chosen is None:
            _add_warning(warnings, "行程缺少可用坐标，跳过周边搜索。")
            return
        tool = self._registered_tool(Capability.NEARBY)
        if tool is None:
            _add_warning(warnings, "未注册 search-nearby 工具，跳过周边搜索。")
            return
        coords = _item_coordinates(chosen)
        if coords is None:
            return
        keyword = next(
            (interest.strip() for interest in interests if interest.strip()),
            "美食",
        )
        outcome = await self._call_registered(
            tool,
            Capability.NEARBY,
            {
                "keyword": keyword,
                "location": f"{coords[0]},{coords[1]}",
                "radius": 2000,
            },
            context,
        )
        self._absorb_outcome(outcome, evidence_by_id, warnings)
        if outcome.error is not None:
            _add_warning(warnings, f"周边搜索失败：{outcome.error}")

    def _record_failure(
        self,
        capability: Capability,
        failures: list[Capability],
        failed_capabilities: list[Capability],
        private: ResearchPrivateState,
        warning: str,
    ) -> None:
        failures.append(capability)
        if capability not in failed_capabilities:
            failed_capabilities.append(capability)
        if warning not in private.warnings:
            private.warnings.append(warning)

    def _plan_calls_for_capabilities(
        self,
        capabilities: Sequence[Capability],
        task: ResearchTask,
    ) -> tuple[list[_PlannedCall], list[Capability]]:
        calls: list[_PlannedCall] = []
        missing: list[Capability] = []
        for capability in capabilities:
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

    def _refresh_poi_candidates(
        self,
        poi_candidates: Sequence[Candidate],
        detail_candidates_by_key: Mapping[tuple[str, str], Candidate],
        detail_candidates_by_request: Mapping[str, Candidate],
        detail_evidence_by_request: Mapping[str, Sequence[Evidence]],
    ) -> list[Candidate]:
        """Replace or enrich selected POIs with data returned by POI detail calls."""

        refreshed: list[Candidate] = []
        for poi in poi_candidates:
            detail = detail_candidates_by_key.get(poi.key)
            if detail is None:
                detail = detail_candidates_by_request.get(poi.external_id)
            if detail is not None:
                refreshed.append(_merge_detail_candidate(poi, detail))
                continue
            evidence_items = detail_evidence_by_request.get(poi.external_id, ())
            enriched = _backfill_candidate_from_detail_evidence(poi, evidence_items)
            refreshed.append(enriched if enriched is not None else poi)
        return refreshed

    def _plan_second_phase_calls(
        self,
        capabilities: Sequence[Capability],
        task: ResearchTask,
        poi_candidates: Sequence[Candidate],
        failures: list[Capability],
        failed_capabilities: list[Capability],
        private: ResearchPrivateState,
    ) -> list[_PlannedCall]:
        if not capabilities:
            return []
        selected_pois = list(poi_candidates[:_MAX_POIS_FOR_SECOND_PHASE])
        located: list[tuple[Candidate, tuple[float, float]]] = []
        for poi in selected_pois:
            coordinates = _candidate_coordinates(poi)
            if coordinates is not None:
                located.append((poi, coordinates))
        missing_names = ", ".join(poi.name for poi in selected_pois) or "无"
        calls: list[_PlannedCall] = []
        for capability in capabilities:
            registered = self.gateway.registry.find_by_capability(capability)
            if not registered:
                self._record_failure(
                    capability,
                    failures,
                    failed_capabilities,
                    private,
                    f"能力 {capability.value} 没有已注册的只读工具",
                )
                continue
            tool = registered[0]
            if capability is Capability.TICKET:
                if not selected_pois:
                    self._record_failure(
                        capability,
                        failures,
                        failed_capabilities,
                        private,
                        "没有 POI 候选，跳过 TICKET 查询",
                    )
                    continue
                for poi in selected_pois:
                    params = {
                        "poi_id": poi.external_id,
                        "date": task.date_range.start_date.isoformat(),
                        "quantity": task.travelers,
                    }
                    calls.append(
                        _PlannedCall(
                            capability=capability,
                            tool_name=tool.spec.name,
                            params=_adapt_params(tool.spec, params),
                        )
                    )
                continue
            if capability is Capability.POI_DETAIL:
                if not selected_pois:
                    self._record_failure(
                        capability,
                        failures,
                        failed_capabilities,
                        private,
                        "没有 POI 候选，跳过 POI_DETAIL 查询",
                    )
                    continue
                for poi in selected_pois:
                    params = {"poi_id": poi.external_id}
                    calls.append(
                        _PlannedCall(
                            capability=capability,
                            tool_name=tool.spec.name,
                            params=_adapt_params(tool.spec, params),
                        )
                    )
                continue
            if capability is Capability.NEARBY:
                if not located:
                    self._record_failure(
                        capability,
                        failures,
                        failed_capabilities,
                        private,
                        f"POI 缺少坐标，跳过 NEARBY 查询: {missing_names}",
                    )
                    continue
                _, coordinates = located[0]
                keyword = next(
                    (
                        interest.strip()
                        for interest in task.interests
                        if isinstance(interest, str) and interest.strip()
                    ),
                    "景点",
                )
                params = {
                    "keyword": keyword,
                    "location": f"{coordinates[0]},{coordinates[1]}",
                    "radius": 2000,
                }
                calls.append(
                    _PlannedCall(
                        capability=capability,
                        tool_name=tool.spec.name,
                        params=_adapt_params(tool.spec, params),
                    )
                )
                continue
            if capability is Capability.DISTANCE:
                if len(located) < 2:
                    self._record_failure(
                        capability,
                        failures,
                        failed_capabilities,
                        private,
                        f"POI 缺少坐标，跳过 DISTANCE 查询: {missing_names}",
                    )
                    continue
                origin, origin_coord = located[0]
                destination, destination_coord = located[1]
                params = {
                    "origin": {
                        "name": origin.name,
                        "lng": origin_coord[0],
                        "lat": origin_coord[1],
                    },
                    "destination": {
                        "name": destination.name,
                        "lng": destination_coord[0],
                        "lat": destination_coord[1],
                    },
                    "mode": "straight",
                }
                calls.append(
                    _PlannedCall(
                        capability=capability,
                        tool_name=tool.spec.name,
                        params=_adapt_params(tool.spec, params),
                    )
                )
                continue
            if capability is Capability.NAV_LINK:
                if not located:
                    self._record_failure(
                        capability,
                        failures,
                        failed_capabilities,
                        private,
                        f"POI 缺少坐标，跳过 NAV_LINK 查询: {missing_names}",
                    )
                    continue
                for _, coordinates in located:
                    params = {"lon": coordinates[0], "lat": coordinates[1]}
                    calls.append(
                        _PlannedCall(
                            capability=capability,
                            tool_name=tool.spec.name,
                            params=_adapt_params(tool.spec, params),
                        )
                    )
                continue
            if capability is Capability.TAXI_LINK:
                if len(located) < 2:
                    self._record_failure(
                        capability,
                        failures,
                        failed_capabilities,
                        private,
                        f"POI 缺少坐标，跳过 TAXI_LINK 查询: {missing_names}",
                    )
                    continue
                for (origin, origin_coord), (destination, destination_coord) in zip(
                    located,
                    located[1:],
                    strict=False,
                ):
                    params = {
                        "slon": origin_coord[0],
                        "slat": origin_coord[1],
                        "sname": origin.name,
                        "dlon": destination_coord[0],
                        "dlat": destination_coord[1],
                        "dname": destination.name,
                    }
                    calls.append(
                        _PlannedCall(
                            capability=capability,
                            tool_name=tool.spec.name,
                            params=_adapt_params(tool.spec, params),
                        )
                    )
                continue
            if capability is Capability.PERSONAL_MAP:
                if not located:
                    self._record_failure(
                        capability,
                        failures,
                        failed_capabilities,
                        private,
                        f"POI 缺少坐标，跳过 PERSONAL_MAP 查询: {missing_names}",
                    )
                    continue
                destination_city = task.destinations[0] if task.destinations else "目的地"
                point_info_list = [
                    {
                        "name": poi.name,
                        "lon": coordinates[0],
                        "lat": coordinates[1],
                        "poiId": poi.external_id,
                    }
                    for poi, coordinates in located
                ]
                params = {
                    "org_name": f"{destination_city}行程点位",
                    "line_list": [
                        {
                            "title": "推荐点位",
                            "pointInfoList": point_info_list,
                        }
                    ],
                }
                calls.append(
                    _PlannedCall(
                        capability=capability,
                        tool_name=tool.spec.name,
                        params=_adapt_params(tool.spec, params),
                    )
                )
                continue
            if capability is Capability.ROUTE:
                if len(located) < 2:
                    self._record_failure(
                        capability,
                        failures,
                        failed_capabilities,
                        private,
                        f"POI 缺少坐标，跳过 ROUTE 查询: {missing_names}",
                    )
                    continue
                for (origin, origin_coord), (destination, destination_coord) in zip(
                    located,
                    located[1:],
                    strict=False,
                ):
                    params = {
                        "origin": {
                            "name": origin.name,
                            "lng": origin_coord[0],
                            "lat": origin_coord[1],
                        },
                        "destination": {
                            "name": destination.name,
                            "lng": destination_coord[0],
                            "lat": destination_coord[1],
                        },
                        "origin_city": origin.city or task.destinations[0],
                        "destination_city": destination.city or task.destinations[0],
                        "mode": _ROUTE_MODES.get(
                            task.local_transport,
                            "driving",
                        ),
                    }
                    calls.append(
                        _PlannedCall(
                            capability=capability,
                            tool_name=tool.spec.name,
                            params=_adapt_params(tool.spec, params),
                        )
                    )
                continue
        return calls

    def _desired_params(self, capability: Capability, task: ResearchTask) -> list[dict[str, Any]]:
        destinations = list(task.destinations)
        start = task.date_range.start_date.isoformat()
        end = task.date_range.end_date.isoformat()
        days = max(1, min(7, (task.date_range.end_date - task.date_range.start_date).days + 1))
        travelers = task.travelers
        if capability is Capability.TRAIN:
            calls = [
                {
                    "origin": task.origin,
                    "destination": destinations[0],
                    "date": start,
                }
            ]
            if end != start:
                calls.append(
                    {
                        "origin": destinations[0],
                        "destination": task.origin,
                        "date": end,
                    }
                )
            return calls
        if capability is Capability.POI:
            keywords = list(dict.fromkeys(task.interests)) or ["景点"]
            return [
                {"city": city, "keyword": keyword}
                for city in destinations
                for keyword in keywords
            ]
        if capability is Capability.WEATHER:
            return [
                {"city": city, "start_date": start, "days": days}
                for city in destinations
            ]
        if capability is Capability.GEOCODE:
            return [{"address": city, "city": city} for city in destinations]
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
    ) -> tuple[list[Evidence], list[Candidate], list[str]]:
        envelope = _parse_mcp_envelope(data)
        if envelope is not None:
            return self._consume_mcp_envelope(envelope, cache_hit)
        legacy = self._normalize_legacy_result(call, data, cache_hit, query_text)
        return legacy[0], legacy[1], []

    def _consume_mcp_envelope(
        self,
        envelope: NormalizedMCPResult,
        cache_hit: bool,
    ) -> tuple[list[Evidence], list[Candidate], list[str]]:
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

    def _normalize_legacy_result(
        self,
        call: _PlannedCall,
        data: Any,
        cache_hit: bool,
        query_text: str,
    ) -> tuple[list[Evidence], list[Candidate]]:
        items = _extract_items(data, call.capability)
        top_level_amap_uri = _extract_amap_uri(data)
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
                data=item,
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
                data=dict(item),
                fetched_at=now,
            )
            candidate_items.append(candidate)
        return evidence_items, candidate_items


def _add_warning(warnings: list[str], message: str) -> None:
    """Append a warning once while preserving deterministic order."""

    cleaned = message.strip()
    if cleaned and cleaned not in warnings:
        warnings.append(cleaned)


def _append_unique(values: list[str], value: str) -> None:
    """Append a non-empty string to a list if it is not already present."""

    cleaned = value.strip()
    if cleaned and cleaned not in values:
        values.append(cleaned)


def _enrich_destination(
    itinerary: Itinerary,
    task: ResearchTask | None,
    request: TravelRequest | None,
) -> str | None:
    """Resolve the destination city used as a route/geocode fallback."""

    if task is not None and task.destinations:
        return task.destinations[0]
    if request is not None and request.constraints.destinations:
        return request.constraints.destinations[0]
    if itinerary.destinations:
        return itinerary.destinations[0]
    for day in itinerary.days:
        for item in day.items:
            if item.city and item.city.strip():
                return item.city.strip()
    return None


def _enrich_interests(
    task: ResearchTask | None,
    request: TravelRequest | None,
) -> list[str]:
    """Return user interests for nearby search keyword selection."""

    if task is not None and task.interests:
        return list(task.interests)
    if request is not None and request.constraints.interests:
        return list(request.constraints.interests)
    return []


def _enrich_local_transport(
    task: ResearchTask | None,
    request: TravelRequest | None,
) -> LocalTransportPreference:
    """Return the local transport preference for route mode mapping."""

    if task is not None:
        return task.local_transport
    if request is not None and request.constraints.local_transport is not None:
        return request.constraints.local_transport
    return LocalTransportPreference.FLEXIBLE


def _is_amap_poi_item(item: ItineraryItem) -> bool:
    """Return whether an itinerary item represents a real Amap POI."""

    if item.kind is ItineraryItemType.TRANSPORT:
        return False
    if item.provider is None or not item.provider.strip():
        return False
    if item.provider.strip().casefold() not in {"amap", "gaode"}:
        return False
    return bool(item.external_id and item.external_id.strip())


def _is_return_transport_item(item: ItineraryItem) -> bool:
    """Return whether a transport item is an explicit return journey."""

    if item.kind is not ItineraryItemType.TRANSPORT:
        return False
    if "return" in item.item_id.casefold():
        return True
    return any(marker in item.title for marker in ("返程", "回程"))


def _item_coordinates(item: ItineraryItem) -> tuple[float, float] | None:
    """Return item coordinates as (longitude, latitude) when present."""

    if item.longitude is None or item.latitude is None:
        return None
    if not _valid_coordinates(item.longitude, item.latitude):
        return None
    return (item.longitude, item.latitude)


def _apply_coordinates(item: ItineraryItem, coords: tuple[float, float]) -> None:
    """Write validated (longitude, latitude) coordinates to an item."""

    lng, lat = coords
    if _valid_coordinates(lng, lat):
        item.longitude = lng
        item.latitude = lat


def _evidence_coordinates(data: Mapping[str, Any]) -> tuple[float, float] | None:
    """Extract validated coordinates from evidence payload data."""

    return _coordinates_from_mapping(data)


def _first_evidence_coordinates(
    evidence_items: Sequence[Evidence],
) -> tuple[float, float] | None:
    """Return the first coordinates found in normalized evidence payloads."""

    for item in evidence_items:
        coords = _coordinates_from_mapping(item.data)
        if coords is not None:
            return coords
    return None


def _append_evidence_id(item: ItineraryItem, evidence_id: str) -> None:
    """Attach an evidence id to an itinerary item without duplicates."""

    if evidence_id and evidence_id not in item.evidence_ids:
        item.evidence_ids.append(evidence_id)


def _detail_identity_matches(evidence: Evidence, external_id: str) -> bool:
    """Return whether a POI detail evidence record belongs to an id."""

    data = evidence.data
    for key in ("external_id", "id", "poi_id", "poiId"):
        value = data.get(key)
        if isinstance(value, (str, int)) and not isinstance(value, bool):
            if str(value).strip() == external_id:
                return True
    query = evidence.query.strip()
    if query == external_id:
        return True
    return "poi_id" in query and external_id in query


def _find_detail_evidence(
    evidence_items: Iterable[Evidence],
    external_id: str,
) -> list[Evidence]:
    """Find reusable POI detail evidence for an item external id."""

    matches: list[Evidence] = []
    for evidence in evidence_items:
        if evidence.capability is not Capability.POI_DETAIL:
            continue
        if evidence.status in {
            EvidenceStatus.UNAVAILABLE,
            EvidenceStatus.CONFLICTING,
        }:
            continue
        if _detail_identity_matches(evidence, external_id):
            matches.append(evidence)
    return matches


def _first_string(data: Mapping[str, Any], keys: Sequence[str]) -> str | None:
    """Return the first non-empty string field among keys."""

    for key in keys:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _looks_like_address(value: str) -> bool:
    """Heuristically detect a structured street address."""

    markers = (
        "省",
        "市",
        "区",
        "县",
        "路",
        "街",
        "巷",
        "弄",
        "大道",
        "广场",
        "大厦",
        "号",
    )
    return any(marker in value for marker in markers)


def _merge_item_location(
    existing: str | None,
    detail_location: str,
    information_status: InformationStatus,
) -> str:
    """Keep existing descriptions unless detail provides a fuller address."""

    if existing is None or not existing.strip():
        return detail_location
    current = existing.strip()
    if current == detail_location:
        return current
    if information_status is InformationStatus.USER_PROVIDED:
        return current
    if any(marker in current for marker in ("→", "->", "—>", "往返")):
        return current
    if _looks_like_address(current) and len(current) >= len(detail_location):
        return current
    if len(detail_location) >= len(current) or _looks_like_address(detail_location):
        return detail_location
    return current


def _apply_detail_evidence(item: ItineraryItem, evidence: Evidence) -> None:
    """Backfill coordinates and location on an item from detail evidence."""

    coords = _coordinates_from_mapping(evidence.data)
    if coords is not None:
        _apply_coordinates(item, coords)
    detail_location = _first_string(
        evidence.data,
        ("address", "formatted_address", "name"),
    )
    if detail_location:
        item.location = _merge_item_location(
            item.location,
            detail_location,
            item.information_status,
        )


def _find_geocode_evidence(
    evidence_items: Iterable[Evidence],
    address: str,
    city: str | None,
) -> Evidence | None:
    """Find reusable geocode evidence matching an address and city."""

    target = address.strip()
    if not target:
        return None
    city_text = city.strip() if city else ""
    for evidence in evidence_items:
        if evidence.capability is not Capability.GEOCODE:
            continue
        if evidence.status in {
            EvidenceStatus.UNAVAILABLE,
            EvidenceStatus.CONFLICTING,
        }:
            continue
        if _coordinates_from_mapping(evidence.data) is None:
            continue
        names = [
            _first_string(evidence.data, ("name",)),
            _first_string(evidence.data, ("address",)),
            _first_string(evidence.data, ("formatted_address",)),
        ]
        if not any(name is not None and name == target for name in names):
            continue
        data_city = evidence.data.get("city")
        if (
            city_text
            and isinstance(data_city, str)
            and data_city.strip()
            and data_city.strip() != city_text
        ):
            continue
        return evidence
    return None


def _geocode_params(address: str, city: str | None) -> dict[str, Any]:
    """Build geocode parameters without sending an empty optional city."""

    params: dict[str, Any] = {"address": address}
    if city and city.strip():
        params["city"] = city.strip()
    return params


_STATION_TIME_RE = re.compile(
    r"([\u4e00-\u9fa5A-Za-z]{2,15})\s*\d{1,2}[:：]\d{2}\s*"
    r"(?:→|->|—>|至|到)\s*([\u4e00-\u9fa5A-Za-z]{2,15})\s*\d{1,2}[:：]\d{2}"
)
_STATION_ARROW_RE = re.compile(
    r"([\u4e00-\u9fa5A-Za-z]{2,15})\s*(?:→|->|—>|至|到)\s*"
    r"([\u4e00-\u9fa5A-Za-z]{2,15})"
)


def _extract_station_names(
    item: ItineraryItem,
) -> tuple[str | None, str | None]:
    """Extract (from_station, to_station) from transport item text."""

    texts = [item.location or "", item.title]
    for text in texts:
        if not text.strip():
            continue
        match = _STATION_TIME_RE.search(text) or _STATION_ARROW_RE.search(text)
        if match is None:
            continue
        origin = match.group(1).strip()
        destination = match.group(2).strip()
        if origin and destination:
            return origin, destination
    location = (item.location or "").strip()
    if (
        location
        and len(location) <= 20
        and not any(marker in location for marker in ("，", ",", "。", ";", "；", "|"))
    ):
        return location, location
    return None, None


def _find_outbound_transport(
    items: Sequence[ItineraryItem],
) -> ItineraryItem | None:
    """Return the first non-return transport item on the first itinerary day."""

    ordered = sorted(items, key=lambda item: normalize_datetime(item.start_at))
    for item in ordered:
        if (
            item.kind is ItineraryItemType.TRANSPORT
            and not _is_return_transport_item(item)
        ):
            return item
    return None


def _find_return_transport_for_days(
    days: Sequence[ItineraryDay],
) -> ItineraryItem | None:
    """Return the explicit or final-day return transport item, if any."""

    if not days:
        return None
    last_day = days[-1]
    ordered = sorted(
        last_day.items,
        key=lambda item: normalize_datetime(item.start_at),
    )
    transports = [
        item for item in ordered if item.kind is ItineraryItemType.TRANSPORT
    ]
    marked = [item for item in transports if _is_return_transport_item(item)]
    if marked:
        return marked[-1]
    if last_day.day > 1 and transports:
        return transports[-1]
    if len(transports) >= 2:
        return transports[-1]
    return None


def _stop_from_item(
    item: ItineraryItem,
    destination: str | None,
) -> _EnrichStop | None:
    """Build a route stop from an itinerary item with coordinates."""

    coords = _item_coordinates(item)
    if coords is None:
        return None
    return _EnrichStop(
        item_id=item.item_id,
        name=item.title,
        city=item.city or destination,
        lng=coords[0],
        lat=coords[1],
    )


def _append_stop(stops: list[_EnrichStop], stop: _EnrichStop) -> None:
    """Append a stop unless it duplicates the immediately previous stop."""

    if (
        stops
        and stops[-1].item_id == stop.item_id
        and stops[-1].lng == stop.lng
        and stops[-1].lat == stop.lat
    ):
        return
    stops.append(stop)


def _find_hotel_anchor(
    days: Sequence[ItineraryDay],
    day_index: int,
    destination: str | None,
) -> _EnrichStop | None:
    """Find today's hotel or the nearest earlier hotel with coordinates."""

    def _hotel_stop(day: ItineraryDay) -> _EnrichStop | None:
        ordered = sorted(
            day.items,
            key=lambda item: normalize_datetime(item.start_at),
        )
        for item in ordered:
            if item.kind is ItineraryItemType.HOTEL:
                stop = _stop_from_item(item, destination)
                if stop is not None:
                    return stop
        return None

    current = _hotel_stop(days[day_index])
    if current is not None:
        return current
    for index in range(day_index - 1, -1, -1):
        previous = _hotel_stop(days[index])
        if previous is not None:
            return previous
    return None


def _first_action_uri(
    evidence_items: Sequence[Evidence],
    data: Any,
) -> str | None:
    """Extract an action or amapuri deep link from evidence or raw data."""

    for evidence in evidence_items:
        if evidence.action_url and evidence.action_url.strip():
            return evidence.action_url.strip()
    uri = _extract_amap_uri(data)
    if uri is not None:
        return uri
    for evidence in evidence_items:
        uri = _extract_amap_uri(evidence.data) or _extract_amap_uri(
            evidence.action_url
        )
        if uri is not None:
            return uri
    return None


def _route_leg_status(evidence_items: Sequence[Evidence]) -> str:
    """Map route evidence statuses to a leg status label."""

    statuses = {item.status for item in evidence_items}
    if EvidenceStatus.LIVE in statuses:
        return EvidenceStatus.LIVE.value
    if EvidenceStatus.CACHED in statuses:
        return EvidenceStatus.CACHED.value
    if EvidenceStatus.ESTIMATED in statuses:
        return EvidenceStatus.ESTIMATED.value
    if evidence_items:
        return evidence_items[0].status.value
    return EvidenceStatus.ESTIMATED.value


_DISTANCE_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")


def _parse_distance(value: Any) -> float | None:
    """Parse a distance value into meters without inventing a value."""

    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return max(0.0, float(value))
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        match = _DISTANCE_NUMBER_RE.search(text.replace(",", ""))
        if match is None:
            return None
        amount = max(0.0, float(match.group(0)))
        lowered = text.casefold()
        if "公里" in text or lowered.endswith("km"):
            return amount * 1000.0
        return amount
    return None


def _parse_duration_minutes(value: Any) -> float | None:
    """Parse a duration value in seconds/minutes into minutes."""

    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return max(0.0, float(value)) / 60.0
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        match = _DISTANCE_NUMBER_RE.search(text.replace(",", ""))
        if match is None:
            return None
        amount = max(0.0, float(match.group(0)))
        lowered = text.casefold()
        if "小时" in text or lowered.endswith("h") or "hour" in lowered:
            return amount * 60.0
        if "分钟" in text or "min" in lowered:
            return amount
        if "秒" in text or lowered.endswith("s") or "sec" in lowered:
            return amount / 60.0
        return amount / 60.0
    return None


def _recursive_distance(value: Any, *, depth: int = 0) -> float | None:
    """Recursively find the first route distance in a payload."""

    if depth > 5:
        return None
    if isinstance(value, Mapping):
        for key in ("distance", "distance_meters", "distance_m", "total_distance"):
            if key in value:
                parsed = _parse_distance(value[key])
                if parsed is not None:
                    return parsed
        for key in (
            "routes",
            "paths",
            "route",
            "result",
            "results",
            "transits",
            "transit",
            "segments",
            "steps",
            "data",
        ):
            if key in value:
                parsed = _recursive_distance(value[key], depth=depth + 1)
                if parsed is not None:
                    return parsed
        for item in value.values():
            if isinstance(item, (Mapping, list, tuple)):
                parsed = _recursive_distance(item, depth=depth + 1)
                if parsed is not None:
                    return parsed
        return None
    if isinstance(value, (list, tuple)):
        for item in value:
            parsed = _recursive_distance(item, depth=depth + 1)
            if parsed is not None:
                return parsed
    return None


def _recursive_duration(value: Any, *, depth: int = 0) -> float | None:
    """Recursively find the first route duration and convert to minutes."""

    if depth > 5:
        return None
    if isinstance(value, Mapping):
        for key in ("duration_minutes", "duration_min", "travel_time_minutes"):
            if key in value:
                parsed = _parse_distance(value[key])
                if parsed is not None:
                    return parsed
        for key in ("duration_seconds", "duration_sec"):
            if key in value:
                parsed = _parse_distance(value[key])
                if parsed is not None:
                    return parsed / 60.0
        for key in ("duration", "travel_time"):
            if key in value:
                parsed = _parse_duration_minutes(value[key])
                if parsed is not None:
                    return parsed
        for key in (
            "routes",
            "paths",
            "route",
            "result",
            "results",
            "transits",
            "transit",
            "segments",
            "steps",
            "data",
        ):
            if key in value:
                parsed = _recursive_duration(value[key], depth=depth + 1)
                if parsed is not None:
                    return parsed
        for item in value.values():
            if isinstance(item, (Mapping, list, tuple)):
                parsed = _recursive_duration(item, depth=depth + 1)
                if parsed is not None:
                    return parsed
        return None
    if isinstance(value, (list, tuple)):
        for item in value:
            parsed = _recursive_duration(item, depth=depth + 1)
            if parsed is not None:
                return parsed
    return None


def _extract_route_distance_meters(
    data_values: Sequence[Mapping[str, Any]],
) -> float | None:
    """Return route distance in meters from normalized evidence data."""

    for data in data_values:
        parsed = _recursive_distance(data)
        if parsed is not None:
            return parsed
    return None


def _extract_route_duration_minutes(
    data_values: Sequence[Mapping[str, Any]],
) -> float | None:
    """Return route duration in minutes from normalized evidence data."""

    for data in data_values:
        parsed = _recursive_duration(data)
        if parsed is not None:
            return parsed
    return None


def _parse_mcp_envelope(data: Any) -> NormalizedMCPResult | None:
    if isinstance(data, NormalizedMCPResult):
        return data
    if not isinstance(data, Mapping):
        return None
    if not _ENVELOPE_KEYS.issubset(set(data)):
        return None
    return NormalizedMCPResult.model_validate(dict(data))


_COORDINATE_DATA_KEYS: tuple[str, ...] = (
    "lng",
    "lon",
    "longitude",
    "lat",
    "latitude",
    "location",
    "coordinates",
    "coordinate",
    "position",
)
_DETAIL_BACKFILL_KEYS: tuple[str, ...] = (
    "location",
    "lng",
    "lon",
    "longitude",
    "lat",
    "latitude",
    "address",
    "formatted_address",
    "city",
)


def _merge_detail_candidate(original: Candidate, detail: Candidate) -> Candidate:
    """Use detail values while preserving non-conflicting fields from POI search."""

    merged_data = dict(original.data)
    if _coordinates_from_mapping(detail.data) is not None:
        for key in _COORDINATE_DATA_KEYS:
            merged_data.pop(key, None)
    merged_data.update(detail.data)
    return detail.model_copy(
        update={
            "data": merged_data,
            "price": detail.price if detail.price is not None else original.price,
            "summary": detail.summary or original.summary,
            "city": detail.city or original.city,
            "source_url": detail.source_url or original.source_url,
            "action_url": detail.action_url or original.action_url,
            "link_type": (
                detail.link_type if detail.link_type is not LinkType.NONE else original.link_type
            ),
        }
    )


def _backfill_candidate_from_detail_evidence(
    original: Candidate,
    evidence_items: Sequence[Evidence],
) -> Candidate | None:
    """Copy only real detail-returned coordinates/address into a POI candidate."""

    detail_data: dict[str, Any] = {}
    for evidence in evidence_items:
        for key in _DETAIL_BACKFILL_KEYS:
            if key in detail_data or key not in evidence.data:
                continue
            value = evidence.data.get(key)
            if value is None or (isinstance(value, str) and not value.strip()):
                continue
            detail_data[key] = value
    if not detail_data:
        return None
    merged_data = dict(original.data)
    if _coordinates_from_mapping(detail_data) is not None:
        for key in _COORDINATE_DATA_KEYS:
            merged_data.pop(key, None)
    merged_data.update(detail_data)
    return original.model_copy(update={"data": merged_data})


def _candidate_coordinates(candidate: Candidate) -> tuple[float, float] | None:
    return _coordinates_from_mapping(candidate.data)


def _coordinates_from_mapping(raw: Mapping[str, Any]) -> tuple[float, float] | None:
    lng = _first_float(raw, ("lng", "lon", "longitude"))
    lat = _first_float(raw, ("lat", "latitude"))
    if lng is not None and lat is not None and _valid_coordinates(lng, lat):
        return (lng, lat)
    for key in ("location", "coordinates", "coordinate", "position"):
        value = raw.get(key)
        if isinstance(value, Mapping):
            nested = _coordinates_from_mapping(value)
            if nested is not None:
                return nested
        elif isinstance(value, str):
            parts = [part.strip() for part in value.split(",")]
            if len(parts) == 2:
                try:
                    pair = (float(parts[0]), float(parts[1]))
                except ValueError:
                    continue
                if _valid_coordinates(*pair):
                    return pair
        elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            if len(value) == 2:
                try:
                    pair = (float(value[0]), float(value[1]))
                except (TypeError, ValueError):
                    continue
                if _valid_coordinates(*pair):
                    return pair
    return None


def _first_float(raw: Mapping[str, Any], keys: Sequence[str]) -> float | None:
    for key in keys:
        value = raw.get(key)
        if isinstance(value, bool) or value is None:
            continue
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str):
            try:
                return float(value.strip())
            except ValueError:
                continue
    return None


def _valid_coordinates(lng: float, lat: float) -> bool:
    return (
        math.isfinite(lng)
        and math.isfinite(lat)
        and -180.0 <= lng <= 180.0
        and -90.0 <= lat <= 90.0
    )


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


_AMAP_URI_RE = re.compile(r"amapuri://[^\s\"'<>]+", re.IGNORECASE)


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
        if resolved_action.strip().casefold().startswith("amapuri://"):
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


__all__ = ["ResearchAgent", "ResearchPrivateState"]
