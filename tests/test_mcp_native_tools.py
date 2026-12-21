"""Tests for native MCP tool registration and ReAct native schema usage."""

from __future__ import annotations

from typing import Any

from mcp_test_helpers import FIXED_NOW, FakeMCPClient, FakeMCPTool, _object_schema
from test_llm_integration import FakeChatModel

from travel_agent.agents.react import (
    BoundedToolLoop,
    ReactAction,
    ReactActionType,
    ReactPolicy,
    format_tools_for_prompt,
)
from travel_agent.agents.research import _PlannedCall
from travel_agent.agents.research.normalization import normalize_result
from travel_agent.domain.enums import Capability, ToolSource
from travel_agent.domain.models import Candidate, Evidence
from travel_agent.tools import (
    SideEffectLevel,
    ToolContext,
    ToolGateway,
    ToolRegistry,
    make_fake_tool,
)
from travel_agent.tools.mcp.adapter import MCPToolAdapter


def _fliggy_hotel_tool() -> FakeMCPTool:
    return FakeMCPTool(
        "search_hotel",
        _object_schema(
            {
                "dest_name": {
                    "type": "string",
                    "description": "目的地，支持国家/省/市/区",
                },
                "key_words": {"type": "string", "description": "品牌/酒店名/商圈关键词"},
                "hotel_bed_types": {"type": "string", "description": "大床房/双床房/多床房"},
                "check_in_date": {"type": "string", "description": "入住日期 YYYY-MM-DD"},
                "check_out_date": {"type": "string", "description": "退房日期 YYYY-MM-DD"},
            },
            ["dest_name"],
        ),
        description="按目的地搜索酒店，支持床型筛选",
        responses=[
            {
                "message": "success",
                "data": {
                    "itemList": [
                        {
                            "shId": "50034499",
                            "name": "锐德特酒店(杭州萧山人民路地铁站店)",
                            "address": "金家桥路51号",
                            "price": "¥25",
                            "detailUrl": "https://router.feizhu.com/hotel/50034499",
                            "latitude": "30.163445",
                            "longitude": "120.275345",
                            "star": "舒适型",
                        }
                    ]
                },
            }
        ],
    )


def _normalizer(
    capability: Capability,
    tool_name: str,
    params: dict[str, Any],
    data: Any,
    cache_hit: bool,
    query_text: str,
) -> tuple[list[Evidence], list[Candidate], list[str]]:
    call = _PlannedCall(capability=capability, tool_name=tool_name, params=params)
    return normalize_result(call, data, cache_hit, query_text)


async def test_discovery_registers_native_mcp_tools_with_native_schema() -> None:
    hotel_tool = _fliggy_hotel_tool()
    marriott_tool = FakeMCPTool(
        "search_marriott_hotel",
        _object_schema(
            {
                "dest_name": {"type": "string"},
                "check_in_date": {"type": "string"},
                "check_out_date": {"type": "string"},
            },
            ["dest_name"],
        ),
        description="搜索万豪集团旗下酒店",
    )
    write_tool = FakeMCPTool(
        "book_hotel",
        _object_schema({"dest_name": {"type": "string"}}, ["dest_name"]),
        description="预订酒店（写操作）",
    )
    client = FakeMCPClient(
        {"fliggy": [hotel_tool, marriott_tool, write_tool]},
    )
    registry = ToolRegistry()
    adapter = MCPToolAdapter(
        client,
        server_names=["fliggy"],
        now=lambda: FIXED_NOW,
        native_registry=registry,
    )

    discovery = await adapter.discover()

    hotel_bindings = discovery.bindings[Capability.HOTEL]
    assert [binding.tool_name for binding in hotel_bindings] == ["search_hotel"]
    assert registry.find("search_hotel") is not None
    assert registry.find("search_marriott_hotel") is None
    assert registry.find("book_hotel") is None
    assert any("疑似写操作" in warning for warning in discovery.warnings)

    registered = registry.find("search_hotel")
    assert registered is not None
    spec = registered.spec
    assert spec.source is ToolSource.MCP_NATIVE
    assert spec.capability is Capability.HOTEL
    assert spec.side_effect is SideEffectLevel.READ
    assert spec.parameters_schema == hotel_tool.input_schema
    assert "按目的地搜索酒店" in spec.description
    assert "provider=fliggy" in spec.description

    gateway = ToolGateway(registry, max_retries=0)
    native_params = {
        "dest_name": "杭州",
        "check_in_date": "2026-12-20",
        "check_out_date": "2026-12-22",
        "hotel_bed_types": "大床房,双床房",
    }
    result = await gateway.execute(
        "search_hotel",
        native_params,
        ToolContext(node="research"),
    )

    assert result.success is True
    assert result.data["provider"] == "fliggy"
    assert hotel_tool.calls == [native_params]
    candidate = result.data["candidates"][0]
    assert candidate["external_id"] == "50034499"
    assert candidate["price"] == 25.0
    assert candidate["data"]["price_basis"] == "lowest_room_type_price"
    assert "search_hotel" in result.data["query"]
    assert "大床房,双床房" in result.data["query"]


