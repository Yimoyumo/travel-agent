"""Service bootstrap helpers: chat model wiring, MCP tools and approvals."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel

from travel_agent.agents.model_factory import create_chat_model
from travel_agent.api import mcp_sessions
from travel_agent.api.schemas import InterruptView
from travel_agent.config import Settings
from travel_agent.domain.enums import (
    ApprovalDecision,
    ApprovalStatus,
    Capability,
    ErrorLayer,
)
from travel_agent.graph.runtime import run_coroutine_sync
from travel_agent.services.approval_store import ApprovalRecord, ApprovalStore
from travel_agent.services.idempotency import compute_params_hash
from travel_agent.services.metrics import MetricsRecorder
from travel_agent.tools.base import ToolContext, ToolError, ToolFailure, ToolSpec
from travel_agent.tools.gateway import ToolGateway
from travel_agent.tools.mcp import CircuitBreaker, MCPObservability
from travel_agent.tools.mcp.session_manager import MCPSessionManager
from travel_agent.tools.mcp_adapter import (
    CANONICAL_TOOL_BY_CAPABILITY,
    MCPDiscoveryResult,
    MCPToolAdapter,
    canonical_tool_specs,
)
from travel_agent.tools.mcp_connections import (
    SERVER_AMAP,
    SERVER_FLIGGY,
    SERVER_TAVILY,
    SERVER_TRAIN,
    SERVER_TRIP,
    build_connections,
    create_mcp_client,
    split_command_args,
    stdio_connection_issue,
)
from travel_agent.tools.registry import ToolRegistry
from travel_agent.tools.write_itinerary import (
    SAVE_ITINERARY_TOOL_NAME,
    register_write_tool,
)

logger = logging.getLogger(__name__)

ChatModelFactory = Callable[[Settings | None], BaseChatModel]

_DEFAULT_CREATE_CHAT_MODEL = create_chat_model

_CAPABILITY_SERVERS: dict[Capability, tuple[str, ...]] = {
    Capability.TRAIN: (SERVER_TRAIN,),
    Capability.ROUTE: (SERVER_AMAP,),
    Capability.WEATHER: (SERVER_AMAP,),
    Capability.POI: (SERVER_AMAP,),
    Capability.HOTEL: (SERVER_FLIGGY, SERVER_TRIP),
    Capability.TICKET: (SERVER_FLIGGY, SERVER_TRIP),
    Capability.WEB: (SERVER_TAVILY,),
    Capability.GEOCODE: (SERVER_AMAP,),
    Capability.REVERSE_GEOCODE: (SERVER_AMAP,),
    Capability.POI_DETAIL: (SERVER_AMAP,),
    Capability.NEARBY: (SERVER_AMAP,),
    Capability.DISTANCE: (SERVER_AMAP,),
    Capability.NAV_LINK: (SERVER_AMAP,),
    Capability.TAXI_LINK: (SERVER_AMAP,),
    Capability.PERSONAL_MAP: (SERVER_AMAP,),
}


def create_chat_model_for_service(
    settings: Settings,
    *,
    factory: ChatModelFactory,
    default_factory: ChatModelFactory,
    fallback_factory: ChatModelFactory,
) -> BaseChatModel | None:
    """Create the shared chat model when an LLM API key is configured."""

    if not settings.llm_api_key.strip():
        return None
    resolved = fallback_factory if factory is default_factory else factory
    return resolved(settings)


def _capability_for_spec(spec: ToolSpec) -> Capability | None:
    """Resolve the capability associated with a canonical tool spec."""

    if spec.capability is not None:
        return spec.capability
    for capability, tool_name in CANONICAL_TOOL_BY_CAPABILITY.items():
        if tool_name == spec.name:
            return capability
    return None


class BootstrapMixin:
    """MCP tool registration, availability reporting and approval verification."""

    settings: Settings
    output_dir: str
    approval_store: ApprovalStore
    tool_availability: dict[str, dict[str, Any]]
    mcp_adapter: MCPToolAdapter | None
    _mcp_session_manager: MCPSessionManager | None
    _mcp_server_reasons: dict[str, str | None]
    registry: ToolRegistry
    gateway: ToolGateway
    metrics: MetricsRecorder
    _mcp_warmup_task: asyncio.Task[None] | None

    def _build_default_registry(self, mcp_client: Any | None) -> ToolRegistry:
        registry = ToolRegistry()
        register_write_tool(
            registry,
            output_root=self.output_dir,
            settings=self.settings,
        )
        self._register_mcp_read_tools(registry, mcp_client)
        return registry

    def _server_availability(self) -> dict[str, str | None]:
        """Return availability reasons per MCP server (``None`` means ready)."""

        cfg = self.settings
        reasons: dict[str, str | None] = {}
        reasons[SERVER_TRAIN] = None if cfg.train_mcp_url.strip() else "TRAIN_MCP_URL 未配置"
        reasons[SERVER_AMAP] = (
            None
            if cfg.amap_api_key.strip() and cfg.amap_mcp_url.strip()
            else "未配置 AMAP_API_KEY 或 AMAP_MCP_URL"
        )
        ready = cfg.tavily_api_key.strip() and cfg.tavily_mcp_url.strip()
        reasons[SERVER_TAVILY] = None if ready else "未配置 TAVILY_API_KEY 或 TAVILY_MCP_URL"
        fliggy_connection: dict[str, Any] = {
            "transport": "stdio",
            "command": cfg.fliggy_mcp_command.strip(),
            "args": split_command_args(cfg.fliggy_mcp_args),
        }
        reasons[SERVER_FLIGGY] = stdio_connection_issue(fliggy_connection, label="FlyAI")
        trip_connection: dict[str, Any] = {
            "transport": "stdio",
            "command": cfg.trip_mcp_command.strip(),
            "args": split_command_args(cfg.trip_mcp_args),
        }
        reasons[SERVER_TRIP] = stdio_connection_issue(trip_connection, label="Trip.com")
        return reasons

    def _register_mcp_read_tools(
        self,
        registry: ToolRegistry,
        mcp_client: Any | None,
    ) -> None:
        server_reasons = self._server_availability()
        available_servers = [name for name, reason in server_reasons.items() if reason is None]
        self._mcp_server_reasons = dict(server_reasons)

        if mcp_client is not None:
            connections = getattr(mcp_client, "connections", None)
            if isinstance(connections, Mapping) and connections:
                available_servers = [str(name) for name in connections]
                for name in available_servers:
                    server_reasons[name] = None
            elif isinstance(connections, Mapping) and not connections:
                available_servers = []
            adapter_server_names: list[str] | None = available_servers or None
            client = mcp_client
        elif available_servers:
            try:
                connections = build_connections(self.settings)
                client = create_mcp_client(self.settings, connections=connections)
                adapter_server_names = available_servers
            except Exception as exc:  # pragma: no cover - defensive startup guard
                client = None
                adapter_server_names = None
                for name in available_servers:
                    server_reasons[name] = f"MCP 连接配置无效: {exc}"
                available_servers = []
                self._mcp_server_reasons = dict(server_reasons)
        else:
            client = None
            adapter_server_names = None

        self._mcp_session_manager = mcp_sessions.build_session_manager(client, self.settings)
        self._mcp_observability = getattr(self, "_mcp_observability", None) or MCPObservability()
        self._mcp_circuit_breaker = getattr(self, "_mcp_circuit_breaker", None) or CircuitBreaker()
        adapter: MCPToolAdapter | None = None
        if client is not None:
            adapter = MCPToolAdapter(
                client,
                settings=self.settings,
                server_names=adapter_server_names,
                native_registry=registry,
                discovery_timeout_seconds=self.settings.mcp_discovery_timeout_seconds,
                discovery_retry_seconds=self.settings.mcp_discovery_retry_seconds,
                session_manager=self._mcp_session_manager,
                observability=self._mcp_observability,
                circuit_breaker=self._mcp_circuit_breaker,
            )
        self.mcp_adapter = adapter
        if mcp_client is not None:
            self._mcp_server_reasons = dict(server_reasons)

        capability_available: dict[Capability, bool] = {}
        for capability, servers in _CAPABILITY_SERVERS.items():
            ready = any(server_reasons.get(server) is None for server in servers)
            capability_available[capability] = ready and adapter is not None
            if capability_available[capability]:
                self.tool_availability[capability.value] = {
                    "available": True,
                    "servers": [server for server in servers if server_reasons.get(server) is None],
                    "reason": None,
                }
            else:
                reasons = [
                    f"{server}: {server_reasons.get(server) or '未连接'}" for server in servers
                ]
                reason_text = "; ".join(reasons)
                self.tool_availability[capability.value] = {
                    "available": False,
                    "servers": [],
                    "reason": reason_text,
                    "status": "unavailable",
                }

        specs = canonical_tool_specs()
        for tool_name, spec in specs.items():
            spec_capability = _capability_for_spec(spec)
            handler = self._make_mcp_handler(
                tool_name,
                spec_capability,
                (
                    adapter
                    if spec_capability is not None
                    and capability_available.get(spec_capability, False)
                    else None
                ),
                str(
                    self.tool_availability.get(
                        spec_capability.value if spec_capability is not None else "",
                        {},
                    ).get("reason")
                    or ""
                ),
            )
            registry.register(spec, handler)

    def _update_tool_availability_from_discovery(
        self,
        discovery: MCPDiscoveryResult,
    ) -> None:
        """Refresh capability availability from actual discovered MCP bindings."""

        server_reasons = self._mcp_server_reasons or self._server_availability()
        for capability, servers in _CAPABILITY_SERVERS.items():
            bindings = discovery.bindings.get(capability, [])
            if bindings:
                self.tool_availability[capability.value] = {
                    "available": True,
                    "servers": list(dict.fromkeys(binding.server_name for binding in bindings)),
                    "reason": None,
                }
                continue
            configured = [server for server in servers if server_reasons.get(server) is None]
            parts: list[str] = []
            if configured:
                parts.append(
                    f"MCP discovery 未发现可用于 {capability.value} 的工具"
                    f"（已配置服务器: {', '.join(configured)}）"
                )
            else:
                parts.extend(
                    f"{server}: {server_reasons.get(server) or '未连接'}" for server in servers
                )
            for server in servers:
                failed = discovery.failed_servers.get(server)
                if failed:
                    parts.append(f"{server} 发现失败: {failed}")
            self.tool_availability[capability.value] = {
                "available": False,
                "servers": [],
                "reason": "; ".join(dict.fromkeys(parts)),
                "status": "unavailable",
            }

    async def discover_mcp_tools(self, *, force: bool = False) -> MCPDiscoveryResult | None:
        """Discover MCP tools and update discovery-backed availability."""

        if self.mcp_adapter is None:
            return None
        discovery = await self.mcp_adapter.discover(force=force)
        self._update_tool_availability_from_discovery(discovery)
        return discovery

    def start_mcp_warmup(self) -> asyncio.Task[None] | None:
        """Schedule non-blocking MCP discovery when warmup is enabled."""

        if not self.settings.mcp_warmup_enabled or self.mcp_adapter is None:
            return None
        existing: asyncio.Task[None] | None = getattr(self, "_mcp_warmup_task", None)
        if existing is not None and not existing.done():
            return existing
        task = asyncio.create_task(self._run_mcp_warmup(), name="mcp-warmup")
        self._mcp_warmup_task = task
        return task

    async def _run_mcp_warmup(self) -> None:
        """Run background MCP discovery without crashing the application."""

        try:
            await self.discover_mcp_tools()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - warmup must stay non-fatal
            logger.warning("MCP warmup failed: %s", type(exc).__name__)

    async def stop_mcp_warmup(self) -> None:
        """Cancel any pending warmup task and clear its reference."""

        task: asyncio.Task[None] | None = getattr(self, "_mcp_warmup_task", None)
        self._mcp_warmup_task = None
        if task is None:
            return
        if not task.done():
            task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    def ensure_mcp_discovery(self) -> None:
        """Warm MCP discovery before a graph run that may call read tools."""

        if self.mcp_adapter is None:
            return
        run_coroutine_sync(self.discover_mcp_tools())

    def _make_mcp_handler(
        self,
        tool_name: str,
        capability: Capability | None,
        adapter: MCPToolAdapter | None,
        unavailable_reason: str,
    ) -> Any:
        async def handler(params: dict[str, Any], context: ToolContext) -> Any:
            del context
            if capability is None:
                raise ToolFailure(
                    ToolError(
                        layer=ErrorLayer.ROUTING,
                        code="capability_unavailable",
                        message=f"工具 {tool_name} 没有可映射的能力",
                        retryable=False,
                        details={"tool": tool_name},
                    )
                )
            if adapter is None:
                raise ToolFailure(
                    ToolError(
                        layer=ErrorLayer.ROUTING,
                        code="capability_unavailable",
                        message=(
                            f"MCP 能力 {capability.value} 不可用: "
                            f"{unavailable_reason or '未配置可用数据源'}"
                        ),
                        retryable=False,
                        details={
                            "capability": capability.value,
                            "tool": tool_name,
                            "status": "unavailable",
                            "reason": unavailable_reason,
                        },
                    )
                )
            return await adapter.execute(capability, params)

        return handler

    def verify_approval(
        self,
        approval_id: str,
        tool_name: str,
        params: dict[str, Any],
    ) -> bool:
        """Fail-closed verifier backed by the persistent ApprovalStore."""

        try:
            if not approval_id or not approval_id.strip():
                return False
            record = self.approval_store.get(approval_id)
            if record is None:
                return False
            if record.status is not ApprovalStatus.APPROVED:
                return False
            if record.tool_name != tool_name:
                return False
            if record.params_hash != compute_params_hash(params):
                return False
            params_trip_id = params.get("trip_id")
            if isinstance(params_trip_id, str) and params_trip_id != record.trip_id:
                return False
            if record.response is not None:
                raw_decision = record.response.get("decision")
                if raw_decision is not None and str(raw_decision) != ApprovalDecision.APPROVE.value:
                    return False
            return True
        except Exception:  # noqa: BLE001 - fail closed on any persistence error
            return False

    def _persist_pending_approval(
        self,
        trip_id: str,
        thread_id: str,
        interrupt: InterruptView,
    ) -> ApprovalRecord | None:
        if interrupt.type != "approval" or not interrupt.approval_id:
            return None
        existing = self.approval_store.get(interrupt.approval_id)
        if existing is not None:
            return existing
        params = interrupt.params or {}
        record = ApprovalRecord(
            approval_id=interrupt.approval_id,
            trip_id=trip_id,
            thread_id=thread_id,
            tool_name=interrupt.action or SAVE_ITINERARY_TOOL_NAME,
            params_hash=compute_params_hash(params),
            status=ApprovalStatus.PENDING,
            response=None,
        )
        return self.approval_store.create(record)


__all__ = [
    "BootstrapMixin",
    "ChatModelFactory",
    "_CAPABILITY_SERVERS",
    "_DEFAULT_CREATE_CHAT_MODEL",
    "_capability_for_spec",
    "create_chat_model",
    "create_chat_model_for_service",
]
