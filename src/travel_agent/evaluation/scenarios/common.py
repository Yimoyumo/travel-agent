"""Shared scripted response helpers for fixed evaluation scenarios."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from travel_agent.domain.enums import Capability, ErrorLayer, EvidenceStatus
from travel_agent.evaluation.runner_models import ScenarioData
from travel_agent.tools import ToolContext, ToolError, ToolFailure
from travel_agent.tools.normalizers import normalize_mcp_result


def _fail_302(params: dict[str, Any], context: ToolContext) -> Any:
    del params, context
    raise ToolFailure(
        ToolError(
            layer=ErrorLayer.EXECUTION,
            code="upstream_302",
            message="12306 返回 302 重定向，无法获取实时车次",
            retryable=True,
            details={"status_code": 302, "provider": "12306"},
        )
    )


def _poi(
    poi_id: str,
    name: str,
    price: float,
    city: str,
    *,
    lng: float,
    lat: float,
    opening_hours: str = "09:00-18:00",
    summary: str = "",
) -> dict[str, Any]:
    return {
        "id": poi_id,
        "name": name,
        "price": price,
        "city": city,
        "lng": lng,
        "lat": lat,
        "opening_hours": opening_hours,
        "summary": summary or f"{city} {name}",
    }


def _train(train_id: str, train_no: str, name: str, price: float, city: str) -> dict[str, Any]:
    return {
        "id": train_id,
        "train_no": train_no,
        "name": name,
        "price": price,
        "city": city,
    }


def _hotel(hotel_id: str, name: str, price: float, city: str) -> dict[str, Any]:
    return {"id": hotel_id, "name": name, "price": price, "city": city}


_POI_ENVELOPE_KEYS = {"provider", "capability", "evidence", "candidates"}


def _normalize_poi_response(
    raw: Any,
    params: dict[str, Any],
    context: ToolContext,
    fetched_at: Any,
) -> Any:
    """Wrap scripted raw POI data into a normalized ``provider=amap`` envelope."""

    payload = raw(params, context) if callable(raw) else raw
    if hasattr(payload, "model_dump") and callable(payload.model_dump):
        payload = payload.model_dump(mode="json")
    if isinstance(payload, dict) and _POI_ENVELOPE_KEYS.issubset(payload):
        return payload
    query = f"{params.get('city', '')} {params.get('keyword', '')}".strip()
    return normalize_mcp_result(
        payload,
        provider="amap",
        capability=Capability.POI,
        query=query,
        fetched_at=fetched_at,
        ttl=86400,
        status=EvidenceStatus.LIVE,
    ).model_dump(mode="json")


def _wrap_poi_response(raw: Any, fetched_at: Any) -> Callable[..., Any]:
    """Return a fake handler that normalizes the scripted POI payload."""

    def _respond(params: dict[str, Any], context: ToolContext) -> Any:
        return _normalize_poi_response(raw, params, context, fetched_at)

    return _respond


def _route_response(params: dict[str, Any], context: ToolContext) -> Any:
    """Return a route payload carrying real distance/duration fields."""

    del context
    raw_origin = params.get("origin")
    raw_destination = params.get("destination")
    origin: dict[str, Any] = raw_origin if isinstance(raw_origin, dict) else {}
    destination: dict[str, Any] = (
        raw_destination if isinstance(raw_destination, dict) else {}
    )
    origin_name = str(origin.get("name") or "起点")
    destination_name = str(destination.get("name") or "终点")
    return [
        {
            "id": f"route-{origin_name}-{destination_name}",
            "name": f"{origin_name}→{destination_name}",
            "distance": 2800,
            "duration": 720,
            "mode": params.get("mode", "driving"),
            "origin": origin_name,
            "destination": destination_name,
        }
    ]


def _geocode_response(params: dict[str, Any], context: ToolContext) -> Any:
    """Return a deterministic geocode response reflecting requested address."""

    del context
    address = str(params.get("address") or "目的地")
    city = str(params.get("city") or address)
    return [
        {
            "name": address,
            "address": address if address.startswith(city) else f"{city}{address}",
            "location": "120.15,30.28",
            "city": city,
        }
    ]


def _nav_link_response(params: dict[str, Any], context: ToolContext) -> Any:
    """Return a deterministic amapuri navigation link for requested coordinates."""

    del context
    lon = params.get("lon", 120.15)
    lat = params.get("lat", 30.28)
    return [
        {
            "title": "高德导航",
            "action_url": (
                "amapuri://navi?sourceApplication=travel-agent"
                f"&lat={lat}&lon={lon}"
            ),
        }
    ]


def _taxi_link_response(params: dict[str, Any], context: ToolContext) -> Any:
    """Return a deterministic amapuri taxi link for requested coordinates."""

    del context
    slon = params.get("slon", 120.15)
    slat = params.get("slat", 30.28)
    dlon = params.get("dlon", 120.13)
    dlat = params.get("dlat", 30.24)
    return [
        {
            "title": "高德打车",
            "action_url": (
                "amapuri://drive/taketaxi?sourceApplication=travel-agent"
                f"&slon={slon}&slat={slat}&dlon={dlon}&dlat={dlat}"
            ),
        }
    ]


def _personal_map_response(params: dict[str, Any], context: ToolContext) -> Any:
    """Return a deterministic amapuri personal-map link."""

    del context
    org_name = str(params.get("org_name") or "行程")
    return [
        {
            "title": org_name,
            "action_url": (
                "amapuri://workInAmap/createWithToken"
                f"?sourceApplication=travel-agent&orgName={quote(org_name)}"
            ),
        }
    ]


def _collect_poi_records(value: Any, records: dict[str, dict[str, Any]]) -> None:
    """Collect raw POI dicts from scenario scripted responses."""

    if isinstance(value, dict):
        raw_id = value.get("id", value.get("poi_id"))
        if isinstance(raw_id, (str, int)) and not isinstance(raw_id, bool):
            records[str(raw_id)] = dict(value)
        return
    if isinstance(value, list):
        for item in value:
            _collect_poi_records(item, records)


def _make_poi_detail_response(
    scenario: ScenarioData,
    destination: str,
    fetched_at: Any,
) -> Any:
    """Build a dynamic normalized POI detail response for fake evaluation tools."""

    records: dict[str, dict[str, Any]] = {}
    _collect_poi_records(scenario.poi_responses, records)

    def _respond(params: dict[str, Any], context: ToolContext) -> Any:
        del context
        raw_id = params.get("poi_id")
        poi_id = str(raw_id) if raw_id is not None else ""
        raw = dict(records.get(poi_id, {}))
        name_value = raw.get("name")
        name = (
            name_value
            if isinstance(name_value, str) and name_value.strip()
            else f"{destination}景点"
        )
        city_value = raw.get("city")
        city = (
            city_value
            if isinstance(city_value, str) and city_value.strip()
            else destination
        )
        location_value = raw.get("location")
        if isinstance(location_value, str) and location_value.strip():
            location = location_value
        else:
            lng = raw.get("lng")
            lat = raw.get("lat")
            if (
                isinstance(lng, (int, float))
                and not isinstance(lng, bool)
                and isinstance(lat, (int, float))
                and not isinstance(lat, bool)
            ):
                location = f"{lng},{lat}"
            else:
                location = "120.15,30.28"
        address_value = raw.get("address")
        address = (
            address_value
            if isinstance(address_value, str) and address_value.strip()
            else f"{city}{name}"
        )
        item = dict(raw)
        item.update(
            {
                "id": poi_id,
                "name": name,
                "address": address,
                "location": location,
                "city": city,
            }
        )
        return normalize_mcp_result(
            {"pois": [item]},
            provider="amap",
            capability=Capability.POI_DETAIL,
            query=poi_id,
            fetched_at=fetched_at,
            ttl=3600,
            status=EvidenceStatus.LIVE,
        ).model_dump(mode="json")

    return _respond
