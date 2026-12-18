"""Trip view assembly, snapshot parsing and interrupt extraction helpers."""

from __future__ import annotations

import shutil
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

from travel_agent.api.bootstrap import BootstrapMixin
from travel_agent.api.schemas import InterruptView, TripSummary, TripView
from travel_agent.domain.enums import (
    ApprovalDecision,
    ApprovalStatus,
    WorkflowStatus,
)
from travel_agent.domain.models import (
    ApprovalResponse,
    ApprovalState,
    Itinerary,
    NodeTrace,
    RuntimeState,
    TravelRequest,
    ValidationReport,
    new_id,
    utc_now,
)
from travel_agent.graph.builder import make_thread_config
from travel_agent.services.user_messages import (
    sanitize_itinerary_reminders,
    sanitize_validation_report,
)
from travel_agent.tools.write_itinerary import resolve_output_dir

ModelT = TypeVar("ModelT", bound=BaseModel)


def _get_field(obj: Any, name: str) -> Any:
    """Read a field from either a mapping or an attribute-bearing object."""

    if isinstance(obj, Mapping):
        return obj.get(name)
    return getattr(obj, name, None)


def _snapshot_values(snapshot: Any) -> dict[str, Any]:
    """Extract graph state values from a checkpoint snapshot."""

    if snapshot is None:
        return {}
    values = _get_field(snapshot, "values")
    if isinstance(values, Mapping):
        return {str(key): value for key, value in values.items()}
    if isinstance(snapshot, Mapping) and "values" not in snapshot:
        return {str(key): value for key, value in snapshot.items()}
    return {}


def _snapshot_tasks(snapshot: Any) -> list[Any]:
    """Extract pending task records from a checkpoint snapshot."""

    tasks = _get_field(snapshot, "tasks")
    if isinstance(tasks, (list, tuple)):
        return list(tasks)
    return []


def _result_values(result: Any) -> dict[str, Any]:
    """Extract state values from an invoke result, ignoring interrupts."""

    if not isinstance(result, Mapping):
        return {}
    return {str(key): value for key, value in result.items() if key != "__interrupt__"}


def _model_or_none(model_type: type[ModelT], value: Any) -> ModelT | None:
    """Validate a raw state value into a domain model when possible."""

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


def delete_trip_storage(
    *,
    approval_store: Any,
    graph: Any,
    output_root: str,
    trip_id: str,
    thread_id: str,
    values: Mapping[str, Any],
) -> None:
    """Delete a trip's checkpoint, approval records and package directory."""

    approval = _model_or_none(ApprovalState, values.get("approval"))
    approved_dir = (
        approval.request.params.output_dir
        if approval is not None and approval.request is not None
        else None
    )
    checkpointer = getattr(graph, "checkpointer", None)
    delete_thread = getattr(checkpointer, "delete_thread", None)
    if callable(delete_thread):
        delete_thread(thread_id)
    approval_store.delete_trip(trip_id)
    root = Path(output_root).resolve()
    targets = {root / trip_id}
    if approved_dir:
        targets.add(Path(approved_dir))
    for target in targets:
        if not target.exists():
            continue
        try:
            resolved = resolve_output_dir(str(target), output_root)
        except ValueError:
            continue
        if resolved == root or not resolved.is_dir():
            continue
        shutil.rmtree(resolved)


def build_replan_approval(
    values: Mapping[str, Any],
    feedback: str,
) -> ApprovalState | None:
    """Build the rejected approval state that resumes a trip for another repair.

    Blocked trips may have no approval state at all, so a synthetic rejected
    round is created; trips already at the round limit cannot be replanned.
    """

    if _model_or_none(Itinerary, values.get("itinerary")) is None:
        return None
    approval = _model_or_none(ApprovalState, values.get("approval"))
    if approval is None:
        approval = ApprovalState(
            status=ApprovalStatus.REJECTED,
            round=1,
            max_rounds=2,
        )
    if approval.round >= approval.max_rounds:
        return None
    request = approval.request
    response = ApprovalResponse(
        approval_id=request.approval_id if request is not None else new_id("approval"),
        decision=ApprovalDecision.REJECT,
        feedback=feedback,
    )
    return ApprovalState(
        status=ApprovalStatus.REJECTED,
        request=request,
        response=response,
        feedback=feedback,
        round=max(1, approval.round),
        max_rounds=approval.max_rounds,
        granted_scopes=[],
    )


def apply_fresh_repair_budget(
    values: Mapping[str, Any],
    updates: dict[str, Any],
) -> None:
    """Give an explicit user replan a fresh automatic-repair budget.

    Without this reset a trip that already used its repair round would be
    blocked immediately after the next validation failure, making the user's
    retry ineffective.
    """

    runtime = _model_or_none(RuntimeState, values.get("runtime"))
    if runtime is not None:
        updates["runtime"] = runtime.model_copy(update={"repair_count": 0})


