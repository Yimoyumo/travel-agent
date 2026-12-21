"""Integration tests for persistent MCP sessions in adapter and service lifecycle."""

from __future__ import annotations

import asyncio
import json
import threading
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mcp.types import CallToolResult, TextContent

from travel_agent.api.app import create_app
from travel_agent.api.service import TravelService
from travel_agent.config import Settings
from travel_agent.domain.enums import Capability, ErrorLayer
from travel_agent.tools import ToolContext, ToolFailure
from travel_agent.tools.mcp.adapter import MCPToolAdapter, _result_is_error
from travel_agent.tools.mcp.session_manager import MCPSessionManager
from travel_agent.tools.normalizing import normalize_mcp_result

FIXED_NOW = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class FakeToolDescriptor:
    """MCP-like tool descriptor returned by fake ``list_tools``."""

    name: str
    description: str
    inputSchema: dict[str, Any]


CallHandler = Callable[["FakeSession", str, dict[str, Any]], Awaitable[Any]]


class FakeSession:
    """Fake MCP session recording tool calls and returning configured results."""

    def __init__(self, client: FakeSessionClient, server_name: str) -> None:
        self.client = client
        self.server_name = server_name
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.closed = False

    async def list_tools(self) -> Any:
        """Return configured tool descriptors, honoring failures and blocking."""
        self.client.list_tools_calls += 1
        if self.server_name in self.client.block_list_tools:
            self.client.list_tools_started.set()
            if not self.client.list_tools_release.is_set():
                while not self.client.list_tools_release.is_set():
                    await asyncio.sleep(0.005)
        failures = self.client.list_tools_failures.get(self.server_name)
        if failures:
            failure = failures.pop(0)
            if failure is not None:
                raise failure
        return SimpleNamespace(tools=list(self.client.servers.get(self.server_name, [])))

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
    ) -> Any:
        """Record and execute one tool call using the configured handler."""
        args = dict(arguments or {})
        self.calls.append((name, args))
        handler = self.client.handler
        if handler is None:
            return self.client.default_result
        return await handler(self, name, args)


class FakeSessionClient:
    """Fake MultiServerMCPClient exposing ``session(server_name)`` contexts."""

    def __init__(
        self,
        servers: Mapping[str, Sequence[Any]],
        *,
        handler: CallHandler | None = None,
        default_result: Any = None,
    ) -> None:
        self.servers = {name: list(tools) for name, tools in servers.items()}
        self.connections: dict[str, dict[str, Any]] = {name: {} for name in servers}
        self.handler = handler
        self.default_result: Any = (
            default_result
            if default_result is not None
            else {"content": [{"type": "text", "text": "ok"}], "isError": False}
        )
        self.connects: list[str] = []
        self.entries: Counter[str] = Counter()
        self.exits: Counter[str] = Counter()
        self.active_sessions: Counter[str] = Counter()
        self.sessions: list[FakeSession] = []
        self.list_tools_calls = 0
        self.list_tools_failures: dict[str, list[BaseException | None]] = {}
        self.block_list_tools: set[str] = set()
        self.list_tools_started = threading.Event()
        self.list_tools_release = threading.Event()

    @asynccontextmanager
    async def session(self, server_name: str) -> Any:
        """Open one fake session and track its enter/exit lifecycle."""
        self.connects.append(server_name)
        session = FakeSession(self, server_name)
        self.sessions.append(session)
        self.entries[server_name] += 1
        self.active_sessions[server_name] += 1
        try:
            yield session
        finally:
            session.closed = True
            self.active_sessions[server_name] -= 1
            self.exits[server_name] += 1


class LegacyTool:
    """Minimal LangChain-like tool used by the legacy ``get_tools`` path."""

    def __init__(self) -> None:
        self.name = "maps_text_search"
        self.description = "Amap POI search"
        self.input_schema: dict[str, Any] = {
            "type": "object",
            "properties": {"city": {"type": "string"}, "query": {"type": "string"}},
            "required": ["city", "query"],
        }
        self.calls: list[dict[str, Any]] = []

    async def ainvoke(self, arguments: dict[str, Any]) -> Any:
        """Record arguments and return a deterministic POI payload."""
        self.calls.append(dict(arguments))
        return {
            "pois": [
                {
                    "id": "poi-legacy",
                    "name": f"{arguments['city']}-{arguments['query']}",
                    "address": "西湖区",
                    "url": "https://www.amap.com/poi/poi-legacy",
                }
            ]
        }


