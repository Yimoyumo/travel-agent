"""Application service that wires tools, approvals and the LangGraph workflow."""

from __future__ import annotations

import json
import shutil
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TypeVar, cast

from langchain_core.language_models.chat_models import BaseChatModel
from langgraph.types import Command
from pydantic import BaseModel

from travel_agent.agents import model_factory as model_factory_module
from travel_agent.agents.model_factory import create_chat_model
from travel_agent.agents.planner import PlannerAgent, trip_id_for_request
from travel_agent.agents.validator import ValidatorAgent
from travel_agent.api.schemas import (
    CreateTripRequest,
    InterruptView,
    PackageView,
    ReplanRequest,
    ResumeRequest,
    TripView,
)
from travel_agent.config import Settings
from travel_agent.config import settings as default_settings
from travel_agent.domain.enums import (
    ApprovalDecision,
    ApprovalStatus,
    Capability,
    ErrorLayer,
    WorkflowStatus,
)
from travel_agent.domain.models import (
    ApprovalResponse,
    ApprovalState,
    Itinerary,
    RuntimeState,
    TravelRequest,
    ValidationReport,
    new_id,
)
from travel_agent.domain.state import create_initial_state
from travel_agent.graph.builder import TravelGraphBuilder, make_thread_config, run_coroutine_sync
from travel_agent.services.approval_store import ApprovalRecord, ApprovalStore
from travel_agent.services.audit import AuditLogger
from travel_agent.services.idempotency import (
    IdempotencyStore,
    SqliteIdempotencyStore,
    compute_params_hash,
)
from travel_agent.services.metrics import MetricsRecorder
from travel_agent.tools.base import (
    ApprovalVerifier,
    ToolContext,
    ToolError,
    ToolFailure,
    ToolSpec,
)
from travel_agent.tools.gateway import ToolGateway
from travel_agent.tools.mcp_adapter import (
    CANONICAL_TOOL_BY_CAPABILITY,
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
)
from travel_agent.tools.registry import ToolRegistry
from travel_agent.tools.write_itinerary import (
    SAVE_ITINERARY_TOOL_NAME,
    register_write_tool,
    resolve_output_dir,
)

ModelT = TypeVar("ModelT", bound=BaseModel)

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


class TravelServiceError(Exception):
    """Base class for API service domain errors."""


class TripNotFoundError(TravelServiceError):
    """Raised when a trip has no persisted graph state."""


class InvalidResumeError(TravelServiceError):
    """Raised when a resume/replan request is invalid for the current state."""


class PackageNotFoundError(TravelServiceError):
    """Raised when no approved delivery package exists for a trip."""


class ReplanNotAllowedError(TravelServiceError):
    """Raised when the current trip state cannot start a new revision."""