async def test_react_loop_uses_native_mcp_schema_and_prefers_it_over_canonical() -> None:
    hotel_tool = _fliggy_hotel_tool()
    client = FakeMCPClient({"fliggy": [hotel_tool]})
    registry = ToolRegistry()
    canonical_tool = make_fake_tool(
        name="search-hotels",
        capability=Capability.HOTEL,
        properties={"city": {"type": "string"}},
        required=["city"],
        default_response={"hotels": []},
        max_retries=0,
    )
    registry.register(canonical_tool.spec, canonical_tool)
    save_tool = make_fake_tool(
        name="save-itinerary",
        side_effect=SideEffectLevel.WRITE,
        properties={"trip_id": {"type": "string"}},
        required=["trip_id"],
        default_response={"saved": True},
        max_retries=0,
    )
    registry.register(save_tool.spec, save_tool)
    adapter = MCPToolAdapter(
        client,
        server_names=["fliggy"],
        now=lambda: FIXED_NOW,
        native_registry=registry,
    )
    await adapter.discover()
    gateway = ToolGateway(registry, max_retries=0)
    model = FakeChatModel(
        responses=[
            ReactAction(
                action=ReactActionType.TOOL_CALL,
                tool_name="search_hotel",
                params={
                    "dest_name": "杭州",
                    "check_in_date": "2026-12-20",
                    "check_out_date": "2026-12-22",
                    "hotel_bed_types": "大床房,双床房",
                },
                reason="使用 MCP 原生酒店工具查询",
            ),
            ReactAction(action=ReactActionType.FINISH, reason="已获得酒店证据"),
        ]
    )
    policy = ReactPolicy(
        max_steps=3,
        max_tool_calls=2,
        timeout_seconds=10.0,
        allowed_capabilities=[Capability.HOTEL],
    )
    loop = BoundedToolLoop(
        gateway=gateway,
        model=model,
        policy=policy,
        normalizer=_normalizer,
        node="research",
    )

    outcome = await loop.run(
        goal="补齐酒店",
        gaps=["缺少酒店"],
        build_prompt=lambda state: (
            format_tools_for_prompt(state.available_tools) + f"|{state.goal}"
        ),
        tool_context=ToolContext(scopes=["travel:read"], node="research"),
    )

    assert outcome.stop_reason == "finished"
    assert outcome.tool_calls == 1
    assert outcome.evidence
    assert outcome.candidates
    assert outcome.candidates[0].external_id == "50034499"
    assert "search_hotel" in model.calls[0]
    assert "hotel_bed_types" in model.calls[0]
    assert "按目的地搜索酒店" in model.calls[0]
    assert "search-hotels" not in model.calls[0]
    assert "save-itinerary" not in model.calls[0]
    assert canonical_tool.call_count == 0
    assert save_tool.call_count == 0
    assert len(hotel_tool.calls) == 1


async def test_native_registration_skips_canonical_only_duplicate_tools() -> None:
    navi = FakeMCPTool(
        "maps_schema_navi",
        _object_schema({"lon": {"type": "string"}, "lat": {"type": "string"}}, ["lon", "lat"]),
        description="导航唤端",
    )
    taxi = FakeMCPTool(
        "maps_schema_take_taxi",
        _object_schema(
            {"dlon": {"type": "string"}, "dlat": {"type": "string"}, "dname": {"type": "string"}},
            ["dlon", "dlat", "dname"],
        ),
        description="打车唤端",
    )
    personal_map = FakeMCPTool(
        "maps_schema_personal_map",
        _object_schema({"orgName": {"type": "string"}}, ["orgName"]),
        description="个性化地图唤端",
    )
    client = FakeMCPClient({"amap": [navi, taxi, personal_map]})
    registry = ToolRegistry()
    adapter = MCPToolAdapter(
        client,
        server_names=["amap"],
        now=lambda: FIXED_NOW,
        native_registry=registry,
    )

    discovery = await adapter.discover()

    assert discovery.bindings[Capability.NAV_LINK][0].tool_name == "maps_schema_navi"
    assert discovery.bindings[Capability.TAXI_LINK][0].tool_name == "maps_schema_take_taxi"
    assert (
        discovery.bindings[Capability.PERSONAL_MAP][0].tool_name == "maps_schema_personal_map"
    )
    assert registry.find("maps_schema_navi") is None
    assert registry.find("maps_schema_take_taxi") is None
    assert registry.find("maps_schema_personal_map") is None


async def test_react_loop_rejects_write_tool_even_when_native_tools_exist() -> None:
    hotel_tool = _fliggy_hotel_tool()
    client = FakeMCPClient({"fliggy": [hotel_tool]})
    registry = ToolRegistry()
    save_tool = make_fake_tool(
        name="save-itinerary",
        side_effect=SideEffectLevel.WRITE,
        properties={"trip_id": {"type": "string"}},
        required=["trip_id"],
        default_response={"saved": True},
        max_retries=0,
    )
    registry.register(save_tool.spec, save_tool)
    adapter = MCPToolAdapter(
        client,
        server_names=["fliggy"],
        now=lambda: FIXED_NOW,
        native_registry=registry,
    )
    await adapter.discover()
    gateway = ToolGateway(registry, max_retries=0)
    model = FakeChatModel(
        responses=[
            ReactAction(
                action=ReactActionType.TOOL_CALL,
                tool_name="save-itinerary",
                params={"trip_id": "trip-1"},
                reason="尝试绕过审批写文件",
            )
        ]
    )
    policy = ReactPolicy(
        max_steps=2,
        max_tool_calls=2,
        timeout_seconds=10.0,
        max_consecutive_failures=1,
        allowed_capabilities=[Capability.HOTEL],
    )
    loop = BoundedToolLoop(
        gateway=gateway,
        model=model,
        policy=policy,
        normalizer=_normalizer,
        node="research",
    )

    outcome = await loop.run(
        goal="补齐酒店",
        gaps=["缺少酒店"],
        build_prompt=lambda state: (
            format_tools_for_prompt(state.available_tools) + f"|{state.goal}"
        ),
    )

    assert outcome.stop_reason == "consecutive_failures"
    assert outcome.tool_calls == 0
    assert save_tool.call_count == 0
    assert "save-itinerary" not in model.calls[0]
    assert "search_hotel" in model.calls[0]
    assert any("未授权" in warning for warning in outcome.warnings)