class LegacyClient:
    """Fake legacy client exposing only ``get_tools`` (no ``session``)."""

    def __init__(self, tools: Sequence[LegacyTool]) -> None:
        self.connections: dict[str, dict[str, Any]] = {"amap": {}}
        self.tools = list(tools)
        self.calls: list[str | None] = []

    async def get_tools(self, *, server_name: str | None = None) -> list[LegacyTool]:
        """Record and return tools for one server."""
        self.calls.append(server_name)
        return list(self.tools)


def _poi_tool() -> FakeToolDescriptor:
    return FakeToolDescriptor(
        name="maps_text_search",
        description="Amap POI search",
        inputSchema={
            "type": "object",
            "properties": {"city": {"type": "string"}, "query": {"type": "string"}},
            "required": ["city", "query"],
        },
    )


def _fliggy_hotel_tool() -> FakeToolDescriptor:
    return FakeToolDescriptor(
        name="search_hotel",
        description="Fliggy hotel search",
        inputSchema={
            "type": "object",
            "properties": {
                "dest_name": {"type": "string"},
                "check_in_date": {"type": "string"},
                "check_out_date": {"type": "string"},
            },
            "required": ["dest_name"],
        },
    )


def _trip_hotel_tool() -> FakeToolDescriptor:
    return FakeToolDescriptor(
        name="search_hotels",
        description="Trip.com hotel search",
        inputSchema={
            "type": "object",
            "properties": {
                "city": {"type": "string"},
                "check_in": {"type": "string"},
                "check_out": {"type": "string"},
                "guests": {"type": "integer"},
            },
            "required": ["city"],
        },
    )


def _poi_handler(city: str, query: str) -> dict[str, Any]:
    return {
        "pois": [
            {
                "id": f"poi-{query}",
                "name": f"{city}-{query}",
                "address": "西湖区",
                "url": f"https://www.amap.com/poi/{query}",
            }
        ]
    }


async def _poi_session_handler(
    session: FakeSession,
    name: str,
    args: dict[str, Any],
) -> Any:
    del session, name
    return _poi_handler(args["city"], args["query"])


def _make_settings(
    tmp_path: Path,
    *,
    warmup: bool = False,
    retry_seconds: float = 30.0,
) -> Settings:
    return Settings(
        data_dir=str(tmp_path / "data"),
        output_dir=str(tmp_path / "output"),
        checkpoint_db_path=str(tmp_path / "checkpoints.sqlite"),
        approval_db_path=str(tmp_path / "approvals.sqlite"),
        idempotency_db_path=str(tmp_path / "idempotency.sqlite"),
        audit_log_path=str(tmp_path / "audit.jsonl"),
        mcp_warmup_enabled=warmup,
        mcp_discovery_retry_seconds=retry_seconds,
    )


async def test_adapter_with_injected_manager_reuses_one_session() -> None:
    client = FakeSessionClient({"amap": [_poi_tool()]}, handler=_poi_session_handler)
    manager = MCPSessionManager(client)
    adapter = MCPToolAdapter(
        client,
        server_names=["amap"],
        now=lambda: FIXED_NOW,
        session_manager=manager,
    )
    try:
        assert adapter.session_manager is manager
        assert adapter.owns_session_manager is False
        first = await adapter.execute(Capability.POI, {"city": "杭州", "keyword": "西湖"})
        second = await adapter.execute(Capability.POI, {"city": "杭州", "keyword": "灵隐寺"})

        assert len(first["candidates"]) == 1
        assert first["candidates"][0]["name"] == "杭州-西湖"
        assert first["evidence"][0]["provider"] == "amap"
        assert second["candidates"][0]["name"] == "杭州-灵隐寺"
        assert adapter.discovery is not None
        assert len(adapter.discovery.bindings[Capability.POI]) == 1
        assert client.connects == ["amap"]
        assert client.entries["amap"] == 1
        assert client.exits["amap"] == 0
        assert client.list_tools_calls == 1
        assert client.sessions[0].calls == [
            ("maps_text_search", {"city": "杭州", "query": "西湖"}),
            ("maps_text_search", {"city": "杭州", "query": "灵隐寺"}),
        ]

        adapter.shutdown()
        assert manager.is_closed is False
    finally:
        await manager.close()
    assert client.exits["amap"] == 1
    assert client.active_sessions["amap"] == 0


