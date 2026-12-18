"""Background trip run coordinator with persistent task state and SSE events."""

from __future__ import annotations

import asyncio
import json
import threading
import uuid
from collections.abc import AsyncIterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Protocol

from travel_agent.api.errors import InvalidResumeError, TripNotFoundError
from travel_agent.api.schemas import (
    CreateTripRequest,
    InterruptView,
    ReplanRequest,
    ResumeRequest,
    TripView,
)
from travel_agent.domain.enums import RunKind, RunStatus, WorkflowStatus
from travel_agent.graph.streaming import EventEmitter
from travel_agent.services.run_events import bind_tool_event_sink, reset_tool_event_sink
from travel_agent.services.run_store import TripRun, TripRunEvent, TripRunStore


class TripRunner(Protocol):
    """Service protocol required by the background run coordinator."""

    def resolve_trip_ids(self, request: CreateTripRequest) -> tuple[str, str, str]:
        """Resolve deterministic trip, request and thread identifiers."""

    def get_trip(self, trip_id: str) -> TripView:
        """Load a trip view from checkpoint state."""

    def current_interrupts(self, trip_id: str) -> list[InterruptView]:
        """Return pending interrupts for a trip."""

    def create_trip(
        self,
        request: CreateTripRequest,
        *,
        emit: EventEmitter | None = None,
    ) -> TripView:
        """Create and run a new trip."""

    def resume_trip(
        self,
        trip_id: str,
        request: ResumeRequest,
        *,
        emit: EventEmitter | None = None,
    ) -> TripView:
        """Resume a paused trip."""

    def replan_trip(
        self,
        trip_id: str,
        request: ReplanRequest,
        *,
        emit: EventEmitter | None = None,
    ) -> TripView:
        """Replan an existing trip."""

    def continue_trip(
        self,
        trip_id: str,
        *,
        emit: EventEmitter | None = None,
    ) -> TripView:
        """Continue a trip from its latest checkpoint."""


