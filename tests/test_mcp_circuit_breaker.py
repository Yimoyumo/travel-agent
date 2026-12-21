"""Tests for the per-key MCP circuit breaker state machine."""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from travel_agent.domain.enums import CircuitState
from travel_agent.tools.mcp.circuit_breaker import CircuitBreaker, CircuitBreakerConfig


class _FakeClock:
    """Deterministic monotonic clock for circuit breaker tests."""

    def __init__(self, now: float = 100.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _breaker(
    *,
    failure_threshold: int = 3,
    recovery_timeout_seconds: float = 30.0,
    half_open_max_calls: int = 1,
    clock: _FakeClock | None = None,
) -> tuple[CircuitBreaker, _FakeClock]:
    fake_clock = clock if clock is not None else _FakeClock()
    config = CircuitBreakerConfig(
        failure_threshold=failure_threshold,
        recovery_timeout_seconds=recovery_timeout_seconds,
        half_open_max_calls=half_open_max_calls,
    )
    return CircuitBreaker(config, clock=fake_clock), fake_clock


def test_config_defaults_and_validation() -> None:
    config = CircuitBreakerConfig()
    assert config.failure_threshold == 3
    assert config.recovery_timeout_seconds == 30.0
    assert config.half_open_max_calls == 1
    assert CircuitBreakerConfig(recovery_timeout_seconds=0).recovery_timeout_seconds == 0

    for kwargs in (
        {"failure_threshold": 0},
        {"failure_threshold": -1},
        {"half_open_max_calls": 0},
        {"half_open_max_calls": -2},
        {"recovery_timeout_seconds": -0.1},
        {"recovery_timeout_seconds": float("nan")},
        {"recovery_timeout_seconds": float("inf")},
    ):
        with pytest.raises(ValueError):
            CircuitBreakerConfig(**kwargs)


def test_closed_allows_and_lazily_creates_key() -> None:
    breaker, _ = _breaker()
    assert breaker.snapshot() == {}
    assert breaker.status("missing")["state"] == CircuitState.CLOSED

    assert breaker.allow("amap") is True
    assert set(breaker.snapshot()) == {"amap"}
    status = breaker.status("amap")
    assert status["key"] == "amap"
    assert status["state"] is CircuitState.CLOSED
    assert status["failure_count"] == 0
    assert status["opened_at"] is None
    assert status["remaining_cooldown_seconds"] is None
    assert status["half_open_in_flight"] == 0


def test_failures_open_at_threshold_and_open_rejects() -> None:
    breaker, clock = _breaker(failure_threshold=3)
    breaker.allow("srv")
    breaker.record_failure("srv")
    breaker.record_failure("srv")
    assert breaker.status("srv")["state"] is CircuitState.CLOSED
    assert breaker.status("srv")["failure_count"] == 2

    breaker.record_failure("srv")
    status = breaker.status("srv")
    assert status["state"] is CircuitState.OPEN
    assert status["failure_count"] == 3
    assert status["opened_at"] == clock.now
    assert status["remaining_cooldown_seconds"] == 30.0
    assert breaker.allow("srv") is False

    clock.advance(29.5)
    assert breaker.allow("srv") is False
    assert breaker.status("srv")["remaining_cooldown_seconds"] == pytest.approx(0.5)


def test_success_resets_consecutive_failure_count() -> None:
    breaker, _ = _breaker(failure_threshold=3)
    breaker.record_failure("srv")
    breaker.record_failure("srv")
    breaker.record_success("srv")
    assert breaker.status("srv")["failure_count"] == 0

    breaker.record_failure("srv")
    breaker.record_failure("srv")
    assert breaker.status("srv")["state"] is CircuitState.CLOSED
    assert breaker.status("srv")["failure_count"] == 2
    breaker.record_failure("srv")
    assert breaker.status("srv")["state"] is CircuitState.OPEN


def test_after_timeout_enters_half_open_and_limits_trials() -> None:
    breaker, clock = _breaker(
        failure_threshold=1,
        recovery_timeout_seconds=10.0,
        half_open_max_calls=2,
    )
    breaker.record_failure("srv")
    assert breaker.status("srv")["state"] is CircuitState.OPEN

    clock.advance(10.0)
    assert breaker.allow("srv") is True
    assert breaker.allow("srv") is True
    assert breaker.allow("srv") is False
    status = breaker.status("srv")
    assert status["state"] is CircuitState.HALF_OPEN
    assert status["half_open_in_flight"] == 2
    assert status["remaining_cooldown_seconds"] is None


def test_trial_success_closes_and_resets_counters() -> None:
    breaker, clock = _breaker(failure_threshold=2, recovery_timeout_seconds=5.0)
    breaker.record_failure("srv")
    breaker.record_failure("srv")
    assert breaker.status("srv")["state"] is CircuitState.OPEN

    clock.advance(5.0)
    assert breaker.allow("srv") is True
    breaker.record_success("srv")
    status = breaker.status("srv")
    assert status["state"] is CircuitState.CLOSED
    assert status["failure_count"] == 0
    assert status["opened_at"] is None
    assert status["remaining_cooldown_seconds"] is None
    assert status["half_open_in_flight"] == 0
    assert breaker.allow("srv") is True


def test_trial_failure_reopens_with_fresh_timestamp() -> None:
    breaker, clock = _breaker(failure_threshold=2, recovery_timeout_seconds=10.0)
    breaker.record_failure("srv")
    breaker.record_failure("srv")
    opened_first = clock.now

    clock.advance(10.0)
    assert breaker.allow("srv") is True
    clock.advance(2.0)
    breaker.record_failure("srv")
    status = breaker.status("srv")
    assert status["state"] is CircuitState.OPEN
    assert status["opened_at"] == opened_first + 12.0
    assert status["opened_at"] > opened_first
    assert status["remaining_cooldown_seconds"] == 10.0
    assert status["half_open_in_flight"] == 0
    assert breaker.allow("srv") is False

    clock.advance(10.0)
    assert breaker.allow("srv") is True
    assert breaker.status("srv")["state"] is CircuitState.HALF_OPEN


def test_per_key_isolation_and_reset() -> None:
    breaker, clock = _breaker(failure_threshold=1, recovery_timeout_seconds=5.0)
    breaker.record_failure("amap/search-pois")
    assert breaker.status("amap/search-pois")["state"] is CircuitState.OPEN
    assert breaker.allow("amap/search-pois") is False
    assert breaker.allow("amap/weather") is True
    assert breaker.status("amap/weather")["state"] is CircuitState.CLOSED

    breaker.record_failure("amap/weather")
    assert breaker.status("amap/weather")["state"] is CircuitState.OPEN
    breaker.reset("amap/weather")
    assert "amap/weather" not in breaker.snapshot()
    assert breaker.status("amap/weather")["state"] is CircuitState.CLOSED
    assert breaker.allow("amap/weather") is True
    assert "amap/search-pois" in breaker.snapshot()

    breaker.reset()
    assert breaker.snapshot() == {}
    clock.advance(1.0)
    assert breaker.allow("amap/search-pois") is True


def test_late_outcomes_while_open_are_ignored() -> None:
    breaker, clock = _breaker(failure_threshold=1, recovery_timeout_seconds=10.0)
    breaker.record_failure("srv")
    opened_at = breaker.status("srv")["opened_at"]
    clock.advance(1.0)
    breaker.record_success("srv")
    breaker.record_failure("srv")
    status = breaker.status("srv")
    assert status["state"] is CircuitState.OPEN
    assert status["opened_at"] == opened_at
    assert status["failure_count"] == 1


def test_half_open_multiple_trials_resolve_appropriately() -> None:
    breaker, clock = _breaker(
        failure_threshold=2,
        recovery_timeout_seconds=5.0,
        half_open_max_calls=2,
    )
    breaker.record_failure("srv")
    breaker.record_failure("srv")
    clock.advance(5.0)
    assert breaker.allow("srv") is True
    assert breaker.allow("srv") is True
    breaker.record_success("srv")
    assert breaker.status("srv")["state"] is CircuitState.CLOSED
    assert breaker.status("srv")["half_open_in_flight"] == 0

    # A remaining trial that fails after closure counts against the closed state.
    breaker.record_failure("srv")
    status = breaker.status("srv")
    assert status["state"] is CircuitState.CLOSED
    assert status["failure_count"] == 1


def test_half_open_concurrent_trial_slot_limit() -> None:
    breaker, clock = _breaker(
        failure_threshold=1,
        recovery_timeout_seconds=5.0,
        half_open_max_calls=3,
    )
    breaker.record_failure("srv")
    clock.advance(5.0)
    workers = 12
    barrier = threading.Barrier(workers)

    def _try_allow() -> bool:
        barrier.wait()
        return breaker.allow("srv")

    with ThreadPoolExecutor(max_workers=workers) as executor:
        results = list(executor.map(lambda _: _try_allow(), range(workers)))

    assert results.count(True) == 3
    assert results.count(False) == workers - 3
    status = breaker.status("srv")
    assert status["state"] is CircuitState.HALF_OPEN
    assert status["half_open_in_flight"] == 3


def test_concurrent_recording_is_thread_safe() -> None:
    breaker, _ = _breaker(failure_threshold=5, recovery_timeout_seconds=10.0)
    workers = 20
    barrier = threading.Barrier(workers)

    def _fail() -> None:
        barrier.wait()
        breaker.record_failure("srv")

    with ThreadPoolExecutor(max_workers=workers) as executor:
        list(executor.map(lambda _: _fail(), range(workers)))

    status = breaker.status("srv")
    assert status["state"] is CircuitState.OPEN
    assert status["failure_count"] == 5

    other, _ = _breaker(failure_threshold=1000)
    start = threading.Barrier(workers)

    def _succeed() -> None:
        start.wait()
        other.record("shared", True)

    with ThreadPoolExecutor(max_workers=workers) as executor:
        list(executor.map(lambda _: _succeed(), range(workers)))

    assert other.status("shared")["failure_count"] == 0
    assert other.status("shared")["state"] is CircuitState.CLOSED


def test_snapshot_is_a_copy_and_json_serializable() -> None:
    breaker, clock = _breaker(failure_threshold=1, recovery_timeout_seconds=10.0)
    breaker.record_failure("srv")
    snapshot = breaker.snapshot()
    assert json.loads(json.dumps(snapshot))["srv"]["state"] == "open"
    snapshot["srv"]["state"] = CircuitState.CLOSED
    snapshot["srv"]["failure_count"] = 99
    snapshot["other"] = {}
    current = breaker.status("srv")
    assert current["state"] is CircuitState.OPEN
    assert current["failure_count"] == 1
    assert set(breaker.snapshot()) == {"srv"}

    clock.advance(10.0)
    assert breaker.status("srv")["remaining_cooldown_seconds"] == 0.0
    assert breaker.status("srv")["state"] is CircuitState.OPEN
    assert breaker.allow("srv") is True
    assert breaker.status("srv")["state"] is CircuitState.HALF_OPEN


def test_zero_recovery_timeout_allows_immediate_half_open() -> None:
    breaker, _ = _breaker(
        failure_threshold=1,
        recovery_timeout_seconds=0.0,
        half_open_max_calls=1,
    )
    breaker.record_failure("srv")
    assert breaker.status("srv")["state"] is CircuitState.OPEN
    assert breaker.allow("srv") is True
    assert breaker.status("srv")["state"] is CircuitState.HALF_OPEN
    assert breaker.allow("srv") is False
