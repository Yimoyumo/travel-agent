"""MCP tool discovery, schema mapping and gateway-compatible handlers.

The adapter discovers tools exposed by configured MCP servers, maps them to the
project's canonical tool names by capability, translates canonical parameters to
the MCP input schema, invokes the existing MCP tool, and normalizes its output
into :class:`Evidence` and :class:`Candidate` records.
"""

from __future__ import annotations

import asyncio
import inspect
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, cast

from travel_agent.config import Settings
from travel_agent.domain.enums import Capability, ErrorLayer, EvidenceStatus
from travel_agent.domain.models import utc_now
from travel_agent.tools.base import ToolContext, ToolError, ToolFailure, ToolSpec
from travel_agent.tools.mcp.circuit_breaker import CircuitBreaker
from travel_agent.tools.mcp.discovery import MCPClientProtocol, MCPDiscoveryResult, MCPToolBinding
from travel_agent.tools.mcp.discovery_cache import (
    ConfiguredServer,
    InflightDiscovery,
    MCPDiscoveryCache,
    await_shared_future,
)
from travel_agent.tools.mcp.errors import classify_mcp_error
from travel_agent.tools.mcp.native import _invoke_mcp_tool as _invoke_mcp_tool
from travel_agent.tools.mcp.native import _result_is_error as _result_is_error
from travel_agent.tools.mcp.native import circuit_open_message
from travel_agent.tools.mcp.native import register_native_tools as _register_native_tools
from travel_agent.tools.mcp.observability import MCPObservability
from travel_agent.tools.mcp.params import (
    map_canonical_params,
    normalize_canonical_params,
    validate_canonical_params,
)
from travel_agent.tools.mcp.queries import annotate_dropped_params, build_query
from travel_agent.tools.mcp.session_models import MCPSessionManagerProtocol
from travel_agent.tools.mcp.specs import _CANONICAL_SPECS, canonical_tool_specs
from travel_agent.tools.mcp_connections import build_connections
from travel_agent.tools.normalizing import NormalizedMCPResult, normalize_mcp_result

if TYPE_CHECKING:
    from travel_agent.tools.registry import ToolRegistry