class RunCoordinator:
    """Execute trip runs in background threads with persistence and SSE events."""

    def __init__(
        self,
        service: TripRunner,
        store: TripRunStore,
        *,
        max_workers: int = 2,
        worker_id: str | None = None,
        lease_seconds: float = 60.0,
        heartbeat_interval: float = 15.0,
        max_attempts: int = 3,
    ) -> None:
        self.service = service
        self.store = store
        self.worker_id = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
        self.lease_seconds = lease_seconds
        self.heartbeat_interval = heartbeat_interval
        self.max_attempts = max_attempts
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="trip-run",
        )
        self._start_lock = threading.Lock()
        self._started = False
        self._closed = False
        self._sub_lock = threading.Lock()
        self._subscribers: dict[
            str,
            list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]],
        ] = {}

    def ensure_started(self) -> None:
        """Start recovery once, re-enqueueing persisted recoverable runs."""

        with self._start_lock:
            if self._started or self._closed:
                return
            self._started = True
            self.store.reset_running_runs()
            for run in self.store.list_recoverable_runs():
                self._schedule(run.run_id)

    def submit_create(self, request: CreateTripRequest) -> TripRun:
        """Persist and schedule a background create run immediately."""

        self.ensure_started()
        trip_id, request_id, thread_id = self.service.resolve_trip_ids(request)
        enriched = request.model_copy(
            update={
                "trip_id": trip_id,
                "request_id": request_id,
                "thread_id": thread_id,
            }
        )
        payload: dict[str, Any] = {
            "request": enriched.model_dump(mode="json"),
        }
        run = self.store.create_run(
            trip_id=trip_id,
            thread_id=thread_id,
            kind=RunKind.CREATE,
            payload=payload,
        )
        self._schedule(run.run_id)
        return run

    def submit_resume(self, trip_id: str, request: ResumeRequest) -> TripRun:
        """Persist and schedule a background resume run for a pending interrupt."""

        self.ensure_started()
        current = self.service.get_trip(trip_id)
        if not current.interrupts:
            raise InvalidResumeError("行程当前没有等待恢复的中断")
        expected = _expected_interrupt(current.interrupts[0])
        payload: dict[str, Any] = {
            "request": request.model_dump(mode="json", exclude_none=True),
            "expected_interrupt": expected,
        }
        run = self.store.create_run(
            trip_id=trip_id,
            thread_id=current.thread_id,
            kind=RunKind.RESUME,
            payload=payload,
        )
        self._schedule(run.run_id)
        return run

    def submit_replan(self, trip_id: str, request: ReplanRequest) -> TripRun:
        """Persist and schedule a background replan run."""

        self.ensure_started()
        current = self.service.get_trip(trip_id)
        pending = current.interrupts[0] if current.interrupts else None
        payload: dict[str, Any] = {
            "request": request.model_dump(mode="json", exclude_none=True),
            "expected_interrupt": _expected_interrupt(pending) if pending else None,
            "base_revision": current.revision,
        }
        run = self.store.create_run(
            trip_id=trip_id,
            thread_id=current.thread_id,
            kind=RunKind.REPLAN,
            payload=payload,
        )
        self._schedule(run.run_id)
        return run

    def get_run(self, run_id: str) -> TripRun | None:
        """Return one persisted run by id."""

        return self.store.get_run(run_id)

    def list_runs(self, trip_id: str) -> list[TripRun]:
        """Return persisted runs for a trip, newest first."""

        return self.store.list_runs(trip_id)

    def latest_run(self, trip_id: str) -> TripRun | None:
        """Return the latest persisted run for a trip."""

        return self.store.get_latest_run(trip_id)

    async def stream_events(
        self,
        trip_id: str,
        *,
        after_seq: int = 0,
        follow: bool = True,
    ) -> AsyncIterator[str]:
        """Yield persisted and live SSE frames for a trip."""

        self.ensure_started()
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=1000)
        self._subscribe(trip_id, loop, queue)
        last_seq = after_seq
        try:
            for event in self.store.list_events(trip_id, after_seq=after_seq):
                last_seq = max(last_seq, event.seq)
                yield _format_event_message(_event_message(event))
            if not follow:
                return
            while True:
                try:
                    message = await asyncio.wait_for(
                        queue.get(),
                        timeout=self.heartbeat_interval,
                    )
                except TimeoutError:
                    yield ": heartbeat\n\n"
                    continue
                seq = int(message.get("seq", 0))
                if seq <= last_seq:
                    continue
                last_seq = seq
                yield _format_event_message(message)
        finally:
            self._unsubscribe(trip_id, loop, queue)

    def shutdown(self) -> None:
        """Stop accepting new runs and close the persistence store."""

        with self._start_lock:
            if self._closed:
                return
            self._closed = True
        self._executor.shutdown(wait=True, cancel_futures=True)
        self.store.close()

    def _schedule(self, run_id: str) -> None:
        if self._closed:
            return
        self._executor.submit(self._execute_run, run_id)

    def _execute_run(self, run_id: str) -> None:
        run = self.store.get_run(run_id)
        if run is None:
            return
        if run.attempt >= self.max_attempts:
            self._finish_failed(run, "超过最大自动恢复次数", emit_event=True)
            return
        claimed = self.store.claim_run(
            run_id,
            worker_id=self.worker_id,
            lease_seconds=self.lease_seconds,
        )
        if claimed is None:
            return
        run = claimed
        event_type = "run_resumed" if run.attempt > 1 else "run_started"
        self._emit(
            run,
            event_type,
            {
                "run_id": run.run_id,
                "trip_id": run.trip_id,
                "kind": run.kind.value,
                "attempt": run.attempt,
                "status": RunStatus.RUNNING.value,
            },
        )
        heartbeat_stop = threading.Event()
        heartbeat_thread = threading.Thread(
            target=self._heartbeat_loop,
            args=(run.run_id, heartbeat_stop),
            daemon=True,
        )
        heartbeat_thread.start()

        def on_tool_event(payload: dict[str, Any]) -> None:
            self._emit(run, "tool_call", payload)

        token = bind_tool_event_sink(on_tool_event)
        try:
            view = self._execute_claimed_run(run)
            self._complete_run(run, view)
        except Exception as exc:  # noqa: BLE001 - background boundary persists failures
            error = str(exc) or type(exc).__name__
            formatted = f"{type(exc).__name__}: {error}"
            self._mark_trip_failed(run.trip_id, formatted)
            self._finish_failed(run, formatted, emit_event=True)
        finally:
            reset_tool_event_sink(token)
            heartbeat_stop.set()

    def _execute_claimed_run(self, run: TripRun) -> TripView:
        emitter = self._make_node_emitter(run)
        payload = run.payload
        if run.attempt > 1:
            recovered = self._try_recovery(run, emitter)
            if recovered is not None:
                return recovered
        if run.kind is RunKind.CREATE:
            request = CreateTripRequest.model_validate(payload.get("request") or {})
            return self.service.create_trip(request, emit=emitter)
        if run.kind is RunKind.RESUME:
            resume_request = ResumeRequest.model_validate(payload.get("request") or {})
            return self.service.resume_trip(run.trip_id, resume_request, emit=emitter)
        replan_request = ReplanRequest.model_validate(payload.get("request") or {})
        return self.service.replan_trip(run.trip_id, replan_request, emit=emitter)

    def _try_recovery(self, run: TripRun, emitter: EventEmitter) -> TripView | None:
        payload = run.payload
        try:
            pending = self.service.current_interrupts(run.trip_id)
        except TripNotFoundError:
            if run.kind is not RunKind.CREATE:
                raise RuntimeError("找不到可恢复的检查点状态") from None
            return None
        expected_raw = payload.get("expected_interrupt")
        expected = expected_raw if isinstance(expected_raw, Mapping) else None
        if pending:
            if expected is not None and _interrupt_matches(pending[0], expected):
                return None
            return self.service.get_trip(run.trip_id)
        if run.kind is RunKind.REPLAN and expected is None:
            current = self.service.get_trip(run.trip_id)
            if current.revision == payload.get("base_revision"):
                return None
        return self.service.continue_trip(run.trip_id, emit=emitter)

    def _make_node_emitter(self, run: TripRun) -> EventEmitter:
        def emit(event_type: str, payload: dict[str, Any]) -> None:
            node = payload.get("node")
            progress_raw = payload.get("progress")
            progress: float | None = None
            if isinstance(progress_raw, (int, float)):
                progress = max(0.0, min(1.0, float(progress_raw)))
            try:
                if event_type == "node_started" and isinstance(node, str):
                    self.store.update_run(run.run_id, current_node=node)
                elif isinstance(node, str) and progress is not None:
                    self.store.update_run(
                        run.run_id,
                        current_node=node,
                        progress=progress,
                    )
                elif progress is not None:
                    self.store.update_run(run.run_id, progress=progress)
            except Exception:  # pragma: no cover - status persistence is best effort
                pass
            self._emit(run, event_type, payload)

        return emit

    def _heartbeat_loop(self, run_id: str, stop: threading.Event) -> None:
        while not stop.wait(self.heartbeat_interval):
            try:
                self.store.heartbeat(
                    run_id,
                    worker_id=self.worker_id,
                    lease_seconds=self.lease_seconds,
                )
            except Exception:  # pragma: no cover - heartbeat best effort
                return

    def _complete_run(self, run: TripRun, view: TripView) -> None:
        approval = next((item for item in view.interrupts if item.type == "approval"), None)
        clarification = next(
            (item for item in view.interrupts if item.type == "clarification"),
            None,
        )
        last_node = view.runtime.last_step if view.runtime is not None else None
        progress = max(0.0, min(1.0, float(view.progress)))
        error: str | None = None
        if approval is not None:
            status = RunStatus.WAITING_APPROVAL
            event_type = "approval_required"
            event_payload = {
                "trip_id": view.trip_id,
                "status": status.value,
                "trip_status": view.status.value,
                "progress": progress,
                "revision": view.revision,
                "interrupt": approval.model_dump(mode="json"),
            }
        elif clarification is not None:
            status = RunStatus.WAITING_CLARIFICATION
            event_type = "clarification_required"
            event_payload = {
                "trip_id": view.trip_id,
                "status": status.value,
                "trip_status": view.status.value,
                "progress": progress,
                "revision": view.revision,
                "interrupt": clarification.model_dump(mode="json"),
            }
        elif view.status is WorkflowStatus.COMPLETED:
            status = RunStatus.SUCCEEDED
            event_type = "run_completed"
            event_payload = {
                "trip_id": view.trip_id,
                "status": status.value,
                "trip_status": view.status.value,
                "progress": progress,
                "revision": view.revision,
            }
        elif view.status is WorkflowStatus.CANCELLED:
            status = RunStatus.CANCELLED
            event_type = "run_cancelled"
            event_payload = {
                "trip_id": view.trip_id,
                "status": status.value,
                "trip_status": view.status.value,
                "progress": progress,
                "revision": view.revision,
            }
        elif view.status in {WorkflowStatus.FAILED, WorkflowStatus.BLOCKED}:
            status = RunStatus.FAILED
            event_type = "run_failed"
            error = _failure_detail(view)
            event_payload = {
                "trip_id": view.trip_id,
                "status": status.value,
                "trip_status": view.status.value,
                "progress": progress,
                "error": error,
            }
        else:
            status = RunStatus.SUCCEEDED
            event_type = "run_completed"
            event_payload = {
                "trip_id": view.trip_id,
                "status": status.value,
                "trip_status": view.status.value,
                "progress": progress,
                "revision": view.revision,
            }
        self.store.finish_run(
            run.run_id,
            status=status,
            current_node=last_node or run.current_node,
            progress=progress,
            error=error,
        )
        self._emit(run, event_type, event_payload)

    def _mark_trip_failed(self, trip_id: str, error: str) -> None:
        """Best-effort checkpoint status overlay when a background run crashes."""

        marker = getattr(self.service, "mark_trip_failed", None)
        if not callable(marker):
            return
        try:
            marker(trip_id, error)
        except Exception:  # pragma: no cover - status persistence must not mask failure
            return

    def _finish_failed(self, run: TripRun, error: str, *, emit_event: bool) -> None:
        self.store.finish_run(
            run.run_id,
            status=RunStatus.FAILED,
            current_node=run.current_node,
            progress=run.progress,
            error=error,
            recoverable=False,
        )
        if emit_event:
            self._emit(
                run,
                "run_failed",
                {
                    "trip_id": run.trip_id,
                    "run_id": run.run_id,
                    "status": RunStatus.FAILED.value,
                    "error": error,
                },
            )

    def _emit(self, run: TripRun, event_type: str, payload: dict[str, Any]) -> TripRunEvent:
        event = self.store.append_event(
            run_id=run.run_id,
            trip_id=run.trip_id,
            event_type=event_type,
            payload=payload,
        )
        message = _event_message(event)
        with self._sub_lock:
            subscribers = list(self._subscribers.get(run.trip_id, []))
        for loop, queue in subscribers:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, message)
            except RuntimeError:  # pragma: no cover - loop closed during disconnect
                continue
        return event

    def _subscribe(
        self,
        trip_id: str,
        loop: asyncio.AbstractEventLoop,
        queue: asyncio.Queue[dict[str, Any]],
    ) -> None:
        with self._sub_lock:
            self._subscribers.setdefault(trip_id, []).append((loop, queue))

    def _unsubscribe(
        self,
        trip_id: str,
        loop: asyncio.AbstractEventLoop,
        queue: asyncio.Queue[dict[str, Any]],
    ) -> None:
        with self._sub_lock:
            entries = self._subscribers.get(trip_id)
            if not entries:
                return
            remaining = [
                (entry_loop, entry_queue)
                for entry_loop, entry_queue in entries
                if not (entry_loop is loop and entry_queue is queue)
            ]
            if remaining:
                self._subscribers[trip_id] = remaining
            else:
                self._subscribers.pop(trip_id, None)


