"""Application service that wires tools, approvals and the LangGraph workflow."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel

from travel_agent.agents import model_factory as model_factory_module
from travel_agent.agents.planner import PlannerAgent
from travel_agent.agents.react.policies import research_policy
from travel_agent.agents.research import ResearchAgent
from travel_agent.agents.validator import ValidatorAgent
from travel_agent.api import mcp_sessions
from travel_agent.api.bootstrap import _CAPABILITY_SERVERS as _CAPABILITY_SERVERS
from travel_agent.api.bootstrap import _DEFAULT_CREATE_CHAT_MODEL as _DEFAULT_CREATE_CHAT_MODEL
from travel_agent.api.bootstrap import _capability_for_spec as _capability_for_spec
from travel_agent.api.bootstrap import create_chat_model as create_chat_model
from travel_agent.api.bootstrap import create_chat_model_for_service
from travel_agent.api.errors import (
    InvalidResumeError,
    PackageNotFoundError,
    ReplanNotAllowedError,
    TravelServiceError,
    TripNotFoundError,
)
from travel_agent.api.trips import TripsMixin
from travel_agent.api.trips import _request_id_for_trip as _request_id_for_trip
from travel_agent.api.trips import _trip_id_for_request_id as _trip_id_for_request_id
from travel_agent.api.views import ModelT as ModelT
from travel_agent.api.views import _get_field as _get_field
from travel_agent.api.views import _model_or_none as _model_or_none
from travel_agent.api.views import _result_values as _result_values
from travel_agent.api.views import _snapshot_tasks as _snapshot_tasks
from travel_agent.api.views import _snapshot_values as _snapshot_values
from travel_agent.api.views import _status_from_interrupts as _status_from_interrupts
from travel_agent.config import Settings
from travel_agent.config import settings as default_settings
from travel_agent.graph.builder import TravelGraphBuilder
from travel_agent.services.approval_store import ApprovalStore
from travel_agent.services.audit import AuditLogger
from travel_agent.services.idempotency import (
    IdempotencyStore,
    SqliteIdempotencyStore,
)
from travel_agent.services.metrics import MetricsRecorder
from travel_agent.tools.base import ApprovalVerifier
from travel_agent.tools.gateway import ToolGateway
from travel_agent.tools.mcp.session_manager import MCPSessionManager
from travel_agent.tools.mcp_adapter import MCPToolAdapter
from travel_agent.tools.registry import ToolRegistry


class TravelService(TripsMixin):
    """Service facade around the tool gateway, approvals and parent graph."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        approval_store: ApprovalStore | None = None,
        gateway: ToolGateway | None = None,
        registry: ToolRegistry | None = None,
        graph: Any | None = None,
        graph_builder: TravelGraphBuilder | None = None,
        mcp_client: Any | None = None,
        idempotency_store: IdempotencyStore | None = None,
        audit_logger: AuditLogger | None = None,
        output_dir: str | Path | None = None,
        approval_db_path: str | Path | None = None,
        idempotency_db_path: str | Path | None = None,
        audit_log_path: str | Path | None = None,
        metrics: MetricsRecorder | None = None,
    ) -> None:
        self.settings = settings if settings is not None else default_settings
        self.output_dir = str(output_dir if output_dir is not None else self.settings.output_dir)
        self._lock = threading.RLock()
        self._trip_locks: dict[str, threading.RLock] = {}
        self._trip_locks_guard = threading.Lock()
        self._owns_approval_store = approval_store is None
        self.approval_store = (
            approval_store
            if approval_store is not None
            else ApprovalStore(
                approval_db_path if approval_db_path is not None else self.settings.approval_db_path
            )
        )
        self._owns_gateway = gateway is None
        self._owned_idempotency_store: SqliteIdempotencyStore | None = None
        self.tool_availability: dict[str, dict[str, Any]] = {}
        self.mcp_adapter: MCPToolAdapter | None = None
        self._mcp_session_manager: MCPSessionManager | None = None
        self._mcp_server_reasons: dict[str, str | None] = {}
        self._mcp_warmup_task: asyncio.Task[None] | None = None
        if metrics is not None:
            self.metrics = metrics
            if gateway is not None:
                gateway.metrics = metrics
        elif gateway is not None:
            self.metrics = gateway.metrics
        else:
            self.metrics = MetricsRecorder()
        if gateway is not None:
            self.registry = gateway.registry
            self.gateway = gateway
        else:
            resolved_registry = (
                registry if registry is not None else self._build_default_registry(mcp_client)
            )
            self.registry = resolved_registry
            resolved_idempotency: IdempotencyStore
            if idempotency_store is not None:
                resolved_idempotency = idempotency_store
            else:
                resolved_idempotency = SqliteIdempotencyStore(
                    idempotency_db_path
                    if idempotency_db_path is not None
                    else self.settings.idempotency_db_path
                )
                self._owned_idempotency_store = resolved_idempotency
            resolved_audit = (
                audit_logger
                if audit_logger is not None
                else AuditLogger(
                    audit_log_path if audit_log_path is not None else self.settings.audit_log_path
                )
            )
            self.gateway = ToolGateway(
                resolved_registry,
                idempotency_store=resolved_idempotency,
                audit_logger=resolved_audit,
                metrics=self.metrics,
                approval_verifier=self.verify_approval,
            )

        self.chat_model: BaseChatModel | None = create_chat_model_for_service(
            self.settings,
            factory=create_chat_model,
            default_factory=_DEFAULT_CREATE_CHAT_MODEL,
            fallback_factory=model_factory_module.create_chat_model,
        )
        self.planner = PlannerAgent(model=self.chat_model, metrics=self.metrics)
        self.validator = ValidatorAgent(model=self.chat_model, metrics=self.metrics)
        self.research = ResearchAgent(
            self.gateway,
            model=self.chat_model,
            metrics=self.metrics,
            policy=research_policy(self.settings),
        )

        self._owns_graph_builder = graph is None and graph_builder is None
        if graph is not None:
            self.graph: Any = graph
            self.graph_builder: TravelGraphBuilder | None = graph_builder
        else:
            if graph_builder is not None:
                self.graph_builder = graph_builder
                if (
                    isinstance(self.graph_builder.planner, PlannerAgent)
                    and self.graph_builder.planner.model is None
                ):
                    self.graph_builder.planner = self.planner
                if (
                    isinstance(self.graph_builder.validator, ValidatorAgent)
                    and self.graph_builder.validator.model is None
                ):
                    self.graph_builder.validator = self.validator
                if (
                    isinstance(self.graph_builder.research, ResearchAgent)
                    and self.graph_builder.research.model is None
                ):
                    self.graph_builder.research = self.research
            else:
                self.graph_builder = TravelGraphBuilder(
                    gateway=self.gateway,
                    planner=self.planner,
                    research=self.research,
                    validator=self.validator,
                    settings=self.settings,
                    output_dir=self.output_dir,
                    checkpoint_path=self.settings.checkpoint_db_path,
                )
            self.graph = self.graph_builder.compile()

    def mcp_server_diagnostics(self) -> dict[str, dict[str, Any]]:
        """Return merged per-server MCP discovery, call and breaker diagnostics."""
        adapter = self.mcp_adapter
        if adapter is None:
            return {}
        obs_snapshot = adapter.observability.snapshot()
        breaker_snapshot = adapter.circuit_breaker.snapshot()
        discovery = adapter.discovery
        status_map = discovery.server_status if discovery is not None else {}
        configured_names = [name for _, name in adapter._configured_servers()]
        names = (
            set(configured_names)
            | set(status_map)
            | set(obs_snapshot)
            | set(breaker_snapshot)
        )
        servers: dict[str, dict[str, Any]] = {}
        for name in sorted(names):
            obs = obs_snapshot.get(name) or adapter.observability.server_status(name)
            status = status_map.get(name)
            circuit = breaker_snapshot.get(name) or adapter.circuit_breaker.status(name)
            last_checked_at = (
                status.last_checked_at.isoformat()
                if status is not None and status.last_checked_at is not None
                else obs.get("last_checked_at")
            )
            next_retry_at = (
                status.next_retry_at.isoformat()
                if status is not None and status.next_retry_at is not None
                else None
            )
            last_error = status.last_error if status is not None else obs.get("last_error")
            available = bool(status.available) if status is not None else False
            tool_count = (
                int(status.tool_count)
                if status is not None
                else int(obs.get("tool_count") or 0)
            )
            discovery_latency = obs.get("discovery_latency_ms")
            if discovery_latency is None and status is not None:
                discovery_latency = status.latency_ms
            servers[name] = {
                "available": available,
                "tool_count": tool_count,
                "last_checked_at": last_checked_at,
                "last_error": last_error,
                "next_retry_at": next_retry_at,
                "discovery_latency_ms": discovery_latency,
                "discovery_count": int(obs.get("discovery_count") or 0),
                "discovery_failures": int(obs.get("discovery_failures") or 0),
                "call_count": int(obs.get("call_count") or 0),
                "call_failures": int(obs.get("call_failures") or 0),
                "last_call_error": obs.get("last_call_error"),
                "call_latency_ms": obs.get("call_latency_ms"),
                "call_latency_avg_ms": obs.get("call_latency_avg_ms"),
                "tools": obs.get("tools") or {},
                "circuit_state": str(circuit.get("state", "closed")),
                "circuit_failure_count": int(circuit.get("failure_count") or 0),
                "circuit_remaining_cooldown_seconds": circuit.get("remaining_cooldown_seconds"),
            }
        return servers

    def close(self) -> None:
        """Shut down MCP sessions/loop and close owned SQLite resources."""
        mcp_sessions.shutdown_session_manager(self._mcp_session_manager)
        self._mcp_session_manager = None
        super().close()


# Friendly aliases for callers and tests.
ApiService = TravelService
TripService = TravelService
Verifier = ApprovalVerifier


__all__ = [
    "ApiService",
    "InvalidResumeError",
    "PackageNotFoundError",
    "ReplanNotAllowedError",
    "TravelService",
    "TravelServiceError",
    "TripNotFoundError",
    "TripService",
    "Verifier",
]
