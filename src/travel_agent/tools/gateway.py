"""Unified tool gateway: validation, timeout, retry, rate limit, cache, audit and metrics."""

from __future__ import annotations

import asyncio
import copy
import inspect
import json
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from travel_agent.core.hashing import (
    compute_idempotency_key,
    compute_params_hash,
    compute_value_hash,
)
from travel_agent.domain.enums import ErrorLayer
from travel_agent.domain.models import new_id
from travel_agent.services.audit import AuditLogger
from travel_agent.services.cache import TTLCache
from travel_agent.services.idempotency import (
    IdempotencyRecord,
    IdempotencyStore,
    InMemoryIdempotencyStore,
)
from travel_agent.services.metrics import MetricsRecorder
from travel_agent.services.run_events import emit_tool_event
from travel_agent.tools.base import (
    ApprovalVerifier,
    RateLimit,
    SideEffectLevel,
    ToolContext,
    ToolError,
    ToolFailure,
    ToolHandler,
    ToolResult,
    ToolSpec,
)
from travel_agent.tools.registry import RegisteredTool, ToolRegistry

Sleeper = Callable[[float], Awaitable[None]]


class _SlidingWindowRateLimiter:
    """Per-key sliding-window counter with an injectable clock."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._calls: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, limit: RateLimit) -> bool:
        """Record a call for ``key`` when the sliding window allows it."""
        now = float(self._clock())
        cutoff = now - limit.period_seconds
        with self._lock:
            window = self._calls.setdefault(key, deque())
            while window and window[0] <= cutoff:
                window.popleft()
            if len(window) >= limit.max_calls:
                return False
            window.append(now)
            return True

    def reset(self) -> None:
        """Clear all recorded call timestamps."""
        with self._lock:
            self._calls.clear()


def _default_approval_verifier(
    approval_id: str,
    tool_name: str,
    params: dict[str, Any],
) -> bool:
    """Fail closed: without an explicitly injected verifier no approval is valid."""

    del approval_id, tool_name, params
    return False


class ToolGateway:
    """Single entry point for every read and write tool invocation."""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        cache: TTLCache | None = None,
        idempotency_store: IdempotencyStore | None = None,
        audit_logger: AuditLogger | None = None,
        metrics: MetricsRecorder | None = None,
        max_retries: int = 2,
        backoff_base_seconds: float = 0.05,
        backoff_max_seconds: float = 2.0,
        default_rate_limit: RateLimit | None = None,
        tool_rate_limits: Mapping[str, RateLimit] | None = None,
        approval_verifier: ApprovalVerifier | None = None,
        sleep: Sleeper | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_retries < 0:
            raise ValueError("max_retries must be non-negative")
        if backoff_base_seconds < 0 or backoff_max_seconds < 0:
            raise ValueError("backoff delays must be non-negative")
        self.registry = registry
        self.cache = cache if cache is not None else TTLCache()
        self.idempotency_store: IdempotencyStore = (
            idempotency_store if idempotency_store is not None else InMemoryIdempotencyStore()
        )
        self.audit_logger = audit_logger if audit_logger is not None else AuditLogger()
        self.audit = self.audit_logger
        self.metrics = metrics if metrics is not None else MetricsRecorder()
        self.max_retries = max_retries
        self.backoff_base_seconds = backoff_base_seconds
        self.backoff_max_seconds = backoff_max_seconds
        self.default_rate_limit = default_rate_limit
        self._tool_rate_limits = dict(tool_rate_limits or {})
        self._approval_verifier = approval_verifier or _default_approval_verifier
        self._sleep: Sleeper = sleep or asyncio.sleep
        self._rate_limiter = _SlidingWindowRateLimiter(clock=clock)

    async def execute(
        self,
        tool_name: str,
        params: Mapping[str, Any],
        context: ToolContext | None = None,
    ) -> ToolResult:
        """Validate, authorize and execute a tool with all gateway protections."""

        ctx = context if context is not None else ToolContext()
        call_id = new_id("call")
        started = time.perf_counter()
        params_hash = _safe_params_hash(params)
        spec: ToolSpec | None = None
        valid_params: dict[str, Any] | None = None
        data: Any = None
        error: ToolError | None = None
        attempts = 0
        retries = 0
        cache_hit = False
        idempotent_replay = False
        intercepted = False
        final_event: str | None = None
        resolved = False

        try:
            registered = self.registry.get(tool_name)
            spec = registered.spec
            valid_params = self.registry.validate_params(tool_name, params)

            required_scope = spec.effective_required_scope
            if not ctx.has_scope(required_scope):
                intercepted = True
                raise ToolFailure(
                    ToolError(
                        layer=ErrorLayer.ROUTING,
                        code="scope_denied",
                        message=f"缺少调用 {tool_name} 所需的 scope: {required_scope}",
                        details={
                            "required_scope": required_scope,
                            "granted_scopes": list(ctx.scopes),
                        },
                    )
                )

            if spec.effective_requires_approval:
                approval_id = ctx.approval_id
                approved = bool(approval_id and approval_id.strip())
                if approved and approval_id is not None:
                    approved = bool(self._approval_verifier(approval_id, tool_name, valid_params))
                if not approved:
                    intercepted = True
                    raise ToolFailure(
                        ToolError(
                            layer=ErrorLayer.ROUTING,
                            code="approval_required",
                            message=f"写工具 {tool_name} 需要有效的 approval_id 审批",
                            details={"approval_id": approval_id},
                        )
                    )
                assert approval_id is not None
                self.audit.record(
                    event="approval",
                    trip_id=ctx.trip_id,
                    thread_id=ctx.thread_id,
                    node=ctx.node,
                    tool=tool_name,
                    params_hash=params_hash,
                    approval_id=approval_id,
                    result_status="approved",
                    latency_ms=_elapsed_ms(started),
                )

            call_key = compute_idempotency_key(tool_name, valid_params)

            if spec.side_effect is SideEffectLevel.READ and spec.cache_ttl_seconds > 0:
                cached = self.cache.get_entry(call_key)
                if cached is not None:
                    data = cached.value
                    cache_hit = True
                    resolved = True
                    final_event = "cache_hit"

            if not resolved and spec.side_effect is SideEffectLevel.WRITE:
                existing = self.idempotency_store.get(call_key)
                if existing is not None:
                    data = copy.deepcopy(existing.result_data)
                    idempotent_replay = True
                    resolved = True
                    final_event = "idempotent_replay"

            if not resolved:
                limit = (
                    spec.rate_limit
                    or self._tool_rate_limits.get(tool_name)
                    or self.default_rate_limit
                )
                if limit is not None and not self._rate_limiter.allow(tool_name, limit):
                    intercepted = True
                    raise ToolFailure(
                        ToolError(
                            layer=ErrorLayer.ROUTING,
                            code="rate_limited",
                            message=(
                                f"工具 {tool_name} 触发限流: "
                                f"{limit.max_calls}/{limit.period_seconds}s"
                            ),
                            retryable=True,
                            details={
                                "max_calls": limit.max_calls,
                                "period_seconds": limit.period_seconds,
                            },
                        )
                    )

                max_attempts = 1 + (
                    spec.max_retries if spec.max_retries is not None else self.max_retries
                )
                for attempt in range(1, max_attempts + 1):
                    attempts = attempt
                    try:
                        raw = await self._call_with_timeout(
                            registered,
                            copy.deepcopy(valid_params),
                            ctx,
                            spec.timeout_seconds,
                        )
                        _ensure_json_serializable(raw)
                        data = copy.deepcopy(raw)
                        error = None
                        break
                    except TimeoutError:
                        error = ToolError(
                            layer=ErrorLayer.EXECUTION,
                            code="timeout",
                            message=(f"工具 {tool_name} 在 {spec.timeout_seconds}s 内未返回"),
                            retryable=True,
                            details={
                                "timeout_seconds": spec.timeout_seconds,
                                "attempt": attempt,
                            },
                        )
                    except ToolFailure as exc:
                        error = exc.error
                    except Exception as exc:
                        error = ToolError(
                            layer=ErrorLayer.EXECUTION,
                            code="execution_error",
                            message=str(exc) or type(exc).__name__,
                            retryable=True,
                            details={"exception_type": type(exc).__name__},
                        )

                    if error.retryable and attempt < max_attempts:
                        retries += 1
                        delay = min(
                            self.backoff_max_seconds,
                            self.backoff_base_seconds * (2 ** (attempt - 1)),
                        )
                        self.audit.record(
                            event="retry",
                            trip_id=ctx.trip_id,
                            thread_id=ctx.thread_id,
                            node=ctx.node,
                            tool=tool_name,
                            params_hash=params_hash,
                            approval_id=ctx.approval_id,
                            result_status="retrying",
                            latency_ms=_elapsed_ms(started),
                            error_layer=error.layer,
                            attempt=attempt,
                            detail=f"{error.code}: {error.message}; backoff={delay}s",
                        )
                        if delay > 0:
                            await self._sleep(delay)
                        continue
                    break

                if error is None:
                    if spec.side_effect is SideEffectLevel.READ and spec.cache_ttl_seconds > 0:
                        self.cache.set(call_key, data, float(spec.cache_ttl_seconds))
                    if spec.side_effect is SideEffectLevel.WRITE:
                        self.idempotency_store.put(
                            IdempotencyRecord(
                                key=call_key,
                                tool_name=tool_name,
                                params_hash=params_hash,
                                result_data=copy.deepcopy(data),
                                result_status="success",
                                latency_ms=_elapsed_ms(started),
                            )
                        )
                    final_event = "execute"
        except ToolFailure as exc:
            error = exc.error
        except Exception as exc:  # pragma: no cover - defensive gateway boundary
            error = ToolError(
                layer=ErrorLayer.EXECUTION,
                code="gateway_error",
                message=str(exc) or type(exc).__name__,
                retryable=False,
                details={"exception_type": type(exc).__name__},
            )

        truncated = False
        original_count: int | None = None
        returned_count: int | None = None
        if error is None and spec is not None:
            try:
                data, truncated, original_count, returned_count = _truncate_result(data, spec)
                if truncated:
                    self.audit.record(
                        event="truncate",
                        trip_id=ctx.trip_id,
                        thread_id=ctx.thread_id,
                        node=ctx.node,
                        tool=tool_name,
                        params_hash=params_hash,
                        approval_id=ctx.approval_id,
                        result_status="success",
                        latency_ms=_elapsed_ms(started),
                        cache_hit=cache_hit,
                        detail=f"{original_count}->{returned_count}",
                    )
            except Exception as exc:  # pragma: no cover - defensive result boundary
                error = ToolError(
                    layer=ErrorLayer.RESULT,
                    code="result_error",
                    message=f"结果处理失败: {exc}",
                    retryable=False,
                    details={"exception_type": type(exc).__name__},
                )
                data = None

        latency_ms = _elapsed_ms(started)
        success = error is None
        if error is not None:
            if intercepted:
                final_event = "blocked"
                result_status = "blocked"
            else:
                final_event = "failure"
                result_status = "error"
        else:
            final_event = final_event or "execute"
            result_status = "success"

        result = ToolResult(
            tool_name=tool_name,
            call_id=call_id,
            success=success,
            data=data if success else None,
            error=error,
            cache_hit=cache_hit,
            idempotent_replay=idempotent_replay,
            truncated=truncated,
            original_count=original_count,
            returned_count=returned_count,
            attempts=attempts,
            latency_ms=latency_ms,
        )

        self.metrics.record_tool_call(
            name=tool_name,
            call_id=call_id,
            success=success,
            latency_ms=latency_ms,
            cache_hit=cache_hit,
            idempotent_replay=idempotent_replay,
            retries=retries,
            error_layer=error.layer if error is not None else None,
            trace_id=ctx.trace_id,
            node=ctx.node,
            metadata={"params_hash": params_hash},
        )
        self.audit.record(
            event=final_event,
            trip_id=ctx.trip_id,
            thread_id=ctx.thread_id,
            node=ctx.node,
            tool=tool_name,
            params_hash=params_hash,
            approval_id=ctx.approval_id,
            result_status=result_status,
            latency_ms=latency_ms,
            error_layer=error.layer if error is not None else None,
            cache_hit=cache_hit,
            detail=(error.code if error is not None else None),
        )
        emit_tool_event(
            {
                "tool": tool_name,
                "node": ctx.node,
                "success": success,
                "attempts": attempts,
                "latency_ms": latency_ms,
                "cache_hit": cache_hit,
                "idempotent_replay": idempotent_replay,
                "error_layer": error.layer.value if error is not None else None,
                "error_code": error.code if error is not None else None,
            }
        )
        return result

    async def call(
        self,
        tool_name: str,
        params: Mapping[str, Any],
        context: ToolContext | None = None,
    ) -> ToolResult:
        """Alias for :meth:`execute`."""

        return await self.execute(tool_name, params, context)

    async def invoke(
        self,
        tool_name: str,
        params: Mapping[str, Any],
        context: ToolContext | None = None,
    ) -> ToolResult:
        """Alias for :meth:`execute`."""

        return await self.execute(tool_name, params, context)

    async def _call_with_timeout(
        self,
        registered: RegisteredTool,
        params: dict[str, Any],
        context: ToolContext,
        timeout_seconds: float,
    ) -> Any:
        handler: ToolHandler = registered.handler
        if inspect.iscoroutinefunction(handler) or inspect.iscoroutinefunction(
            type(handler).__call__
        ):
            return await asyncio.wait_for(handler(params, context), timeout=timeout_seconds)
        result = await asyncio.wait_for(
            asyncio.to_thread(handler, params, context),
            timeout=timeout_seconds,
        )
        if inspect.isawaitable(result):
            return await asyncio.wait_for(result, timeout=timeout_seconds)
        return result


def _elapsed_ms(started: float) -> int:
    return max(0, int((time.perf_counter() - started) * 1000))


def _safe_params_hash(params: Any) -> str:
    try:
        if isinstance(params, Mapping):
            return compute_params_hash(params)
        return compute_value_hash(params)
    except (TypeError, ValueError):
        return compute_value_hash(str(params))


def _ensure_json_serializable(data: Any) -> None:
    try:
        json.dumps(data, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ToolFailure(
            ToolError(
                layer=ErrorLayer.RESULT,
                code="invalid_result",
                message="工具返回值不是合法 JSON 结果",
                retryable=False,
                details={"reason": str(exc)},
            )
        ) from exc


def _truncate_result(
    data: Any,
    spec: ToolSpec,
) -> tuple[Any, bool, int | None, int | None]:
    copied = copy.deepcopy(data)
    limit = spec.max_results
    if limit is None:
        return copied, False, None, None
    if isinstance(copied, list):
        original = len(copied)
        if original > limit:
            return copied[:limit], True, original, limit
        return copied, False, original, original
    if isinstance(copied, dict) and spec.result_items_key is not None:
        items = copied.get(spec.result_items_key)
        if isinstance(items, list):
            original = len(items)
            if original > limit:
                copied[spec.result_items_key] = items[:limit]
                return copied, True, original, limit
            return copied, False, original, original
    return copied, False, None, None
