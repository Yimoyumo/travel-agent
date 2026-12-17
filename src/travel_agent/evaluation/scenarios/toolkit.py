"""Fake tool gateway construction for fixed evaluation scenarios."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from travel_agent.domain.enums import Capability, ErrorLayer, EvidenceStatus
from travel_agent.domain.models import TravelRequest, utc_now
from travel_agent.evaluation.dataset import EvalTask
from travel_agent.evaluation.runner_models import TaskToolkit
from travel_agent.evaluation.scenarios.common import (
    _geocode_response,
    _make_poi_detail_response,
    _nav_link_response,
    _personal_map_response,
    _route_response,
    _taxi_link_response,
    _wrap_poi_response,
)
from travel_agent.evaluation.scenarios.resolver import _scenario_for
from travel_agent.tools import (
    FakeTool,
    ToolContext,
    ToolGateway,
    ToolRegistry,
    make_fake_tool,
    register_write_tool,
)
from travel_agent.tools.normalizers import normalize_mcp_result


def build_task_toolkit(task: EvalTask, request: TravelRequest, work_dir: Path) -> TaskToolkit:
    """Build fake tools, gateway and fake write handler for one task."""

    scenario = _scenario_for(task, request)
    dest = scenario.destination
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
        responses=scenario.train_responses,
        default_response=scenario.train_responses[-1],
        max_retries=scenario.train_max_retries,
    )
    poi_fetched_at = utc_now()
    wrapped_poi_responses = [
        _wrap_poi_response(response, poi_fetched_at)
        for response in scenario.poi_responses
    ]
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
        default_response=_wrap_poi_response(
            scenario.poi_responses[-1],
            poi_fetched_at,
        ),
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
        default_response={"city": dest, "condition": "晴", "temperature": 12},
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
        responses=scenario.hotel_responses,
        default_response=scenario.hotel_responses[-1],
        max_retries=0,
    )
    route_point: dict[str, Any] = {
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
            "origin": route_point,
            "destination": route_point,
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
                "name": dest,
                "formatted_address": f"{dest}市",
                "location": "120.15,30.28",
                "city": dest,
            }
        ],
        max_retries=0,
    )
    poi_detail = make_fake_tool(
        name="get-poi-detail",
        capability=Capability.POI_DETAIL,
        properties={"poi_id": {"type": "string"}},
        required=["poi_id"],
        default_response=_make_poi_detail_response(
            scenario,
            dest,
            utc_now(),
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
            query=dest,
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
                "origin": f"{dest}景点",
                "destination": f"{dest}街区",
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
    tools: dict[str, FakeTool] = {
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
    }
    registry = ToolRegistry()
    for tool in tools.values():
        registry.register(tool.spec, tool)

    write_calls: list[dict[str, Any]] = []

    def fake_write_handler(params: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        del context
        write_calls.append(dict(params))
        return {
            "saved": True,
            "trip_id": params.get("trip_id"),
            "revision": params.get("revision"),
            "files": ["itinerary.md", "trip.json", "manifest.json"],
            "content_hash": params.get("content_hash"),
        }

    register_write_tool(registry, handler=fake_write_handler)
    expected: dict[str, str] = {}

    def approval_verifier(
        approval_id: str,
        tool_name: str,
        params: dict[str, Any],
    ) -> bool:
        return (
            tool_name == "save-itinerary"
            and approval_id == expected.get("approval_id")
            and str(params.get("revision")) == expected.get("revision")
        )

    from travel_agent.services.audit import AuditLogger
    from travel_agent.services.idempotency import SqliteIdempotencyStore

    gateway = ToolGateway(
        registry,
        idempotency_store=SqliteIdempotencyStore(work_dir / "idempotency.sqlite"),
        audit_logger=AuditLogger(work_dir / "audit.jsonl"),
        approval_verifier=approval_verifier,
        max_retries=0,
    )
    return TaskToolkit(
        tools=tools,
        registry=registry,
        gateway=gateway,
        expected_approval=expected,
        write_calls=write_calls,
    )


def _tool_error_layers(toolkit: TaskToolkit) -> list[ErrorLayer]:
    layers: list[ErrorLayer] = []
    for record in toolkit.gateway.metrics.records:
        if record.error_layer is not None:
            layers.append(record.error_layer)
    return layers


def _duplicate_tool_calls(toolkit: TaskToolkit) -> int:
    """Count replayed duplicate executions; single-process runs do not replay."""

    duplicates = 0
    seen: set[tuple[str, str]] = set()
    for record in toolkit.gateway.metrics.records:
        if not record.success:
            continue
        key = (record.name, str(record.metadata.get("params_hash", "")))
        if record.metadata.get("checkpoint_replay") is True and key in seen:
            duplicates += 1
        seen.add(key)
    return duplicates
