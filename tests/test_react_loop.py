"""Tests for the bounded ReAct tool loop and its safety limits."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from test_llm_integration import FakeChatModel

from travel_agent.agents.react import (
    BoundedToolLoop,
    ReactAction,
    ReactActionType,
    ReactPolicy,
    ReactToolInfo,
    format_tools_for_prompt,
)
from travel_agent.domain.enums import Capability, EvidenceStatus
from travel_agent.domain.models import Evidence
from travel_agent.tools import (
    SideEffectLevel,
    ToolContext,
    ToolGateway,
    ToolRegistry,
    make_fake_tool,
)


def _weather_tool(*, side_effect: SideEffectLevel = SideEffectLevel.READ) -> Any:
    return make_fake_tool(
        name="search-weather",
        capability=Capability.WEATHER,
        side_effect=side_effect,
        properties={"city": {"type": "string"}},
        required=["city"],
        default_response={"weather": "晴"},
        max_retries=0,
    )


def _normalizer(counter: dict[str, int]) -> Any:
    def _normalize(
        capability: Capability,
        tool_name: str,
        params: dict[str, Any],
        data: Any,
        cache_hit: bool,
        query_text: str,
    ) -> tuple[list[Evidence], list[Any], list[str]]:
        del cache_hit, query_text
        counter["calls"] = counter.get("calls", 0) + 1
        payload = dict(data) if isinstance(data, Mapping) else {"value": data}
        return (
            [
                Evidence(
                    evidence_id=f"ev-react-{counter['calls']}",
                    provider=tool_name,
                    capability=capability,
                    status=EvidenceStatus.LIVE,
                    data=payload,
                    title=str(params.get("city") or "城市"),
                )
            ],
            [],
            [],
        )

    return _normalize


def _gateway(*tools: Any) -> ToolGateway:
    registry = ToolRegistry()
    for tool in tools:
        registry.register(tool.spec, tool)
    return ToolGateway(registry, max_retries=0)


def _policy(**overrides: Any) -> ReactPolicy:
    values: dict[str, Any] = {
        "max_steps": 3,
        "max_tool_calls": 2,
        "timeout_seconds": 10.0,
        "allowed_capabilities": [Capability.WEATHER],
    }
    values.update(overrides)
    return ReactPolicy(**values)


async def test_bounded_loop_executes_read_tool_then_finishes() -> None:
    tool = _weather_tool()
    model = FakeChatModel(
        responses=[
            ReactAction(
                action=ReactActionType.TOOL_CALL,
                tool_name="search-weather",
                params={"city": "杭州"},
                reason="查询天气",
            ),
            ReactAction(action=ReactActionType.FINISH, reason="证据足够"),
        ]
    )
    loop = BoundedToolLoop(
        gateway=_gateway(tool),
        model=model,
        policy=_policy(),
        normalizer=_normalizer({}),
        node="research",
    )

    outcome = await loop.run(
        goal="补齐天气",
        gaps=["缺少天气"],
        build_prompt=lambda state: f"{state.goal}:{state.remaining_steps}",
        tool_context=ToolContext(scopes=["travel:read"], node="research"),
    )

    assert outcome.stop_reason == "finished"
    assert outcome.tool_calls == 1
    assert outcome.llm_calls == 2
    assert len(outcome.evidence) == 1
    assert outcome.evidence[0].title == "杭州"
    assert len(outcome.steps) == 2
    assert tool.call_count == 1
    assert tool.calls[0][0] == {"city": "杭州"}


async def test_bounded_loop_hides_and_rejects_write_tools() -> None:
    read_tool = _weather_tool()
    write_tool = make_fake_tool(
        name="save-weather",
        capability=Capability.WEATHER,
        side_effect=SideEffectLevel.WRITE,
        properties={"city": {"type": "string"}},
        required=["city"],
        default_response={},
    )
    model = FakeChatModel(
        responses=[
            ReactAction(
                action=ReactActionType.TOOL_CALL,
                tool_name="save-weather",
                params={"city": "杭州"},
                reason="尝试写操作",
            )
        ]
    )
    loop = BoundedToolLoop(
        gateway=_gateway(read_tool, write_tool),
        model=model,
        policy=_policy(max_consecutive_failures=1),
        normalizer=_normalizer({}),
        node="research",
    )

    outcome = await loop.run(
        goal="补齐天气",
        gaps=["缺少天气"],
        build_prompt=lambda state: (
            format_tools_for_prompt(state.available_tools) + f"|{state.goal}"
        ),
    )

    assert outcome.stop_reason == "consecutive_failures"
    assert outcome.tool_calls == 0
    assert read_tool.call_count == 0
    assert write_tool.call_count == 0
    assert "search-weather" in model.calls[0]
    assert "save-weather" not in model.calls[0]
    assert any("未授权" in warning for warning in outcome.warnings)


async def test_bounded_loop_stops_on_duplicate_call() -> None:
    tool = _weather_tool()
    action = ReactAction(
        action=ReactActionType.TOOL_CALL,
        tool_name="search-weather",
        params={"city": "杭州"},
        reason="重复查询",
    )
    model = FakeChatModel(responses=[action, action])
    loop = BoundedToolLoop(
        gateway=_gateway(tool),
        model=model,
        policy=_policy(max_steps=3, max_tool_calls=3),
        normalizer=_normalizer({}),
        node="research",
    )

    outcome = await loop.run(
        goal="补齐天气",
        gaps=["缺少天气"],
        build_prompt=lambda state: state.goal,
    )

    assert outcome.stop_reason == "duplicate_action"
    assert outcome.tool_calls == 1
    assert tool.call_count == 1
    assert any("重复调用" in warning for warning in outcome.warnings)


async def test_bounded_loop_falls_back_on_model_error() -> None:
    tool = _weather_tool()
    model = FakeChatModel(responses=[RuntimeError("model down")])
    loop = BoundedToolLoop(
        gateway=_gateway(tool),
        model=model,
        policy=_policy(),
        normalizer=_normalizer({}),
        node="research",
    )

    outcome = await loop.run(
        goal="补齐天气",
        gaps=["缺少天气"],
        build_prompt=lambda state: state.goal,
    )

    assert outcome.stop_reason == "llm_error"
    assert outcome.evidence == []
    assert outcome.tool_calls == 0
    assert any("回退确定性流程" in warning for warning in outcome.warnings)


async def test_bounded_loop_respects_tool_call_limit() -> None:
    tool = _weather_tool()
    model = FakeChatModel(
        responses=[
            ReactAction(
                action=ReactActionType.TOOL_CALL,
                tool_name="search-weather",
                params={"city": "杭州"},
            ),
            ReactAction(
                action=ReactActionType.TOOL_CALL,
                tool_name="search-weather",
                params={"city": "苏州"},
            ),
        ]
    )
    loop = BoundedToolLoop(
        gateway=_gateway(tool),
        model=model,
        policy=_policy(max_steps=3, max_tool_calls=1),
        normalizer=_normalizer({}),
        node="research",
    )

    outcome = await loop.run(
        goal="补齐天气",
        gaps=["缺少天气"],
        build_prompt=lambda state: state.goal,
    )

    assert outcome.stop_reason == "max_tool_calls"
    assert outcome.tool_calls == 1
    assert outcome.llm_calls == 1
    assert tool.call_count == 1


async def test_bounded_loop_stops_on_timeout_without_llm_call() -> None:
    ticks = iter([0.0, 10.0])
    model = FakeChatModel(responses=[])
    loop = BoundedToolLoop(
        gateway=_gateway(_weather_tool()),
        model=model,
        policy=_policy(timeout_seconds=5.0),
        normalizer=_normalizer({}),
        node="research",
        clock=lambda: next(ticks),
    )

    outcome = await loop.run(
        goal="补齐天气",
        gaps=["缺少天气"],
        build_prompt=lambda state: state.goal,
    )

    assert outcome.stop_reason == "timeout"
    assert outcome.llm_calls == 0
    assert outcome.tool_calls == 0


async def test_bounded_loop_stops_when_tool_returns_no_new_data() -> None:
    tool = _weather_tool()
    existing = Evidence(
        evidence_id="ev-existing",
        provider="search-weather",
        capability=Capability.WEATHER,
        status=EvidenceStatus.LIVE,
        data={"weather": "晴"},
    )

    def _same_normalizer(
        capability: Capability,
        tool_name: str,
        params: dict[str, Any],
        data: Any,
        cache_hit: bool,
        query_text: str,
    ) -> tuple[list[Evidence], list[Any], list[str]]:
        del capability, tool_name, params, data, cache_hit, query_text
        return [existing], [], []

    model = FakeChatModel(
        responses=[
            ReactAction(
                action=ReactActionType.TOOL_CALL,
                tool_name="search-weather",
                params={"city": "杭州"},
            )
        ]
    )
    loop = BoundedToolLoop(
        gateway=_gateway(tool),
        model=model,
        policy=_policy(max_no_progress_steps=1),
        normalizer=_same_normalizer,
        node="research",
    )

    outcome = await loop.run(
        goal="补齐天气",
        gaps=["缺少天气"],
        build_prompt=lambda state: state.goal,
        existing_evidence=[existing],
    )

    assert outcome.stop_reason == "no_progress"
    assert outcome.evidence == []
    assert tool.call_count == 1


def test_format_tools_for_prompt_is_compact_json() -> None:
    state_tools = [
        ReactToolInfo(
            name="search-hotels",
            capability=Capability.HOTEL,
            description="查酒店并支持床型筛选",
            parameters_schema={
                "type": "object",
                "properties": {"hotel_bed_types": {"type": "string"}},
                "required": ["city"],
            },
        )
    ]
    text = format_tools_for_prompt(state_tools)
    assert '"name":"search-hotels"' in text
    assert '"capability":"hotel"' in text
    assert '"description":"查酒店并支持床型筛选"' in text
    assert '"hotel_bed_types":{"type":"string"}' in text
    assert '"required":["city"]' in text
