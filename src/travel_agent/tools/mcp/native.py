"""Register discovered MCP tools with their native names and schemas."""

from __future__ import annotations

import copy
import inspect
import json
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from travel_agent.domain.enums import Capability, ErrorLayer, EvidenceStatus, ToolSource
from travel_agent.tools.base import (
    SideEffectLevel,
    ToolContext,
    ToolError,
    ToolFailure,
    ToolSpec,
)
from travel_agent.tools.mcp.discovery import MCPDiscoveryResult, MCPToolBinding
from travel_agent.tools.mcp.errors import classify_mcp_error
from travel_agent.tools.mcp.specs import _CANONICAL_SPECS
from travel_agent.tools.normalizing import normalize_mcp_result

if TYPE_CHECKING:
    from travel_agent.tools.registry import ToolRegistry

InvokeTool = Callable[[Any, Mapping[str, Any]], Awaitable[Any]]
IsResultError = Callable[[Any], tuple[bool, str]]
CallGuard = Callable[[MCPToolBinding], bool]
CallObserver = Callable[[MCPToolBinding, bool, float, str | None], None]

_WRITE_TOOL_TOKENS: tuple[str, ...] = (
    "book",
    "booking",
    "reserve",
    "reservation",
    "order",
    "pay",
    "payment",
    "cancel",
    "delete",
    "remove",
    "update",
    "submit",
    "purchase",
    "refund",
    "save",
    "write",
    "modify",
    "create_order",
)
_SPECIALIZED_HOTEL_TOKENS: tuple[str, ...] = ("marriott", "package", "keyword_search", "ai_search")
_CANONICAL_ONLY_CAPABILITIES: frozenset[Capability] = frozenset(
    {
        Capability.NAV_LINK,
        Capability.TAXI_LINK,
        Capability.PERSONAL_MAP,
    }
)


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


def circuit_open_message(server_name: str) -> str:
    """Return the standardized error text for an open MCP circuit."""
    return f"circuit_open: MCP server '{server_name}' circuit is open"


def is_write_like_tool_name(tool_name: str) -> bool:
    """Return whether an MCP tool name looks like a write or booking action."""

    normalized = tool_name.casefold()
    return any(token in normalized for token in _WRITE_TOOL_TOKENS)


def is_generic_hotel_binding(tool_name: str, property_map: Mapping[str, str]) -> bool:
    """Return whether a hotel binding accepts core city/stay-date parameters."""

    if not {"city", "check_in", "check_out"}.issubset(property_map):
        return False
    normalized = tool_name.casefold()
    return not any(token in normalized for token in _SPECIALIZED_HOTEL_TOKENS)


def _description_for_binding(
    discovery: MCPDiscoveryResult,
    binding: MCPToolBinding,
) -> str:
    """Resolve the discovered MCP description for one binding."""

    for info in discovery.tools_by_server.get(binding.server_name, []):
        if info.name == binding.tool_name and info.description.strip():
            return info.description.strip()
    return f"MCP tool {binding.tool_name}"


def _native_spec_for(
    discovery: MCPDiscoveryResult,
    binding: MCPToolBinding,
    name: str,
) -> ToolSpec:
    """Build a ToolSpec from a discovered MCP binding without redefining schema."""

    canonical = _CANONICAL_SPECS.get(binding.capability)
    description = (
        f"{_description_for_binding(discovery, binding)}"
        f"（MCP provider={binding.provider}, server={binding.server_name}）"
    )
    schema = copy.deepcopy(binding.input_schema) or {"type": "object", "properties": {}}
    return ToolSpec(
        name=name,
        description=description,
        capability=binding.capability,
        source=ToolSource.MCP_NATIVE,
        parameters_schema=schema,
        side_effect=SideEffectLevel.READ,
        timeout_seconds=canonical.timeout_seconds if canonical is not None else 30.0,
        max_results=canonical.max_results if canonical is not None else None,
        result_items_key=canonical.result_items_key if canonical is not None else None,
        cache_ttl_seconds=canonical.cache_ttl_seconds if canonical is not None else 0,
        max_retries=canonical.max_retries if canonical is not None else None,
        required_scope="travel:read",
        rate_limit=(
            canonical.rate_limit.model_copy(deep=True)
            if canonical is not None and canonical.rate_limit is not None
            else None
        ),
        version=f"mcp:{binding.server_name}",
    )


