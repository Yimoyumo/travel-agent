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
from travel_agent.tools.mcp.discovery import (
    MCPClientProtocol,
    MCPDiscoveryResult,
    MCPToolBinding,
)
from travel_agent.tools.mcp.discovery_cache import (
    ConfiguredServer,
    InflightDiscovery,
    MCPDiscoveryCache,
    await_shared_future,
)
from travel_agent.tools.mcp.errors import classify_mcp_error
from travel_agent.tools.mcp.native import register_native_tools as _register_native_tools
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


async def _invoke_mcp_tool(tool: Any, arguments: Mapping[str, Any]) -> Any:
    """Invoke an MCP tool through its async, sync or callable interface."""
    ainvoke = getattr(tool, "ainvoke", None)
    if callable(ainvoke):
        result = ainvoke(dict(arguments))
        if inspect.isawaitable(result):
            return await result
        return result
    invoke = getattr(tool, "invoke", None)
    if callable(invoke):
        result = invoke(dict(arguments))
        if inspect.isawaitable(result):
            return await result
        return result
    if callable(tool):
        result = tool(dict(arguments))
        if inspect.isawaitable(result):
            return await result
        return result
    raise TypeError(f"MCP tool {type(tool).__name__} is not callable")


def _content_message(content: Any) -> str:
    """Render MCP content blocks into a readable error message."""
    if isinstance(content, str):
        return content
    blocks: Sequence[Any]
    if isinstance(content, Mapping):
        blocks = [content]
    elif isinstance(content, Sequence) and not isinstance(content, (str, bytes)):
        blocks = content
    else:
        return str(content) if content else ""
    texts: list[str] = []
    for block in blocks:
        if isinstance(block, Mapping):
            text = block.get("text")
        else:
            text = getattr(block, "text", None)
        if isinstance(text, str) and text.strip():
            texts.append(text.strip())
    if texts:
        return "\n".join(texts)
    return str(content) if content else ""


def _result_is_error(raw: Any) -> tuple[bool, str]:
    """Detect MCP error envelopes and return their error message."""
    if isinstance(raw, Mapping):
        if raw.get("isError") is True or raw.get("is_error") is True:
            message = _content_message(raw.get("content")) or raw.get("message")
            return True, str(message or raw.get("error") or "MCP error")
    is_error = getattr(raw, "isError", None)
    if is_error is None:
        is_error = getattr(raw, "is_error", None)
    if is_error is True:
        message = (
            _content_message(getattr(raw, "content", None))
            or _content_message(getattr(raw, "structuredContent", None))
            or "MCP error"
        )
        return True, message
    status = getattr(raw, "status", None)
    if status == "error":
        message = (
            _content_message(getattr(raw, "content", None))
            or "MCP tool returned error status"
        )
        return True, message
    return False, ""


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
    ) -> None:
        self.client = client
        self.settings = settings
        self._server_names = list(server_names) if server_names is not None else None
        self._now = now if callable(now) else utc_now
        self._native_registry = native_registry
        self._clock = clock
        self._session_manager = session_manager
        self._owns_session_manager = owns_session_manager
        self._discovery_cache = MCPDiscoveryCache(
            get_tools_for_server=self._get_tools_for_server,
            now=self._now,
            clock=self._clock,
            discovery_timeout_seconds=discovery_timeout_seconds,
            discovery_retry_seconds=discovery_retry_seconds,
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
            remaining_bindings = max(1, len(bindings) - index)
            remaining_budget = deadline - loop.time()
            binding_timeout = max(0.05, remaining_budget / remaining_bindings)
            dropped: list[str] = []
            try:
                arguments = map_canonical_params(
                    capability,
                    resolved_params,
                    binding.input_schema,
                    dropped=dropped,
                )
                if capability is Capability.ROUTE:
                    dropped = [key for key in dropped if key != "mode"]
                raw = await asyncio.wait_for(
                    _invoke_mcp_tool(binding.tool, arguments),
                    timeout=binding_timeout,
                )
                is_error, error_message = _result_is_error(raw)
                if is_error:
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
