"""Research call planning methods for the Research agent."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from travel_agent.agents.research.base import ResearchAgentBase
from travel_agent.agents.research.constants import (
    _MAX_POIS_FOR_SECOND_PHASE,
    _ROUTE_MODES,
)
from travel_agent.agents.research.helpers import (
    _backfill_candidate_from_detail_evidence,
    _candidate_coordinates,
    _merge_detail_candidate,
)
from travel_agent.agents.research.models import ResearchPrivateState, _PlannedCall
from travel_agent.agents.research.normalization import _adapt_params
from travel_agent.core.geo import format_coordinates
from travel_agent.domain.enums import Capability
from travel_agent.domain.models import Candidate, Evidence
from travel_agent.domain.protocols import ResearchTask


class PlanningMixin(ResearchAgentBase):
    """Capability planning and POI candidate refresh methods for ResearchAgent."""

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

    @staticmethod
    def _top_poi_name_for_hotel(
        poi_candidates: Sequence[Candidate],
        city: str,
        task: ResearchTask,
    ) -> str | None:
        """Pick the first relevant attraction name for nearby hotel search."""

        city_candidates = [
            candidate
            for candidate in poi_candidates
            if candidate.name.strip()
            and (
                not candidate.city
                or candidate.city == city
                or city in candidate.city
                or candidate.city in city
            )
        ]
        pool = city_candidates or [
            candidate for candidate in poi_candidates if candidate.name.strip()
        ]
        if not pool:
            return None
        preferred_keywords = {
            keyword.strip()
            for keyword in task.interests
            if isinstance(keyword, str) and keyword.strip()
        }
        if preferred_keywords:
            preferred = [
                candidate
                for candidate in pool
                if str(candidate.data.get("keyword") or "").strip() in preferred_keywords
            ]
            if preferred:
                pool = preferred
        return pool[0].name.strip()

    def _plan_hotel_calls(
        self,
        task: ResearchTask,
        poi_candidates: Sequence[Candidate],
    ) -> tuple[list[_PlannedCall], list[Capability]]:
        """Plan hotel queries after POIs are known, preferring nearby hotels."""

        registered = self.gateway.registry.find_by_capability(Capability.HOTEL)
        if not registered:
            return [], [Capability.HOTEL]
        tool = registered[0]
        calls: list[_PlannedCall] = []
        for base_params in self._desired_params(Capability.HOTEL, task):
            params = dict(base_params)
            city = params.get("city")
            if isinstance(city, str) and city.strip():
                poi_name = self._top_poi_name_for_hotel(poi_candidates, city, task)
                if poi_name:
                    params["poi_name"] = poi_name
                    params["sort"] = "distance_asc"
            calls.append(
                _PlannedCall(
                    capability=Capability.HOTEL,
                    tool_name=tool.spec.name,
                    params=_adapt_params(tool.spec, params),
                )
            )
        return calls, []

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
                    "location": format_coordinates(coordinates),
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
            return [{"city": city} for city in destinations]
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
