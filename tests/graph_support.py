"""Shared fake tools, gateways and graph builders for graph tests."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import quote

from travel_agent.agents.planner import PlannerAgent
from travel_agent.agents.protocols import PlannerLike, ResearchLike, ValidatorLike
from travel_agent.agents.research import ResearchAgent
from travel_agent.agents.validator import ValidatorAgent
from travel_agent.config import Settings
from travel_agent.domain import (
    BudgetRange,
    Capability,
    Constraints,
    DateRange,
    EvidenceStatus,
    IntercityTransportPreference,
    LocalTransportPreference,
    Pace,
    TravelRequest,
)
from travel_agent.domain.models import utc_now
from travel_agent.graph.builder import TravelGraphBuilder
from travel_agent.services.audit import AuditLogger
from travel_agent.services.idempotency import SqliteIdempotencyStore
from travel_agent.tools import (
    ApprovalVerifier,
    FakeTool,
    SideEffectLevel,
    ToolGateway,
    ToolRegistry,
    make_fake_tool,
)
from travel_agent.tools.base import ToolContext
from travel_agent.tools.normalizers import normalize_mcp_result

SAVE_ITINERARY_SCHEMA: dict[str, Any] = {
    "trip_id": {"type": "string"},
    "revision": {"type": "integer", "minimum": 1},
    "output_dir": {"type": "string"},
    "formats": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 6},
    "content_hash": {"type": "string"},
    "overwrite_policy": {
        "type": "string",
        "enum": ["reject_if_exists", "replace_same_revision"],
    },
}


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
            "distance": 3200,
            "duration": 900,
            "mode": params.get("mode", "driving"),
            "origin": origin_name,
            "destination": destination_name,
        }
    ]


def _geocode_response(params: dict[str, Any], context: ToolContext) -> Any:
    """Return a deterministic geocode response reflecting requested address."""

    del context
    address = str(params.get("address") or "杭州")
    city = str(params.get("city") or "杭州")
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
    """Collect raw POI dicts from scripted fake response shapes."""

    if isinstance(value, dict):
        raw_id = value.get("id", value.get("poi_id"))
        if isinstance(raw_id, (str, int)) and not isinstance(raw_id, bool):
            records[str(raw_id)] = dict(value)
        return
    if isinstance(value, list):
        for item in value:
            _collect_poi_records(item, records)


def _make_poi_detail_response(
    records: dict[str, dict[str, Any]],
    default_locations: dict[str, str],
    fetched_at: Any,
) -> Any:
    """Build a dynamically populated normalized POI detail response.

    The response mirrors real ``maps_search_detail`` output: it always carries
    ``id``, ``name``, ``address``, ``location`` (``lng,lat``) and ``city`` while
    keeping any extra scripted POI fields such as ``price`` or ``opening_hours``.
    """

    def _respond(params: dict[str, Any], context: ToolContext) -> Any:
        del context
        raw_id = params.get("poi_id")
        poi_id = str(raw_id) if raw_id is not None else ""
        raw = dict(records.get(poi_id, {}))
        name_value = raw.get("name")
        name = name_value if isinstance(name_value, str) and name_value.strip() else f"POI {poi_id}"
        city_value = raw.get("city")
        city = city_value if isinstance(city_value, str) and city_value.strip() else "杭州"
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
                location = default_locations.get(poi_id, "120.15,30.28")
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


def make_fake_tools(
    *,
    poi_responses: list[Any] | None = None,
    hotel_responses: list[Any] | None = None,
    poi_cache_ttl: int = 0,
    weather_response: Any = None,
) -> dict[str, FakeTool]:
    """Build deterministic fake tools for all capabilities used by the graph."""

    train = make_fake_tool(
        name="search-trains",
        capability=Capability.TRAIN,
        properties={
            "origin": {"type": "string"},
            "destination": {"type": "string"},
            "date": {"type": "string"},
            "seat_type": {"type": "string"},
        },
        required=["origin", "destination", "date"],
        default_response=[
            {
                "id": "train-1",
                "train_no": "G7301",
                "name": "G7301 上海→杭州",
                "price": 73,
                "city": "杭州",
            }
        ],
        max_retries=0,
    )
    default_poi_records = [
        {
            "id": "poi-1",
            "name": "西湖",
            "price": 60,
            "city": "杭州",
            "summary": "经典湖景",
        },
        {
            "id": "poi-2",
            "name": "灵隐寺",
            "price": 45,
            "city": "杭州",
            "summary": "古刹",
        },
    ]
    poi_records: dict[str, dict[str, Any]] = {}
    _collect_poi_records(default_poi_records, poi_records)
    if poi_responses is not None:
        _collect_poi_records(poi_responses, poi_records)
    poi_fetched_at = utc_now()
    wrapped_poi_responses = (
        [_wrap_poi_response(response, poi_fetched_at) for response in poi_responses]
        if poi_responses is not None
        else None
    )
    poi = make_fake_tool(
        name="search-pois",
        capability=Capability.POI,
        properties={
            "city": {"type": "string"},
            "keyword": {"type": "string"},
            "radius": {"type": "integer"},
        },
        required=["city", "keyword"],
        responses=wrapped_poi_responses,
        default_response=_wrap_poi_response(default_poi_records, poi_fetched_at),
        cache_ttl_seconds=poi_cache_ttl,
        max_retries=0,
    )
    weather = make_fake_tool(
        name="search-weather",
        capability=Capability.WEATHER,
        properties={
            "city": {"type": "string"},
            "start_date": {"type": "string"},
            "days": {"type": "integer"},
        },
        required=["city", "start_date", "days"],
        default_response=weather_response
        or {"city": "杭州", "condition": "晴", "temperature": 18},
        max_retries=0,
    )
    hotel = make_fake_tool(
        name="search-hotels",
        capability=Capability.HOTEL,
        properties={
            "city": {"type": "string"},
            "check_in": {"type": "string"},
            "check_out": {"type": "string"},
            "guests": {"type": "integer"},
        },
        required=["city", "check_in", "check_out", "guests"],
        responses=hotel_responses,
        default_response=[
            {"id": "hotel-1", "name": "西湖酒店", "price": 400, "city": "杭州"},
            {"id": "hotel-2", "name": "湖滨酒店", "price": 520, "city": "杭州"},
        ],
        max_retries=0,
    )
    route_point_schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "lng": {"type": "number"},
            "lat": {"type": "number"},
        },
        "additionalProperties": False,
    }
    route = make_fake_tool(
        name="search-route",
        capability=Capability.ROUTE,
        properties={
            "origin": route_point_schema,
            "destination": route_point_schema,
            "origin_city": {"type": "string"},
            "destination_city": {"type": "string"},
            "mode": {"type": "string", "enum": ["bus", "walk", "bike", "driving"]},
        },
        required=["origin", "destination", "mode"],
        default_response=_route_response,
        max_retries=0,
    )
    ticket = make_fake_tool(
        name="search-tickets",
        capability=Capability.TICKET,
        properties={
            "poi_id": {"type": "string"},
            "date": {"type": "string"},
            "quantity": {"type": "integer", "minimum": 1},
        },
        required=["poi_id", "date", "quantity"],
        default_response=[],
        max_retries=0,
    )
    web = make_fake_tool(
        name="search-web",
        capability=Capability.WEB,
        properties={
            "query": {"type": "string"},
            "max_results": {"type": "integer", "minimum": 1},
        },
        required=["query"],
        default_response=[],
        max_retries=0,
    )
    geocode = make_fake_tool(
        name="geocode-address",
        capability=Capability.GEOCODE,
        properties={
            "address": {"type": "string"},
            "city": {"type": "string"},
        },
        required=["address"],
        default_response=_geocode_response,
        max_retries=0,
    )
    reverse_geocode = make_fake_tool(
        name="reverse-geocode",
        capability=Capability.REVERSE_GEOCODE,
        properties={"location": {"type": "string"}},
        required=["location"],
        default_response=[
            {
                "name": "杭州",
                "formatted_address": "浙江省杭州市西湖区",
                "location": "120.15,30.28",
                "city": "杭州",
            }
        ],
        max_retries=0,
    )
    detail_fetched_at = utc_now()
    poi_detail = make_fake_tool(
        name="get-poi-detail",
        capability=Capability.POI_DETAIL,
        properties={"poi_id": {"type": "string"}},
        required=["poi_id"],
        default_response=_make_poi_detail_response(
            poi_records,
            {
                "poi-1": "120.15,30.28",
                "poi-2": "120.13,30.24",
            },
            detail_fetched_at,
        ),
        max_retries=0,
    )
    nearby = make_fake_tool(
        name="search-nearby",
        capability=Capability.NEARBY,
        properties={
            "keyword": {"type": "string"},
            "location": {"type": "string"},
            "radius": {"type": "integer"},
            "strategy": {"type": "integer"},
        },
        required=["keyword", "location"],
        default_response=normalize_mcp_result(
            {"results": []},
            provider="amap",
            capability=Capability.NEARBY,
            query="nearby",
            fetched_at=utc_now(),
            ttl=3600,
            status=EvidenceStatus.LIVE,
        ).model_dump(mode="json"),
        max_retries=0,
    )
    distance = make_fake_tool(
        name="measure-distance",
        capability=Capability.DISTANCE,
        properties={
            "origin": {"type": "object"},
            "destination": {"type": "object"},
            "mode": {"type": "string", "enum": ["straight", "driving", "walking"]},
        },
        required=["origin", "destination"],
        default_response=[
            {
                "distance": 1200,
                "duration": 300,
                "mode": "straight",
                "origin": "西湖",
                "destination": "灵隐寺",
            }
        ],
        max_retries=0,
    )
    nav_link = make_fake_tool(
        name="create-nav-link",
        capability=Capability.NAV_LINK,
        properties={
            "lon": {"type": "number"},
            "lat": {"type": "number"},
        },
        required=["lon", "lat"],
        default_response=_nav_link_response,
        max_retries=0,
    )
    taxi_link = make_fake_tool(
        name="create-taxi-link",
        capability=Capability.TAXI_LINK,
        properties={
            "slon": {"type": "number"},
            "slat": {"type": "number"},
            "sname": {"type": "string"},
            "dlon": {"type": "number"},
            "dlat": {"type": "number"},
            "dname": {"type": "string"},
        },
        required=["dlon", "dlat", "dname"],
        default_response=_taxi_link_response,
        max_retries=0,
    )
    personal_map = make_fake_tool(
        name="create-personal-map",
        capability=Capability.PERSONAL_MAP,
        properties={
            "org_name": {"type": "string"},
            "line_list": {"type": "array"},
        },
        required=["org_name", "line_list"],
        default_response=_personal_map_response,
        max_retries=0,
    )
    write = make_fake_tool(
        name="save-itinerary",
        side_effect=SideEffectLevel.WRITE,
        properties=SAVE_ITINERARY_SCHEMA,
        required=list(SAVE_ITINERARY_SCHEMA),
        default_response={"saved": True, "files": ["itinerary.md", "trip.json"]},
        required_scope="itinerary:write",
        requires_approval=True,
        max_retries=0,
    )
    return {
        "search-trains": train,
        "search-pois": poi,
        "search-weather": weather,
        "search-hotels": hotel,
        "search-route": route,
        "search-tickets": ticket,
        "search-web": web,
        "geocode-address": geocode,
        "reverse-geocode": reverse_geocode,
        "get-poi-detail": poi_detail,
        "search-nearby": nearby,
        "measure-distance": distance,
        "create-nav-link": nav_link,
        "create-taxi-link": taxi_link,
        "create-personal-map": personal_map,
        "save-itinerary": write,
    }


def register_tools(tools: dict[str, FakeTool]) -> ToolRegistry:
    registry = ToolRegistry()
    for tool in tools.values():
        registry.register(tool.spec, tool)
    return registry


def make_gateway(
    registry: ToolRegistry,
    *,
    idempotency_path: Path | str,
    approval_verifier: ApprovalVerifier,
    audit_path: Path | str | None = None,
) -> ToolGateway:
    """Construct a gateway with explicit approval verification and SQLite idempotency."""

    audit = AuditLogger(audit_path) if audit_path is not None else AuditLogger()
    return ToolGateway(
        registry,
        idempotency_store=SqliteIdempotencyStore(idempotency_path),
        audit_logger=audit,
        approval_verifier=approval_verifier,
        max_retries=0,
    )


def make_complete_request(*, request_id: str = "req-graph-001") -> TravelRequest:
    return TravelRequest(
        request_id=request_id,
        raw_input="12月20日从上海去杭州玩5天，2个人，预算5000",
        constraints=Constraints(
            origin="上海",
            destinations=["杭州"],
            date_range=DateRange(
                start_date=date(2026, 12, 20),
                end_date=date(2026, 12, 24),
            ),
            travelers=2,
            trip_days=5,
            budget_range=BudgetRange(min_amount=2000, max_amount=5000),
            intercity_transport=IntercityTransportPreference.TRAIN,
            local_transport=LocalTransportPreference.PUBLIC_TRANSIT,
            interests=["美食", "博物馆"],
            pace=Pace.BALANCED,
        ),
    )


def make_incomplete_request() -> TravelRequest:
    return TravelRequest(
        request_id="req-clarify-001",
        raw_input="我想去杭州玩",
    )


def make_builder(
    gateway: ToolGateway,
    *,
    checkpoint_path: Path | str,
    output_dir: Path | str,
    planner: PlannerLike | None = None,
    research: ResearchLike | None = None,
    validator: ValidatorLike | None = None,
) -> TravelGraphBuilder:
    settings = Settings(
        checkpoint_db_path=str(checkpoint_path),
        output_dir=str(output_dir),
    )
    return TravelGraphBuilder(
        gateway=gateway,
        planner=planner if planner is not None else PlannerAgent(),
        research=research if research is not None else ResearchAgent(gateway),
        validator=validator if validator is not None else ValidatorAgent(),
        settings=settings,
        output_dir=str(output_dir),
        checkpoint_path=checkpoint_path,
    )


def extract_interrupt(response: dict[str, Any]) -> dict[str, Any]:
    interrupts = response.get("__interrupt__")
    assert isinstance(interrupts, (list, tuple)) and interrupts
    first = interrupts[0]
    value = getattr(first, "value", None)
    assert isinstance(value, dict)
    return value


def approval_verifier_for(expected: dict[str, str]) -> ApprovalVerifier:
    """Return a verifier that only accepts the expected approval id and revision."""

    def _verify(approval_id: str, tool_name: str, params: dict[str, Any]) -> bool:
        revision = str(params.get("revision"))
        return (
            tool_name == "save-itinerary"
            and approval_id == expected.get("approval_id")
            and revision == expected.get("revision")
        )

    return _verify


def save_tool_context(
    *,
    approval_id: str,
    trip_id: str = "trip-graph-001",
) -> ToolContext:
    return ToolContext(
        trip_id=trip_id,
        node="save_itinerary",
        scopes=["travel:read", "itinerary:write"],
        approval_id=approval_id,
    )
