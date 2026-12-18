"""Trip lifecycle operations for the API service."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from langgraph.types import Command

from travel_agent.agents.planner import trip_id_for_request
from travel_agent.api.errors import (
    InvalidResumeError,
    PackageNotFoundError,
    ReplanNotAllowedError,
    TripNotFoundError,
)
from travel_agent.api.history import summarize_trips
from travel_agent.api.package_files import resolve_package_file_path
from travel_agent.api.run_recovery import approval_replay_payload
from travel_agent.api.schemas import (
    CreateTripRequest,
    InterruptView,
    PackageView,
    ReplanRequest,
    ResumeRequest,
    TripSummary,
    TripView,
)
from travel_agent.api.views import (
    ViewsMixin,
    _model_or_none,
    _snapshot_values,
)
from travel_agent.domain.enums import ApprovalDecision, ApprovalStatus
from travel_agent.domain.models import (
    ApprovalResponse,
    ApprovalState,
    Itinerary,
    TravelRequest,
    new_id,
)
from travel_agent.domain.state import create_initial_state
from travel_agent.graph.builder import TravelGraphBuilder, make_thread_config
from travel_agent.graph.streaming import EventEmitter, invoke_graph
from travel_agent.services.idempotency import SqliteIdempotencyStore
from travel_agent.tools.mcp_adapter import MCPToolAdapter
from travel_agent.tools.write_itinerary import resolve_output_dir


def _request_id_for_trip(trip_id: str) -> str:
    """Derive a deterministic request id from a trip id."""

    if trip_id.startswith("trip-"):
        return f"req-{trip_id[5:]}"
    return f"req-{trip_id}"


def _trip_id_for_request_id(request_id: str) -> str:
    """Derive a deterministic trip id from a request id."""

    stub = TravelRequest(request_id=request_id, raw_input="placeholder")
    return trip_id_for_request(stub)


class TripsMixin(ViewsMixin):
    """Create, resume, replan and package-delivery operations for trips."""

    graph_builder: TravelGraphBuilder | None
    _owns_graph_builder: bool
    _owned_idempotency_store: SqliteIdempotencyStore | None
    _owns_approval_store: bool
    _lock: Any
    mcp_adapter: MCPToolAdapter | None

    def create_trip(
        self,
        request: CreateTripRequest,
        *,
        emit: EventEmitter | None = None,
    ) -> TripView:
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
            self.ensure_mcp_discovery()
            result = invoke_graph(
                self.graph,
                create_initial_state(travel_request),
                make_thread_config(thread_id),
                emit,
            )
            return self._build_view(trip_id, thread_id, result=result)

    def get_trip(self, trip_id: str) -> TripView:
        """Load current checkpoint state and pending interrupts for a trip."""

        thread_id = self._thread_id(trip_id)
        with self._lock:
            self._require_state(trip_id, thread_id)
            return self._build_view(trip_id, thread_id, result=None)

    def resume_trip(
        self,
        trip_id: str,
        request: ResumeRequest,
        *,
        emit: EventEmitter | None = None,
    ) -> TripView:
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
            if not (
                current.type == "approval"
                and request.decision is ApprovalDecision.APPROVE
            ):
                self.ensure_mcp_discovery()
            try:
                result = invoke_graph(
                    self.graph,
                    Command(resume=resume_value),
                    make_thread_config(thread_id),
                    emit,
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

    def replan_trip(
        self,
        trip_id: str,
        request: ReplanRequest,
        *,
        emit: EventEmitter | None = None,
    ) -> TripView:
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
                self.ensure_mcp_discovery()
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
                result = invoke_graph(
                    self.graph,
                    None,
                    make_thread_config(thread_id),
                    emit,
                )
                return self._build_view(trip_id, thread_id, result=result)
            raise ReplanNotAllowedError("当前图不支持从终态重新规划")

    def list_trips(self) -> list[TripSummary]:
        """List persisted trips registered in the approval store, newest first."""

        with self._lock:
            trip_ids = [trip_id for trip_id, _thread_id in self.approval_store.list_trip_threads()]
        return summarize_trips(
            trip_ids,
            get_trip=self.get_trip,
            get_package=self.get_package,
        )

    def resolve_package_file(self, trip_id: str, filename: str) -> Path:
        """Resolve one approved package file, rejecting path traversal attempts."""

        return resolve_package_file_path(self.get_package(trip_id), filename)

    def resolve_trip_ids(self, request: CreateTripRequest) -> tuple[str, str, str]:
        """Resolve deterministic trip/request/thread ids for a create request."""

        return self._resolve_ids(request)

    def current_interrupts(self, trip_id: str) -> list[InterruptView]:
        """Return currently pending interrupts for a trip, or raise when missing."""

        thread_id = self._thread_id(trip_id)
        with self._lock:
            snapshot = self._require_state(trip_id, thread_id)
            return self._pending_interrupts(snapshot)

    def continue_trip(self, trip_id: str, *, emit: EventEmitter | None = None) -> TripView:
        """Continue a trip from its latest checkpoint without new user input."""

        thread_id = self._thread_id(trip_id)
        with self._lock:
            self._require_state(trip_id, thread_id)
            self.ensure_mcp_discovery()
            result = invoke_graph(self.graph, None, make_thread_config(thread_id), emit)
            return self._build_view(trip_id, thread_id, result=result)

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
            files = sorted(path.name for path in target.iterdir() if path.is_file())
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
            replay = approval_replay_payload(record, decision, request, approval_id)
            if replay is not None:
                return replay, approval_id
            raise InvalidResumeError(f"审批已处理，当前状态为 {record.status.value}: {approval_id}")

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


__all__ = [
    "TripsMixin",
    "_request_id_for_trip",
    "_trip_id_for_request_id",
]
