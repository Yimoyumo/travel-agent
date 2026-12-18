"""Itinerary enrichment methods for the Research agent."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from travel_agent.agents.research.base import ResearchAgentBase
from travel_agent.agents.research.constants import _ROUTE_MODES
from travel_agent.agents.research.cost_estimation import (
    MAX_COST_ESTIMATE_QUERIES,
    build_cost_estimate_query,
    can_estimate_item_cost,
    estimate_price_from_evidence,
    format_cost_estimate_note,
    has_estimated_price_note,
)
from travel_agent.agents.research.helpers import (
    _add_warning,
    _append_evidence_id,
    _append_unique,
    _apply_coordinates,
    _apply_detail_evidence,
    _enrich_destination,
    _enrich_interests,
    _enrich_local_transport,
    _evidence_coordinates,
    _find_detail_evidence,
    _find_geocode_evidence,
    _geocode_params,
    _is_amap_poi_item,
    _is_return_transport_item,
    _item_coordinates,
)
from travel_agent.agents.research.models import (
    _EnrichCallOutcome,
    _EnrichStop,
    _PlannedCall,
)
from travel_agent.agents.research.normalization import _adapt_params
from travel_agent.agents.research.routes import _extract_station_names, _first_action_uri
from travel_agent.core.hashing import canonical_json_params
from travel_agent.core.links import is_amap_deeplink
from travel_agent.domain.enums import Capability, ItineraryItemType
from travel_agent.domain.models import Candidate, Evidence, Itinerary, ItineraryItem, TravelRequest
from travel_agent.domain.protocols import ItineraryEnrichmentResult, ResearchTask
from travel_agent.services.budget import rebuild_itinerary_budget
from travel_agent.services.scheduler import normalize_datetime
from travel_agent.services.transport import analyze_return_buffer
from travel_agent.services.user_messages import filter_user_facing_messages
from travel_agent.tools.base import ToolContext
from travel_agent.tools.registry import RegisteredTool


def _strip_coordinate_failure_notes(item: ItineraryItem) -> None:
    """Drop contradictory coordinate-failure sentences once item has coords."""

    if not item.notes or _item_coordinates(item) is None:
        return
    kept: list[str] = []
    for note in item.notes:
        if "坐标解析失败" not in note:
            kept.append(note)
            continue
        parts = re.split(r"(?<=[。；;])", note)
        cleaned = "".join(part for part in parts if "坐标解析失败" not in part).strip()
        if cleaned:
            kept.append(cleaned)
    item.notes = kept


class EnrichmentMixin(ResearchAgentBase):
    """Post-plan Amap enrichment methods mixed into ResearchAgent."""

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

        candidate_list = list(candidates or [])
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
        for item in all_items:
            _strip_coordinate_failure_notes(item)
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
        enriched, react_warnings = await self._fill_enrichment_gaps(
            enriched,
            task,
            request,
            list(evidence_by_id.values()),
            candidate_list,
            tool_context,
            evidence_by_id,
        )
        for warning in react_warnings:
            _add_warning(warnings, warning)
        await self._estimate_unknown_costs(
            enriched,
            destination,
            evidence_by_id,
            tool_context,
            warnings,
        )
        travelers = (
            request.constraints.travelers
            if request is not None and request.constraints.travelers
            else task.travelers
            if task is not None
            else 1
        )
        budget_limit = (
            request.constraints.budget_range.max_amount
            if request is not None and request.constraints.budget_range is not None
            else task.budget_range.max_amount
            if task is not None and task.budget_range is not None
            else enriched.budget.limit
        )
        enriched = enriched.model_copy(
            update={
                "budget": rebuild_itinerary_budget(
                    enriched,
                    travelers=travelers,
                    limit=budget_limit,
                )
            }
        )
        buffer_info = analyze_return_buffer(enriched)
        if buffer_info is not None and buffer_info.is_tight:
            _append_unique(enriched.risks, buffer_info.message)
            _append_unique(enriched.pending_confirmations, buffer_info.message)
        for warning in filter_user_facing_messages(warnings):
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

    @staticmethod
    def _apply_cost_estimate(
        targets: Sequence[ItineraryItem],
        price: float,
        evidence: Evidence | None,
    ) -> None:
        """Write a web price estimate onto items without confirming the cost."""

        note = format_cost_estimate_note(price)
        for item in targets:
            item.cost = price
            item.cost_known = False
            if not has_estimated_price_note(item):
                item.notes.append(note)
            if evidence is not None:
                _append_evidence_id(item, evidence.evidence_id)

    async def _estimate_unknown_costs(
        self,
        itinerary: Itinerary,
        destination: str | None,
        evidence_by_id: dict[str, Evidence],
        context: ToolContext,
        warnings: list[str],
    ) -> None:
        """Fill unknown costs with Tavily price hints marked as estimates only."""

        groups: dict[tuple[object, str], list[ItineraryItem]] = {}
        for day in itinerary.days:
            for item in day.items:
                if not can_estimate_item_cost(item):
                    continue
                key = (item.kind, item.title)
                groups.setdefault(key, []).append(item)
        if not groups:
            return
        existing_web = [
            item for item in evidence_by_id.values() if item.capability is Capability.WEB
        ]
        pending: list[tuple[ItineraryItem, list[ItineraryItem]]] = []
        for targets in groups.values():
            representative = targets[0]
            existing = estimate_price_from_evidence(existing_web, representative)
            if existing is not None:
                price, evidence = existing
                self._apply_cost_estimate(targets, price, evidence)
                continue
            pending.append((representative, targets))
        if not pending:
            return
        web_tool = self._registered_tool(Capability.WEB)
        if web_tool is None:
            return
        for representative, targets in pending[:MAX_COST_ESTIMATE_QUERIES]:
            query = build_cost_estimate_query(representative, city=destination)
            outcome = await self._call_registered(
                web_tool,
                Capability.WEB,
                {"query": query, "max_results": 3},
                context,
            )
            self._absorb_outcome(outcome, evidence_by_id, warnings)
            if outcome.error is not None:
                _add_warning(
                    warnings,
                    f"费用估算补查失败（{representative.title}）：{outcome.error}",
                )
                continue
            matched = estimate_price_from_evidence(outcome.evidence, representative)
            if matched is None:
                continue
            price, evidence = matched
            self._apply_cost_estimate(targets, price, evidence)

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
        destination_set = set(itinerary.destinations)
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
                city: str | None
                if item.city and (not destination_set or item.city in destination_set):
                    city = item.city
                else:
                    city = destination or item.city
                if coords is None:
                    if not target:
                        _add_warning(
                            warnings,
                            f"未能解析交通站点名称，跳过站点坐标查询：{item.title}",
                        )
                        continue
                    variants = [target]
                    if not target.endswith("站"):
                        variants.append(f"{target}站")
                    last_error: str | None = None
                    resolved = False
                    for variant in variants:
                        reusable = _find_geocode_evidence(
                            evidence_by_id.values(),
                            variant,
                            city,
                        )
                        if reusable is not None:
                            reused = _evidence_coordinates(reusable.data)
                            if reused is not None:
                                coords = reused
                                _apply_coordinates(item, coords)
                                _append_evidence_id(item, reusable.evidence_id)
                                resolved = True
                                break
                        if geocode_tool is None:
                            if not missing_warned:
                                _add_warning(
                                    warnings,
                                    "未注册 geocode-address 工具，跳过站点/酒店坐标解析。",
                                )
                                missing_warned = True
                            break
                        outcome = await self._call_registered(
                            geocode_tool,
                            Capability.GEOCODE,
                            _geocode_params(variant, city),
                            context,
                        )
                        self._absorb_outcome(outcome, evidence_by_id, warnings)
                        if outcome.error is not None:
                            last_error = outcome.error
                            continue
                        matched = _find_geocode_evidence(
                            outcome.evidence,
                            variant,
                            city,
                        )
                        if matched is not None:
                            coords = _evidence_coordinates(matched.data)
                        else:
                            coords = None
                        if coords is None:
                            last_error = "未返回有效坐标"
                            continue
                        _apply_coordinates(item, coords)
                        for evidence_item in outcome.evidence:
                            _append_evidence_id(item, evidence_item.evidence_id)
                        resolved = True
                        break
                    if not resolved or coords is None:
                        if last_error is not None:
                            _add_warning(
                                warnings,
                                f"交通站点坐标解析失败（{item.title} / {target}）：{last_error}",
                            )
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
            matched = _find_geocode_evidence(outcome.evidence, address, city)
            coords = _evidence_coordinates(matched.data) if matched is not None else None
            if coords is None:
                _add_warning(
                    warnings,
                    f"酒店坐标解析失败（{item.title}）：未返回有效坐标",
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
            if item.map_url and is_amap_deeplink(item.map_url):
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
