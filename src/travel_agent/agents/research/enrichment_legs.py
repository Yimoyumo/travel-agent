"""Daily transit leg, personal map and nearby search enrichment methods."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from travel_agent.agents.research.base import ResearchAgentBase
from travel_agent.agents.research.helpers import (
    _add_warning,
    _is_amap_poi_item,
    _item_coordinates,
)
from travel_agent.agents.research.models import _EnrichStop
from travel_agent.agents.research.routes import (
    _append_stop,
    _extract_route_distance_meters,
    _extract_route_duration_minutes,
    _find_hotel_anchor,
    _find_outbound_transport,
    _find_return_transport_for_days,
    _first_action_uri,
    _route_leg_status,
    _stop_from_item,
)
from travel_agent.core.geo import format_coordinates
from travel_agent.domain.enums import Capability, ItineraryItemType
from travel_agent.domain.models import Evidence, Itinerary, ItineraryItem, TravelLeg
from travel_agent.services.scheduler import normalize_datetime
from travel_agent.tools.base import ToolContext


class EnrichmentLegsMixin(ResearchAgentBase):
    """Route building, map creation and nearby search methods for ResearchAgent."""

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
            activity_kinds = {
                ItineraryItemType.ATTRACTION,
                ItineraryItemType.TICKET,
                ItineraryItemType.MEAL,
                ItineraryItemType.FREE_TIME,
                ItineraryItemType.OTHER,
            }
            activities = [
                item for item in ordered_items if item.kind in activity_kinds
            ]
            if is_first and outbound_item is not None and activities:
                first_activity = activities[0]
                has_leg = any(
                    leg.from_item_id == outbound_item.item_id
                    and leg.to_item_id == first_activity.item_id
                    for leg in legs
                )
                if not has_leg:
                    _add_warning(
                        warnings,
                        f"第 {day.day} 天「{outbound_item.title}」→"
                        f"「{first_activity.title}」缺少可验证的市内交通段，"
                        "请出行前用地图核实路线与耗时。",
                    )
            if (
                is_last
                and return_item is not None
                and return_item in ordered_items
                and activities
            ):
                last_activity = activities[-1]
                has_return_leg = any(
                    leg.from_item_id == last_activity.item_id
                    and leg.to_item_id == return_item.item_id
                    for leg in legs
                )
                if not has_return_leg:
                    _add_warning(
                        warnings,
                        f"第 {day.day} 天「{last_activity.title}」→"
                        f"「{return_item.title}」缺少可验证的市内交通段，"
                        "请出行前用地图核实路线与耗时。",
                    )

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
                "location": format_coordinates(coords),
                "radius": 2000,
            },
            context,
        )
        self._absorb_outcome(outcome, evidence_by_id, warnings)
        if outcome.error is not None:
            _add_warning(warnings, f"周边搜索失败：{outcome.error}")
