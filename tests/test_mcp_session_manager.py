"""Tests for the persistent MCP session manager and its loop-agnostic API."""

from __future__ import annotations

import asyncio
import json
import threading
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from travel_agent.domain.enums import Capability, ErrorLayer
from travel_agent.tools.mcp import (
    MCPSessionManager,
    MCPSessionUnavailableError,
    PersistentMCPTool,
    classify_mcp_error,
)
from travel_agent.tools.mcp.adapter import MCPToolAdapter, _invoke_mcp_tool
from travel_agent.tools.mcp.discovery import _extract_schema_from_tool

FIXED_NOW_ISO = "2026-12-15T10:00:00+00:00"


@dataclass(frozen=True)
class FakeToolDescriptor:
    """MCP-like tool descriptor returned by fake ``list_tools``."""

    name: str
    description: str
    inputSchema: dict[str, Any]


CallHandler = Callable[["FakeMCPSession", str, dict[str, Any]], Awaitable[Any]]


class FakeMCPSession:
    """Fake session supporting list_tools/call_tool and cancellation tracking."""

    def __init__(self, client: FakeMCPClient, server_name: str) -> None:
        self.client = client
        self.server_name = server_name
        self.closed = False
        self.enter_task: Any = None
        self.exit_task: Any = None
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.active_calls = 0
        self.max_active_calls = 0
        self.cancelled_calls = 0

    async def list_tools(self) -> Any:
        """Return descriptors configured for this server."""
        self.client.list_tools_calls += 1
        if self.client.list_tools_delay:
            await asyncio.sleep(self.client.list_tools_delay)
        if self.client.list_tools_failures:
            failure = self.client.list_tools_failures.pop(0)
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
        self.active_calls += 1
        self.max_active_calls = max(self.max_active_calls, self.active_calls)
        self.client.active_calls_by_server[self.server_name] = max(
            self.client.active_calls_by_server[self.server_name],
            self.active_calls,
        )
        try:
            handler = self.client.handler
            if handler is None:
                return self.client.default_result
            return await handler(self, name, args)
        except asyncio.CancelledError:
            self.cancelled_calls += 1
            raise
        finally:
            self.active_calls -= 1


class FakeMCPClient:
    """Fake MultiServerMCPClient exposing one session context manager per server."""

    def __init__(
        self,
        servers: Mapping[str, Sequence[Any]],
        *,
        handler: CallHandler | None = None,
        default_result: Any = None,
    ) -> None:
        self.servers = {name: list(tools) for name, tools in servers.items()}
        self.handler = handler
        self.default_result = (
            default_result
            if default_result is not None
            else {"content": [{"type": "text", "text": "ok"}], "isError": False}
        )
        self.connects: list[str] = []
        self.entries: Counter[str] = Counter()
        self.exits: Counter[str] = Counter()
        self.active_sessions: Counter[str] = Counter()
        self.sessions: list[FakeMCPSession] = []
        self.active_calls_by_server: dict[str, int] = {name: 0 for name in servers}
        self.list_tools_calls = 0
        self.connect_delays: dict[str, float] = {}
        self.connect_failures: dict[str, list[BaseException | None]] = {}
        self.list_tools_delay = 0.0
        self.list_tools_failures: list[BaseException | None] = []

    @asynccontextmanager
    async def session(self, server_name: str) -> Any:
        """Open a fake session, tracking entry/exit and configured failures."""
        self.connects.append(server_name)
        failures = self.connect_failures.get(server_name)
        if failures:
            failure = failures.pop(0)
            if failure is not None:
                raise failure
        delay = self.connect_delays.get(server_name, 0.0)
        if delay:
            await asyncio.sleep(delay)
        session = FakeMCPSession(self, server_name)
        session.enter_task = asyncio.current_task()
        self.sessions.append(session)
        self.entries[server_name] += 1
        self.active_sessions[server_name] += 1
        try:
            yield session
        finally:
            session.exit_task = asyncio.current_task()
            self.active_sessions[server_name] -= 1
            self.exits[server_name] += 1
            session.closed = True


