"""Fixed evaluation scenarios and fake tool wiring."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote

from travel_agent.domain.enums import Capability, ErrorLayer, EvidenceStatus
from travel_agent.domain.models import TravelRequest, utc_now
from travel_agent.evaluation.dataset import EvalTask
from travel_agent.evaluation.runner_models import ScenarioData, TaskToolkit
from travel_agent.tools import (
    FakeTool,
    ToolContext,
    ToolError,
    ToolFailure,
    ToolGateway,
    ToolRegistry,
    make_fake_tool,
    register_write_tool,
)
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


def _scenario_for(task: EvalTask, request: TravelRequest) -> ScenarioData:
    dest = request.constraints.destinations[0] if request.constraints.destinations else "目的地"
    origin = request.constraints.origin or "出发地"
    budget = (
        request.constraints.budget_range.max_amount
        if request.constraints.budget_range is not None
        else 5000.0
    )
    coords = (120.15, 30.28)
    if task.id == "normal-01":
        return ScenarioData(
            destination=dest,
            train_responses=[[_train("train-g2", "G2", f"G2 {origin}→{dest}", 553, dest)]],
            poi_responses=[
                [
                    _poi("bj-gugong", "故宫", 60, dest, lng=116.397, lat=39.918,
                         opening_hours="08:30-17:00"),
                    _poi("bj-hutong", "南锣鼓巷", 0, dest, lng=116.403, lat=39.937),
                    _poi("bj-tiantan", "天坛", 34, dest, lng=116.410, lat=39.882),
                ]
            ],
            hotel_responses=[
                [
                    _hotel("bj-qianmen", "前门酒店", 800, dest),
                    _hotel("bj-wangfujing", "王府井客栈", 900, dest),
                ]
            ],
        )
    if task.id == "normal-02":
        return ScenarioData(
            destination=dest,
            train_responses=[[_train("train-g7301", "G7301", f"G7301 {origin}→{dest}", 73, dest)]],
            poi_responses=[
                [
                    _poi("hz-xihu", "西湖", 0, dest, lng=120.15, lat=30.25),
                    _poi("hz-lingyin", "灵隐寺", 45, dest, lng=120.10, lat=30.24),
                ]
            ],
            hotel_responses=[
                [
                    _hotel("hz-hubin", "湖滨酒店", 420, dest),
                    _hotel("hz-xihu", "西湖酒店", 480, dest),
                ]
            ],
        )
    if task.id == "normal-03":
        return ScenarioData(
            destination=dest,
            train_responses=[[_train("train-g8501", "G8501", f"G8501 {origin}→{dest}", 154, dest)]],
            poi_responses=[
                [
                    _poi("cd-kuanzhai", "宽窄巷子", 0, dest, lng=104.05, lat=30.66),
                    _poi("cd-wuhouci", "武侯祠", 50, dest, lng=104.04, lat=30.64),
                    _poi("cd-jinli", "锦里", 0, dest, lng=104.04, lat=30.64),
                ]
            ],
            hotel_responses=[[_hotel("cd-chunxi", "春熙路酒店", 600, dest)]],
        )
    if task.id == "normal-04":
        return ScenarioData(
            destination=dest,
            train_responses=[[_train("train-g1901", "G1901", f"G1901 {origin}→{dest}", 229, dest)]],
            poi_responses=[
                [
                    _poi("xa-bingmayong", "兵马俑", 120, dest, lng=109.27, lat=34.38,
                         opening_hours="08:30-17:00"),
                    _poi("xa-chengqiang", "西安城墙", 54, dest, lng=108.94, lat=34.26),
                    _poi("xa-dayanta", "大雁塔", 40, dest, lng=108.96, lat=34.22),
                ]
            ],
            hotel_responses=[[_hotel("xa-zhonglou", "钟楼酒店", 650, dest)]],
        )
    if task.id == "normal-05":
        return ScenarioData(
            destination=dest,
            train_responses=[[_train("train-d6201", "D6201", f"D6201 {origin}→{dest}", 85, dest)]],
            poi_responses=[
                [
                    _poi("xm-gulangyu", "鼓浪屿", 35, dest, lng=118.07, lat=24.45),
                    _poi("xm-huandao", "环岛路", 0, dest, lng=118.12, lat=24.44),
                ]
            ],
            hotel_responses=[[_hotel("xm-haibian", "海边酒店", 480, dest)]],
        )
    if task.id == "backedge-01":
        return ScenarioData(
            destination=dest,
            train_responses=[[_train("train-g7301", "G7301", f"G7301 {origin}→{dest}", 73, dest)]],
            poi_responses=[
                [
                    _poi("hz-xihu", "西湖", 0, dest, lng=120.15, lat=30.25),
                    _poi("hz-lingyin", "灵隐寺", 45, dest, lng=120.10, lat=30.24),
                    _poi("hz-songcheng", "宋城", 300, dest, lng=120.09, lat=30.17),
                ]
            ],
            hotel_responses=[
                [_hotel("hz-lux", "西湖奢华酒店", 1200, dest)],
                [_hotel("hz-eco", "经济型酒店", 500, dest)],
            ],
        )
    if task.id == "backedge-02":
        good = [_train("train-g7001", "G7001", f"G7001 {origin}→{dest}", 134, dest)]
        return ScenarioData(
            destination=dest,
            train_responses=[_fail_302, _fail_302, _fail_302, _fail_302, good, good],
            train_max_retries=1,
            poi_responses=[
                [
                    _poi("nj-zhongshan", "中山陵", 0, dest, lng=118.85, lat=32.06),
                    _poi("nj-fuzimiao", "夫子庙", 0, dest, lng=118.79, lat=32.02),
                    _poi("nj-zongtongfu", "总统府", 35, dest, lng=118.80, lat=32.04),
                ]
            ],
            hotel_responses=[[_hotel("nj-xinjiekou", "新街口酒店", 500, dest)]],
        )
    if task.id == "backedge-03":
        return ScenarioData(
            destination=dest,
            train_responses=[[_train("train-g7002", "G7002", f"G7002 {origin}→{dest}", 140, dest)]],
            poi_responses=[
                [
                    _poi("nj-museum", "南京博物院", 0, dest, lng=118.82, lat=32.04,
                         opening_hours="09:00-11:00"),
                    _poi("nj-zongtongfu", "总统府", 35, dest, lng=118.80, lat=32.04,
                         opening_hours="08:30-17:00"),
                    _poi("nj-fuzimiao", "夫子庙", 0, dest, lng=118.79, lat=32.02,
                         opening_hours="09:00-22:00"),
                ],
                [
                    _poi("nj-zhongshanling", "中山陵", 0, dest, lng=118.85, lat=32.06,
                         opening_hours="08:30-17:00"),
                    _poi("nj-liuchao", "六朝博物馆", 0, dest, lng=118.81, lat=32.04,
                         opening_hours="09:00-17:00"),
                ],
            ],
            hotel_responses=[[_hotel("nj-jinling", "金陵酒店", 450, dest)]],
        )
    if task.id == "backedge-04":
        return ScenarioData(
            destination=dest,
            train_responses=[[_train("train-g2", "G2", f"G2 {origin}→{dest}", 553, dest)]],
            poi_responses=[
                [
                    _poi("bj-gugong", "故宫", 60, dest, lng=116.397, lat=39.918,
                         opening_hours="08:30-17:00"),
                    _poi("bj-hutong", "胡同", 0, dest, lng=116.403, lat=39.937),
                    _poi("bj-tiantan", "天坛", 34, dest, lng=116.410, lat=39.882),
                ]
            ],
            hotel_responses=[
                [_hotel("bj-lux", "王府井豪华酒店", 5000, dest)],
                [_hotel("bj-budget", "前门经济酒店", 500, dest)],
            ],
        )
    if task.id == "negative-03":
        return ScenarioData(
            destination=dest,
            train_responses=[[_train("train-z164", "Z164", f"Z164 {origin}→{dest}", 1200, dest)]],
            poi_responses=[
                [
                    _poi("ls-budala", "布达拉宫", 200, dest, lng=91.12, lat=29.66,
                         opening_hours="09:00-17:00"),
                    _poi("ls-dazhaosi", "大昭寺", 85, dest, lng=91.13, lat=29.65),
                    _poi("ls-bakuo", "八廓街", 0, dest, lng=91.13, lat=29.65),
                ]
            ],
            hotel_responses=[[_hotel("ls-hotel", "拉萨酒店", max(800.0, budget), dest)]],
        )
    return ScenarioData(
        destination=dest,
        train_responses=[[_train("train-generic", "G100", f"G100 {origin}→{dest}", 200, dest)]],
        poi_responses=[
            [
                _poi("generic-1", f"{dest}博物馆", 0, dest, lng=coords[0], lat=coords[1]),
                _poi("generic-2", f"{dest}老街", 30, dest, lng=coords[0] + 0.01, lat=coords[1]),
            ]
        ],
        hotel_responses=[[_hotel("generic-hotel", f"{dest}酒店", 400, dest)]],
    )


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


__all__ = [
    "ScenarioData",
    "TaskToolkit",
    "build_task_toolkit",
]