def _expected_interrupt(interrupt: InterruptView) -> dict[str, Any]:
    return {
        "type": interrupt.type,
        "approval_id": interrupt.approval_id,
        "request_id": interrupt.request_id,
    }


def _interrupt_matches(interrupt: InterruptView, expected: Mapping[str, Any]) -> bool:
    if expected.get("type") and expected.get("type") != interrupt.type:
        return False
    expected_approval = expected.get("approval_id")
    if expected_approval and expected_approval != interrupt.approval_id:
        return False
    expected_request = expected.get("request_id")
    if expected_request and expected_request != interrupt.request_id:
        return False
    return True


def _failure_detail(view: TripView) -> str:
    if view.runtime is not None and view.runtime.node_trace:
        detail = view.runtime.node_trace[-1].detail
        if detail:
            return detail
    return f"行程状态: {view.status.value}"


def _event_message(event: TripRunEvent) -> dict[str, Any]:
    return {
        "id": event.id,
        "seq": event.seq,
        "run_id": event.run_id,
        "trip_id": event.trip_id,
        "type": event.event_type,
        "event": event.event_type,
        "payload": event.payload,
        "created_at": event.created_at.isoformat(),
    }


def _format_event_message(message: dict[str, Any]) -> str:
    payload = json.dumps(message, ensure_ascii=False, sort_keys=True, default=str)
    return f"id: {message['seq']}\ndata: {payload}\n\n"


__all__ = ["RunCoordinator", "TripRunner"]
