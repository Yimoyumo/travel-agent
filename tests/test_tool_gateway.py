"""Tests for tool registry and gateway behaviors."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from travel_agent.domain import Capability, ErrorLayer
from travel_agent.services.audit import AuditLogger
from travel_agent.services.cache import TTLCache
from travel_agent.tools import (
    RateLimit,
    SideEffectLevel,
    ToolContext,
    ToolGateway,
    ToolRegistry,
    ToolSpec,
    make_fake_tool,
)


def _gateway(
    registry: ToolRegistry,
    *,
    audit_path: Path | None = None,
    **kwargs: Any,
) -> ToolGateway:
    audit = AuditLogger(audit_path) if audit_path is not None else AuditLogger()
    return ToolGateway(registry, audit_logger=audit, **kwargs)


async def test_gateway_success_registers_capability_and_audits(tmp_path: Path) -> None:
    registry = ToolRegistry()
    tool = make_fake_tool(
        name="search-pois",
        capability=Capability.POI,
        properties={"city": {"type": "string"}},
        required=["city"],
        default_response=[{"id": "poi-1", "name": "西湖"}],
    )
    registry.register(tool.spec, tool)

    assert [spec.name for spec in registry.get_by_capability(Capability.POI)] == ["search-pois"]
    assert registry.find_by_capability(Capability.POI)[0].handler is tool

    gateway = _gateway(registry, audit_path=tmp_path / "audit.jsonl")
    context = ToolContext(trip_id="trip-1", thread_id="thread-1", node="research")
    result = await gateway.execute("search-pois", {"city": "杭州"}, context)

    assert result.success is True
    assert result.data == [{"id": "poi-1", "name": "西湖"}]
    assert result.error is None
    assert result.attempts == 1
    assert result.cache_hit is False
    assert tool.call_count == 1

    events = gateway.audit.events
    assert len(events) == 1
    event = events[0]
    assert event.event == "execute"
    assert event.tool == "search-pois"
    assert event.trip_id == "trip-1"
    assert event.thread_id == "thread-1"
    assert event.node == "research"
    assert event.result_status == "success"
    assert event.params_hash is not None
    assert event.params_hash.startswith("sha256:")
    assert event.error_layer is None

    summary = gateway.metrics.summary()
    assert summary.tool_calls == 1
    assert summary.cache_hits == 0
    assert summary.cache_misses == 1


async def test_parameter_and_parsing_errors_are_layered() -> None:
    registry = ToolRegistry()
    tool = make_fake_tool(
        name="search-pois",
        capability=Capability.POI,
        properties={"city": {"type": "string"}},
        required=["city"],
        default_response=[],
    )
    registry.register(tool.spec, tool)
    gateway = _gateway(registry)

    missing = await gateway.execute("search-pois", {})
    assert missing.success is False
    assert missing.error is not None
    assert missing.error.layer is ErrorLayer.PARAMETER
    assert missing.error.code == "invalid_parameters"
    assert missing.error.retryable is False

    wrong_type = await gateway.execute("search-pois", {"city": 123})
    assert wrong_type.error is not None
    assert wrong_type.error.layer is ErrorLayer.PARAMETER

    extra = await gateway.execute("search-pois", {"city": "杭州", "extra": True})
    assert extra.error is not None
    assert extra.error.layer is ErrorLayer.PARAMETER

    bad_params: Any = ["not", "an", "object"]
    parsing = await gateway.execute("search-pois", bad_params)
    assert parsing.error is not None
    assert parsing.error.layer is ErrorLayer.PARSING
    assert parsing.error.code == "invalid_params_object"

    unknown = await gateway.execute("search-missing", {})
    assert unknown.error is not None
    assert unknown.error.layer is ErrorLayer.ROUTING
    assert unknown.error.code == "unknown_tool"

    assert tool.call_count == 0
    events = gateway.audit.events
    assert len(events) == 5
    assert all(event.event == "failure" for event in events)
    assert [event.error_layer for event in events] == [
        ErrorLayer.PARAMETER,
        ErrorLayer.PARAMETER,
        ErrorLayer.PARAMETER,
        ErrorLayer.PARSING,
        ErrorLayer.ROUTING,
    ]
    summary = gateway.metrics.summary()
    assert summary.tool_calls == 5


async def test_timeout_returns_execution_error_without_retry() -> None:
    registry = ToolRegistry()
    tool = make_fake_tool(
        name="search-weather",
        capability=Capability.WEATHER,
        properties={"city": {"type": "string"}},
        required=["city"],
        default_response={"days": []},
        timeout_seconds=0.01,
        max_retries=0,
    )
    tool.delay_seconds = 0.1
    registry.register(tool.spec, tool)
    gateway = _gateway(registry, max_retries=0)

    result = await gateway.execute("search-weather", {"city": "杭州"})

    assert result.success is False
    assert result.error is not None
    assert result.error.layer is ErrorLayer.EXECUTION
    assert result.error.code == "timeout"
    assert result.error.retryable is True
    assert result.attempts == 1
    assert result.data is None
    assert tool.call_count == 1

    events = gateway.audit.events
    assert any(
        event.event == "failure" and event.error_layer is ErrorLayer.EXECUTION
        for event in events
    )


async def test_retry_with_exponential_backoff() -> None:
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    registry = ToolRegistry()
    tool = make_fake_tool(
        name="search-web",
        capability=Capability.WEB,
        properties={"query": {"type": "string"}},
        required=["query"],
        responses=[RuntimeError("temporary-1"), RuntimeError("temporary-2"), {"results": ["a"]}],
        timeout_seconds=1.0,
        max_retries=2,
    )
    registry.register(tool.spec, tool)
    gateway = _gateway(
        registry,
        sleep=fake_sleep,
        backoff_base_seconds=0.01,
        backoff_max_seconds=0.05,
    )

    result = await gateway.execute("search-web", {"query": "西湖"})

    assert result.success is True
    assert result.data == {"results": ["a"]}
    assert result.attempts == 3
    assert tool.call_count == 3
    assert delays == [0.01, 0.02]

    events = gateway.audit.events
    retry_events = [event for event in events if event.event == "retry"]
    assert len(retry_events) == 2
    assert [event.attempt for event in retry_events] == [1, 2]
    assert all(event.error_layer is ErrorLayer.EXECUTION for event in retry_events)
    execute_events = [event for event in events if event.event == "execute"]
    assert len(execute_events) == 1
    assert gateway.metrics.records[0].retries == 2


async def test_rate_limit_blocks_excess_calls() -> None:
    registry = ToolRegistry()
    tool = make_fake_tool(
        name="search-pois",
        capability=Capability.POI,
        properties={"city": {"type": "string"}},
        required=["city"],
        default_response=[{"id": "poi-1"}],
        rate_limit=RateLimit(max_calls=1, period_seconds=60.0),
    )
    registry.register(tool.spec, tool)
    gateway = _gateway(registry)

    first = await gateway.execute("search-pois", {"city": "杭州"})
    second = await gateway.execute("search-pois", {"city": "上海"})

    assert first.success is True
    assert second.success is False
    assert second.error is not None
    assert second.error.layer is ErrorLayer.ROUTING
    assert second.error.code == "rate_limited"
    assert tool.call_count == 1
    blocked = [event for event in gateway.audit.events if event.event == "blocked"]
    assert len(blocked) == 1
    assert blocked[0].result_status == "blocked"


async def test_read_cache_hit_skips_handler_and_is_audited() -> None:
    registry = ToolRegistry()
    tool = make_fake_tool(
        name="search-pois",
        capability=Capability.POI,
        properties={"city": {"type": "string"}},
        required=["city"],
        default_response=[{"id": "poi-1"}],
        cache_ttl_seconds=60,
    )
    registry.register(tool.spec, tool)
    gateway = _gateway(registry)

    first = await gateway.execute("search-pois", {"city": "杭州"})
    second = await gateway.execute("search-pois", {"city": "杭州"})
    third = await gateway.execute("search-pois", {"city": "上海"})

    assert first.success is True
    assert first.cache_hit is False
    assert second.success is True
    assert second.cache_hit is True
    assert second.data == first.data
    assert third.cache_hit is False
    assert tool.call_count == 2

    cache_events = [event for event in gateway.audit.events if event.event == "cache_hit"]
    assert len(cache_events) == 1
    assert cache_events[0].cache_hit is True

    summary = gateway.metrics.summary()
    assert summary.tool_calls == 3
    assert summary.cache_hits == 1
    assert summary.cache_misses == 2
    assert summary.cache_hit_rate == pytest.approx(1 / 3)


def test_ttl_cache_expires_and_copies_values() -> None:
    now = [0.0]
    cache = TTLCache(clock=lambda: now[0])
    payload = {"items": [1, 2]}
    cache.set("key", payload, ttl_seconds=10.0)
    payload["items"].append(3)

    entry = cache.get_entry("key")
    assert entry is not None
    assert entry.value == {"items": [1, 2]}
    assert cache.get("key") == {"items": [1, 2]}
    entry.value["items"].append(9)
    assert cache.get("key") == {"items": [1, 2]}

    now[0] = 10.0
    assert cache.get("key") is None
    assert cache.get_entry("key") is None
    cache.set("never", {"x": 1}, ttl_seconds=0)
    assert cache.get("never") is None


async def test_result_truncation_list_and_dict() -> None:
    registry = ToolRegistry()
    list_tool = make_fake_tool(
        name="search-hotels",
        capability=Capability.HOTEL,
        properties={"city": {"type": "string"}},
        required=["city"],
        default_response=[{"id": index} for index in range(5)],
        max_results=2,
    )
    dict_tool = make_fake_tool(
        name="search-trains",
        capability=Capability.TRAIN,
        properties={"origin": {"type": "string"}},
        required=["origin"],
        default_response={"trains": [{"id": index} for index in range(4)]},
        max_results=2,
        result_items_key="trains",
    )
    registry.register(list_tool.spec, list_tool)
    registry.register(dict_tool.spec, dict_tool)
    gateway = _gateway(registry)

    list_result = await gateway.execute("search-hotels", {"city": "杭州"})
    assert list_result.success is True
    assert list_result.truncated is True
    assert list_result.original_count == 5
    assert list_result.returned_count == 2
    assert list_result.data == [{"id": 0}, {"id": 1}]

    dict_result = await gateway.execute("search-trains", {"origin": "上海"})
    assert dict_result.success is True
    assert dict_result.truncated is True
    assert dict_result.original_count == 4
    assert dict_result.returned_count == 2
    assert isinstance(dict_result.data, dict)
    assert dict_result.data["trains"] == [{"id": 0}, {"id": 1}]

    truncate_events = [event for event in gateway.audit.events if event.event == "truncate"]
    assert len(truncate_events) == 2


async def test_write_tool_requires_scope_and_approval_id() -> None:
    registry = ToolRegistry()
    tool = make_fake_tool(
        name="save-itinerary",
        side_effect=SideEffectLevel.WRITE,
        properties={
            "trip_id": {"type": "string"},
            "revision": {"type": "integer", "minimum": 1},
        },
        required=["trip_id", "revision"],
        default_response={"saved": True},
        required_scope="itinerary:write",
        requires_approval=True,
        max_retries=0,
    )
    registry.register(tool.spec, tool)
    gateway = _gateway(
        registry,
        approval_verifier=lambda approval_id, tool_name, params: approval_id == "approval-1",
    )
    params = {"trip_id": "trip-1", "revision": 1}

    denied_scope = await gateway.execute("save-itinerary", params, ToolContext())
    assert denied_scope.success is False
    assert denied_scope.error is not None
    assert denied_scope.error.layer is ErrorLayer.ROUTING
    assert denied_scope.error.code == "scope_denied"
    assert tool.call_count == 0

    no_approval = await gateway.execute(
        "save-itinerary",
        params,
        ToolContext(scopes=["travel:read", "itinerary:write"]),
    )
    assert no_approval.success is False
    assert no_approval.error is not None
    assert no_approval.error.code == "approval_required"
    assert tool.call_count == 0

    approved = await gateway.execute(
        "save-itinerary",
        params,
        ToolContext(
            trip_id="trip-1",
            thread_id="thread-1",
            node="save_itinerary",
            scopes=["itinerary:write"],
            approval_id="approval-1",
        ),
    )
    assert approved.success is True
    assert approved.data == {"saved": True}
    assert tool.call_count == 1

    events = gateway.audit.events
    blocked_events = [event for event in events if event.event == "blocked"]
    assert len(blocked_events) == 2
    assert all(event.result_status == "blocked" for event in blocked_events)
    assert all(event.error_layer is ErrorLayer.ROUTING for event in blocked_events)

    approval_events = [event for event in events if event.event == "approval"]
    assert len(approval_events) == 1
    assert approval_events[0].approval_id == "approval-1"
    assert approval_events[0].result_status == "approved"

    execute_events = [
        event for event in events if event.event == "execute" and event.tool == "save-itinerary"
    ]
    assert len(execute_events) == 1
    assert execute_events[0].approval_id == "approval-1"


async def test_write_tool_fails_closed_without_explicit_approval_verifier() -> None:
    registry = ToolRegistry()
    tool = make_fake_tool(
        name="save-itinerary",
        side_effect=SideEffectLevel.WRITE,
        properties={"trip_id": {"type": "string"}},
        required=["trip_id"],
        default_response={"saved": True},
        max_retries=0,
    )
    registry.register(tool.spec, tool)
    gateway = _gateway(registry)
    forged_context = ToolContext(
        trip_id="trip-1",
        thread_id="thread-1",
        node="save_itinerary",
        scopes=["travel:read", "itinerary:write"],
        approval_id="approval-forged-123",
    )

    result = await gateway.execute(
        "save-itinerary",
        {"trip_id": "trip-1"},
        forged_context,
    )

    assert result.success is False
    assert result.error is not None
    assert result.error.layer is ErrorLayer.ROUTING
    assert result.error.code == "approval_required"
    assert tool.call_count == 0
    events = gateway.audit.events
    assert [event.event for event in events] == ["blocked"]
    assert events[0].approval_id == "approval-forged-123"
    assert events[0].result_status == "blocked"
    assert events[0].error_layer is ErrorLayer.ROUTING


async def test_write_tool_custom_approval_verifier_can_reject() -> None:
    registry = ToolRegistry()
    tool = make_fake_tool(
        name="save-itinerary",
        side_effect=SideEffectLevel.WRITE,
        properties={"trip_id": {"type": "string"}},
        required=["trip_id"],
        default_response={"saved": True},
        max_retries=0,
    )
    registry.register(tool.spec, tool)
    gateway = _gateway(
        registry,
        approval_verifier=lambda approval_id, tool_name, params: approval_id == "approval-valid",
    )
    context = ToolContext(scopes=["itinerary:write"], approval_id="approval-wrong")

    result = await gateway.execute("save-itinerary", {"trip_id": "trip-1"}, context)

    assert result.success is False
    assert result.error is not None
    assert result.error.code == "approval_required"
    assert tool.call_count == 0


async def test_invalid_tool_result_returns_result_layer_error() -> None:
    registry = ToolRegistry()
    tool = make_fake_tool(
        name="search-web",
        capability=Capability.WEB,
        properties={"query": {"type": "string"}},
        required=["query"],
        default_response={"not_json": {1, 2}},
        max_retries=0,
    )
    registry.register(tool.spec, tool)
    gateway = _gateway(registry)

    result = await gateway.execute("search-web", {"query": "西湖"})

    assert result.success is False
    assert result.error is not None
    assert result.error.layer is ErrorLayer.RESULT
    assert result.error.code == "invalid_result"


def test_registry_rejects_duplicate_and_invalid_schema() -> None:
    registry = ToolRegistry()
    good_spec = ToolSpec(
        name="search-pois",
        description="fake",
        parameters_schema={
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
        },
    )
    handler = make_fake_tool(
        name="search-pois",
        properties={"city": {"type": "string"}},
        required=["city"],
        default_response=[],
    )
    registry.register(good_spec, handler)
    with pytest.raises(ValueError, match="already registered"):
        registry.register(good_spec, handler)

    bad_registry = ToolRegistry()
    bad_spec = good_spec.model_copy(
        update={"name": "search-bad", "parameters_schema": {"type": "nope"}}
    )
    with pytest.raises(ValueError, match="invalid JSON Schema"):
        bad_registry.register(bad_spec, handler)
