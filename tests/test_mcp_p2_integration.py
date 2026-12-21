"""Integration tests for MCP observability, circuit breaker and diagnostics."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mcp_test_helpers import FIXED_NOW, FakeMCPClient, FakeMCPTool, _object_schema
from test_mcp_session_integration import (
    FakeSessionClient,
    _poi_session_handler,
)
from test_mcp_session_integration import _poi_tool as _session_poi_tool

from travel_agent.api.app import create_app
from travel_agent.api.service import TravelService
from travel_agent.config import Settings
from travel_agent.domain.enums import Capability, CircuitState, ErrorLayer
from travel_agent.tools import ToolContext, ToolFailure, ToolGateway, ToolRegistry
from travel_agent.tools.mcp.adapter import MCPToolAdapter
from travel_agent.tools.mcp.circuit_breaker import CircuitBreaker, CircuitBreakerConfig

_FIXED_NOW = FIXED_NOW
_POI_PAYLOAD: dict[str, Any] = {
    "pois": [
        {
            "id": "poi-1",
            "name": "西湖",
            "address": "西湖区",
            "url": "https://www.amap.com/poi/poi-1",
        }
    ]
}
_NATIVE_HOTEL_PAYLOAD: dict[str, Any] = {
    "message": "success",
    "data": {
        "itemList": [
            {
                "shId": "50034499",
                "name": "测试酒店",
                "address": "杭州",
                "price": "¥25",
                "detailUrl": "https://router.feizhu.com/hotel/50034499",
                "latitude": "30.16",
                "longitude": "120.27",
            }
        ]
    },
}
_DIAGNOSTIC_FIELDS = {
    "available",
    "tool_count",
    "last_checked_at",
    "last_error",
    "next_retry_at",
    "discovery_latency_ms",
    "discovery_count",
    "discovery_failures",
    "call_count",
    "call_failures",
    "last_call_error",
    "call_latency_ms",
    "call_latency_avg_ms",
    "tools",
    "circuit_state",
    "circuit_failure_count",
    "circuit_remaining_cooldown_seconds",
}


class _FakeClock:
    """Deterministic monotonic clock shared by discovery and breaker tests."""

    def __init__(self, now: float = 100.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _breaker(
    *,
    threshold: int = 3,
    recovery: float = 30.0,
    clock: _FakeClock | None = None,
) -> CircuitBreaker:
    config = CircuitBreakerConfig(
        failure_threshold=threshold,
        recovery_timeout_seconds=recovery,
    )
    return CircuitBreaker(config, clock=clock or _FakeClock())


def _make_settings(tmp_path: Path, *, warmup: bool = False) -> Settings:
    return Settings(
        data_dir=str(tmp_path / "data"),
        output_dir=str(tmp_path / "output"),
        checkpoint_db_path=str(tmp_path / "checkpoints.sqlite"),
        approval_db_path=str(tmp_path / "approvals.sqlite"),
        idempotency_db_path=str(tmp_path / "idempotency.sqlite"),
        audit_log_path=str(tmp_path / "audit.jsonl"),
        mcp_warmup_enabled=warmup,
    )


def _no_adapter_settings(tmp_path: Path) -> Settings:
    return _make_settings(tmp_path).model_copy(
        update={
            "train_mcp_url": "",
            "amap_api_key": "",
            "tavily_api_key": "",
            "fliggy_mcp_command": "definitely-not-a-real-command",
            "trip_mcp_command": "definitely-not-a-real-command",
        }
    )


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


def _poi_tool(responses: Sequence[Any] | None = None) -> FakeMCPTool:
    return FakeMCPTool(
        "maps_text_search",
        _object_schema(
            {"city": {"type": "string"}, "query": {"type": "string"}},
            ["city", "query"],
        ),
        description="Amap POI search",
        responses=responses,
    )


def _fliggy_hotel_tool(responses: Sequence[Any] | None = None) -> FakeMCPTool:
    return FakeMCPTool(
        "search_hotels",
        _object_schema(
            {
                "city": {"type": "string"},
                "check_in": {"type": "string"},
                "check_out": {"type": "string"},
                "guests": {"type": "integer"},
            },
            ["city", "check_in", "check_out", "guests"],
        ),
        description="Fliggy hotel search",
        responses=responses,
    )


def _trip_hotel_tool(responses: Sequence[Any] | None = None) -> FakeMCPTool:
    return FakeMCPTool(
        "trip_search_hotels",
        _object_schema(
            {
                "city": {"type": "string"},
                "check_in": {"type": "string"},
                "check_out": {"type": "string"},
                "guests": {"type": "integer"},
            },
            ["city", "check_in", "check_out", "guests"],
        ),
        description="Trip.com hotel search",
        responses=responses,
    )


def _native_hotel_tool(responses: Sequence[Any] | None = None) -> FakeMCPTool:
    return FakeMCPTool(
        "search_hotel",
        _object_schema(
            {
                "dest_name": {"type": "string"},
                "check_in_date": {"type": "string"},
                "check_out_date": {"type": "string"},
            },
            ["dest_name"],
        ),
        description="Fliggy hotel search",
        responses=responses,
    )


_HOTEL_PARAMS: dict[str, Any] = {
    "city": "杭州",
    "check_in": "2026-12-20",
    "check_out": "2026-12-22",
    "guests": 2,
}
_NATIVE_HOTEL_PARAMS: dict[str, Any] = {
    "dest_name": "杭州",
    "check_in_date": "2026-12-20",
    "check_out_date": "2026-12-22",
}


async def test_discovery_observability_records_success_and_failure_per_server() -> None:
    client = FakeMCPClient(
        {"train": [_train_tool()], "trip": []},
        failures={"trip": ConnectionError("trip offline")},
    )
    adapter = MCPToolAdapter(
        client,
        server_names=["train", "trip"],
        now=lambda: _FIXED_NOW,
        clock=_FakeClock(),
        discovery_retry_seconds=30.0,
    )

    discovery = await adapter.discover()

    assert set(discovery.server_status) == {"train", "trip"}
    obs = adapter.observability.snapshot()
    assert set(obs) == {"train", "trip"}
    assert obs["train"]["discovery_count"] == 1
    assert obs["train"]["discovery_failures"] == 0
    assert obs["train"]["tool_count"] == 1
    assert obs["train"]["last_error"] is None
    assert obs["train"]["discovery_latency_ms"] is not None
    assert obs["train"]["discovery_latency_ms"] >= 0
    assert obs["trip"]["discovery_count"] == 1
    assert obs["trip"]["discovery_failures"] == 1
    assert obs["trip"]["tool_count"] == 0
    assert obs["trip"]["last_error"] is not None
    assert "trip offline" in obs["trip"]["last_error"]
    assert obs["trip"]["discovery_latency_ms"] is not None
    assert obs["trip"]["discovery_latency_ms"] >= 0
    assert adapter.circuit_breaker.status("train")["failure_count"] == 0
    assert adapter.circuit_breaker.status("trip")["failure_count"] == 1
    assert adapter.circuit_breaker.status("trip")["state"] is CircuitState.CLOSED


async def test_discovery_circuit_opens_skips_queries_and_recovers_after_cooldown() -> None:
    clock = _FakeClock()
    breaker = _breaker(threshold=1, recovery=30.0, clock=clock)
    client = FakeMCPClient(
        {"train": [_train_tool()], "trip": []},
        failures={"trip": ConnectionError("trip offline")},
    )
    adapter = MCPToolAdapter(
        client,
        server_names=["train", "trip"],
        now=lambda: _FIXED_NOW,
        clock=clock,
        discovery_retry_seconds=1.0,
        circuit_breaker=breaker,
    )

    first = await adapter.discover()

    assert client.calls == ["train", "trip"]
    assert "trip offline" in first.failed_servers["trip"]
    assert breaker.status("trip")["state"] is CircuitState.OPEN
    assert adapter.observability.server_status("trip")["discovery_count"] == 1

    clock.advance(2.0)
    second = await adapter.discover()

    assert client.calls == ["train", "trip"]
    assert second.failed_servers["trip"] == "circuit_open: MCP server 'trip' circuit is open"
    trip_status = second.server_status["trip"]
    assert trip_status.available is False
    assert trip_status.last_error == "circuit_open: MCP server 'trip' circuit is open"
    assert trip_status.next_retry_at is not None
    assert trip_status.next_retry_at > _FIXED_NOW + timedelta(seconds=1.0)
    assert trip_status.next_retry_at <= _FIXED_NOW + timedelta(seconds=30.0)
    assert trip_status.latency_ms == 0.0
    obs = adapter.observability.server_status("trip")
    assert obs["discovery_count"] == 1
    assert obs["discovery_failures"] == 1
    assert breaker.status("trip")["failure_count"] == 1

    clock.advance(28.0)
    client._failures.pop("trip")
    recovered = await adapter.discover()

    assert client.calls == ["train", "trip", "trip"]
    assert recovered.failed_servers == {}
    assert recovered.server_status["trip"].available is True
    assert breaker.status("trip")["state"] is CircuitState.CLOSED
    assert adapter.observability.server_status("trip")["discovery_count"] == 2
    assert adapter.observability.server_status("trip")["discovery_failures"] == 1


async def test_tool_call_circuit_opens_and_falls_back_to_closed_provider() -> None:
    clock = _FakeClock()
    breaker = _breaker(threshold=1, recovery=30.0, clock=clock)
    fliggy = _fliggy_hotel_tool(responses=[RuntimeError("fliggy down")])
    trip = _trip_hotel_tool(
        responses=[
            {"hotels": [{"hotel_id": "trip-1", "hotel_name": "Trip 酒店", "price": 400}]}
        ]
    )
    client = FakeMCPClient({"fliggy": [fliggy], "trip": [trip]})
    adapter = MCPToolAdapter(
        client,
        server_names=["fliggy", "trip"],
        now=lambda: _FIXED_NOW,
        clock=clock,
        circuit_breaker=breaker,
    )

    first = await adapter.execute(Capability.HOTEL, _HOTEL_PARAMS)

    assert first["provider"] == "trip.com"
    assert first["fallback_from"] == "fliggy"
    assert len(fliggy.calls) == 1
    assert len(trip.calls) == 1
    assert breaker.status("fliggy")["state"] is CircuitState.OPEN
    fliggy_obs = adapter.observability.server_status("fliggy")
    assert fliggy_obs["call_count"] == 1
    assert fliggy_obs["call_failures"] == 1
    assert fliggy_obs["last_call_error"] is not None
    assert "fliggy down" in fliggy_obs["last_call_error"]
    assert fliggy_obs["tools"]["search_hotels"]["call_count"] == 1
    assert fliggy_obs["tools"]["search_hotels"]["call_failures"] == 1
    trip_obs = adapter.observability.server_status("trip")
    assert trip_obs["call_count"] == 1
    assert trip_obs["call_failures"] == 0

    second = await adapter.execute(Capability.HOTEL, _HOTEL_PARAMS)

    assert second["provider"] == "trip.com"
    assert second["fallback_from"] == "fliggy"
    assert any("circuit_open" in warning for warning in second["warnings"])
    assert len(fliggy.calls) == 1
    assert len(trip.calls) == 2
    fliggy_obs_after = adapter.observability.server_status("fliggy")
    assert fliggy_obs_after["call_count"] == 1
    assert fliggy_obs_after["call_failures"] == 1
    assert breaker.status("fliggy")["failure_count"] == 1


async def test_all_providers_open_returns_structured_circuit_open_without_calls() -> None:
    clock = _FakeClock()
    breaker = _breaker(threshold=1, recovery=30.0, clock=clock)
    fliggy = _fliggy_hotel_tool(responses=[RuntimeError("fliggy down")])
    trip = _trip_hotel_tool(responses=[RuntimeError("trip down")])
    client = FakeMCPClient({"fliggy": [fliggy], "trip": [trip]})
    adapter = MCPToolAdapter(
        client,
        server_names=["fliggy", "trip"],
        now=lambda: _FIXED_NOW,
        clock=clock,
        circuit_breaker=breaker,
    )

    with pytest.raises(ToolFailure):
        await adapter.execute(Capability.HOTEL, _HOTEL_PARAMS)
    assert breaker.status("fliggy")["state"] is CircuitState.OPEN
    assert breaker.status("trip")["state"] is CircuitState.OPEN
    assert len(fliggy.calls) == 1
    assert len(trip.calls) == 1

    with pytest.raises(ToolFailure) as exc_info:
        await adapter.execute(Capability.HOTEL, _HOTEL_PARAMS)

    error = exc_info.value.error
    assert error.code == "circuit_open"
    assert error.layer is ErrorLayer.ROUTING
    assert error.retryable is True
    attempts = error.details["attempts"]
    assert len(attempts) == 2
    assert {attempt["server"] for attempt in attempts} == {"fliggy", "trip"}
    assert all(attempt["code"] == "circuit_open" for attempt in attempts)
    assert all(attempt["layer"] == ErrorLayer.ROUTING.value for attempt in attempts)
    assert all(attempt["skipped"] is True for attempt in attempts)
    assert len(fliggy.calls) == 1
    assert len(trip.calls) == 1
    assert adapter.observability.server_status("fliggy")["call_count"] == 1
    assert adapter.observability.server_status("trip")["call_count"] == 1


async def test_breaker_half_open_success_closes_and_failure_reopens() -> None:
    clock = _FakeClock()
    breaker = _breaker(threshold=1, recovery=30.0, clock=clock)
    poi = _poi_tool(
        responses=[
            RuntimeError("down"),
            _POI_PAYLOAD,
            RuntimeError("down-again"),
            RuntimeError("still-down"),
        ]
    )
    client = FakeMCPClient({"amap": [poi]})
    adapter = MCPToolAdapter(
        client,
        server_names=["amap"],
        now=lambda: _FIXED_NOW,
        clock=clock,
        circuit_breaker=breaker,
    )
    params = {"city": "杭州", "keyword": "西湖"}

    with pytest.raises(ToolFailure):
        await adapter.execute(Capability.POI, params)
    assert breaker.status("amap")["state"] is CircuitState.OPEN

    clock.advance(30.0)
    result = await adapter.execute(Capability.POI, params)
    assert result["provider"] == "amap"
    assert breaker.status("amap")["state"] is CircuitState.CLOSED
    assert breaker.status("amap")["failure_count"] == 0

    with pytest.raises(ToolFailure):
        await adapter.execute(Capability.POI, params)
    assert breaker.status("amap")["state"] is CircuitState.OPEN

    clock.advance(30.0)
    with pytest.raises(ToolFailure):
        await adapter.execute(Capability.POI, params)
    status = breaker.status("amap")
    assert status["state"] is CircuitState.OPEN
    assert status["remaining_cooldown_seconds"] == 30.0
    assert len(poi.calls) == 4
    obs = adapter.observability.server_status("amap")
    assert obs["call_count"] == 4
    assert obs["call_failures"] == 3


async def test_canonical_tool_calls_record_observability_and_breaker() -> None:
    clock = _FakeClock()
    poi = _poi_tool(
        responses=[
            _POI_PAYLOAD,
            {"isError": True, "content": [{"type": "text", "text": "upstream boom"}]},
        ]
    )
    client = FakeMCPClient({"amap": [poi]})
    adapter = MCPToolAdapter(
        client,
        server_names=["amap"],
        now=lambda: _FIXED_NOW,
        clock=clock,
    )

    result = await adapter.execute(Capability.POI, {"city": "杭州", "keyword": "西湖"})
    assert result["provider"] == "amap"

    with pytest.raises(ToolFailure) as exc_info:
        await adapter.execute(Capability.POI, {"city": "杭州", "keyword": "灵隐寺"})
    assert exc_info.value.error.code == "mcp_tool_error"

    obs = adapter.observability.server_status("amap")
    assert obs["call_count"] == 2
    assert obs["call_failures"] == 1
    assert obs["last_call_error"] is not None
    assert "upstream boom" in obs["last_call_error"]
    assert obs["call_latency_ms"] is not None
    assert obs["call_latency_ms"] >= 0
    assert obs["call_latency_avg_ms"] is not None
    assert obs["call_latency_avg_ms"] >= 0
    tool = obs["tools"]["maps_text_search"]
    assert tool["call_count"] == 2
    assert tool["call_failures"] == 1
    assert tool["last_error"] is not None
    assert "upstream boom" in tool["last_error"]
    breaker_status = adapter.circuit_breaker.status("amap")
    assert breaker_status["failure_count"] == 1
    assert breaker_status["state"] is CircuitState.CLOSED


async def test_native_tool_calls_record_observability_and_breaker_gating() -> None:
    clock = _FakeClock()
    breaker = _breaker(threshold=1, recovery=30.0, clock=clock)
    hotel = _native_hotel_tool(
        responses=[_NATIVE_HOTEL_PAYLOAD, RuntimeError("native boom")]
    )
    client = FakeMCPClient({"fliggy": [hotel]})
    registry = ToolRegistry()
    adapter = MCPToolAdapter(
        client,
        server_names=["fliggy"],
        now=lambda: _FIXED_NOW,
        clock=clock,
        native_registry=registry,
        circuit_breaker=breaker,
    )
    await adapter.discover()
    assert registry.find("search_hotel") is not None
    gateway = ToolGateway(registry, max_retries=0)

    first = await gateway.execute(
        "search_hotel",
        _NATIVE_HOTEL_PARAMS,
        ToolContext(node="research"),
    )
    assert first.success is True
    assert first.data["provider"] == "fliggy"
    obs = adapter.observability.server_status("fliggy")
    assert obs["call_count"] == 1
    assert obs["call_failures"] == 0
    assert obs["tools"]["search_hotel"]["call_count"] == 1
    assert obs["tools"]["search_hotel"]["call_failures"] == 0

    second = await gateway.execute(
        "search_hotel",
        {**_NATIVE_HOTEL_PARAMS, "dest_name": "宁波"},
        ToolContext(node="research"),
    )
    assert second.success is False
    assert second.error is not None
    assert second.error.code == "mcp_execution_error"
    assert breaker.status("fliggy")["state"] is CircuitState.OPEN
    obs = adapter.observability.server_status("fliggy")
    assert obs["call_count"] == 2
    assert obs["call_failures"] == 1
    assert obs["last_call_error"] is not None
    assert "native boom" in obs["last_call_error"]
    assert obs["tools"]["search_hotel"]["call_failures"] == 1

    third = await gateway.execute(
        "search_hotel",
        {**_NATIVE_HOTEL_PARAMS, "dest_name": "温州"},
        ToolContext(node="research"),
    )
    assert third.success is False
    assert third.error is not None
    assert third.error.code == "circuit_open"
    assert third.error.layer is ErrorLayer.ROUTING
    assert third.error.retryable is True
    assert len(hotel.calls) == 2
    obs = adapter.observability.server_status("fliggy")
    assert obs["call_count"] == 2
    assert obs["call_failures"] == 1


def test_tools_status_servers_diagnostics_after_call_fallback_and_refresh(
    tmp_path: Path,
) -> None:
    settings = _make_settings(tmp_path)
    fliggy = _fliggy_hotel_tool(responses=[RuntimeError("fliggy down")])
    trip = _trip_hotel_tool(
        responses=[
            {"hotels": [{"hotel_id": "trip-1", "hotel_name": "Trip 酒店", "price": 400}]}
        ]
    )
    mcp_client = FakeMCPClient({"fliggy": [fliggy], "trip": [trip]})
    service = TravelService(settings=settings, mcp_client=mcp_client)
    app = create_app(service=service, settings=settings)
    try:
        result = asyncio.run(
            service.gateway.execute(
                "search-hotels",
                _HOTEL_PARAMS,
                ToolContext(node="research"),
            )
        )
        assert result.success is True
        assert result.data["provider"] == "trip.com"
        assert result.data["fallback_from"] == "fliggy"

        http = TestClient(app)
        response = http.get("/tools/status")
        assert response.status_code == 200
        body = response.json()
        assert set(body) == {"registered", "availability", "servers"}
        assert json.loads(json.dumps(body)) == body
        servers = body["servers"]
        assert set(servers) == {"fliggy", "trip"}
        for diagnostics in servers.values():
            assert set(diagnostics) == _DIAGNOSTIC_FIELDS

        fliggy_diag = servers["fliggy"]
        assert fliggy_diag["available"] is True
        assert fliggy_diag["tool_count"] == 1
        assert fliggy_diag["last_checked_at"] is not None
        assert fliggy_diag["last_error"] is None
        assert fliggy_diag["next_retry_at"] is None
        assert fliggy_diag["discovery_latency_ms"] is not None
        assert fliggy_diag["discovery_latency_ms"] >= 0
        assert fliggy_diag["discovery_count"] == 1
        assert fliggy_diag["discovery_failures"] == 0
        assert fliggy_diag["call_count"] == 1
        assert fliggy_diag["call_failures"] == 1
        assert fliggy_diag["last_call_error"] is not None
        assert "fliggy down" in fliggy_diag["last_call_error"]
        assert fliggy_diag["call_latency_ms"] is not None
        assert fliggy_diag["call_latency_ms"] >= 0
        assert fliggy_diag["call_latency_avg_ms"] is not None
        assert fliggy_diag["call_latency_avg_ms"] >= 0
        assert fliggy_diag["tools"]["search_hotels"]["call_count"] == 1
        assert fliggy_diag["tools"]["search_hotels"]["call_failures"] == 1
        assert fliggy_diag["circuit_state"] == "closed"
        assert fliggy_diag["circuit_failure_count"] == 1
        assert fliggy_diag["circuit_remaining_cooldown_seconds"] is None

        trip_diag = servers["trip"]
        assert trip_diag["available"] is True
        assert trip_diag["tool_count"] == 1
        assert trip_diag["call_count"] == 1
        assert trip_diag["call_failures"] == 0
        assert trip_diag["last_call_error"] is None
        assert trip_diag["tools"]["trip_search_hotels"]["call_count"] == 1
        assert trip_diag["circuit_state"] == "closed"
        assert trip_diag["circuit_failure_count"] == 0
        assert service.mcp_server_diagnostics() == servers

        refreshed = http.get("/tools/status?refresh=true")
        assert refreshed.status_code == 200
        refreshed_servers = refreshed.json()["servers"]
        assert refreshed_servers["fliggy"]["discovery_count"] == 2
        assert refreshed_servers["trip"]["discovery_count"] == 2
        assert refreshed_servers["fliggy"]["call_count"] == 1
        assert refreshed_servers["fliggy"]["call_failures"] == 1
        assert refreshed_servers["trip"]["call_count"] == 1
        assert sorted(
            name for name in mcp_client.calls if name is not None
        ) == ["fliggy", "fliggy", "trip", "trip"]
    finally:
        service.close()


def test_tools_status_servers_diagnostics_after_lifespan_warmup(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, warmup=True)
    mcp_client = FakeMCPClient({"fliggy": [_fliggy_hotel_tool()]})
    service = TravelService(settings=settings, mcp_client=mcp_client)
    app = create_app(service=service, settings=settings)

    with TestClient(app) as http:
        deadline = time.monotonic() + 3.0
        body: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            response = http.get("/tools/status")
            assert response.status_code == 200
            candidate = response.json()
            if candidate["availability"].get("hotel", {}).get("available"):
                body = candidate
                break
            time.sleep(0.02)
        assert body is not None
        diagnostics = body["servers"]["fliggy"]
        assert set(diagnostics) == _DIAGNOSTIC_FIELDS
        assert diagnostics["available"] is True
        assert diagnostics["tool_count"] == 1
        assert diagnostics["discovery_count"] >= 1
        assert diagnostics["circuit_state"] == "closed"


def test_tools_status_servers_diagnostics_with_persistent_session_client(
    tmp_path: Path,
) -> None:
    settings = _make_settings(tmp_path)
    mcp_client = FakeSessionClient(
        {"amap": [_session_poi_tool()]},
        handler=_poi_session_handler,
    )
    service = TravelService(settings=settings, mcp_client=mcp_client)
    app = create_app(service=service, settings=settings)
    try:
        with TestClient(app) as http:
            response = http.get("/tools/status?refresh=true")
            assert response.status_code == 200
            servers = response.json()["servers"]
            assert set(servers) == {"amap"}
            assert servers["amap"]["available"] is True
            assert servers["amap"]["tool_count"] == 1
            assert servers["amap"]["discovery_count"] == 1
            assert servers["amap"]["call_count"] == 0

            result = asyncio.run(
                service.gateway.execute(
                    "search-pois",
                    {"city": "杭州", "keyword": "西湖"},
                    ToolContext(node="research"),
                )
            )
            assert result.success is True

            after = http.get("/tools/status").json()["servers"]["amap"]
            assert after["call_count"] == 1
            assert after["call_failures"] == 0
            assert after["last_call_error"] is None
            assert after["tools"]["maps_text_search"]["call_count"] == 1
            assert after["circuit_state"] == "closed"
    finally:
        service.close()


def test_tools_status_servers_empty_without_mcp_adapter(tmp_path: Path) -> None:
    settings = _no_adapter_settings(tmp_path)
    service = TravelService(settings=settings)
    try:
        assert service.mcp_adapter is None
        assert service.mcp_server_diagnostics() == {}
        app = create_app(service=service, settings=settings)
        http = TestClient(app)
        response = http.get("/tools/status")
        assert response.status_code == 200
        body = response.json()
        assert set(body) == {"registered", "availability", "servers"}
        assert body["servers"] == {}
    finally:
        service.close()