class TravelService:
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
        self.output_dir = str(
            output_dir
            if output_dir is not None
            else self.settings.output_dir
        )
        self._lock = threading.RLock()
        self._owns_approval_store = approval_store is None
        self.approval_store = (
            approval_store
            if approval_store is not None
            else ApprovalStore(
                approval_db_path
                if approval_db_path is not None
                else self.settings.approval_db_path
            )
        )
        self._owns_gateway = gateway is None
        self._owned_idempotency_store: SqliteIdempotencyStore | None = None
        self.tool_availability: dict[str, dict[str, Any]] = {}
        self.mcp_adapter: MCPToolAdapter | None = None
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
                    audit_log_path
                    if audit_log_path is not None
                    else self.settings.audit_log_path
                )
            )
            self.gateway = ToolGateway(
                resolved_registry,
                idempotency_store=resolved_idempotency,
                audit_logger=resolved_audit,
                metrics=self.metrics,
                approval_verifier=self.verify_approval,
            )

        self.chat_model: BaseChatModel | None = None
        if self.settings.llm_api_key.strip():
            factory = create_chat_model
            if factory is _DEFAULT_CREATE_CHAT_MODEL:
                factory = model_factory_module.create_chat_model
            self.chat_model = factory(self.settings)
        self.planner = PlannerAgent(model=self.chat_model, metrics=self.metrics)
        self.validator = ValidatorAgent(model=self.chat_model, metrics=self.metrics)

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
            else:
                self.graph_builder = TravelGraphBuilder(
                    gateway=self.gateway,
                    planner=self.planner,
                    validator=self.validator,
                    settings=self.settings,
                    output_dir=self.output_dir,
                    checkpoint_path=self.settings.checkpoint_db_path,
                )
            self.graph = self.graph_builder.compile()

    # ------------------------------------------------------------------
    # Configuration / tool wiring
    # ------------------------------------------------------------------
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
        reasons[SERVER_TRAIN] = (
            None if cfg.train_mcp_url.strip() else "TRAIN_MCP_URL 未配置"
        )
        reasons[SERVER_AMAP] = (
            None
            if cfg.amap_api_key.strip() and cfg.amap_mcp_url.strip()
            else "未配置 AMAP_API_KEY 或 AMAP_MCP_URL"
        )
        reasons[SERVER_TAVILY] = (
            None
            if cfg.tavily_api_key.strip() and cfg.tavily_mcp_url.strip()
            else "未配置 TAVILY_API_KEY 或 TAVILY_MCP_URL"
        )
        fliggy_command = cfg.fliggy_mcp_command.strip()
        reasons[SERVER_FLIGGY] = (
            None
            if fliggy_command and shutil.which(fliggy_command)
            else f"FlGIGY MCP 命令不可用: {fliggy_command or '<empty>'}"
        )
        trip_command = cfg.trip_mcp_command.strip()
        reasons[SERVER_TRIP] = (
            None
            if trip_command and shutil.which(trip_command)
            else f"Trip.com MCP 命令不可用: {trip_command or '<empty>'}"
        )
        return reasons

    def _register_mcp_read_tools(
        self,
        registry: ToolRegistry,
        mcp_client: Any | None,
    ) -> None:
        server_reasons = self._server_availability()
        available_servers = [
            name for name, reason in server_reasons.items() if reason is None
        ]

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
        else:
            client = None
            adapter_server_names = None

        adapter: MCPToolAdapter | None = None
        if client is not None:
            adapter = MCPToolAdapter(
                client,
                settings=self.settings,
                server_names=adapter_server_names,
            )
        self.mcp_adapter = adapter

        capability_available: dict[Capability, bool] = {}
        for capability, servers in _CAPABILITY_SERVERS.items():
            ready = any(server_reasons.get(server) is None for server in servers)
            capability_available[capability] = ready and adapter is not None
            if capability_available[capability]:
                self.tool_availability[capability.value] = {
                    "available": True,
                    "servers": [
                        server for server in servers if server_reasons.get(server) is None
                    ],
                    "reason": None,
                }
            else:
                reasons = [
                    f"{server}: {server_reasons.get(server) or '未连接'}"
                    for server in servers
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

    # ------------------------------------------------------------------
    # Approval verification
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # Public operations
    # ------------------------------------------------------------------
    def create_trip(self, request: CreateTripRequest) -> TripView:
        """Start a new graph thread and return its first state/interrupt."""

        trip_id, request_id, thread_id = self._resolve_ids(request)
        travel_request = TravelRequest(
            request_id=request_id,
            raw_input=request.raw_input,
            constraints=request.resolved_constraints(),
            default_assumptions=list(request.default_assumptions),
            locale=request.locale,
        )
        self.approval_store.register_trip_thread(trip_id, thread_id)
        with self._lock:
            if self.mcp_adapter is not None:
                run_coroutine_sync(self.mcp_adapter.discover())
            result = self.graph.invoke(
                create_initial_state(travel_request),
                make_thread_config(thread_id),
            )
            return self._build_view(trip_id, thread_id, result=result)

    def get_trip(self, trip_id: str) -> TripView:
        """Load current checkpoint state and pending interrupts for a trip."""

        thread_id = self._thread_id(trip_id)
        with self._lock:
            self._require_state(trip_id, thread_id)
            return self._build_view(trip_id, thread_id, result=None)

    def resume_trip(self, trip_id: str, request: ResumeRequest) -> TripView:
        """Resume a clarification or approval interrupt."""

        thread_id = self._thread_id(trip_id)
        with self._lock:
            snapshot = self._require_state(trip_id, thread_id)
            pending = self._pending_interrupts(snapshot)
            if not pending:
                raise InvalidResumeError("行程当前没有等待恢复的中断")
            current = pending[0]
            approval_id: str | None = None
            if current.type == "clarification":
                payload = request.clarification_payload()
                if payload is None:
                    raise InvalidResumeError("澄清中断需要提供 answers 或 payload")
                resume_value: Any = payload
            elif current.type == "approval":
                resume_value, approval_id = self._prepare_approval_resume(
                    trip_id, thread_id, current, request
                )
            else:
                resume_value = (
                    request.payload
                    if request.payload is not None
                    else request.model_dump(mode="json", exclude_none=True)
                )
            try:
                result = self.graph.invoke(
                    Command(resume=resume_value),
                    make_thread_config(thread_id),
                )
            except Exception:
                if approval_id is not None:
                    self.approval_store.update(
                        approval_id,
                        status=ApprovalStatus.PENDING,
                        response=None,
                    )
                raise
            return self._build_view(trip_id, thread_id, result=result)

    def replan_trip(self, trip_id: str, request: ReplanRequest) -> TripView:
        """Request a feedback-driven repair/revision of an existing trip."""

        thread_id = self._thread_id(trip_id)
        with self._lock:
            snapshot = self._require_state(trip_id, thread_id)
            pending = self._pending_interrupts(snapshot)
            feedback = request.feedback or request.raw_input or "用户请求重新规划"
            if pending:
                if pending[0].type == "approval":
                    return self.resume_trip(
                        trip_id,
                        ResumeRequest(decision=ApprovalDecision.REJECT, feedback=feedback),
                    )
                raise InvalidResumeError("当前处于澄清中断，请先通过 resume 回答澄清问题")

            values = _snapshot_values(snapshot)
            approval = _model_or_none(ApprovalState, values.get("approval"))
            itinerary = _model_or_none(Itinerary, values.get("itinerary"))
            if approval is None or approval.request is None or itinerary is None:
                raise ReplanNotAllowedError("当前行程没有可重新规划的审批或行程版本")
            if approval.round >= approval.max_rounds:
                raise ReplanNotAllowedError("已达到审批轮次上限，无法继续重新规划")

            response = ApprovalResponse(
                approval_id=approval.request.approval_id,
                decision=ApprovalDecision.REJECT,
                feedback=feedback,
            )
            rejected = ApprovalState(
                status=ApprovalStatus.REJECTED,
                request=approval.request,
                response=response,
                feedback=feedback,
                round=max(1, approval.round),
                max_rounds=approval.max_rounds,
                granted_scopes=[],
            )
            if hasattr(self.graph, "update_state"):
                extra_updates: dict[str, Any] = {"approval": rejected}
                if request.constraints is not None or request.raw_input is not None:
                    current_request = _model_or_none(TravelRequest, values.get("request"))
                    if current_request is not None:
                        constraints = (
                            request.constraints
                            if request.constraints is not None
                            else current_request.constraints
                        )
                        updated_request = current_request.model_copy(
                            update={
                                "constraints": constraints,
                                "raw_input": request.raw_input or current_request.raw_input,
                            }
                        )
                        extra_updates["request"] = updated_request
                self.graph.update_state(
                    make_thread_config(thread_id),
                    extra_updates,
                    as_node="approval",
                )
                result = self.graph.invoke(None, make_thread_config(thread_id))
                return self._build_view(trip_id, thread_id, result=result)
            raise ReplanNotAllowedError("当前图不支持从终态重新规划")

    def get_package(self, trip_id: str) -> PackageView:
        """Return the approved delivery package metadata from disk."""

        thread_id = self._thread_id(trip_id)
        with self._lock:
            snapshot = self._require_state(trip_id, thread_id)
            values = _snapshot_values(snapshot)
            approval = _model_or_none(ApprovalState, values.get("approval"))
            if (
                approval is None
                or approval.status is not ApprovalStatus.APPROVED
                or approval.request is None
            ):
                raise PackageNotFoundError("交付包尚未生成：需要用户批准当前行程版本")
            params = approval.request.params
            try:
                target = resolve_output_dir(params.output_dir, self.output_dir)
            except ValueError as exc:
                raise PackageNotFoundError(f"交付包目录不可用: {exc}") from exc
            manifest_path = target / "manifest.json"
            if not manifest_path.is_file():
                raise PackageNotFoundError("已批准版本尚未生成交付包文件")
            try:
                manifest_raw = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise PackageNotFoundError(f"交付包 manifest 无法读取: {exc}") from exc
            manifest = manifest_raw if isinstance(manifest_raw, dict) else {}
            raw_entries = manifest.get("files")
            file_entries = (
                [dict(entry) for entry in raw_entries if isinstance(entry, Mapping)]
                if isinstance(raw_entries, list)
                else []
            )
            files = sorted(
                path.name for path in target.iterdir() if path.is_file()
            )
            revision_raw = manifest.get("revision", params.revision)
            revision = (
                revision_raw
                if isinstance(revision_raw, int) and not isinstance(revision_raw, bool)
                else params.revision
            )
            content_hash_raw = manifest.get("content_hash", params.content_hash)
            content_hash = (
                content_hash_raw if isinstance(content_hash_raw, str) else params.content_hash
            )
            return PackageView(
                trip_id=trip_id,
                revision=revision,
                available=True,
                output_dir=str(target),
                content_hash=content_hash,
                files=files,
                manifest=manifest,
                file_entries=[cast(dict[str, Any], entry) for entry in file_entries],
            )

    def close(self) -> None:
        """Close owned SQLite resources."""

        if self._owns_graph_builder and self.graph_builder is not None:
            self.graph_builder.close()
            self.graph_builder = None
        if self._owned_idempotency_store is not None:
            self._owned_idempotency_store.close()
            self._owned_idempotency_store = None
        if self._owns_approval_store:
            self.approval_store.close()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _resolve_ids(self, request: CreateTripRequest) -> tuple[str, str, str]:
        if request.trip_id:
            trip_id = request.trip_id
            derived_request_id = _request_id_for_trip(trip_id)
            if request.request_id and request.request_id != derived_request_id:
                expected_trip = _trip_id_for_request_id(request.request_id)
                if expected_trip != trip_id:
                    raise InvalidResumeError(
                        f"trip_id={trip_id} 与 request_id={request.request_id} 不一致"
                    )
                request_id = request.request_id
            else:
                request_id = derived_request_id
        elif request.request_id:
            request_id = request.request_id
            trip_id = _trip_id_for_request_id(request_id)
        else:
            trip_id = new_id("trip")
            request_id = _request_id_for_trip(trip_id)
        thread_id = request.thread_id or trip_id
        return trip_id, request_id, thread_id

    def _thread_id(self, trip_id: str) -> str:
        stored = self.approval_store.get_thread_id(trip_id)
        return stored or trip_id

    def _require_state(self, trip_id: str, thread_id: str) -> Any:
        snapshot = self.graph.get_state(make_thread_config(thread_id))
        values = _snapshot_values(snapshot)
        if not values:
            raise TripNotFoundError(f"行程不存在: {trip_id}")
        return snapshot

    def _prepare_approval_resume(
        self,
        trip_id: str,
        thread_id: str,
        interrupt: InterruptView,
        request: ResumeRequest,
    ) -> tuple[dict[str, Any], str]:
        approval_id = interrupt.approval_id
        if approval_id is None:
            raise InvalidResumeError("审批中断缺少 approval_id")
        if request.approval_id is not None and request.approval_id != approval_id:
            raise InvalidResumeError(
                f"approval_id 不匹配: 当前等待 {approval_id}, 收到 {request.approval_id}"
            )
        decision = request.decision
        if decision is None:
            raise InvalidResumeError("审批中断需要提供 decision")
        if decision is ApprovalDecision.REJECT and not (request.feedback or "").strip():
            raise InvalidResumeError("驳回审批必须填写 feedback")

        record = self.approval_store.get(approval_id)
        if record is None:
            self._persist_pending_approval(trip_id, thread_id, interrupt)
            record = self.approval_store.get(approval_id)
        if record is None:
            raise InvalidResumeError(f"审批记录不存在: {approval_id}")
        if record.status is not ApprovalStatus.PENDING:
            raise InvalidResumeError(
                f"审批已处理，当前状态为 {record.status.value}: {approval_id}"
            )

        if decision is ApprovalDecision.APPROVE:
            granted_scopes = list(request.granted_scopes) or ["itinerary:write"]
            if "itinerary:write" not in granted_scopes:
                granted_scopes.append("itinerary:write")
            status = ApprovalStatus.APPROVED
        elif decision is ApprovalDecision.REJECT:
            granted_scopes = []
            status = ApprovalStatus.REJECTED
        else:
            granted_scopes = []
            status = ApprovalStatus.CANCELLED
        response = ApprovalResponse(
            approval_id=approval_id,
            decision=decision,
            feedback=request.feedback,
            granted_scopes=granted_scopes,
        )
        self.approval_store.update(
            approval_id,
            status=status,
            response=response.model_dump(mode="json"),
        )
        payload: dict[str, Any] = {
            "approval_id": approval_id,
            "decision": decision.value,
            "feedback": request.feedback,
            "granted_scopes": granted_scopes,
        }
        return payload, approval_id

    def _build_view(
        self,
        trip_id: str,
        thread_id: str,
        *,
        result: Any = None,
    ) -> TripView:
        snapshot: Any = None
        if hasattr(self.graph, "get_state"):
            try:
                snapshot = self.graph.get_state(make_thread_config(thread_id))
            except Exception:  # pragma: no cover - tolerate fake graphs without state
                snapshot = None
        snapshot_values = _snapshot_values(snapshot)
        result_values = _result_values(result)
        values = result_values if result_values else snapshot_values
        if not values:
            if snapshot_values:
                values = snapshot_values
        interrupts = self._result_interrupts(result)
        if not interrupts and snapshot is not None:
            interrupts = self._pending_interrupts(snapshot)
        for interrupt in interrupts:
            if interrupt.type == "approval":
                self._persist_pending_approval(trip_id, thread_id, interrupt)

        runtime = _model_or_none(RuntimeState, values.get("runtime"))
        approval = _model_or_none(ApprovalState, values.get("approval"))
        request = _model_or_none(TravelRequest, values.get("request"))
        itinerary = _model_or_none(Itinerary, values.get("itinerary"))
        validation = _model_or_none(ValidationReport, values.get("validation"))
        raw_evidence = values.get("evidence")
        raw_candidates = values.get("candidates")
        evidence_count = len(raw_evidence) if isinstance(raw_evidence, list) else 0
        candidate_count = len(raw_candidates) if isinstance(raw_candidates, list) else 0
        status = runtime.status if runtime is not None else _status_from_interrupts(interrupts)
        return TripView(
            trip_id=trip_id,
            thread_id=thread_id,
            request_id=request.request_id if request is not None else None,
            status=status,
            next_node=runtime.next_node if runtime is not None else None,
            progress=runtime.progress if runtime is not None else 0.0,
            revision=(
                itinerary.revision
                if itinerary is not None
                else runtime.revision
                if runtime is not None
                else 1
            ),
            interrupts=interrupts,
            approval_status=approval.status if approval is not None else None,
            request=request,
            itinerary=itinerary,
            validation=validation,
            approval=approval,
            runtime=runtime,
            evidence_count=evidence_count,
            candidate_count=candidate_count,
        )

    def _result_interrupts(self, result: Any) -> list[InterruptView]:
        if not isinstance(result, Mapping):
            return []
        raw = result.get("__interrupt__")
        if raw is None:
            return []
        if not isinstance(raw, (list, tuple)):
            raw = [raw]
        return [InterruptView.from_value(item) for item in raw]

    def _pending_interrupts(self, snapshot: Any) -> list[InterruptView]:
        tasks = _snapshot_tasks(snapshot)
        interrupts: list[InterruptView] = []
        for task in tasks:
            task_interrupts = _get_field(task, "interrupts")
            if isinstance(task_interrupts, (list, tuple)):
                for interrupt in task_interrupts:
                    interrupts.append(InterruptView.from_value(interrupt))
        if interrupts:
            return interrupts
        values = _snapshot_values(snapshot)
        runtime = _model_or_none(RuntimeState, values.get("runtime"))
        if runtime is None:
            return []
        approval = _model_or_none(ApprovalState, values.get("approval"))
        if (
            runtime.next_node == "approval"
            and approval is not None
            and approval.request is not None
            and approval.status is ApprovalStatus.PENDING
        ):
            request = approval.request
            return [
                InterruptView(
                    type="approval",
                    approval_id=request.approval_id,
                    action=request.action,
                    params=request.params.model_dump(mode="json"),
                    round=approval.round,
                    revision=request.params.revision,
                )
            ]
        return []


# ----------------------------------------------------------------------
# Module-level helpers
# ----------------------------------------------------------------------
def _request_id_for_trip(trip_id: str) -> str:
    if trip_id.startswith("trip-"):
        return f"req-{trip_id[5:]}"
    return f"req-{trip_id}"


def _trip_id_for_request_id(request_id: str) -> str:
    stub = TravelRequest(request_id=request_id, raw_input="placeholder")
    return trip_id_for_request(stub)


def _capability_for_spec(spec: ToolSpec) -> Capability | None:
    if spec.capability is not None:
        return spec.capability
    for capability, tool_name in CANONICAL_TOOL_BY_CAPABILITY.items():
        if tool_name == spec.name:
            return capability
    return None


def _get_field(obj: Any, name: str) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name)
    return getattr(obj, name, None)