def _status_from_interrupts(interrupts: list[InterruptView]) -> WorkflowStatus:
    """Infer a workflow status from the first recognized pending interrupt."""

    for interrupt in interrupts:
        if interrupt.type == "approval":
            return WorkflowStatus.AWAITING_APPROVAL
        if interrupt.type == "clarification":
            return WorkflowStatus.CLARIFYING
    return WorkflowStatus.CLARIFYING


def build_trip_summary(view: TripView, *, package_available: bool) -> TripSummary:
    """Build a lightweight history summary from a full trip view."""

    itinerary = view.itinerary
    request = view.request
    constraints = request.constraints if request is not None else None
    budget = itinerary.budget if itinerary is not None else None
    date_range = constraints.date_range if constraints is not None else None
    budget_range = constraints.budget_range if constraints is not None else None
    raw_input = request.raw_input if request is not None else None
    title = (itinerary.title.strip() if itinerary is not None else "") or raw_input or "未命名行程"
    budget_limit: float | None = None
    if budget is not None and budget.limit is not None:
        budget_limit = budget.limit
    elif budget_range is not None:
        budget_limit = budget_range.max_amount
    updated_at = None
    if view.runtime is not None:
        updated_at = view.runtime.updated_at
    elif request is not None:
        updated_at = request.created_at
    currency = "CNY"
    if budget is not None:
        currency = budget.currency
    elif budget_range is not None:
        currency = budget_range.currency
    return TripSummary(
        trip_id=view.trip_id,
        thread_id=view.thread_id,
        status=view.status,
        progress=view.progress,
        revision=view.revision,
        approval_status=view.approval_status,
        title=title,
        raw_input=raw_input,
        origin=constraints.origin if constraints is not None else None,
        destinations=list(constraints.destinations) if constraints is not None else [],
        start_date=date_range.start_date if date_range is not None else None,
        end_date=date_range.end_date if date_range is not None else None,
        travelers=constraints.travelers if constraints is not None else None,
        trip_days=constraints.trip_days if constraints is not None else None,
        budget_limit=budget_limit,
        known_cost=budget.total if budget is not None else None,
        reference_cost=(
            budget.reference_total if budget is not None and budget.estimated_total > 0 else None
        ),
        currency=currency,
        package_available=package_available,
        updated_at=updated_at,
    )


class ViewsMixin(BootstrapMixin):
    """Build API views from graph results, snapshots and interrupts."""

    graph: Any
    _lock: Any
    approval_store: Any
    _trip_locks: dict[str, Any]
    _trip_locks_guard: Any

    def _thread_id(self, trip_id: str) -> str:
        stored = self.approval_store.get_thread_id(trip_id)
        return stored or trip_id

    def _trip_lock(self, trip_id: str) -> Any:
        with self._trip_locks_guard:
            lock = self._trip_locks.get(trip_id)
            if lock is None:
                lock = threading.RLock()
                self._trip_locks[trip_id] = lock
            return lock

    def mark_trip_failed(self, trip_id: str, error: str) -> None:
        """Persist a failed runtime status after an unexpected background failure."""

        thread_id = self._thread_id(trip_id)
        with self._trip_lock(trip_id):
            try:
                snapshot = self.graph.get_state(make_thread_config(thread_id))
            except Exception:  # pragma: no cover - best effort failure overlay
                return
            values = _snapshot_values(snapshot)
            if not values:
                return
            runtime = _model_or_none(RuntimeState, values.get("runtime")) or RuntimeState()
            detail = error[:500] if error else None
            trace = NodeTrace(
                node=runtime.last_step or "runtime",
                event="failed",
                timestamp=utc_now(),
                detail=detail,
            )
            updated = runtime.model_copy(
                update={
                    "status": WorkflowStatus.FAILED,
                    "next_node": None,
                    "updated_at": utc_now(),
                    "node_trace": [*runtime.node_trace, trace],
                }
            )
            try:
                self.graph.update_state(make_thread_config(thread_id), {"runtime": updated})
            except Exception:  # pragma: no cover - best effort failure overlay
                return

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
        if itinerary is not None:
            itinerary = sanitize_itinerary_reminders(itinerary)
        if validation is not None:
            validation = sanitize_validation_report(validation)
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


__all__ = [
    "ModelT",
    "ViewsMixin",
    "build_trip_summary",
    "_get_field",
    "_model_or_none",
    "_result_values",
    "_snapshot_tasks",
    "_snapshot_values",
    "_status_from_interrupts",
]
