"""Thread-safe per-key circuit breaker state machine for MCP servers and tools."""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from travel_agent.domain.enums import CircuitState


@dataclass(frozen=True, slots=True)
class CircuitBreakerConfig:
    """Tunable thresholds for the circuit breaker manager."""

    failure_threshold: int = 3
    recovery_timeout_seconds: float = 30.0
    half_open_max_calls: int = 1

    def __post_init__(self) -> None:
        if isinstance(self.failure_threshold, bool) or self.failure_threshold < 1:
            raise ValueError("failure_threshold must be an integer >= 1")
        if isinstance(self.half_open_max_calls, bool) or self.half_open_max_calls < 1:
            raise ValueError("half_open_max_calls must be an integer >= 1")
        timeout = self.recovery_timeout_seconds
        if isinstance(timeout, bool) or not math.isfinite(timeout) or timeout < 0:
            raise ValueError("recovery_timeout_seconds must be finite and >= 0")


@dataclass(slots=True)
class _CircuitEntry:
    """Mutable state tracked for a single breaker key."""

    state: CircuitState = CircuitState.CLOSED
    failure_count: int = 0
    opened_at: float | None = None
    half_open_in_flight: int = 0


class CircuitBreaker:
    """Manage independent circuit breakers keyed by server or server/tool.

    Callers must ask :meth:`allow` before starting an operation and report the
    outcome with :meth:`record_success` or :meth:`record_failure` only when the
    call was allowed. Rejected calls do not need to be recorded.
    """

    def __init__(
        self,
        config: CircuitBreakerConfig | None = None,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._config = config if config is not None else CircuitBreakerConfig()
        self._clock = clock if clock is not None else time.monotonic
        self._lock = threading.Lock()
        self._entries: dict[str, _CircuitEntry] = {}

    @property
    def config(self) -> CircuitBreakerConfig:
        """Return the immutable breaker configuration."""
        return self._config

    def allow(self, key: str) -> bool:
        """Admit a call for ``key`` and consume a half-open trial slot if needed."""
        with self._lock:
            entry = self._entries.setdefault(key, _CircuitEntry())
            now = self._clock()
            if entry.state is CircuitState.OPEN:
                if not self._cooldown_elapsed(entry, now=now):
                    return False
                entry.state = CircuitState.HALF_OPEN
                entry.half_open_in_flight = 0
            if entry.state is CircuitState.HALF_OPEN:
                if entry.half_open_in_flight >= self._config.half_open_max_calls:
                    return False
                entry.half_open_in_flight += 1
            return True

    def record(self, key: str, success: bool) -> None:
        """Record the outcome of an admitted call for ``key``."""
        with self._lock:
            entry = self._entries.setdefault(key, _CircuitEntry())
            now = self._clock()
            if success:
                self._record_success_locked(entry)
            else:
                self._record_failure_locked(entry, now=now)

    def record_success(self, key: str) -> None:
        """Record a successful call for ``key``."""
        self.record(key, True)

    def record_failure(self, key: str) -> None:
        """Record a failed call for ``key``."""
        self.record(key, False)

    def status(self, key: str) -> dict[str, Any]:
        """Return a JSON-serializable diagnostic snapshot for one key."""
        with self._lock:
            now = self._clock()
            return self._snapshot_locked(key, self._entries.get(key), now=now)

    def snapshot(self) -> dict[str, dict[str, Any]]:
        """Return a copy of the diagnostic snapshots for all tracked keys."""
        with self._lock:
            now = self._clock()
            return {
                key: self._snapshot_locked(key, entry, now=now)
                for key, entry in self._entries.items()
            }

    def reset(self, key: str | None = None) -> None:
        """Reset one key, or all keys when ``key`` is omitted."""
        with self._lock:
            if key is None:
                self._entries.clear()
            else:
                self._entries.pop(key, None)

    def _cooldown_elapsed(self, entry: _CircuitEntry, *, now: float) -> bool:
        if entry.opened_at is None:
            return True
        return now - entry.opened_at >= self._config.recovery_timeout_seconds

    def _record_success_locked(self, entry: _CircuitEntry) -> None:
        if entry.state is CircuitState.CLOSED:
            entry.failure_count = 0
        elif entry.state is CircuitState.HALF_OPEN:
            self._close(entry)
        # Late successes from calls admitted before opening are ignored.

    def _record_failure_locked(self, entry: _CircuitEntry, *, now: float) -> None:
        if entry.state is CircuitState.CLOSED:
            entry.failure_count += 1
            if entry.failure_count >= self._config.failure_threshold:
                self._open(entry, now=now)
        elif entry.state is CircuitState.HALF_OPEN:
            self._open(entry, now=now)
        # Late failures from calls admitted before opening are ignored.

    def _open(self, entry: _CircuitEntry, *, now: float) -> None:
        entry.state = CircuitState.OPEN
        entry.opened_at = now
        entry.half_open_in_flight = 0
        entry.failure_count = max(entry.failure_count, self._config.failure_threshold)

    def _close(self, entry: _CircuitEntry) -> None:
        entry.state = CircuitState.CLOSED
        entry.failure_count = 0
        entry.opened_at = None
        entry.half_open_in_flight = 0

    def _snapshot_locked(
        self,
        key: str,
        entry: _CircuitEntry | None,
        *,
        now: float,
    ) -> dict[str, Any]:
        if entry is None:
            return {
                "key": key,
                "state": CircuitState.CLOSED,
                "failure_count": 0,
                "opened_at": None,
                "remaining_cooldown_seconds": None,
                "half_open_in_flight": 0,
            }
        remaining: float | None = None
        if entry.state is CircuitState.OPEN and entry.opened_at is not None:
            elapsed = now - entry.opened_at
            remaining = max(0.0, self._config.recovery_timeout_seconds - elapsed)
        return {
            "key": key,
            "state": entry.state,
            "failure_count": entry.failure_count,
            "opened_at": entry.opened_at,
            "remaining_cooldown_seconds": remaining,
            "half_open_in_flight": entry.half_open_in_flight,
        }