def _snapshot_values(snapshot: Any) -> dict[str, Any]:
    if snapshot is None:
        return {}
    values = _get_field(snapshot, "values")
    if isinstance(values, Mapping):
        return {str(key): value for key, value in values.items()}
    if isinstance(snapshot, Mapping) and "values" not in snapshot:
        return {str(key): value for key, value in snapshot.items()}
    return {}


def _snapshot_tasks(snapshot: Any) -> list[Any]:
    tasks = _get_field(snapshot, "tasks")
    if isinstance(tasks, (list, tuple)):
        return list(tasks)
    return []


def _result_values(result: Any) -> dict[str, Any]:
    if not isinstance(result, Mapping):
        return {}
    return {
        str(key): value
        for key, value in result.items()
        if key != "__interrupt__"
    }


def _model_or_none(model_type: type[ModelT], value: Any) -> ModelT | None:
    if value is None:
        return None
    if isinstance(value, model_type):
        return value
    if isinstance(value, Mapping):
        try:
            return model_type.model_validate(dict(value))
        except Exception:
            return None
    return None


def _status_from_interrupts(interrupts: list[InterruptView]) -> WorkflowStatus:
    for interrupt in interrupts:
        if interrupt.type == "approval":
            return WorkflowStatus.AWAITING_APPROVAL
        if interrupt.type == "clarification":
            return WorkflowStatus.CLARIFYING
    return WorkflowStatus.CLARIFYING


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