async def _wait_until(
    predicate: Callable[[], bool],
    *,
    timeout: float = 1.0,
) -> None:
    """Poll a synchronous predicate with tiny event-loop yields."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() >= deadline:
            raise AssertionError("condition was not met before timeout")
        await asyncio.sleep(0.005)


def _make_manager(
    client: FakeMCPClient,
    *,
    clock_now: list[float] | None = None,
    **kwargs: Any,
) -> MCPSessionManager:
    """Build a manager with a unique thread name and injectable clock."""
    now = clock_now if clock_now is not None else [0.0]
    return MCPSessionManager(
        client,
        clock=lambda: now[0],
        thread_name=f"mcp-session-test-{uuid4().hex}",
        **kwargs,
    )


async def test_environment_uses_fake_client_and_no_real_mcp() -> None:
    client = FakeMCPClient({"srv": []})
    manager = _make_manager(client)
    await manager.start()
    try:
        assert manager.is_running is True
        assert client.connects == []
    finally:
        await manager.close()


async def test_persistent_session_is_reused_across_list_and_call_operations() -> None:
    tool = FakeToolDescriptor(
        name="maps_text_search",
        description="Amap POI search",
        inputSchema={
            "type": "object",
            "properties": {"city": {"type": "string"}, "query": {"type": "string"}},
            "required": ["city", "query"],
        },
    )
    client = FakeMCPClient({"amap": [tool]}, default_result={"ok": True})
    manager = _make_manager(client)
    try:
        await manager.start()
        first_tools = await manager.list_tools("amap")
        second_tools = await manager.list_tools("amap")
        for index in range(5):
            assert await manager.call_tool("amap", "maps_text_search", {"i": index}) == {
                "ok": True
            }
        assert len(first_tools) == len(second_tools) == 1
        assert client.connects == ["amap"]
        assert client.entries["amap"] == 1
        assert client.exits["amap"] == 0
        session = client.sessions[0]
        assert [args for _, args in session.calls] == [{"i": i} for i in range(5)]
        assert client.list_tools_calls == 2
    finally:
        await manager.close()
    assert client.exits["amap"] == 1
    assert client.active_sessions["amap"] == 0
    assert client.sessions[0].closed is True
    assert client.sessions[0].exit_task is client.sessions[0].enter_task


async def test_servers_have_isolated_sessions_and_cooldowns() -> None:
    def server_tools(name: str) -> list[FakeToolDescriptor]:
        return [
            FakeToolDescriptor(
                name=f"{name}_tool",
                description=f"{name} tool",
                inputSchema={"type": "object", "properties": {}},
            )
        ]

    async def handler(
        session: FakeMCPSession,
        name: str,
        args: dict[str, Any],
    ) -> Any:
        if session.server_name == "broken":
            raise ConnectionError("broken eof")
        return {"server": session.server_name, "tool": name, "args": args}

    clock_now = [100.0]
    client = FakeMCPClient(
        {"broken": server_tools("broken"), "healthy": server_tools("healthy")},
        handler=handler,
    )
    manager = _make_manager(client, clock_now=clock_now, reconnect_cooldown_seconds=5.0)
    try:
        with pytest.raises(ConnectionError, match="broken eof"):
            await manager.call_tool("broken", "broken_tool", {})
        with pytest.raises(MCPSessionUnavailableError):
            await manager.call_tool("broken", "broken_tool", {})

        healthy = await manager.call_tool("healthy", "healthy_tool", {"x": 1})
        assert healthy == {
            "server": "healthy",
            "tool": "healthy_tool",
            "args": {"x": 1},
        }
        assert client.entries["healthy"] == 1
        assert client.entries["broken"] == 1
        assert client.exits["broken"] == 1
        assert client.connects.count("broken") == 1
        assert client.sessions[0].closed is True

        healthy_tool = next(iter(await manager.list_tools("healthy")))
        assert await healthy_tool.ainvoke({"x": 2}) == {
            "server": "healthy",
            "tool": "healthy_tool",
            "args": {"x": 2},
        }
        assert client.entries["healthy"] == 1
    finally:
        await manager.close()


async def test_concurrent_calls_respect_per_server_semaphore() -> None:
    tool = FakeToolDescriptor(
        name="echo",
        description="Echo",
        inputSchema={"type": "object", "properties": {"i": {"type": "integer"}}},
    )

    async def handler(
        session: FakeMCPSession,
        name: str,
        args: dict[str, Any],
    ) -> Any:
        await asyncio.sleep(0.05)
        return {"name": name, "args": args}

    client = FakeMCPClient({"srv": [tool]}, handler=handler)
    manager = _make_manager(client, max_concurrent_calls_per_server=2)
    try:
        results = await asyncio.gather(
            *(manager.call_tool("srv", "echo", {"i": i}) for i in range(8))
        )
        assert [result["args"]["i"] for result in results] == list(range(8))
        session = client.sessions[0]
        assert session.max_active_calls <= 2
        assert session.max_active_calls == 2
        assert client.active_calls_by_server["srv"] <= 2
        assert client.connects == ["srv"]
        assert client.entries["srv"] == 1
    finally:
        await manager.close()


async def test_cancellation_releases_semaphore_and_keeps_session_alive() -> None:
    tool = FakeToolDescriptor(
        name="echo",
        description="Echo",
        inputSchema={"type": "object", "properties": {}},
    )

    async def handler(
        session: FakeMCPSession,
        name: str,
        args: dict[str, Any],
    ) -> Any:
        if name == "slow":
            await asyncio.Event().wait()
        return {"name": name, "args": args}

    client = FakeMCPClient({"srv": [tool]}, handler=handler)
    manager = _make_manager(client, max_concurrent_calls_per_server=1)
    try:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(
                manager.call_tool("srv", "slow", {}),
                timeout=0.05,
            )
        await _wait_until(
            lambda: bool(client.sessions) and client.sessions[0].cancelled_calls == 1
        )
        result = await manager.call_tool("srv", "echo", {"ok": True})
        assert result == {"name": "echo", "args": {"ok": True}}
        assert client.entries["srv"] == 1
        assert client.exits["srv"] == 0
        assert client.sessions[0].closed is False
    finally:
        await manager.close()
    assert client.exits["srv"] == 1


async def test_session_failure_reconnects_after_cooldown() -> None:
    tool = FakeToolDescriptor(
        name="flaky",
        description="Flaky tool",
        inputSchema={"type": "object", "properties": {}},
    )
    failures_left = [1]

    async def handler(
        session: FakeMCPSession,
        name: str,
        args: dict[str, Any],
    ) -> Any:
        del session, name, args
        if failures_left[0] > 0:
            failures_left[0] -= 1
            raise ConnectionError("session eof")
        return {"recovered": True}

    clock_now = [0.0]
    client = FakeMCPClient({"srv": [tool]}, handler=handler)
    manager = _make_manager(client, clock_now=clock_now, reconnect_cooldown_seconds=5.0)
    try:
        with pytest.raises(ConnectionError, match="session eof"):
            await manager.call_tool("srv", "flaky", {})
        assert client.entries["srv"] == 1
        assert client.exits["srv"] == 1
        assert client.sessions[0].closed is True

        clock_now[0] = 4.5
        with pytest.raises(MCPSessionUnavailableError) as exc_info:
            await manager.call_tool("srv", "flaky", {})
        unavailable = exc_info.value
        assert unavailable.server_name == "srv"
        assert unavailable.retry_after_seconds == pytest.approx(0.5)
        assert client.connects == ["srv"]
        assert client.entries["srv"] == 1
        classified = classify_mcp_error(unavailable, server_name="srv", tool_name="flaky")
        assert classified.layer is ErrorLayer.EXECUTION
        assert classified.code == "mcp_connection_error"
        assert classified.retryable is True

        clock_now[0] = 5.0
        assert await manager.call_tool("srv", "flaky", {}) == {"recovered": True}
        assert client.connects == ["srv", "srv"]
        assert client.entries["srv"] == 2
        assert client.exits["srv"] == 1
        assert client.sessions[1] is not client.sessions[0]
        assert client.sessions[1].closed is False
        assert client.sessions[0].exit_task is client.sessions[0].enter_task
    finally:
        await manager.close()
    assert client.exits["srv"] == 2
    assert client.sessions[1].exit_task is client.sessions[1].enter_task


async def test_connect_failure_and_connect_timeout_report_errors_and_recover() -> None:
    tool = FakeToolDescriptor(
        name="echo",
        description="Echo",
        inputSchema={"type": "object", "properties": {}},
    )
    clock_now = [0.0]
    client = FakeMCPClient({"srv": [tool]}, default_result={"ok": True})
    client.connect_failures["srv"] = [ConnectionError("spawn failed")]
    manager = _make_manager(
        client,
        clock_now=clock_now,
        connect_timeout_seconds=0.05,
        reconnect_cooldown_seconds=5.0,
    )
    try:
        with pytest.raises(ConnectionError, match="spawn failed"):
            await manager.call_tool("srv", "echo", {})
        assert client.connects == ["srv"]
        assert client.entries["srv"] == 0
        with pytest.raises(MCPSessionUnavailableError):
            await manager.call_tool("srv", "echo", {})
        assert client.connects == ["srv"]

        clock_now[0] = 5.0
        client.connect_delays["srv"] = 1.0
        with pytest.raises(TimeoutError, match="connect timed out") as timeout_info:
            await manager.call_tool("srv", "echo", {})
        assert client.connects == ["srv", "srv"]
        assert client.entries["srv"] == 0
        timeout_error = classify_mcp_error(timeout_info.value, server_name="srv")
        assert timeout_error.layer is ErrorLayer.EXECUTION
        assert timeout_error.code == "timeout"
        assert timeout_error.retryable is True

        clock_now[0] = 10.0
        client.connect_delays["srv"] = 0.0
        assert await manager.call_tool("srv", "echo", {}) == {"ok": True}
        assert client.connects == ["srv", "srv", "srv"]
        assert client.entries["srv"] == 1
    finally:
        await manager.close()


async def test_list_tools_failure_marks_session_disconnected() -> None:
    tool = FakeToolDescriptor(
        name="echo",
        description="Echo",
        inputSchema={"type": "object", "properties": {}},
    )
    clock_now = [0.0]
    client = FakeMCPClient({"srv": [tool]})
    client.list_tools_failures = [ConnectionError("list failed")]
    manager = _make_manager(client, clock_now=clock_now, reconnect_cooldown_seconds=5.0)
    try:
        with pytest.raises(ConnectionError, match="list failed"):
            await manager.list_tools("srv")
        assert client.entries["srv"] == 1
        assert client.exits["srv"] == 1
        with pytest.raises(MCPSessionUnavailableError):
            await manager.list_tools("srv")
        clock_now[0] = 5.0
        tools = await manager.list_tools("srv")
        assert [wrapper.name for wrapper in tools] == ["echo"]
        assert client.entries["srv"] == 2
    finally:
        await manager.close()


async def test_wrapper_attributes_and_loop_agnostic_ainvoke() -> None:
    raw_result = object()
    tool = FakeToolDescriptor(
        name="maps_text_search",
        description="Amap POI search",
        inputSchema={
            "type": "object",
            "properties": {"city": {"type": "string"}, "query": {"type": "string"}},
            "required": ["city", "query"],
        },
    )
    client = FakeMCPClient({"amap": [tool]}, default_result=raw_result)
    manager = _make_manager(client)
    try:
        wrappers = await manager.list_tools("amap")
        assert len(wrappers) == 1
        wrapper = wrappers[0]
        assert isinstance(wrapper, PersistentMCPTool)
        assert wrapper.name == "maps_text_search"
        assert wrapper.description == "Amap POI search"
        assert wrapper.server_name == "amap"
        assert wrapper.input_schema == tool.inputSchema
        assert wrapper.inputSchema is wrapper.input_schema
        assert json.loads(json.dumps(wrapper.input_schema)) == tool.inputSchema
        assert _extract_schema_from_tool(wrapper) == tool.inputSchema

        assert await wrapper.ainvoke({"city": "杭州", "query": "西湖"}) is raw_result
        # Invoke from a brand-new event loop in a worker thread.
        fresh_loop_result = await asyncio.to_thread(
            lambda: asyncio.run(wrapper.ainvoke({"city": "杭州", "query": "灵隐寺"}))
        )
        assert fresh_loop_result is raw_result
        invoked = await _invoke_mcp_tool(wrapper, {"city": "杭州", "query": "西溪"})
        assert invoked is raw_result
        session = client.sessions[0]
        assert session.calls == [
            ("maps_text_search", {"city": "杭州", "query": "西湖"}),
            ("maps_text_search", {"city": "杭州", "query": "灵隐寺"}),
            ("maps_text_search", {"city": "杭州", "query": "西溪"}),
        ]
        assert client.entries["amap"] == 1
    finally:
        await manager.close()


async def test_call_from_multiple_threads_and_fresh_event_loops() -> None:
    tool = FakeToolDescriptor(
        name="echo",
        description="Echo",
        inputSchema={
            "type": "object",
            "properties": {"i": {"type": "integer"}},
            "required": ["i"],
        },
    )

    async def handler(
        session: FakeMCPSession,
        name: str,
        args: dict[str, Any],
    ) -> Any:
        del session, name
        return {"echo": args["i"]}

    client = FakeMCPClient({"srv": [tool]}, handler=handler)
    manager = _make_manager(client, max_concurrent_calls_per_server=2)
    try:
        def worker(index: int) -> Any:
            async def run() -> Any:
                wrappers = await manager.list_tools("srv")
                assert wrappers[0].name == "echo"
                return await wrappers[0].ainvoke({"i": index})

            return asyncio.run(run())

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = await asyncio.to_thread(
                lambda: list(pool.map(worker, range(8)))
            )
        assert results == [{"echo": index} for index in range(8)]
        assert client.entries["srv"] == 1
        assert client.exits["srv"] == 0
        assert client.sessions[0].max_active_calls <= 2
    finally:
        await manager.close()
    assert client.exits["srv"] == 1


async def test_close_is_idempotent_and_stops_thread_and_sessions() -> None:
    tools = {
        "one": [
            FakeToolDescriptor(
                name="one_tool",
                description="One",
                inputSchema={"type": "object", "properties": {}},
            )
        ],
        "two": [
            FakeToolDescriptor(
                name="two_tool",
                description="Two",
                inputSchema={"type": "object", "properties": {}},
            )
        ],
    }
    client = FakeMCPClient(tools, default_result={"ok": True})
    manager = _make_manager(client)
    await manager.start()
    await manager.list_tools("one")
    await manager.list_tools("two")
    assert client.entries == {"one": 1, "two": 1}
    thread = manager._thread
    assert thread is not None
    assert thread.is_alive()

    await manager.close()
    assert manager.is_running is False
    assert manager.is_closed is True
    assert not thread.is_alive()
    for name in ("one", "two"):
        assert client.exits[name] == 1
        assert client.active_sessions[name] == 0
    assert all(session.closed for session in client.sessions)
    assert all(session.exit_task is session.enter_task for session in client.sessions)

    await manager.close()
    manager.shutdown()
    assert manager.is_running is False
    with pytest.raises(RuntimeError, match="closed"):
        await manager.call_tool("one", "one_tool", {})
    with pytest.raises(RuntimeError, match="closed"):
        await manager.start()


async def test_shutdown_from_another_thread_closes_sessions() -> None:
    tool = FakeToolDescriptor(
        name="echo",
        description="Echo",
        inputSchema={"type": "object", "properties": {}},
    )
    client = FakeMCPClient({"srv": [tool]}, default_result={"ok": True})
    manager = _make_manager(client)
    await manager.list_tools("srv")
    assert client.entries["srv"] == 1

    worker = threading.Thread(target=manager.shutdown, kwargs={"timeout": 5.0})
    worker.start()
    worker.join(timeout=5.0)
    assert not worker.is_alive()
    assert manager.is_running is False
    assert client.exits["srv"] == 1
    assert client.active_sessions["srv"] == 0
    assert client.sessions[0].closed is True


async def test_close_before_start_is_noop_and_blocks_restart() -> None:
    client = FakeMCPClient({"srv": []})
    manager = _make_manager(client)
    await manager.close()
    manager.shutdown()
    assert manager.is_running is False
    assert client.connects == []
    with pytest.raises(RuntimeError, match="closed"):
        await manager.list_tools("srv")


async def test_close_cancels_hanging_connect_and_active_calls() -> None:
    tool = FakeToolDescriptor(
        name="echo",
        description="Echo",
        inputSchema={"type": "object", "properties": {}},
    )
    client = FakeMCPClient({"srv": [tool]}, default_result={"ok": True})
    client.connect_delays["srv"] = 5.0
    manager = _make_manager(client, connect_timeout_seconds=10.0)
    call_task = asyncio.create_task(manager.call_tool("srv", "echo", {}))
    await _wait_until(lambda: client.connects == ["srv"])
    await asyncio.wait_for(manager.close(), timeout=1.0)
    with pytest.raises(asyncio.CancelledError):
        await call_task
    assert client.entries["srv"] == 0
    assert client.exits["srv"] == 0
    assert manager.is_running is False


async def test_adapter_discovery_and_execution_reuse_persistent_session() -> None:
    tool = FakeToolDescriptor(
        name="maps_text_search",
        description="Amap POI search",
        inputSchema={
            "type": "object",
            "properties": {
                "city": {"type": "string"},
                "query": {"type": "string"},
            },
            "required": ["city", "query"],
        },
    )

    async def handler(
        session: FakeMCPSession,
        name: str,
        args: dict[str, Any],
    ) -> Any:
        del session, name
        return {
            "pois": [
                {
                    "id": "poi-1",
                    "name": f"{args['city']}-{args['query']}",
                    "address": "西湖区",
                    "url": "https://www.amap.com/poi/poi-1",
                }
            ]
        }

    client = FakeMCPClient({"amap": [tool]}, handler=handler)
    manager = _make_manager(client)

    class SessionDiscoveryClient:
        """Adapter-facing client backed by the persistent session manager."""

        async def get_tools(self, *, server_name: str | None = None) -> list[Any]:
            if server_name is not None:
                return list(await manager.list_tools(server_name))
            tools: list[Any] = []
            for name in client.servers:
                tools.extend(await manager.list_tools(name))
            return tools

    adapter = MCPToolAdapter(
        SessionDiscoveryClient(),
        server_names=["amap"],
        now=lambda: datetime(2026, 12, 15, 10, 0, tzinfo=UTC),
    )
    try:
        first = await adapter.execute(
            Capability.POI,
            {"city": "杭州", "keyword": "西湖"},
        )
        second = await adapter.execute(
            Capability.POI,
            {"city": "杭州", "keyword": "灵隐寺"},
        )
        assert first["provider"] == "amap"
        assert first["capability"] == Capability.POI.value
        assert first["candidates"][0]["name"] == "杭州-西湖"
        assert first["fetched_at"].startswith(FIXED_NOW_ISO[:19])
        assert second["candidates"][0]["name"] == "杭州-灵隐寺"
        assert client.entries["amap"] == 1
        assert client.connects == ["amap"]
        assert client.sessions[0].calls == [
            ("maps_text_search", {"city": "杭州", "query": "西湖"}),
            ("maps_text_search", {"city": "杭州", "query": "灵隐寺"}),
        ]
        assert adapter.discovery is not None
        assert len(adapter.discovery.bindings[Capability.POI]) == 1
    finally:
        await manager.close()
    assert client.exits["amap"] == 1


def test_constructor_validates_limits() -> None:
    client = FakeMCPClient({"srv": []})
    with pytest.raises(ValueError, match="connect_timeout_seconds"):
        MCPSessionManager(client, connect_timeout_seconds=0)
    with pytest.raises(ValueError, match="max_concurrent_calls_per_server"):
        MCPSessionManager(client, max_concurrent_calls_per_server=0)
    with pytest.raises(ValueError, match="reconnect_cooldown_seconds"):
        MCPSessionManager(client, reconnect_cooldown_seconds=-0.1)
    with pytest.raises(ValueError, match="shutdown_timeout_seconds"):
        MCPSessionManager(client, shutdown_timeout_seconds=0)