async def test_adapter_owned_manager_shutdown_is_idempotent() -> None:
    client = FakeSessionClient({"amap": [_poi_tool()]}, handler=_poi_session_handler)
    manager = MCPSessionManager(client)
    adapter = MCPToolAdapter(
        client,
        server_names=["amap"],
        session_manager=manager,
        owns_session_manager=True,
    )
    try:
        await adapter.discover()
        assert client.entries["amap"] == 1
        adapter.shutdown()
        assert manager.is_closed is True
        assert manager.is_running is False
        assert client.exits["amap"] == 1
        adapter.close()
        adapter.shutdown()
        assert client.exits["amap"] == 1
    finally:
        await manager.close()


async def test_adapter_normalizes_raw_mcp_result_variants_and_errors() -> None:
    payload = _poi_handler("杭州", "西湖")

    async def handler(
        session: FakeSession,
        name: str,
        args: dict[str, Any],
    ) -> Any:
        del session, name
        mode = args["query"]
        if mode == "call-text":
            return CallToolResult(
                content=[
                    TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))
                ]
            )
        if mode == "call-structured":
            return CallToolResult(content=[], structuredContent=payload)
        if mode == "namespace-structured":
            return SimpleNamespace(content=[], structuredContent=payload, isError=False)
        if mode == "namespace-content":
            return SimpleNamespace(
                content=[
                    SimpleNamespace(
                        type="text",
                        text=json.dumps(payload, ensure_ascii=False),
                    )
                ],
                isError=False,
            )
        if mode == "error":
            return CallToolResult(
                content=[TextContent(type="text", text="upstream boom")],
                isError=True,
            )
        raise AssertionError(f"unexpected mode {mode}")

    client = FakeSessionClient({"amap": [_poi_tool()]}, handler=handler)
    manager = MCPSessionManager(client)
    adapter = MCPToolAdapter(
        client,
        server_names=["amap"],
        now=lambda: FIXED_NOW,
        session_manager=manager,
    )
    try:
        for mode in (
            "call-text",
            "call-structured",
            "namespace-structured",
            "namespace-content",
        ):
            result = await adapter.execute(Capability.POI, {"city": "杭州", "keyword": mode})
            assert result["candidates"][0]["name"] == "杭州-西湖"
            assert result["evidence"][0]["provider"] == "amap"

        with pytest.raises(ToolFailure) as exc_info:
            await adapter.execute(Capability.POI, {"city": "杭州", "keyword": "error"})
        error = exc_info.value.error
        assert error.layer is ErrorLayer.EXECUTION
        assert error.code == "mcp_tool_error"
        assert "upstream boom" in error.message
        assert error.details["attempts"][0]["server"] == "amap"

        assert _result_is_error(
            {"isError": True, "content": [{"type": "text", "text": "bad mapping"}]}
        ) == (True, "bad mapping")
        assert _result_is_error(SimpleNamespace(is_error=True, content="snake error")) == (
            True,
            "snake error",
        )
        assert _result_is_error(CallToolResult(content=[], isError=False)) == (False, "")
        assert client.entries["amap"] == 1
        assert len(client.sessions[0].calls) == 5
    finally:
        await manager.close()


def test_result_raw_pydantic_normalizes_without_adapter() -> None:
    raw = CallToolResult(
        content=[
            TextContent(
                type="text",
                text=json.dumps(_poi_handler("杭州", "西湖"), ensure_ascii=False),
            )
        ]
    )
    is_error, message = _result_is_error(raw)
    assert is_error is False
    assert message == ""
    normalized = normalize_mcp_result(
        raw,
        provider="amap",
        capability=Capability.POI,
        query="q",
        fetched_at=FIXED_NOW,
    )
    assert normalized.candidates[0].name == "杭州-西湖"


