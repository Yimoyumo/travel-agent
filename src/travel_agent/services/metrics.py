"""Metrics collection for LLM calls and tool gateway invocations."""

from __future__ import annotations

import threading
from contextvars import ContextVar, Token
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import Field

from travel_agent.domain.enums import ErrorLayer
from travel_agent.domain.models import DomainModel, Metrics, new_id, utc_now


class CallType(StrEnum):
    """Kind of externally metered call."""

    LLM = "llm"
    TOOL = "tool"


class CallRecord(DomainModel):
    """One LLM or tool call measurement."""

    call_id: str = Field(default_factory=lambda: new_id("call"))
    call_type: CallType
    name: str = Field(min_length=1)
    timestamp: datetime = Field(default_factory=utc_now)
    trace_id: str | None = None
    node: str | None = None
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    latency_ms: int = Field(default=0, ge=0)
    estimated_cost: float = Field(default=0.0, ge=0.0)
    cache_hit: bool = False
    idempotent_replay: bool = False
    retries: int = Field(default=0, ge=0)
    success: bool = True
    error_layer: ErrorLayer | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class MetricsRecorder:
    """In-memory metrics recorder producing per-task summary metrics."""

    def __init__(self) -> None:
        self._records: list[CallRecord] = []
        self._lock = threading.Lock()

    def record(self, record: CallRecord) -> CallRecord:
        """Append one call record and return it."""
        self._append_record(record)
        scope = _active_metrics_scope.get()
        if scope is not None and scope is not self:
            scope._append_record(record)
        return record

    def _append_record(self, record: CallRecord) -> None:
        with self._lock:
            self._records.append(record)

    def drain_summary(self) -> Metrics:
        """Aggregate records collected since the last drain and clear them."""
        with self._lock:
            records = self._records
            self._records = []
        return _summary_from_records(records)

    def record_tool_call(
        self,
        *,
        name: str,
        call_id: str | None = None,
        success: bool = True,
        latency_ms: int = 0,
        cache_hit: bool = False,
        idempotent_replay: bool = False,
        retries: int = 0,
        error_layer: ErrorLayer | None = None,
        trace_id: str | None = None,
        node: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> CallRecord:
        """Record a tool invocation with latency, retry and cache metadata."""
        return self.record(
            CallRecord(
                call_id=call_id or new_id("call"),
                call_type=CallType.TOOL,
                name=name,
                trace_id=trace_id,
                node=node,
                latency_ms=latency_ms,
                cache_hit=cache_hit,
                idempotent_replay=idempotent_replay,
                retries=retries,
                success=success,
                error_layer=error_layer,
                metadata=metadata or {},
            )
        )

    def record_llm_call(
        self,
        *,
        name: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        latency_ms: int = 0,
        estimated_cost: float = 0.0,
        call_id: str | None = None,
        success: bool = True,
        error_layer: ErrorLayer | None = None,
        trace_id: str | None = None,
        node: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> CallRecord:
        """Record an LLM invocation with token usage, latency and estimated cost."""
        return self.record(
            CallRecord(
                call_id=call_id or new_id("call"),
                call_type=CallType.LLM,
                name=name,
                trace_id=trace_id,
                node=node,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                latency_ms=latency_ms,
                estimated_cost=estimated_cost,
                success=success,
                error_layer=error_layer,
                metadata=metadata or {},
            )
        )

    @property
    def records(self) -> list[CallRecord]:
        """Return a snapshot copy of all recorded calls."""
        with self._lock:
            return list(self._records)

    def summary(self) -> Metrics:
        """Aggregate calls into the domain Metrics model shared with graph state."""

        return _summary_from_records(self.records)

    def error_layer_counts(self) -> dict[ErrorLayer, int]:
        """Count recorded failures grouped by error layer."""
        counts: dict[ErrorLayer, int] = {}
        for record in self.records:
            if record.error_layer is not None:
                counts[record.error_layer] = counts.get(record.error_layer, 0) + 1
        return counts

    def reset(self) -> None:
        """Clear all recorded call metrics."""
        with self._lock:
            self._records.clear()


_active_metrics_scope: ContextVar[MetricsRecorder | None] = ContextVar(
    "travel_agent_metrics_scope",
    default=None,
)


def _summary_from_records(records: list[CallRecord]) -> Metrics:
    """Aggregate raw call records into the shared Metrics model."""
    tool_records = [record for record in records if record.call_type is CallType.TOOL]
    cache_hits = sum(1 for record in tool_records if record.cache_hit)
    cache_misses = len(tool_records) - cache_hits
    input_tokens = sum(record.input_tokens for record in records)
    output_tokens = sum(record.output_tokens for record in records)
    return Metrics(
        llm_calls=sum(1 for record in records if record.call_type is CallType.LLM),
        tool_calls=len(tool_records),
        total_tokens=input_tokens + output_tokens,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        elapsed_ms=sum(record.latency_ms for record in records),
        cache_hits=cache_hits,
        cache_misses=cache_misses,
        cache_hit_rate=(cache_hits / len(tool_records)) if tool_records else 0.0,
        estimated_cost=sum(record.estimated_cost for record in records),
    )


def merge_metrics(base: Metrics, delta: Metrics) -> Metrics:
    """Add a freshly drained delta onto cumulative runtime metrics."""
    tool_calls = base.tool_calls + delta.tool_calls
    cache_hits = base.cache_hits + delta.cache_hits
    return Metrics(
        llm_calls=base.llm_calls + delta.llm_calls,
        tool_calls=tool_calls,
        total_tokens=base.total_tokens + delta.total_tokens,
        input_tokens=base.input_tokens + delta.input_tokens,
        output_tokens=base.output_tokens + delta.output_tokens,
        elapsed_ms=base.elapsed_ms + delta.elapsed_ms,
        cache_hits=cache_hits,
        cache_misses=base.cache_misses + delta.cache_misses,
        cache_hit_rate=(cache_hits / tool_calls) if tool_calls else 0.0,
        estimated_cost=base.estimated_cost + delta.estimated_cost,
    )


def bind_metrics_scope(recorder: MetricsRecorder) -> Token[MetricsRecorder | None]:
    """Bind a collector that mirrors every call recorded in this context."""
    return _active_metrics_scope.set(recorder)


def reset_metrics_scope(token: Token[MetricsRecorder | None]) -> None:
    """Restore the previous active metrics collector."""
    _active_metrics_scope.reset(token)


def drain_active_metrics() -> Metrics:
    """Return and clear metrics captured by the active collector, if any."""
    scope = _active_metrics_scope.get()
    if scope is None:
        return Metrics()
    return scope.drain_summary()


__all__ = [
    "CallRecord",
    "CallType",
    "MetricsRecorder",
    "bind_metrics_scope",
    "drain_active_metrics",
    "merge_metrics",
    "reset_metrics_scope",
]
