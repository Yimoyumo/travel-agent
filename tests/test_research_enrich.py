"""Tests for post-plan Amap itinerary enrichment and return-trip buffers."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any

from graph_support import make_fake_tools, register_tools

from travel_agent.agents.research import ResearchAgent
from travel_agent.agents.research.cost_estimation import (
    build_cost_estimate_query,
    extract_estimated_price,
)
from travel_agent.agents.research.helpers import _find_geocode_evidence
from travel_agent.domain import (
    Budget,
    Candidate,
    CandidateType,
    Capability,
    DateRange,
    ErrorLayer,
    Evidence,
    EvidenceStatus,
    InformationStatus,
    Itinerary,
    ItineraryDay,
    ItineraryItem,
    ItineraryItemType,
    LinkType,
    LocalTransportPreference,
    ResearchTask,
    TravelLeg,
)
from travel_agent.services.transport import analyze_return_buffer
from travel_agent.tools import ToolError, ToolFailure, ToolGateway, ToolRegistry

CST = timezone(timedelta(hours=8))


def _task(
    *,
    local_transport: LocalTransportPreference = LocalTransportPreference.PUBLIC_TRANSIT,
    interests: list[str] | None = None,
) -> ResearchTask:
    return ResearchTask(
        destinations=["杭州"],
        date_range=DateRange(
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 21),
        ),
        origin="上海",
        travelers=2,
        local_transport=local_transport,
        interests=list(interests or []),
        required_capabilities=[],
    )


def _itinerary(
    *,
    last_activity_end_hour: int = 13,
    last_activity_end_minute: int = 30,
) -> Itinerary:
    return Itinerary(
        trip_id="trip-enrich-001",
        revision=1,
        title="杭州 2 日行程",
        origin="上海",
        destinations=["杭州"],
        date_range=DateRange(
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 21),
        ),
        days=[
            ItineraryDay(
                day=1,
                date=date(2026, 12, 20),
                title="第 1 天：杭州",
                items=[
                    ItineraryItem(
                        item_id="outbound-1",
                        kind=ItineraryItemType.TRANSPORT,
                        title="G1 上海→杭州",
                        start_at=datetime(2026, 12, 20, 7, 30, tzinfo=CST),
                        end_at=datetime(2026, 12, 20, 9, 0, tzinfo=CST),
                        city="杭州",
                        location="上海虹桥 06:42 → 杭州东 08:07",
                        provider="12306",
                        external_id="G1",
                        information_status=InformationStatus.LIVE_VERIFIED,
                    ),
                    ItineraryItem(
                        item_id="attraction-1",
                        kind=ItineraryItemType.ATTRACTION,
                        title="西湖",
                        start_at=datetime(2026, 12, 20, 10, 30, tzinfo=CST),
                        end_at=datetime(2026, 12, 20, 12, 30, tzinfo=CST),
                        city="杭州",
                        location="经典湖景",
                        provider="amap",
                        external_id="B0XIHU",
                        information_status=InformationStatus.LIVE_VERIFIED,
                    ),
                    ItineraryItem(
                        item_id="meal-1",
                        kind=ItineraryItemType.MEAL,
                        title="楼外楼",
                        start_at=datetime(2026, 12, 20, 12, 45, tzinfo=CST),
                        end_at=datetime(2026, 12, 20, 13, 45, tzinfo=CST),
                        city="杭州",
                        location="杭帮菜",
                        provider="amap",
                        external_id="B0LOUWAI",
                        information_status=InformationStatus.LIVE_VERIFIED,
                    ),
                    ItineraryItem(
                        item_id="hotel-1",
                        kind=ItineraryItemType.HOTEL,
                        title="西湖酒店",
                        start_at=datetime(2026, 12, 20, 15, 0, tzinfo=CST),
                        end_at=datetime(2026, 12, 20, 15, 30, tzinfo=CST),
                        city="杭州",
                        location="杭州市西湖区北山街1号",
                        provider="fliggy",
                        external_id="hotel-1",
                        information_status=InformationStatus.LIVE_VERIFIED,
                    ),
                ],
            ),
            ItineraryDay(
                day=2,
                date=date(2026, 12, 21),
                title="第 2 天：杭州",
                items=[
                    ItineraryItem(
                        item_id="attraction-2",
                        kind=ItineraryItemType.ATTRACTION,
                        title="灵隐寺",
                        start_at=datetime(2026, 12, 21, 10, 0, tzinfo=CST),
                        end_at=datetime(
                            2026,
                            12,
                            21,
                            last_activity_end_hour,
                            last_activity_end_minute,
                            tzinfo=CST,
                        ),
                        city="杭州",
                        location="古刹",
                        provider="amap",
                        external_id="B0LINGYIN",
                        information_status=InformationStatus.LIVE_VERIFIED,
                    ),
                    ItineraryItem(
                        item_id="return-transport-1",
                        kind=ItineraryItemType.TRANSPORT,
                        title="返程 G1 杭州→上海",
                        start_at=datetime(2026, 12, 21, 14, 39, tzinfo=CST),
                        end_at=datetime(2026, 12, 21, 15, 50, tzinfo=CST),
                        city="杭州",
                        location="杭州东 14:39 → 上海虹桥 15:50",
                        provider="12306",
                        external_id="return:G1",
                        information_status=InformationStatus.LIVE_VERIFIED,
                    ),
                ],
            ),
        ],
        budget=Budget(),
    )


def _poi_responses() -> list[Any]:
    return [
        [
            {
                "id": "B0UNUSED",
                "name": "无关景点",
                "address": "杭州市无关路1号",
                "location": "120.20,30.30",
                "city": "杭州",
            },
            {
                "id": "B0XIHU",
                "name": "西湖",
                "address": "杭州市西湖区龙井路1号",
                "location": "120.13,30.25",
                "city": "杭州",
            },
            {
                "id": "B0LOUWAI",
                "name": "楼外楼",
                "address": "杭州市西湖区孤山路30号",
                "location": "120.14,30.26",
                "city": "杭州",
            },
            {
                "id": "B0LINGYIN",
                "name": "灵隐寺",
                "address": "杭州市西湖区法云弄1号",
                "location": "120.10,30.24",
                "city": "杭州",
            },
        ]
    ]


def _gateway_with_tools(tools: dict[str, Any]) -> ToolGateway:
    return ToolGateway(register_tools(tools), max_retries=0)


async def test_enrich_itinerary_writes_tavily_price_estimate_only() -> None:
    itinerary = _itinerary()
    target = next(
        item for day in itinerary.days for item in day.items if item.item_id == "attraction-2"
    )
    target.cost = 0.0
    target.cost_known = False
    tools = make_fake_tools(
        web_response=[
            {
                "title": "灵隐寺门票价格",
                "url": "https://example.com/lingyin-price",
                "content": "灵隐寺门票价格 45元，飞来峰景区联票另计，请以景区官方为准。",
            }
        ],
    )
    gateway = _gateway_with_tools(tools)
    agent = ResearchAgent(gateway)

    result = await agent.enrich_itinerary(itinerary, _task())

    enriched_target = next(
        item
        for day in result.itinerary.days
        for item in day.items
        if item.item_id == "attraction-2"
    )
    assert enriched_target.cost == 45.0
    assert enriched_target.cost_known is False
    assert any("费用估算" in note and "45" in note for note in enriched_target.notes)
    estimated_budget = result.itinerary.budget
    assert estimated_budget.estimated_total > 0
    assert estimated_budget.reference_total >= estimated_budget.estimated_total
    assert enriched_target.evidence_ids
    estimate_evidence = next(
        item
        for item in result.evidence
        if item.evidence_id in enriched_target.evidence_ids and item.capability is Capability.WEB
    )
    assert estimate_evidence.source_url == "https://example.com/lingyin-price"
    assert tools["search-web"].call_count == 1


async def test_enrich_itinerary_reuses_existing_web_price_evidence() -> None:
    itinerary = _itinerary()
    target = next(
        item for day in itinerary.days for item in day.items if item.item_id == "attraction-1"
    )
    target.cost = 0.0
    target.cost_known = False
    existing = Evidence(
        evidence_id="ev-web-xihu-price",
        provider="tavily",
        capability=Capability.WEB,
        query="西湖 门票价格",
        fetched_at=datetime(2026, 12, 18, tzinfo=UTC),
        status=EvidenceStatus.LIVE,
        data={
            "title": "西湖门票",
            "content": "西湖景区免费开放，雷峰塔门票价格 40元。",
        },
        title="西湖门票",
        source_url="https://example.com/xihu-price",
    )
    tools = make_fake_tools(web_response=[])
    gateway = _gateway_with_tools(tools)
    agent = ResearchAgent(gateway)

    result = await agent.enrich_itinerary(itinerary, _task(), evidence=[existing])

    enriched_target = next(
        item
        for day in result.itinerary.days
        for item in day.items
        if item.item_id == "attraction-1"
    )
    assert enriched_target.cost_known is False
    assert enriched_target.cost == 40.0
    assert "ev-web-xihu-price" in enriched_target.evidence_ids
    assert tools["search-web"].call_count == 0


def test_cost_estimation_price_extraction_and_query() -> None:
    assert extract_estimated_price("灵隐寺门票价格 45元") == 45.0
    assert extract_estimated_price("二等座参考价 ¥73") == 73.0
    assert extract_estimated_price("2026年12月20日开放，无价格信息") is None
    item = ItineraryItem(
        item_id="attraction-1",
        kind=ItineraryItemType.ATTRACTION,
        title="灵隐寺",
        start_at=datetime(2026, 12, 20, 10, 0, tzinfo=CST),
        city="杭州",
        information_status=InformationStatus.LIVE_VERIFIED,
        cost_known=False,
    )
    assert "灵隐寺" in build_cost_estimate_query(item, city="杭州")
    assert "门票价格" in build_cost_estimate_query(item, city="杭州")


async def test_enrich_itinerary_binds_final_items_and_builds_transit_legs() -> None:
    tools = make_fake_tools(poi_responses=_poi_responses())
    gateway = _gateway_with_tools(tools)
    agent = ResearchAgent(gateway)

    result = await agent.enrich_itinerary(_itinerary(), _task(interests=["美食", "博物馆"]))

    enriched = result.itinerary
    items_by_id = {item.item_id: item for day in enriched.days for item in day.items}
    xihu = items_by_id["attraction-1"]
    assert xihu.longitude == 120.13
    assert xihu.latitude == 30.25
    assert xihu.location == "杭州市西湖区龙井路1号"
    assert xihu.map_url is not None
    assert xihu.map_url.startswith("amapuri://navi")
    assert xihu.map_url != xihu.action_url

    evidence_by_id = {item.evidence_id: item for item in result.evidence}
    linked_capabilities = {
        evidence_by_id[eid].capability for eid in xihu.evidence_ids if eid in evidence_by_id
    }
    assert Capability.POI_DETAIL in linked_capabilities
    assert Capability.NAV_LINK in linked_capabilities
    assert any(
        item.capability is Capability.POI_DETAIL and item.data.get("id") == "B0XIHU"
        for item in result.evidence
    )
    assert any(item.capability is Capability.NAV_LINK for item in result.evidence)
    assert any(item.capability is Capability.ROUTE for item in result.evidence)
    assert any(item.capability is Capability.TAXI_LINK for item in result.evidence)
    assert any(item.capability is Capability.GEOCODE for item in result.evidence)
    assert any(item.capability is Capability.NEARBY for item in result.evidence)
    assert any(item.capability is Capability.PERSONAL_MAP for item in result.evidence)

    detail_ids = [params["poi_id"] for params, _context in tools["get-poi-detail"].calls]
    assert set(detail_ids) == {"B0XIHU", "B0LOUWAI", "B0LINGYIN"}
    assert "B0UNUSED" not in detail_ids

    geocode_addresses = [params["address"] for params, _context in tools["geocode-address"].calls]
    assert "杭州东" in geocode_addresses
    assert "杭州市西湖区北山街1号" in geocode_addresses

    day_one_legs = enriched.days[0].transit_legs
    assert day_one_legs
    station_leg = day_one_legs[0]
    assert station_leg.from_name == "杭州东"
    assert station_leg.to_name == "西湖"
    assert station_leg.mode == "bus"
    assert station_leg.distance_meters == 3200.0
    assert station_leg.duration_minutes == 15.0
    assert station_leg.status == "live"
    assert station_leg.evidence_ids
    assert station_leg.taxi_url is not None
    assert station_leg.taxi_url.startswith("amapuri://drive/taketaxi")
    assert day_one_legs[-1].to_name == "西湖酒店"
    assert enriched.days[1].transit_legs
    assert enriched.days[1].transit_legs[-1].to_name == "杭州东"

    route_calls = [params for params, _context in tools["search-route"].calls]
    assert any(
        params["destination"]["name"] == "西湖"
        and params["destination"]["lng"] == 120.13
        and params["destination"]["lat"] == 30.25
        and params["mode"] == "bus"
        for params in route_calls
    )

    nav_calls = [params for params, _context in tools["create-nav-link"].calls]
    assert any(params["lon"] == 120.13 and params["lat"] == 30.25 for params in nav_calls)

    assert enriched.personal_map_url is not None
    assert enriched.personal_map_url.startswith("amapuri://workInAmap")
    personal_params = tools["create-personal-map"].calls[0][0]
    assert personal_params["org_name"] == "杭州 2 日行程"
    point_ids = {
        point["poiId"] for line in personal_params["line_list"] for point in line["pointInfoList"]
    }
    assert point_ids == {"B0XIHU", "B0LOUWAI", "B0LINGYIN"}
    assert len(personal_params["line_list"]) == 2

    nearby_params = tools["search-nearby"].calls[0][0]
    assert nearby_params["keyword"] == "美食"
    assert nearby_params["radius"] == 2000
    assert nearby_params["location"] == "120.15,30.28"

    assert not any("返程前时间偏紧" in risk for risk in enriched.risks)
    assert result.warnings == []


async def test_enrich_reuses_existing_detail_evidence_without_duplicate_call() -> None:
    tools = make_fake_tools(poi_responses=_poi_responses())
    gateway = _gateway_with_tools(tools)
    itinerary = _itinerary()
    selected = (
        itinerary.days[0]
        .items[1]
        .model_copy(
            update={
                "item_id": "selected-poi",
                "title": "灵隐寺",
                "location": None,
                "external_id": "B0LINGYIN",
                "latitude": None,
                "longitude": None,
            }
        )
    )
    single_day = Itinerary(
        trip_id="trip-single",
        revision=1,
        title="杭州一日",
        origin="上海",
        destinations=["杭州"],
        days=[
            ItineraryDay(
                day=1,
                date=date(2026, 12, 20),
                title="第 1 天：杭州",
                items=[selected],
            )
        ],
        budget=Budget(),
    )
    existing_detail = Evidence(
        evidence_id="ev-existing-detail",
        provider="amap",
        capability=Capability.POI_DETAIL,
        query="B0LINGYIN",
        fetched_at=datetime.now(UTC),
        ttl=3600,
        status=EvidenceStatus.LIVE,
        data={
            "id": "B0LINGYIN",
            "name": "灵隐寺",
            "address": "杭州市西湖区法云弄1号",
            "location": "120.10,30.24",
            "city": "杭州",
        },
        title="灵隐寺",
        link_type=LinkType.NONE,
    )

    result = await ResearchAgent(gateway).enrich_itinerary(
        single_day,
        _task(interests=["景点"]),
        evidence=[existing_detail],
    )

    item = result.itinerary.days[0].items[0]
    assert tools["get-poi-detail"].call_count == 0
    assert item.longitude == 120.10
    assert item.latitude == 30.24
    assert "ev-existing-detail" in item.evidence_ids
    assert any(evidence.evidence_id == "ev-existing-detail" for evidence in result.evidence)


async def test_enrich_binds_actual_itinerary_item_regardless_of_candidate_order() -> None:
    tools = make_fake_tools(poi_responses=_poi_responses())
    gateway = _gateway_with_tools(tools)
    selected = ItineraryItem(
        item_id="selected-anyway",
        kind=ItineraryItemType.ATTRACTION,
        title="灵隐寺",
        start_at=datetime(2026, 12, 20, 10, 0, tzinfo=CST),
        end_at=datetime(2026, 12, 20, 12, 0, tzinfo=CST),
        city="杭州",
        provider="amap",
        external_id="B0LINGYIN",
        information_status=InformationStatus.LIVE_VERIFIED,
    )
    itinerary = Itinerary(
        trip_id="trip-order-independent",
        revision=1,
        title="顺序无关测试",
        origin="上海",
        destinations=["杭州"],
        days=[
            ItineraryDay(
                day=1,
                date=date(2026, 12, 20),
                title="第 1 天：杭州",
                items=[selected],
            )
        ],
        budget=Budget(),
    )
    candidates = [
        Candidate(
            provider="amap",
            external_id="B0UNUSED",
            category=CandidateType.ATTRACTION,
            name="无关景点",
            information_status=InformationStatus.LIVE_VERIFIED,
            evidence_ids=["ev-unused"],
        ),
        Candidate(
            provider="amap",
            external_id="B0LINGYIN",
            category=CandidateType.ATTRACTION,
            name="灵隐寺",
            information_status=InformationStatus.LIVE_VERIFIED,
            evidence_ids=["ev-lingyin"],
        ),
    ]

    result = await ResearchAgent(gateway).enrich_itinerary(
        itinerary,
        _task(),
        candidates=list(reversed(candidates)),
    )

    detail_ids = [params["poi_id"] for params, _context in tools["get-poi-detail"].calls]
    assert detail_ids == ["B0LINGYIN"]
    enriched_item = result.itinerary.days[0].items[0]
    assert enriched_item.longitude == 120.10
    assert enriched_item.latitude == 30.24
    assert enriched_item.location == "杭州市西湖区法云弄1号"


async def test_enrich_flags_tight_return_buffer_and_adds_risks() -> None:
    tools = make_fake_tools(poi_responses=_poi_responses())
    tools["search-route"].default_response = lambda params, context: [
        {
            "id": "route-tight",
            "name": "机场专线",
            "distance": 6000,
            "duration": 3600,
            "mode": params.get("mode", "driving"),
        }
    ]

    result = await ResearchAgent(_gateway_with_tools(tools)).enrich_itinerary(
        _itinerary(last_activity_end_hour=13, last_activity_end_minute=30),
        _task(interests=["美食"]),
    )

    enriched = result.itinerary
    last_day = enriched.days[-1]
    assert last_day.transit_legs
    assert last_day.transit_legs[-1].duration_minutes == 60.0
    assert any("返程前时间偏紧" in risk for risk in enriched.risks)
    assert any("返程前时间偏紧" in pending for pending in enriched.pending_confirmations)
    reminder = next(risk for risk in enriched.risks if "返程前时间偏紧" in risk)
    assert "13:30" in reminder
    assert "14:39" in reminder
    assert "69" in reminder
    assert "60" in reminder
    assert "30" in reminder

    info = analyze_return_buffer(enriched)
    assert info is not None
    assert info.is_tight is True
    assert info.route_duration_minutes == 60.0
    assert info.gap_minutes == 69.0


def test_analyze_return_buffer_sufficient_and_unknown_route_duration() -> None:
    itinerary = _itinerary()
    last_day = itinerary.days[-1]
    return_item = last_day.items[-1]
    last_day.transit_legs = [
        TravelLeg(
            from_item_id="attraction-2",
            to_item_id=return_item.item_id,
            from_name="灵隐寺",
            to_name="杭州东",
            mode="bus",
            duration_minutes=15.0,
            evidence_ids=["ev-route"],
            status="live",
        )
    ]

    info = analyze_return_buffer(itinerary)
    assert info is not None
    assert info.is_tight is False
    assert "已预留约 69 分钟" in info.message

    last_day.transit_legs = []
    unknown_gap = _itinerary(
        last_activity_end_hour=14,
        last_activity_end_minute=15,
    )
    unknown_info = analyze_return_buffer(unknown_gap)
    assert unknown_info is not None
    assert unknown_info.is_tight is True
    assert unknown_info.route_duration_minutes is None
    assert "返程前时间偏紧" in unknown_info.message
    assert "到站交通耗时待确认" in unknown_info.message


async def test_enrich_missing_tools_records_warnings_without_crashing() -> None:
    gateway = ToolGateway(ToolRegistry(), max_retries=0)

    result = await ResearchAgent(gateway).enrich_itinerary(_itinerary(), _task())

    enriched = result.itinerary
    assert result.evidence == []
    assert enriched.personal_map_url is None
    assert all(not day.transit_legs for day in enriched.days)
    first_item = enriched.days[0].items[1]
    assert first_item.longitude is None
    assert first_item.latitude is None
    assert first_item.map_url is None
    assert result.warnings
    assert any("缺少可验证的市内交通段" in warning for warning in result.warnings)
    for warning in result.warnings:
        assert warning in enriched.risks
        assert warning in enriched.pending_confirmations


async def test_enrich_tool_failures_record_warnings_and_continue() -> None:
    tools = make_fake_tools(poi_responses=_poi_responses())
    failure = ToolFailure(
        ToolError(
            layer=ErrorLayer.EXECUTION,
            code="upstream_down",
            message="模拟上游失败",
            retryable=False,
        )
    )
    tools["get-poi-detail"].default_response = failure
    tools["search-route"].default_response = failure
    gateway = _gateway_with_tools(tools)
    itinerary = _itinerary()
    item = (
        itinerary.days[0]
        .items[1]
        .model_copy(
            update={
                "location": None,
                "latitude": 30.25,
                "longitude": 120.13,
            }
        )
    )
    itinerary.days[0].items[1] = item

    result = await ResearchAgent(gateway).enrich_itinerary(itinerary, _task())

    enriched = result.itinerary
    assert any("高德 POI 详情获取失败" in warning for warning in result.warnings)
    assert any("路线查询失败" in warning for warning in result.warnings)
    assert any("高德 POI 详情获取失败" in risk for risk in enriched.risks)
    assert any("路线查询失败" in pending for pending in enriched.pending_confirmations)
    assert all(not day.transit_legs for day in enriched.days)
    enriched_item = enriched.days[0].items[1]
    assert enriched_item.item_id == "attraction-1"
    assert enriched_item.map_url is not None
    assert enriched_item.map_url.startswith("amapuri://navi")
    assert enriched.personal_map_url is not None


def test_find_geocode_evidence_prefers_poi_level_query_match_over_coarse_city() -> None:
    wrong = Evidence(
        evidence_id="ev-geo-wrong",
        provider="amap",
        capability=Capability.GEOCODE,
        query='maps_geo {"address": "杭州西站", "city": "杭州"}',
        status=EvidenceStatus.LIVE,
        data={
            "city": "杭州市",
            "level": "公交地铁站点",
            "location": "120.093170,30.262826",
        },
    )
    coarse = Evidence(
        evidence_id="ev-geo-coarse",
        provider="amap",
        capability=Capability.GEOCODE,
        query='maps_geo {"address": "杭州西", "city": "杭州"}',
        status=EvidenceStatus.LIVE,
        data={
            "city": "杭州市",
            "level": "市",
            "location": "120.209903,30.246566",
        },
    )
    correct = Evidence(
        evidence_id="ev-geo-correct",
        provider="amap",
        capability=Capability.GEOCODE,
        query='maps_geo {"address": "杭州西站", "city": "杭州"}',
        status=EvidenceStatus.LIVE,
        data={
            "city": "杭州市",
            "level": "兴趣点",
            "location": "119.986781,30.297932",
        },
    )

    found = _find_geocode_evidence([wrong, coarse, correct], "杭州西", "杭州")

    assert found is not None
    assert found.evidence_id == "ev-geo-correct"


async def test_enrich_retries_coarse_station_geocode_with_suffix_and_builds_return_leg() -> None:
    tools = make_fake_tools(poi_responses=_poi_responses())

    def geocode_response(params: dict[str, Any], context: Any) -> Any:
        del context
        address = str(params.get("address") or "")
        if address == "杭州西":
            return [
                {
                    "name": "杭州市",
                    "location": "120.209903,30.246566",
                    "city": "杭州",
                    "level": "市",
                }
            ]
        if address == "杭州西站":
            return [
                {
                    "name": "杭州西站",
                    "location": "119.986781,30.297932",
                    "city": "杭州",
                    "level": "兴趣点",
                }
            ]
        return [
            {
                "name": address,
                "address": address,
                "location": "120.15,30.28",
                "city": "杭州",
            }
        ]

    tools["geocode-address"].default_response = geocode_response
    itinerary = _itinerary()
    return_item = (
        itinerary.days[1]
        .items[-1]
        .model_copy(
            update={
                "location": "杭州西 14:39 → 上海南 15:50",
                "longitude": None,
                "latitude": None,
            }
        )
    )
    itinerary.days[1].items[-1] = return_item

    result = await ResearchAgent(_gateway_with_tools(tools)).enrich_itinerary(
        itinerary,
        _task(),
    )

    enriched_return = result.itinerary.days[1].items[-1]
    assert enriched_return.longitude == 119.986781
    assert enriched_return.latitude == 30.297932
    geocode_addresses = [params["address"] for params, _context in tools["geocode-address"].calls]
    assert "杭州西" in geocode_addresses
    assert "杭州西站" in geocode_addresses
    assert any(
        leg.to_item_id == enriched_return.item_id for leg in result.itinerary.days[1].transit_legs
    )
    assert not any("坐标解析失败" in warning for warning in result.warnings)
    assert not any("缺少可验证的市内交通段" in warning for warning in result.warnings)


async def test_enrich_uses_destination_city_for_return_station_geocode_reuse() -> None:
    tools = make_fake_tools(poi_responses=_poi_responses())
    itinerary = _itinerary()
    return_item = (
        itinerary.days[1]
        .items[-1]
        .model_copy(
            update={
                "location": "杭州西 14:39 → 上海南 15:50",
                "city": "上海",
                "longitude": None,
                "latitude": None,
            }
        )
    )
    itinerary.days[1].items[-1] = return_item
    west_station = Evidence(
        evidence_id="ev-geo-west-station",
        provider="amap",
        capability=Capability.GEOCODE,
        query='maps_geo {"address": "杭州西站", "city": "杭州"}',
        fetched_at=datetime.now(UTC),
        ttl=3600,
        status=EvidenceStatus.LIVE,
        data={
            "city": "杭州市",
            "level": "兴趣点",
            "location": "119.986781,30.297932",
        },
    )

    result = await ResearchAgent(_gateway_with_tools(tools)).enrich_itinerary(
        itinerary,
        _task(),
        evidence=[west_station],
    )

    enriched_return = result.itinerary.days[1].items[-1]
    assert enriched_return.longitude == 119.986781
    assert enriched_return.latitude == 30.297932
    assert any(
        leg.to_item_id == enriched_return.item_id for leg in result.itinerary.days[1].transit_legs
    )
    assert not any("坐标解析失败" in warning for warning in result.warnings)
    assert not any("缺少可验证的市内交通段" in warning for warning in result.warnings)
    geocode_calls = [params for params, _context in tools["geocode-address"].calls]
    assert not any(params.get("address") == "杭州西" for params in geocode_calls)