def test_service_bootstrap_session_manager_and_cross_thread_reuse(
    tmp_path: Path,
) -> None:
    client = FakeSessionClient({"amap": [_poi_tool()]}, handler=_poi_session_handler)
    settings = _make_settings(tmp_path)
    service = TravelService(settings=settings, mcp_client=client)
    manager = service._mcp_session_manager
    assert isinstance(manager, MCPSessionManager)
    active_manager = manager
    assert service.mcp_adapter is not None
    assert service.mcp_adapter.session_manager is active_manager

    results: list[Any] = [None] * 4

    def _worker(index: int) -> None:
        async def _run() -> Any:
            return await service.gateway.execute(
                "search-pois",
                {"city": "杭州", "keyword": f"景点{index}"},
                ToolContext(trip_id="trip-1", node="research"),
            )

        results[index] = asyncio.run(_run())

    try:
        threads = [threading.Thread(target=_worker, args=(index,)) for index in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5.0)
            assert not thread.is_alive()
        assert all(result is not None for result in results)
        assert all(result.success is True for result in results)
        names = {result.data["candidates"][0]["name"] for result in results}
        assert names == {f"杭州-景点{i}" for i in range(4)}
        assert client.connects == ["amap"]
        assert client.entries["amap"] == 1
        assert client.active_sessions["amap"] == 1
        assert len(client.sessions[0].calls) == 4

        assert active_manager.is_running is True
        service.close()
        assert service._mcp_session_manager is None
        assert active_manager.is_closed is True
        assert active_manager.is_running is False
        assert client.exits["amap"] == 1
        assert client.active_sessions["amap"] == 0
        service.close()
        assert client.exits["amap"] == 1
    finally:
        service.close()


def test_fallback_to_trip_when_fliggy_session_call_fails(tmp_path: Path) -> None:
    async def handler(
        session: FakeSession,
        name: str,
        args: dict[str, Any],
    ) -> Any:
        del name, args
        if session.server_name == "fliggy":
            raise ConnectionError("fliggy session down")
        return {
            "hotels": [
                {
                    "hotel_id": "trip-1",
                    "hotel_name": "Trip 酒店",
                    "price": 400,
                }
            ]
        }

    client = FakeSessionClient(
        {"fliggy": [_fliggy_hotel_tool()], "trip": [_trip_hotel_tool()]},
        handler=handler,
    )
    settings = _make_settings(tmp_path)
    service = TravelService(settings=settings, mcp_client=client)
    try:
        assert service.mcp_adapter is not None
        result = asyncio.run(
            service.mcp_adapter.execute(
                Capability.HOTEL,
                {
                    "city": "杭州",
                    "check_in": "2026-12-20",
                    "check_out": "2026-12-22",
                    "guests": 2,
                },
            )
        )
        assert result["provider"] == "trip.com"
        assert result["fallback_from"] == "fliggy"
        assert result["candidates"][0]["name"] == "Trip 酒店"
        assert any("已切换到 trip" in warning for warning in result["warnings"])
        assert client.connects == ["fliggy", "trip"]
        assert client.entries == {"fliggy": 1, "trip": 1}
        assert client.exits["fliggy"] == 1
        assert client.exits["trip"] == 0
        fliggy_session = next(
            session for session in client.sessions if session.server_name == "fliggy"
        )
        trip_session = next(
            session for session in client.sessions if session.server_name == "trip"
        )
        assert [name for name, _ in fliggy_session.calls] == ["search_hotel"]
        assert [name for name, _ in trip_session.calls] == ["search_hotels"]
    finally:
        service.close()
    assert client.exits["trip"] == 1
    assert client.active_sessions["trip"] == 0


def test_legacy_client_without_session_keeps_get_tools_path(tmp_path: Path) -> None:
    tool = LegacyTool()
    client = LegacyClient([tool])
    settings = _make_settings(tmp_path)
    service = TravelService(settings=settings, mcp_client=client)
    try:
        assert service._mcp_session_manager is None
        assert service.mcp_adapter is not None
        assert service.mcp_adapter.session_manager is None
        assert service.mcp_adapter.owns_session_manager is False

        result = asyncio.run(
            service.gateway.execute(
                "search-pois",
                {"city": "杭州", "keyword": "西湖"},
                ToolContext(trip_id="trip-1", node="research"),
            )
        )
        assert result.success is True
        assert result.data["candidates"][0]["name"] == "杭州-西湖"
        assert client.calls == ["amap"]
        assert tool.calls == [{"city": "杭州", "query": "西湖"}]
    finally:
        service.close()
    service.close()