class MCPToolAdapter:
    """Discover MCP tools and expose them through canonical registered tools.

    A supplied ``session_manager`` lists tools and runs wrappers through one
    persistent session per server. Without it the adapter keeps the legacy
    ``client.get_tools`` path; it never auto-creates a manager (bootstrap does).
    """

    def __init__(
        self,
        client: MCPClientProtocol | Any,
        *,
        settings: Settings | None = None,
        server_names: Sequence[str] | None = None,
        now: Any | None = None,
        native_registry: ToolRegistry | None = None,
        discovery_timeout_seconds: float = 30.0,
        discovery_retry_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
        session_manager: MCPSessionManagerProtocol | None = None,
        owns_session_manager: bool = False,
        observability: MCPObservability | None = None,
        circuit_breaker: CircuitBreaker | None = None,
    ) -> None:
        self.client = client
        self.settings = settings
        self._server_names = list(server_names) if server_names is not None else None
        self._now = now if callable(now) else utc_now
        self._native_registry = native_registry
        self._clock = clock
        self._session_manager = session_manager
        self._owns_session_manager = owns_session_manager
        self._observability = observability or MCPObservability()
        self._circuit_breaker = circuit_breaker or CircuitBreaker(clock=clock)
        self._discovery_cache = MCPDiscoveryCache(
            get_tools_for_server=self._get_tools_for_server,
            now=self._now,
            clock=self._clock,
            discovery_timeout_seconds=discovery_timeout_seconds,
            discovery_retry_seconds=discovery_retry_seconds,
            observability=self._observability,
            circuit_breaker=self._circuit_breaker,
        )
        self._discovery_state_lock = threading.Lock()
        self._inflight_discovery: InflightDiscovery | None = None
        self.discovery: MCPDiscoveryResult | None = None

    @property
    def session_manager(self) -> MCPSessionManagerProtocol | None:
        """Return the injected persistent session manager, if any."""
        return self._session_manager

    @property
    def owns_session_manager(self) -> bool:
        """Return whether ``shutdown`` closes the injected session manager."""
        return self._owns_session_manager

    @property
    def observability(self) -> MCPObservability:
        """Return the shared MCP discovery/call observability recorder."""
        return self._observability

    @property
    def circuit_breaker(self) -> CircuitBreaker:
        """Return the shared per-server MCP circuit breaker."""
        return self._circuit_breaker

    def _allow_binding_call(self, binding: MCPToolBinding) -> bool:
        """Check the shared per-server breaker; denials surface as ROUTING circuit_open."""
        return self._circuit_breaker.allow(binding.server_name)

    def _observe_binding_call(
        self,
        binding: MCPToolBinding,
        success: bool,
        latency_ms: float,
        error: str | None,
    ) -> None:
        """Record one real MCP binding call in observability and the server breaker."""
        self._observability.record_call(
            binding.server_name,
            binding.tool_name,
            success=success,
            latency_ms=latency_ms,
            error=error,
        )
        self._circuit_breaker.record(binding.server_name, success)

    def shutdown(self) -> None:
        """Shut down the owned session manager, if any (idempotent)."""
        manager = self._session_manager
        if manager is None or not self._owns_session_manager:
            return
        manager.shutdown()

    def close(self) -> None:
        """Alias for :meth:`shutdown`."""
        self.shutdown()

    @property
    def discovery_timeout_seconds(self) -> float:
        """Return the per-server discovery timeout in seconds."""
        return self._discovery_cache.timeout_seconds

    @discovery_timeout_seconds.setter
    def discovery_timeout_seconds(self, value: float) -> None:
        """Update the per-server discovery timeout in seconds."""
        self._discovery_cache.timeout_seconds = max(0.1, float(value))

    @property
    def discovery_retry_seconds(self) -> float:
        """Return the failed-server retry cooldown in seconds."""
        return self._discovery_cache.retry_seconds

    @discovery_retry_seconds.setter
    def discovery_retry_seconds(self, value: float) -> None:
        """Update the failed-server retry cooldown in seconds."""
        self._discovery_cache.retry_seconds = max(0.0, float(value))

    def _resolve_server_names(self) -> list[str | None]:
        """Resolve server names from explicit config, client connections or settings."""
        if self._server_names is not None:
            return list(self._server_names)
        connections = getattr(self.client, "connections", None)
        if isinstance(connections, Mapping) and connections:
            return [str(name) for name in connections]
        if self.settings is not None:
            return list(build_connections(self.settings))
        return [None]

    async def _get_tools_for_server(self, server_name: str | None) -> Sequence[Any]:
        """List tools via the session manager or legacy ``client.get_tools``."""
        if self._session_manager is not None:
            return await self._session_manager.list_tools(server_name or "default")
        get_tools = self.client.get_tools
        signature = inspect.signature(get_tools)
        accepts_server = "server_name" in signature.parameters or any(
            parameter.kind is inspect.Parameter.VAR_KEYWORD
            for parameter in signature.parameters.values()
        )
        if accepts_server:
            return cast(Sequence[Any], await get_tools(server_name=server_name))
        return cast(Sequence[Any], await get_tools())

    def _configured_servers(self) -> list[ConfiguredServer]:
        """Resolve configured MCP servers as raw/display name pairs."""
        return [
            (raw_server, raw_server or "default")
            for raw_server in self._resolve_server_names()
        ]

    async def discover(self, *, force: bool = False) -> MCPDiscoveryResult:
        """Discover tools with per-server caching and cross-loop single-flight."""
        while True:
            configured = self._configured_servers()
            with self._discovery_state_lock:
                if (
                    not force
                    and self._discovery_cache.is_fresh(
                        configured,
                        now_clock=self._clock(),
                    )
                ):
                    cached = self._discovery_cache.result
                    if cached is not None:
                        self.discovery = cached
                        return cached
                inflight = self._inflight_discovery
                if inflight is None:
                    inflight = InflightDiscovery(force=force)
                    self._inflight_discovery = inflight
                    owner = True
                else:
                    owner = False
            if owner:
                return await self._run_discovery_owner(inflight)
            result = await await_shared_future(inflight.future)
            if force and not inflight.force:
                continue
            return result

    async def _run_discovery_owner(
        self,
        inflight: InflightDiscovery,
    ) -> MCPDiscoveryResult:
        """Run one owned discovery refresh and resolve or fail all waiters."""
        try:
            result = await self._discover_uncached(force=inflight.force)
        except BaseException as exc:
            with self._discovery_state_lock:
                if self._inflight_discovery is inflight:
                    self._inflight_discovery = None
                if not inflight.future.done():
                    inflight.future.set_exception(exc)
            raise
        with self._discovery_state_lock:
            if self._inflight_discovery is inflight:
                self._inflight_discovery = None
            if not inflight.future.done():
                inflight.future.set_result(result)
        return result

    async def _discover_uncached(self, *, force: bool = False) -> MCPDiscoveryResult:
        """Refresh due servers through the cache and apply resulting bindings."""
        configured = self._configured_servers()
        plan = await self._discovery_cache.compute(configured, force=force)
        self.discovery = plan.result
        if self._native_registry is not None:
            self.register_native_tools(self._native_registry, replace=True)
        self._discovery_cache.commit(plan)
        return plan.result

    def register_native_tools(
        self,
        registry: ToolRegistry,
        *,
        replace: bool = False,
    ) -> dict[str, ToolSpec]:
        """Register discovered read-only MCP tools with native names and schemas."""
        if self.discovery is None:
            return {}
        return _register_native_tools(
            registry,
            self.discovery,
            invoke_tool=_invoke_mcp_tool,
            is_result_error=_result_is_error,
            now=self._now,
            replace=replace,
            guard_call=self._allow_binding_call,
            observe_call=self._observe_binding_call,
            clock=self._clock,
        )

    async def register_tools(
        self,
        registry: ToolRegistry,
        *,
        replace: bool = False,
    ) -> dict[str, ToolSpec]:
        """Register all canonical MCP-backed tools on ``registry``."""
        await self.discover()
        specs = canonical_tool_specs()
        for capability, spec in _CANONICAL_SPECS.items():
            handler = self._make_handler(capability)
            registry.register(spec.model_copy(deep=True), handler, replace=replace)
        return specs

    def _make_handler(self, capability: Capability) -> Any:
        """Create a gateway-compatible async handler bound to a capability."""
        async def handler(params: dict[str, Any], context: ToolContext) -> dict[str, Any]:
            del context
            return await self.execute(capability, params)

        return handler

    def _ordered_bindings(
        self,
        capability: Capability,
        params: Mapping[str, Any],
    ) -> list[MCPToolBinding]:
        """Order route bindings so mode-matching tools are tried first."""
        assert self.discovery is not None
        candidates = list(self.discovery.bindings.get(capability, []))
        if capability is not Capability.ROUTE:
            return candidates
        mode = str(params.get("mode", ""))
        matching = [binding for binding in candidates if mode in binding.modes]
        generic = [binding for binding in candidates if not binding.modes]
        others = [binding for binding in candidates if binding.modes and mode not in binding.modes]
        return matching + generic + others

    async def execute(
        self,
        capability: Capability,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Execute a canonical capability against bound MCP tools with fallback."""
        resolved_params = normalize_canonical_params(capability, params)
        validate_canonical_params(capability, resolved_params)
        await self.discover()
        bindings = self._ordered_bindings(capability, resolved_params)
        if not bindings:
            raise ToolFailure(
                ToolError(
                    layer=ErrorLayer.ROUTING,
                    code="capability_unavailable",
                    message=f"没有可用的 MCP 数据源支持能力: {capability.value}",
                    retryable=False,
                    details={"capability": capability.value},
                )
            )

        spec = _CANONICAL_SPECS[capability]
        query = build_query(capability, resolved_params)
        loop = asyncio.get_running_loop()
        headroom = min(0.25, spec.timeout_seconds * 0.1)
        deadline = loop.time() + max(0.1, spec.timeout_seconds - headroom)
        city_param = resolved_params.get("city")
        if not isinstance(city_param, str):
            city_param = resolved_params.get("destination")
        resolved_city = city_param.strip() if isinstance(city_param, str) else None
        fetched_at = self._now()
        ttl = spec.cache_ttl_seconds if spec.cache_ttl_seconds > 0 else None
        attempts: list[dict[str, Any]] = []
        first_provider: str | None = None
        last_error: ToolError | None = None

        for index, binding in enumerate(bindings):
            if first_provider is None:
                first_provider = binding.provider
            skipped = False
            dropped: list[str] = []
            try:
                if not self._allow_binding_call(binding):
                    skipped = True
                    raise ToolFailure(
                        ToolError(
                            layer=ErrorLayer.ROUTING,
                            code="circuit_open",
                            message=circuit_open_message(binding.server_name),
                            retryable=True,
                            details={
                                "capability": capability.value,
                                "server": binding.server_name,
                                "tool": binding.tool_name,
                            },
                        )
                    )
                remaining_bindings = max(1, len(bindings) - index)
                remaining_budget = deadline - loop.time()
                binding_timeout = max(0.05, remaining_budget / remaining_bindings)
                arguments = map_canonical_params(
                    capability,
                    resolved_params,
                    binding.input_schema,
                    dropped=dropped,
                )
                if capability is Capability.ROUTE:
                    dropped = [key for key in dropped if key != "mode"]
                started_clock = self._clock()
                try:
                    raw = await asyncio.wait_for(
                        _invoke_mcp_tool(binding.tool, arguments),
                        timeout=binding_timeout,
                    )
                except Exception as exc:
                    latency_ms = max(0.0, (self._clock() - started_clock) * 1000.0)
                    self._observe_binding_call(
                        binding, False, latency_ms, f"{type(exc).__name__}: {exc}"
                    )
                    raise
                latency_ms = max(0.0, (self._clock() - started_clock) * 1000.0)
                is_error, error_message = _result_is_error(raw)
                if is_error:
                    self._observe_binding_call(
                        binding, False, latency_ms, f"mcp_tool_error: {error_message}"
                    )
                    raise ToolFailure(
                        ToolError(
                            layer=ErrorLayer.EXECUTION,
                            code="mcp_tool_error",
                            message=f"MCP 工具返回错误: {error_message}",
                            retryable=False,
                            details={
                                "capability": capability.value,
                                "server": binding.server_name,
                                "tool": binding.tool_name,
                            },
                        )
                    )
                self._observe_binding_call(binding, True, latency_ms, None)
                warnings = list(binding.schema_warnings)
                if dropped:
                    warnings.append(
                        f"MCP 工具 {binding.server_name}/{binding.tool_name} 不支持参数 "
                        f"{', '.join(dict.fromkeys(dropped))}，已忽略"
                    )
                fallback_from = first_provider if first_provider != binding.provider else None
                if fallback_from is not None and attempts:
                    previous = attempts[-1]
                    warnings.append(
                        f"{fallback_from} 调用失败，已切换到 {binding.provider}: "
                        f"{previous.get('message', '')}"
                    )
                normalized: NormalizedMCPResult = normalize_mcp_result(
                    raw,
                    provider=binding.provider,
                    capability=capability,
                    query=annotate_dropped_params(query, dropped),
                    fetched_at=fetched_at,
                    ttl=ttl,
                    status=EvidenceStatus.LIVE,
                    warnings=warnings,
                    fallback_from=fallback_from,
                    city=resolved_city,
                )
                return normalized.model_dump(mode="json")
            except Exception as exc:  # noqa: BLE001 - classify and fall back by binding order
                error = classify_mcp_error(
                    exc,
                    capability=capability,
                    server_name=binding.server_name,
                    tool_name=binding.tool_name,
                )
                last_error = error
                attempt: dict[str, Any] = {
                    "provider": binding.provider,
                    "server": binding.server_name,
                    "tool": binding.tool_name,
                    "layer": error.layer.value,
                    "code": error.code,
                    "message": error.message,
                    "retryable": error.retryable,
                }
                if dropped:
                    attempt["ignored_params"] = list(dict.fromkeys(dropped))
                if skipped:
                    attempt["skipped"] = True
                attempts.append(attempt)
                continue

        if last_error is not None:
            details = dict(last_error.details)
            details["attempts"] = attempts
            raise ToolFailure(
                ToolError(
                    layer=last_error.layer,
                    code=last_error.code,
                    message=last_error.message,
                    retryable=last_error.retryable,
                    details=details,
                )
            )
        raise ToolFailure(
            ToolError(
                layer=ErrorLayer.ROUTING,
                code="capability_unavailable",
                message=f"没有可用的 MCP 数据源支持能力: {capability.value}",
                retryable=False,
                details={"capability": capability.value},
            )
        )


# Friendly aliases for callers and tests.
MCPAdapter = MCPToolAdapter
