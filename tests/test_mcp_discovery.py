"""MCP tool discovery, schema mapping and compatibility tests."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Mapping, Sequence
from datetime import timedelta
from typing import Any

import pytest
from mcp_test_helpers import (
    FIXED_NOW,
    FakeMCPClient,
    FakeMCPTool,
    _build_client,
    _object_schema,
)

from travel_agent.domain.enums import Capability, ErrorLayer, ToolSource
from travel_agent.tools import (
    SideEffectLevel,
    ToolContext,
    ToolFailure,
    ToolGateway,
    ToolRegistry,
    make_fake_tool,
)
from travel_agent.tools.mcp_adapter import (
    CANONICAL_TOOL_BY_CAPABILITY,
    MCPToolAdapter,
    canonical_tool_specs,
    check_schema_compatibility,
    map_canonical_params,
)


async def test_discovery_maps_tools_to_canonical_capabilities() -> None:
    client = _build_client()
    adapter = MCPToolAdapter(client, now=lambda: FIXED_NOW, server_names=list(client.connections))

    discovery = await adapter.discover()

    assert discovery.failed_servers == {}
    for capability in CANONICAL_TOOL_BY_CAPABILITY:
        assert discovery.bindings[capability], f"missing binding for {capability.value}"

    assert discovery.bindings[Capability.TRAIN][0].tool_name == "query_trains"
    assert discovery.bindings[Capability.WEATHER][0].tool_name == "maps_weather"
    assert discovery.bindings[Capability.ROUTE][0].tool_name == "maps_direction_driving"
    assert "driving" in discovery.bindings[Capability.ROUTE][0].modes
    assert discovery.bindings[Capability.POI][0].tool_name == "maps_text_search"
    assert discovery.bindings[Capability.WEB][0].tool_name == "tavily_search"
    assert discovery.bindings[Capability.GEOCODE][0].tool_name == "maps_geo"
    assert discovery.bindings[Capability.REVERSE_GEOCODE][0].tool_name == "maps_regeocode"
    assert discovery.bindings[Capability.POI_DETAIL][0].tool_name == "maps_search_detail"
    assert discovery.bindings[Capability.NEARBY][0].tool_name == "maps_around_search"
    assert discovery.bindings[Capability.DISTANCE][0].tool_name == "maps_distance"
    assert discovery.bindings[Capability.NAV_LINK][0].tool_name == "maps_schema_navi"
    assert discovery.bindings[Capability.TAXI_LINK][0].tool_name == "maps_schema_take_taxi"
    assert discovery.bindings[Capability.PERSONAL_MAP][0].tool_name == "maps_schema_personal_map"

    hotel_bindings = discovery.bindings[Capability.HOTEL]
    assert [binding.provider for binding in hotel_bindings] == ["fliggy", "trip.com"]
    assert hotel_bindings[0].tool_name == "search_hotels"
    assert "search_flights" not in {
        info.name for infos in discovery.tools_by_server.values() for info in infos
        if info.capability is not None
    }


@pytest.mark.asyncio
async def test_parallel_discovery_shares_one_cold_start() -> None:
    client = _build_client()
    adapter = MCPToolAdapter(client)

    results = await asyncio.gather(*(adapter.discover() for _ in range(8)))

    assert all(result is results[0] for result in results)
    assert client.calls == ["train", "amap", "tavily", "fliggy", "trip"]


async def test_register_tools_registers_canonical_specs_and_schemas() -> None:
    adapter = MCPToolAdapter(_build_client(), now=lambda: FIXED_NOW)
    registry = ToolRegistry()
    specs = await adapter.register_tools(registry)

    assert set(specs) == set(CANONICAL_TOOL_BY_CAPABILITY.values())
    assert set(registry.names()) == set(specs)

    train_spec = registry.get("search-trains").spec
    assert train_spec.capability is Capability.TRAIN
    assert train_spec.side_effect is SideEffectLevel.READ
    assert train_spec.timeout_seconds == 20.0
    assert train_spec.max_results == 500
    assert train_spec.parameters_schema["required"] == ["origin", "destination", "date"]
    assert train_spec.rate_limit is not None
    assert train_spec.rate_limit.max_calls == 200

    web_spec = registry.get("search-web").spec
    assert web_spec.timeout_seconds == 20.0
    assert web_spec.max_results == 5
    assert web_spec.parameters_schema["properties"]["max_results"]["default"] == 5

    hotel_spec = registry.get("search-hotels").spec
    assert hotel_spec.max_results == 20
    assert hotel_spec.timeout_seconds == 30.0

    for tool_name in (
        "geocode-address",
        "reverse-geocode",
        "get-poi-detail",
        "search-nearby",
        "measure-distance",
        "create-nav-link",
        "create-taxi-link",
        "create-personal-map",
    ):
        spec = registry.get(tool_name).spec
        assert spec.side_effect is SideEffectLevel.READ
        assert spec.max_retries == 1
        assert spec.timeout_seconds in {15.0, 20.0}
        assert spec.max_results is not None and spec.max_results >= 5

    for tool_name in ("create-nav-link", "create-taxi-link", "create-personal-map"):
        assert registry.get(tool_name).spec.cache_ttl_seconds == 0
    assert registry.get("geocode-address").spec.cache_ttl_seconds == 3600
    assert registry.get("search-nearby").spec.cache_ttl_seconds == 3600

    fresh = canonical_tool_specs()
    assert set(fresh) == set(specs)


def test_schema_compatibility_and_parameter_mapping_aliases() -> None:
    schema = _object_schema(
        {
            "from_station": {"type": "string"},
            "to_station": {"type": "string"},
            "travel_date": {"type": "string"},
            "seat_type": {"type": "string"},
        },
        ["from_station", "to_station", "travel_date"],
    )
    compatibility = check_schema_compatibility(Capability.TRAIN, schema)
    assert compatibility.compatible is True
    assert compatibility.errors == []
    assert compatibility.property_map["origin"] == "from_station"
    assert compatibility.property_map["destination"] == "to_station"
    assert compatibility.property_map["date"] == "travel_date"

    mapped = map_canonical_params(
        Capability.TRAIN,
        {
            "origin": "上海虹桥",
            "destination": "杭州东",
            "date": "2026-12-20",
            "seat_type": "二等座",
        },
        schema,
    )
    assert mapped == {
        "from_station": "上海虹桥",
        "to_station": "杭州东",
        "travel_date": "2026-12-20",
        "seat_type": "二等座",
    }


def test_route_objects_are_mapped_to_coordinates_for_string_schema() -> None:
    schema = _object_schema(
        {
            "origin": {"type": "string"},
            "destination": {"type": "string"},
        },
        ["origin", "destination"],
    )
    mapped = map_canonical_params(
        Capability.ROUTE,
        {
            "origin": {"lng": 120.15, "lat": 30.28},
            "destination": {"name": "西湖", "lng": 120.13, "lat": 30.24},
            "mode": "driving",
        },
        schema,
    )
    assert mapped == {"origin": "120.15,30.28", "destination": "120.13,30.24"}

    object_schema = _object_schema(
        {
            "origin": {
                "type": "object",
                "properties": {"lng": {"type": "number"}, "lat": {"type": "number"}},
            },
            "destination": {
                "type": "object",
                "properties": {"lng": {"type": "number"}, "lat": {"type": "number"}},
            },
        },
        ["origin", "destination"],
    )
    mapped_objects = map_canonical_params(
        Capability.ROUTE,
        {
            "origin": {"lng": 120.15, "lat": 30.28},
            "destination": {"lng": 120.13, "lat": 30.24},
            "mode": "walk",
        },
        object_schema,
    )
    assert mapped_objects["origin"] == {"lng": 120.15, "lat": 30.28}


def test_incompatible_schema_and_invalid_mapped_params_raise_parameter_errors() -> None:
    incompatible = _object_schema(
        {"secret_token": {"type": "string"}},
        ["secret_token"],
    )
    compatibility = check_schema_compatibility(Capability.POI, incompatible)
    assert compatibility.compatible is False
    assert "secret_token" in compatibility.errors[0]

    with pytest.raises(ToolFailure) as exc_info:
        map_canonical_params(Capability.POI, {"city": "杭州", "keyword": "西湖"}, incompatible)
    assert exc_info.value.error.layer is ErrorLayer.PARAMETER
    assert exc_info.value.error.code == "mcp_schema_incompatible"

    wrong_type = _object_schema(
        {"city": {"type": "string"}, "keyword": {"type": "string"}, "radius": {"type": "string"}},
        ["city", "keyword"],
    )
    with pytest.raises(ToolFailure) as invalid_info:
        map_canonical_params(
            Capability.POI,
            {"city": "杭州", "keyword": "西湖", "radius": 1000},
            wrong_type,
        )
    assert invalid_info.value.error.layer is ErrorLayer.PARAMETER
    assert invalid_info.value.error.code == "mcp_parameter_validation_failed"


class _FakeClock:
    def __init__(self) -> None:
        self.value = 0.0

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


class _BarrierClient(FakeMCPClient):
    def __init__(self, servers: Mapping[str, Sequence[FakeMCPTool]], expected: int) -> None:
        super().__init__(servers)
        self.expected = expected
        self.all_started = asyncio.Event()
        self.active = 0
        self.max_active = 0

    async def get_tools(self, *, server_name: str | None = None) -> list[Any]:
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        if self.active >= self.expected:
            self.all_started.set()
        try:
            await asyncio.wait_for(self.all_started.wait(), timeout=0.5)
            return await super().get_tools(server_name=server_name)
        finally:
            self.active -= 1


class _DelayedClient(FakeMCPClient):
    def __init__(
        self,
        servers: Mapping[str, Sequence[FakeMCPTool]],
        delays: Mapping[str, float],
        *,
        failures: Mapping[str, BaseException] | None = None,
    ) -> None:
        super().__init__(servers, failures=failures)
        self.delays = dict(delays)

    async def get_tools(self, *, server_name: str | None = None) -> list[Any]:
        delay = self.delays.get(server_name or "", 0.0)
        if delay > 0:
            await asyncio.sleep(delay)
        return await super().get_tools(server_name=server_name)


class _BlockingClient(FakeMCPClient):
    def __init__(self, servers: Mapping[str, Sequence[FakeMCPTool]]) -> None:
        super().__init__(servers)
        self.started = threading.Event()
        self.release = threading.Event()
        self.entered = 0
        self._guard = threading.Lock()

    async def get_tools(self, *, server_name: str | None = None) -> list[Any]:
        with self._guard:
            self.entered += 1
        self.started.set()
        while not self.release.is_set():
            await asyncio.sleep(0.005)
        return await super().get_tools(server_name=server_name)


def _train_tool() -> FakeMCPTool:
    return FakeMCPTool(
        "query_trains",
        _object_schema(
            {
                "from_station": {"type": "string"},
                "to_station": {"type": "string"},
                "travel_date": {"type": "string"},
            },
            ["from_station", "to_station", "travel_date"],
        ),
        description="12306 trains",
    )


def _weather_tool() -> FakeMCPTool:
    return FakeMCPTool(
        "maps_weather",
        _object_schema({"city": {"type": "string"}}, ["city"]),
        description="Amap weather",
    )


def _poi_tool() -> FakeMCPTool:
    return FakeMCPTool(
        "maps_text_search",
        _object_schema(
            {"city": {"type": "string"}, "query": {"type": "string"}},
            ["city", "query"],
        ),
        description="Amap POI search",
    )


def _web_tool() -> FakeMCPTool:
    return FakeMCPTool(
        "tavily_search",
        _object_schema({"query": {"type": "string"}}, ["query"]),
        description="Tavily web search",
    )


async def test_discovery_queries_servers_concurrently() -> None:
    client = _BarrierClient(
        {
            "train": [_train_tool()],
            "amap": [_weather_tool(), _poi_tool()],
            "tavily": [_web_tool()],
        },
        expected=3,
    )
    adapter = MCPToolAdapter(client, server_names=["train", "amap", "tavily"])

    discovery = await adapter.discover()

    assert client.max_active == 3
    assert discovery.failed_servers == {}
    for server_status in discovery.server_status.values():
        assert server_status.available is True
        assert server_status.latency_ms is not None and server_status.latency_ms >= 0


async def test_discovery_isolates_slow_server_and_records_status() -> None:
    class HangingClient(FakeMCPClient):
        async def get_tools(self, *, server_name: str | None = None) -> list[Any]:
            if server_name == "trip":
                await asyncio.sleep(5.0)
            return await super().get_tools(server_name=server_name)

    client = HangingClient({"train": [_train_tool()], "trip": []})
    adapter = MCPToolAdapter(
        client,
        server_names=["train", "trip"],
        now=lambda: FIXED_NOW,
        discovery_timeout_seconds=0.05,
        discovery_retry_seconds=30.0,
    )
    started = time.monotonic()
    discovery = await adapter.discover()
    elapsed = time.monotonic() - started

    assert elapsed < 1.0
    assert discovery.failed_servers == {"trip": discovery.failed_servers["trip"]}
    assert "timeout" in discovery.failed_servers["trip"]
    assert discovery.bindings[Capability.TRAIN][0].server_name == "train"

    train_status = discovery.server_status["train"]
    assert train_status.available is True
    assert train_status.tool_count == 1
    assert train_status.last_checked_at == FIXED_NOW
    assert train_status.last_error is None
    assert train_status.next_retry_at is None
    assert train_status.latency_ms is not None and train_status.latency_ms >= 0

    trip_status = discovery.server_status["trip"]
    assert trip_status.available is False
    assert trip_status.tool_count == 0
    assert trip_status.last_checked_at == FIXED_NOW
    assert trip_status.last_error == discovery.failed_servers["trip"]
    assert trip_status.next_retry_at == FIXED_NOW + timedelta(seconds=30.0)
    assert trip_status.latency_ms is not None and trip_status.latency_ms >= 0


async def test_discovery_order_is_deterministic_regardless_of_completion() -> None:
    client = _DelayedClient(
        {
            "amap": [_weather_tool(), _poi_tool()],
            "train": [_train_tool()],
            "tavily": [_web_tool()],
        },
        delays={"tavily": 0.03, "amap": 0.0, "train": 0.01},
        failures={"train": ConnectionError("train offline")},
    )
    adapter = MCPToolAdapter(client, server_names=["tavily", "amap", "train"])

    discovery = await adapter.discover()

    assert list(discovery.tools_by_server) == ["tavily", "amap"]
    assert list(discovery.server_status) == ["tavily", "amap", "train"]
    assert set(discovery.failed_servers) == {"train"}
    all_bindings = [
        binding
        for capability_bindings in discovery.bindings.values()
        for binding in capability_bindings
    ]
    ordered_servers = [
        binding.server_name for binding in sorted(all_bindings, key=lambda item: item.order)
    ]
    assert ordered_servers == ["tavily", "amap", "amap"]


async def test_failed_server_cooldown_retries_only_due_server_and_recovers() -> None:
    client = _build_client()
    client._failures["trip"] = ConnectionError("trip offline")
    clock = _FakeClock()
    registry = ToolRegistry()
    adapter = MCPToolAdapter(
        client,
        server_names=["train", "amap", "tavily", "fliggy", "trip"],
        now=lambda: FIXED_NOW,
        clock=clock,
        discovery_timeout_seconds=1.0,
        discovery_retry_seconds=30.0,
        native_registry=registry,
    )

    first = await adapter.discover()

    assert client.calls == ["train", "amap", "tavily", "fliggy", "trip"]
    assert "trip offline" in first.failed_servers["trip"]
    assert registry.find("trip_search_hotels") is None
    trip_status = first.server_status["trip"]
    assert trip_status.available is False
    assert trip_status.tool_count == 0
    assert trip_status.last_checked_at == FIXED_NOW
    assert trip_status.next_retry_at == FIXED_NOW + timedelta(seconds=30.0)
    train_status = first.server_status["train"]
    assert train_status.available is True
    initial_calls = list(client.calls)

    clock.advance(29.0)
    cached = await adapter.discover()
    assert cached is first
    assert client.calls == initial_calls
    assert cached.server_status["trip"] == trip_status
    assert cached.failed_servers == first.failed_servers

    client._failures.pop("trip")
    clock.advance(2.0)
    recovered = await adapter.discover()

    assert client.calls == [*initial_calls, "trip"]
    assert recovered.failed_servers == {}
    assert recovered.server_status["train"] == train_status
    recovered_trip = recovered.server_status["trip"]
    assert recovered_trip.available is True
    assert recovered_trip.tool_count == 1
    assert recovered_trip.last_error is None
    assert recovered_trip.next_retry_at is None
    assert recovered_trip.last_checked_at == FIXED_NOW
    assert [binding.provider for binding in recovered.bindings[Capability.HOTEL]] == [
        "fliggy",
        "trip.com",
    ]
    assert registry.find("trip_search_hotels") is not None

    gateway = ToolGateway(registry, max_retries=0)
    execution = await gateway.execute(
        "trip_search_hotels",
        {
            "city": "杭州",
            "check_in": "2026-12-20",
            "check_out": "2026-12-22",
            "guests": 2,
        },
        ToolContext(node="research"),
    )
    assert execution.success is True
    assert execution.data["provider"] == "trip.com"

    calls_after_recovery = len(client.calls)
    clock.advance(120.0)
    again = await adapter.discover()
    assert again is recovered
    assert len(client.calls) == calls_after_recovery


async def test_zero_cooldown_retries_failed_server_every_call() -> None:
    client = FakeMCPClient(
        {"train": [_train_tool()], "trip": []},
        failures={"trip": ConnectionError("trip offline")},
    )
    adapter = MCPToolAdapter(
        client,
        server_names=["train", "trip"],
        clock=lambda: 0.0,
        discovery_retry_seconds=0.0,
    )

    first = await adapter.discover()
    second = await adapter.discover()
    third = await adapter.discover()

    assert client.calls == ["train", "trip", "trip", "trip"]
    assert "trip" in first.failed_servers
    assert "trip" in second.failed_servers
    assert "trip" in third.failed_servers
    assert second.server_status["train"] == first.server_status["train"]


async def test_force_discovery_refreshes_all_servers_even_within_cooldown() -> None:
    client = _build_client()
    client._failures["trip"] = ConnectionError("trip offline")
    clock = _FakeClock()
    adapter = MCPToolAdapter(
        client,
        server_names=["train", "amap", "tavily", "fliggy", "trip"],
        now=lambda: FIXED_NOW,
        clock=clock,
        discovery_retry_seconds=30.0,
    )

    first = await adapter.discover()
    assert len(client.calls) == 5
    clock.advance(1.0)

    refreshed = await adapter.discover(force=True)

    assert refreshed is not first
    assert len(client.calls) == 10
    assert sorted(
        name for name in client.calls[5:] if name is not None
    ) == ["amap", "fliggy", "tavily", "train", "trip"]
    assert "trip" in refreshed.failed_servers
    assert refreshed.server_status["trip"].last_checked_at == FIXED_NOW


async def test_force_during_normal_inflight_runs_forced_refresh_after_join(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _BlockingClient(
        {
            "train": [_train_tool()],
            "tavily": [_web_tool()],
        }
    )
    adapter = MCPToolAdapter(client, server_names=["train", "tavily"])
    recorded_forces: list[bool] = []
    original_discover = adapter._discover_uncached

    async def recording_discover(*, force: bool = False) -> Any:
        recorded_forces.append(force)
        return await original_discover(force=force)

    monkeypatch.setattr(adapter, "_discover_uncached", recording_discover)
    owner = asyncio.create_task(adapter.discover())
    for _ in range(100):
        if client.started.is_set():
            break
        await asyncio.sleep(0)
    assert client.started.is_set()
    forced = asyncio.create_task(adapter.discover(force=True))
    await asyncio.sleep(0.02)
    client.release.set()

    owner_result = await owner
    forced_result = await forced

    assert forced_result is not owner_result
    assert recorded_forces == [False, True]
    assert sorted(
        name for name in client.calls if name is not None
    ) == ["tavily", "tavily", "train", "train"]


async def test_cross_thread_and_event_loop_discovery_shares_cold_start() -> None:
    client = _BlockingClient(
        {
            "train": [_train_tool()],
            "tavily": [_web_tool()],
        }
    )
    adapter = MCPToolAdapter(client, server_names=["train", "tavily"])
    results: list[Any] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            results.append(asyncio.run(adapter.discover()))
        except BaseException as exc:  # pragma: no cover - surfaced through errors
            errors.append(exc)

    first_thread = threading.Thread(target=worker)
    first_thread.start()
    assert client.started.wait(timeout=2.0)
    second_thread = threading.Thread(target=worker)
    second_thread.start()
    time.sleep(0.05)
    assert second_thread.is_alive()
    client.release.set()
    first_thread.join(timeout=2.0)
    second_thread.join(timeout=2.0)

    assert errors == []
    assert len(results) == 2
    assert results[0] is results[1]
    assert sorted(
        name for name in client.calls if name is not None
    ) == ["tavily", "train"]


async def test_cancelled_waiter_does_not_break_owner_or_other_waiters() -> None:
    client = _BlockingClient(
        {
            "train": [_train_tool()],
            "tavily": [_web_tool()],
        }
    )
    adapter = MCPToolAdapter(client, server_names=["train", "tavily"])

    owner = asyncio.create_task(adapter.discover())
    for _ in range(100):
        if client.started.is_set():
            break
        await asyncio.sleep(0)
    assert client.started.is_set()
    cancelled_waiter = asyncio.create_task(adapter.discover())
    healthy_waiter = asyncio.create_task(adapter.discover())
    await asyncio.sleep(0.01)
    cancelled_waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled_waiter
    client.release.set()

    owner_result = await owner
    waiter_result = await healthy_waiter
    assert owner_result is waiter_result
    assert sorted(
        name for name in client.calls if name is not None
    ) == ["tavily", "train"]


async def test_cancelled_owner_resolves_waiters_with_failure_and_clears_inflight() -> None:
    client = _BlockingClient(
        {
            "train": [_train_tool()],
            "tavily": [_web_tool()],
        }
    )
    adapter = MCPToolAdapter(client, server_names=["train", "tavily"])

    owner = asyncio.create_task(adapter.discover())
    for _ in range(100):
        if client.started.is_set():
            break
        await asyncio.sleep(0)
    assert client.started.is_set()
    waiter = asyncio.create_task(adapter.discover())
    await asyncio.sleep(0.01)
    owner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await owner
    with pytest.raises(asyncio.CancelledError):
        await waiter
    assert adapter._inflight_discovery is None

    client.release.set()
    retried = await adapter.discover()
    assert set(retried.server_status) == {"train", "tavily"}
    assert sorted(
        name for name in client.calls if name is not None
    ) == ["tavily", "train"]


async def test_owner_exception_resolves_waiters_and_clears_inflight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = MCPToolAdapter(_build_client())

    async def failing_discovery(*, force: bool = False) -> Any:
        del force
        await asyncio.sleep(0.01)
        raise RuntimeError("discovery boom")

    monkeypatch.setattr(adapter, "_discover_uncached", failing_discovery)
    owner = asyncio.create_task(adapter.discover())
    await asyncio.sleep(0)
    waiter = asyncio.create_task(adapter.discover())

    with pytest.raises(RuntimeError, match="discovery boom"):
        await owner
    with pytest.raises(RuntimeError, match="discovery boom"):
        await waiter
    assert adapter._inflight_discovery is None


async def test_owner_failure_without_waiters_clears_state_for_next_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = MCPToolAdapter(_build_client())
    recorded_forces: list[bool] = []
    original_discover = adapter._discover_uncached

    async def flaky_discovery(*, force: bool = False) -> Any:
        recorded_forces.append(force)
        if len(recorded_forces) == 1:
            raise RuntimeError("boom once")
        return await original_discover(force=force)

    monkeypatch.setattr(adapter, "_discover_uncached", flaky_discovery)
    with pytest.raises(RuntimeError, match="boom once"):
        await adapter.discover(force=True)
    assert adapter._inflight_discovery is None

    result = await adapter.discover()
    assert recorded_forces == [True, False]
    assert result.failed_servers == {}
    assert adapter._inflight_discovery is None


async def test_native_reregistration_keeps_canonical_tools_intact() -> None:
    client = _build_client()
    registry = ToolRegistry()
    canonical_tool = make_fake_tool(
        name="search_hotels",
        capability=Capability.HOTEL,
        properties={"city": {"type": "string"}},
        required=["city"],
        default_response={"hotels": []},
        max_retries=0,
    )
    registry.register(canonical_tool.spec, canonical_tool)
    adapter = MCPToolAdapter(
        client,
        server_names=["fliggy"],
        now=lambda: FIXED_NOW,
        native_registry=registry,
    )

    first = await adapter.discover(force=True)
    second = await adapter.discover(force=True)

    assert first.failed_servers == {}
    assert second.failed_servers == {}
    canonical = registry.find("search_hotels")
    assert canonical is not None
    assert canonical.spec.source is not ToolSource.MCP_NATIVE
    native = registry.find("fliggy.search_hotels")
    assert native is not None
    assert native.spec.source is ToolSource.MCP_NATIVE
