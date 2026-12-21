"""Concurrent per-server MCP discovery cache, retry cooldown and single-flight helpers."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable, Mapping, Sequence
from concurrent.futures import Future as ConcurrentFuture
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from functools import partial
from typing import Any

from travel_agent.domain.enums import Capability
from travel_agent.tools.mcp.circuit_breaker import CircuitBreaker
from travel_agent.tools.mcp.compatibility import check_schema_compatibility
from travel_agent.tools.mcp.discovery import (
    MCPDiscoveryResult,
    MCPServerDiscoveryStatus,
    MCPToolBinding,
    MCPToolInfo,
    _binding_sort_key,
    _extract_schema_from_tool,
    _infer_capability,
    _infer_route_modes,
    _provider_for_server,
)
from travel_agent.tools.mcp.errors import classify_mcp_error
from travel_agent.tools.mcp.native import (
    circuit_open_message,
    is_generic_hotel_binding,
    is_write_like_tool_name,
)
from travel_agent.tools.mcp.observability import MCPObservability
from travel_agent.tools.mcp.specs import CANONICAL_TOOL_BY_CAPABILITY

GetToolsForServer = Callable[[str | None], Awaitable[Sequence[Any]]]
ConfiguredServer = tuple[str | None, str]


@dataclass(slots=True)
class _ServerOutcome:
    """Cached discovery outcome and retry metadata for one configured server."""

    raw_name: str | None
    server_name: str
    available: bool
    tools: list[MCPToolInfo]
    warnings: list[str]
    bindings: list[MCPToolBinding]
    error: str | None
    status: MCPServerDiscoveryStatus
    next_retry_clock: float | None


@dataclass(slots=True)
class DiscoveryPlan:
    """Computed discovery result ready to commit into the adapter cache."""

    result: MCPDiscoveryResult
    entries: dict[str, _ServerOutcome]
    configured: tuple[ConfiguredServer, ...]


def _retrieve_shared_future_exception(
    future: ConcurrentFuture[MCPDiscoveryResult],
) -> None:
    """Retrieve shared future exceptions so failures without waiters are not leaked."""

    if not future.cancelled():
        future.exception()


@dataclass(slots=True)
class InflightDiscovery:
    """Shared single-flight discovery operation spanning threads and event loops."""

    force: bool
    future: ConcurrentFuture[MCPDiscoveryResult] = field(default_factory=ConcurrentFuture)

    def __post_init__(self) -> None:
        """Attach exception retrieval to the shared concurrent future."""
        self.future.add_done_callback(_retrieve_shared_future_exception)


def _consume_future_result(future: asyncio.Future[MCPDiscoveryResult]) -> None:
    """Retrieve an orphaned exception after a waiter was cancelled."""
    if not future.cancelled():
        future.exception()


async def await_shared_future(
    future: ConcurrentFuture[MCPDiscoveryResult],
) -> MCPDiscoveryResult:
    """Await a cross-loop concurrent future without cancelling it on waiter cancellation."""
    loop = asyncio.get_running_loop()
    wrapped: asyncio.Future[MCPDiscoveryResult] = asyncio.wrap_future(future, loop=loop)
    try:
        return await asyncio.shield(wrapped)
    except asyncio.CancelledError:
        wrapped.add_done_callback(_consume_future_result)
        raise


def _parse_server_tools(
    server_name: str,
    tools: Sequence[Any],
) -> tuple[list[MCPToolInfo], list[str], list[MCPToolBinding]]:
    """Parse discovered tool descriptors for one server in their original order."""

    info_list: list[MCPToolInfo] = []
    warnings: list[str] = []
    bindings: list[MCPToolBinding] = []
    for tool in tools:
        name = str(getattr(tool, "name", "") or "").strip()
        if not name:
            continue
        description = str(getattr(tool, "description", "") or "")
        input_schema = _extract_schema_from_tool(tool)
        if is_write_like_tool_name(name):
            warnings.append(
                f"MCP 工具 {server_name}/{name} 疑似写操作，已忽略且不会暴露给 Agent"
            )
            info_list.append(
                MCPToolInfo(
                    server_name=server_name,
                    name=name,
                    description=description,
                    input_schema=input_schema,
                    capability=None,
                )
            )
            continue
        capability = _infer_capability(server_name, name, description)
        info = MCPToolInfo(
            server_name=server_name,
            name=name,
            description=description,
            input_schema=input_schema,
            capability=capability,
        )
        info_list.append(info)
        if capability is None:
            continue
        compatibility = check_schema_compatibility(capability, input_schema)
        if not compatibility.compatible:
            message = (
                f"MCP 工具 {server_name}/{name} 与 {capability.value} 不兼容: "
                + "; ".join(compatibility.errors)
            )
            warnings.append(message)
            continue
        if capability is Capability.HOTEL and not is_generic_hotel_binding(
            name,
            compatibility.property_map,
        ):
            warnings.append(
                f"MCP 工具 {server_name}/{name} 缺少通用酒店核心参数或为专用品牌/套餐工具，"
                "已忽略该酒店绑定"
            )
            continue
        for warning in compatibility.warnings:
            warnings.append(f"MCP 工具 {server_name}/{name}: {warning}")
        modes = (
            _infer_route_modes(name, description)
            if capability is Capability.ROUTE
            else ()
        )
        provider = _provider_for_server(server_name, tool)
        bindings.append(
            MCPToolBinding(
                capability=capability,
                server_name=server_name,
                provider=provider,
                tool_name=name,
                tool=tool,
                input_schema=input_schema,
                modes=modes,
                schema_warnings=list(compatibility.warnings),
                order=0,
            )
        )
    return info_list, warnings, bindings


class MCPDiscoveryCache:
    """Per-server discovery cache with concurrent probing and retry cooldowns."""

    def __init__(
        self,
        *,
        get_tools_for_server: GetToolsForServer,
        now: Callable[[], datetime],
        clock: Callable[[], float],
        discovery_timeout_seconds: float,
        discovery_retry_seconds: float,
        observability: MCPObservability | None = None,
        circuit_breaker: CircuitBreaker | None = None,
    ) -> None:
        self._get_tools_for_server = get_tools_for_server
        self._now = now
        self._clock = clock
        self.timeout_seconds = max(0.1, float(discovery_timeout_seconds))
        self.retry_seconds = max(0.0, float(discovery_retry_seconds))
        self._observability = observability or MCPObservability()
        self._circuit_breaker = circuit_breaker or CircuitBreaker(clock=clock)
        self._lock = threading.Lock()
        self._entries: dict[str, _ServerOutcome] = {}
        self._result: MCPDiscoveryResult | None = None
        self._configured: tuple[ConfiguredServer, ...] = ()

    @property
    def result(self) -> MCPDiscoveryResult | None:
        """Return the most recently committed discovery result."""
        with self._lock:
            return self._result

    def is_fresh(
        self,
        configured: Sequence[ConfiguredServer],
        *,
        now_clock: float,
    ) -> bool:
        """Return whether cached results can be reused without querying any server."""
        target = tuple(configured)
        with self._lock:
            return self._is_fresh_locked(target, now_clock)

    def _is_fresh_locked(
        self,
        configured: tuple[ConfiguredServer, ...],
        now_clock: float,
    ) -> bool:
        """Check cache freshness while the cache lock is held."""
        if self._result is None or self._configured != configured:
            return False
        for _, server_name in configured:
            entry = self._entries.get(server_name)
            if entry is None:
                return False
            if entry.available:
                continue
            if entry.next_retry_clock is None or now_clock >= entry.next_retry_clock:
                return False
        return True

    async def compute(
        self,
        configured: Sequence[ConfiguredServer],
        *,
        force: bool = False,
    ) -> DiscoveryPlan:
        """Query only missing/due servers concurrently and build a deterministic plan."""
        target = tuple(configured)
        now_clock = self._clock()
        with self._lock:
            entries = dict(self._entries)
            current = self._result
            current_configured = self._configured

        outcomes: dict[str, _ServerOutcome] = {}
        to_query: list[ConfiguredServer] = []
        for raw_name, server_name in target:
            existing = entries.get(server_name)
            if existing is not None and existing.raw_name != raw_name:
                existing = None
            if force or existing is None:
                to_query.append((raw_name, server_name))
                continue
            if existing.available:
                outcomes[server_name] = existing
                continue
            if existing.next_retry_clock is None or now_clock >= existing.next_retry_clock:
                to_query.append((raw_name, server_name))
                continue
            outcomes[server_name] = existing

        if to_query:
            queried = await asyncio.gather(
                *(
                    self._query_server(raw_name, server_name)
                    for raw_name, server_name in to_query
                )
            )
            for (_, server_name), outcome in zip(to_query, queried, strict=True):
                outcomes[server_name] = outcome

        if (
            not to_query
            and current is not None
            and current_configured == target
            and all(server_name in outcomes for _, server_name in target)
        ):
            return DiscoveryPlan(
                result=current,
                entries={name: outcomes[name] for _, name in target},
                configured=target,
            )

        result = self._build_result(target, outcomes)
        return DiscoveryPlan(
            result=result,
            entries={name: outcomes[name] for _, name in target},
            configured=target,
        )

    def commit(self, plan: DiscoveryPlan) -> None:
        """Atomically publish a computed discovery plan into the cache."""
        with self._lock:
            self._entries = dict(plan.entries)
            self._result = plan.result
            self._configured = plan.configured

    async def _query_server(
        self,
        raw_name: str | None,
        server_name: str,
    ) -> _ServerOutcome:
        """Discover tools for one server with breaker gating and observability."""
        started_clock = self._clock()
        if not self._circuit_breaker.allow(server_name):
            return self._circuit_open_outcome(raw_name, server_name, started_clock)
        try:
            tools = await asyncio.wait_for(
                self._get_tools_for_server(raw_name),
                timeout=self.timeout_seconds,
            )
            info_list, warnings, bindings = _parse_server_tools(server_name, tools)
        except Exception as exc:  # noqa: BLE001 - isolate broken servers at startup
            error = classify_mcp_error(exc, server_name=server_name)
            finished_clock = self._clock()
            latency_ms = max(0.0, (finished_clock - started_clock) * 1000.0)
            checked_at = self._now()
            message = f"{error.code}: {error.message}"
            self._observability.record_discovery(
                server_name,
                success=False,
                latency_ms=latency_ms,
                tool_count=0,
                error=message,
            )
            self._circuit_breaker.record_failure(server_name)
            status = MCPServerDiscoveryStatus(
                server_name=server_name,
                available=False,
                tool_count=0,
                last_checked_at=checked_at,
                last_error=message,
                next_retry_at=checked_at + timedelta(seconds=self.retry_seconds),
                latency_ms=latency_ms,
            )
            return _ServerOutcome(
                raw_name=raw_name,
                server_name=server_name,
                available=False,
                tools=[],
                warnings=[],
                bindings=[],
                error=message,
                status=status,
                next_retry_clock=finished_clock + self.retry_seconds,
            )

        finished_clock = self._clock()
        latency_ms = max(0.0, (finished_clock - started_clock) * 1000.0)
        checked_at = self._now()
        self._observability.record_discovery(
            server_name,
            success=True,
            latency_ms=latency_ms,
            tool_count=len(info_list),
        )
        self._circuit_breaker.record_success(server_name)
        status = MCPServerDiscoveryStatus(
            server_name=server_name,
            available=True,
            tool_count=len(info_list),
            last_checked_at=checked_at,
            last_error=None,
            next_retry_at=None,
            latency_ms=latency_ms,
        )
        return _ServerOutcome(
            raw_name=raw_name,
            server_name=server_name,
            available=True,
            tools=info_list,
            warnings=warnings,
            bindings=bindings,
            error=None,
            status=status,
            next_retry_clock=None,
        )

    def _circuit_open_outcome(
        self,
        raw_name: str | None,
        server_name: str,
        started_clock: float,
    ) -> _ServerOutcome:
        """Build a skipped outcome when the breaker rejects discovery (no new failure)."""
        finished_clock = self._clock()
        checked_at = self._now()
        message = circuit_open_message(server_name)
        breaker_status = self._circuit_breaker.status(server_name)
        remaining = breaker_status.get("remaining_cooldown_seconds")
        cooldown = self.retry_seconds
        if isinstance(remaining, int | float) and remaining > cooldown:
            cooldown = float(remaining)
        status = MCPServerDiscoveryStatus(
            server_name=server_name,
            available=False,
            tool_count=0,
            last_checked_at=checked_at,
            last_error=message,
            next_retry_at=checked_at + timedelta(seconds=cooldown),
            latency_ms=0.0,
        )
        return _ServerOutcome(
            raw_name=raw_name,
            server_name=server_name,
            available=False,
            tools=[],
            warnings=[],
            bindings=[],
            error=message,
            status=status,
            next_retry_clock=max(finished_clock, started_clock) + cooldown,
        )

    def _build_result(
        self,
        configured: tuple[ConfiguredServer, ...],
        outcomes: Mapping[str, _ServerOutcome],
    ) -> MCPDiscoveryResult:
        """Aggregate cached per-server outcomes in configured server/tool order."""
        tools_by_server: dict[str, list[MCPToolInfo]] = {}
        bindings: dict[Capability, list[MCPToolBinding]] = {
            capability: [] for capability in CANONICAL_TOOL_BY_CAPABILITY
        }
        failed_servers: dict[str, str] = {}
        warnings: list[str] = []
        server_status: dict[str, MCPServerDiscoveryStatus] = {}
        order = 0
        for _, server_name in configured:
            outcome = outcomes[server_name]
            server_status[server_name] = outcome.status
            if not outcome.available:
                message = outcome.error or "mcp_execution_error: MCP server 发现失败"
                failed_servers[server_name] = message
                warnings.append(f"MCP server {server_name} 发现失败: {message}")
                continue
            tools_by_server[server_name] = list(outcome.tools)
            warnings.extend(outcome.warnings)
            for binding in outcome.bindings:
                order += 1
                bindings[binding.capability].append(replace(binding, order=order))

        for capability in CANONICAL_TOOL_BY_CAPABILITY:
            if not bindings[capability]:
                warnings.append(f"未发现可用于 {capability.value} 的 MCP 工具")
            bindings[capability].sort(key=partial(_binding_sort_key, capability))

        return MCPDiscoveryResult(
            tools_by_server=tools_by_server,
            bindings=bindings,
            failed_servers=failed_servers,
            warnings=warnings,
            server_status=server_status,
        )