async def _execute_native_binding(
    binding: MCPToolBinding,
    params: Mapping[str, Any],
    *,
    invoke_tool: InvokeTool,
    is_result_error: IsResultError,
    now: Callable[[], Any],
    guard_call: CallGuard | None = None,
    observe_call: CallObserver | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Invoke one concrete MCP binding with native params and normalize the result."""

    canonical = _CANONICAL_SPECS.get(binding.capability)
    query = (
        f"{binding.tool_name} "
        + json.dumps(dict(params), ensure_ascii=False, sort_keys=True, default=str)
    )
    city_value = None
    for key in ("city", "dest_name", "destination", "city_name", "cityName"):
        candidate = params.get(key)
        if isinstance(candidate, str) and candidate.strip():
            city_value = candidate.strip()
            break
    if guard_call is not None and not guard_call(binding):
        raise ToolFailure(
            ToolError(
                layer=ErrorLayer.ROUTING,
                code="circuit_open",
                message=circuit_open_message(binding.server_name),
                retryable=True,
                details={
                    "capability": binding.capability.value,
                    "server": binding.server_name,
                    "tool": binding.tool_name,
                },
            )
        )
    started_clock = clock() if observe_call is not None else None
    try:
        raw = await invoke_tool(binding.tool, dict(params))
    except ToolFailure as exc:
        if observe_call is not None and started_clock is not None:
            latency_ms = max(0.0, (clock() - started_clock) * 1000.0)
            observe_call(
                binding,
                False,
                latency_ms,
                f"{exc.error.code}: {exc.error.message}",
            )
        raise
    except Exception as exc:  # noqa: BLE001 - classify MCP boundary failures
        error = classify_mcp_error(
            exc,
            capability=binding.capability,
            server_name=binding.server_name,
            tool_name=binding.tool_name,
        )
        if observe_call is not None and started_clock is not None:
            latency_ms = max(0.0, (clock() - started_clock) * 1000.0)
            observe_call(binding, False, latency_ms, f"{error.code}: {error.message}")
        raise ToolFailure(error) from exc

    latency_ms = (
        max(0.0, (clock() - started_clock) * 1000.0)
        if started_clock is not None
        else 0.0
    )
    is_error, error_message = is_result_error(raw)
    if is_error:
        if observe_call is not None:
            observe_call(binding, False, latency_ms, f"mcp_tool_error: {error_message}")
        raise ToolFailure(
            ToolError(
                layer=ErrorLayer.EXECUTION,
                code="mcp_tool_error",
                message=f"MCP 工具返回错误: {error_message}",
                retryable=False,
                details={
                    "capability": binding.capability.value,
                    "server": binding.server_name,
                    "tool": binding.tool_name,
                },
            )
        )
    if observe_call is not None:
        observe_call(binding, True, latency_ms, None)
    try:
        normalized = normalize_mcp_result(
            raw,
            provider=binding.provider,
            capability=binding.capability,
            query=query,
            fetched_at=now(),
            ttl=(
                canonical.cache_ttl_seconds
                if canonical is not None and canonical.cache_ttl_seconds > 0
                else None
            ),
            status=EvidenceStatus.LIVE,
            warnings=list(binding.schema_warnings),
            city=city_value,
        )
        return normalized.model_dump(mode="json")
    except ToolFailure:
        raise
    except Exception as exc:  # noqa: BLE001 - classify MCP boundary failures
        error = classify_mcp_error(
            exc,
            capability=binding.capability,
            server_name=binding.server_name,
            tool_name=binding.tool_name,
        )
        raise ToolFailure(error) from exc


def _make_native_handler(
    binding: MCPToolBinding,
    *,
    invoke_tool: InvokeTool,
    is_result_error: IsResultError,
    now: Callable[[], Any],
    guard_call: CallGuard | None = None,
    observe_call: CallObserver | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> Callable[[dict[str, Any], ToolContext], Awaitable[dict[str, Any]]]:
    """Create a gateway-compatible handler bound to one concrete MCP binding."""

    async def handler(params: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        del context
        return await _execute_native_binding(
            binding,
            params,
            invoke_tool=invoke_tool,
            is_result_error=is_result_error,
            now=now,
            guard_call=guard_call,
            observe_call=observe_call,
            clock=clock,
        )

    return handler


def register_native_tools(
    registry: ToolRegistry,
    discovery: MCPDiscoveryResult,
    *,
    invoke_tool: InvokeTool,
    is_result_error: IsResultError,
    now: Callable[[], Any],
    replace: bool = False,
    guard_call: CallGuard | None = None,
    observe_call: CallObserver | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, ToolSpec]:
    """Register discovered read-only MCP tools using their native schemas."""

    specs: dict[str, ToolSpec] = {}
    claimed: set[str] = set()
    for bindings in discovery.bindings.values():
        for binding in bindings:
            if is_write_like_tool_name(binding.tool_name):
                continue
            if binding.capability in _CANONICAL_ONLY_CAPABILITIES:
                continue
            base_name = binding.tool_name
            existing = registry.find(base_name)
            if existing is not None:
                if existing.spec.source is ToolSource.MCP_NATIVE:
                    if not replace:
                        specs[base_name] = existing.spec
                        continue
                    if base_name in claimed:
                        continue
                    name = base_name
                else:
                    name = f"{binding.server_name}.{base_name}"
                    if registry.find(name) is not None:
                        name = f"{binding.provider}.{binding.server_name}.{base_name}"
            else:
                name = base_name
            if name in claimed:
                continue
            existing = registry.find(name)
            if existing is not None and existing.spec.source is not ToolSource.MCP_NATIVE:
                continue
            spec = _native_spec_for(discovery, binding, name)
            handler = _make_native_handler(
                binding,
                invoke_tool=invoke_tool,
                is_result_error=is_result_error,
                now=now,
                guard_call=guard_call,
                observe_call=observe_call,
                clock=clock,
            )
            registry.register(
                spec,
                handler,
                replace=(
                    replace
                    and existing is not None
                    and existing.spec.source is ToolSource.MCP_NATIVE
                ),
            )
            claimed.add(name)
            specs[name] = spec
    return specs


__all__ = [
    "circuit_open_message",
    "is_generic_hotel_binding",
    "is_write_like_tool_name",
    "register_native_tools",
]