async def test_session_discovery_failure_is_isolated_and_recovers_after_cooldowns() -> None:
    client = FakeSessionClient(
        {
            "amap": [_poi_tool()],
            "trip": [_trip_hotel_tool()],
        },
    )
    client.list_tools_failures["trip"] = [ConnectionError("trip discovery down")]
    manager = MCPSessionManager(client, reconnect_cooldown_seconds=0.01)
    adapter = MCPToolAdapter(
        client,
        server_names=["amap", "trip"],
        session_manager=manager,
        discovery_timeout_seconds=0.5,
        discovery_retry_seconds=0.01,
    )
    try:
        first = await adapter.discover()
        assert "trip" in first.failed_servers
        assert first.server_status["amap"].available is True
        assert first.server_status["trip"].available is False
        assert first.server_status["trip"].last_error is not None
        assert first.bindings[Capability.POI]
        assert first.bindings[Capability.HOTEL] == []
        assert client.entries["amap"] == 1
        assert client.entries["trip"] == 1
        assert client.exits["trip"] == 1

        await asyncio.sleep(0.05)
        second = await adapter.discover()
        assert second.failed_servers == {}
        assert second.bindings[Capability.POI]
        assert second.bindings[Capability.HOTEL]
        assert second.server_status["trip"].available is True
        assert client.entries["amap"] == 1
        assert client.entries["trip"] == 2
        assert client.connects == ["amap", "trip", "trip"]
        assert client.exits["amap"] == 0
        assert client.exits["trip"] == 1
    finally:
        await manager.close()
    assert client.exits["amap"] == 1
    assert client.exits["trip"] == 2


def test_warmup_and_refresh_reuse_session_and_close_manager(tmp_path: Path) -> None:
    client = FakeSessionClient({"amap": [_poi_tool()]}, handler=_poi_session_handler)
    settings = _make_settings(tmp_path, warmup=True)
    service = TravelService(settings=settings, mcp_client=client)
    manager = service._mcp_session_manager
    assert isinstance(manager, MCPSessionManager)
    app = create_app(service=service, settings=settings)

    with TestClient(app) as http:
        first = http.get("/tools/status")
        assert first.status_code == 200, first.text
        body = first.json()
        assert body["availability"]["poi"]["available"] is True
        assert body["availability"]["poi"]["servers"] == ["amap"]
        assert "maps_text_search" in body["registered"]

        refreshed = http.get("/tools/status?refresh=true")
        assert refreshed.status_code == 200, refreshed.text
        assert refreshed.json()["availability"]["poi"]["available"] is True
        assert client.entries["amap"] == 1
        assert client.list_tools_calls == 2
        assert manager.is_running is True

    assert manager.is_closed is True
    assert manager.is_running is False
    assert service._mcp_session_manager is None
    assert client.exits["amap"] == 1
    assert client.active_sessions["amap"] == 0


async def test_shutdown_cancels_in_progress_discovery_without_hanging() -> None:
    client = FakeSessionClient({"amap": [_poi_tool()]})
    client.block_list_tools = {"amap"}
    manager = MCPSessionManager(client)
    adapter = MCPToolAdapter(client, server_names=["amap"], session_manager=manager)
    try:
        task = asyncio.create_task(adapter.discover())
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 2.0
        while not client.list_tools_started.is_set():
            if loop.time() >= deadline:
                raise AssertionError("discovery did not start")
            await asyncio.sleep(0.005)

        await asyncio.wait_for(asyncio.to_thread(manager.shutdown), timeout=2.0)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2.0)
        assert manager.is_closed is True
        assert manager.is_running is False
        assert client.exits["amap"] == 1
        assert client.active_sessions["amap"] == 0
    finally:
        client.list_tools_release.set()
        await manager.close()
