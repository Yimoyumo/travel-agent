"""Tests for the thread-safe MCP observability recorder."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta

import pytest

from travel_agent.tools.mcp.observability import MCPObservability


class _StepClock:
    """Deterministic UTC clock that advances by one second per call."""

    def __init__(self, start: datetime) -> None:
        self._current = start
        self._lock = threading.Lock()

    def __call__(self) -> datetime:
        """Return the current timestamp and advance by one second."""
        with self._lock:
            value = self._current
            self._current += timedelta(seconds=1)
            return value


def test_discovery_status_tracks_counts_latency_and_errors() -> None:
    start = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    clock = _StepClock(start)
    obs = MCPObservability(now=clock)

    first = obs.record_discovery("amap", success=True, latency_ms=12.5, tool_count=4)
    assert first["server_name"] == "amap"
    assert first["discovery_count"] == 1
    assert first["discovery_failures"] == 0
    assert first["tool_count"] == 4
    assert first["last_checked_at"] == start.isoformat()
    assert first["last_discovery_success_at"] == start.isoformat()
    assert first["last_error"] is None
    assert first["discovery_latency_ms"] == 12.5
    assert first["discovery_latency_total_ms"] == 12.5
    assert first["discovery_latency_avg_ms"] == 12.5

    second = obs.record_discovery(
        "amap",
        success=False,
        latency_ms=7.5,
        tool_count=0,
        error="  timeout  ",
    )
    assert second["discovery_count"] == 2
    assert second["discovery_failures"] == 1
    assert second["tool_count"] == 0
    assert second["last_checked_at"] == (start + timedelta(seconds=1)).isoformat()
    assert second["last_discovery_success_at"] == start.isoformat()
    assert second["last_error"] == "timeout"
    assert second["discovery_latency_ms"] == 7.5
    assert second["discovery_latency_total_ms"] == 20.0
    assert second["discovery_latency_avg_ms"] == 10.0

    third = obs.record_discovery("amap", success=True, latency_ms=10.0, tool_count=3)
    assert third["discovery_count"] == 3
    assert third["discovery_failures"] == 1
    assert third["tool_count"] == 3
    assert third["last_error"] == "timeout"
    assert third["last_discovery_success_at"] == (start + timedelta(seconds=2)).isoformat()
    assert third["discovery_latency_total_ms"] == 30.0
    assert third["discovery_latency_avg_ms"] == 10.0

    stored = obs.server_status("amap")
    assert stored == third
    assert json.loads(json.dumps(stored, sort_keys=True)) == stored


def test_call_status_tracks_server_and_tool_breakdown() -> None:
    start = datetime(2026, 2, 3, 4, 5, 6, tzinfo=UTC)
    clock = _StepClock(start)
    obs = MCPObservability(now=clock)

    obs.record_call("amap", "search-pois", success=True, latency_ms=20.0)
    obs.record_call(
        "amap",
        "search-pois",
        success=False,
        latency_ms=10.0,
        error="rate limited",
    )
    latest = obs.record_call("amap", "route", success=True, latency_ms=30.0)

    assert latest["call_count"] == 3
    assert latest["call_failures"] == 1
    assert latest["last_call_at"] == (start + timedelta(seconds=2)).isoformat()
    assert latest["last_call_success_at"] == (start + timedelta(seconds=2)).isoformat()
    assert latest["last_call_error"] == "rate limited"
    assert latest["call_latency_ms"] == 30.0
    assert latest["call_latency_total_ms"] == 60.0
    assert latest["call_latency_avg_ms"] == 20.0

    tools = latest["tools"]
    assert list(tools) == ["route", "search-pois"]

    pois = tools["search-pois"]
    assert pois["tool_name"] == "search-pois"
    assert pois["call_count"] == 2
    assert pois["call_failures"] == 1
    assert pois["last_error"] == "rate limited"
    assert pois["last_call_at"] == (start + timedelta(seconds=1)).isoformat()
    assert pois["last_call_success_at"] == start.isoformat()
    assert pois["call_latency_ms"] == 10.0
    assert pois["call_latency_total_ms"] == 30.0
    assert pois["call_latency_avg_ms"] == 15.0

    route = tools["route"]
    assert route["call_count"] == 1
    assert route["call_failures"] == 0
    assert route["last_error"] is None
    assert route["call_latency_avg_ms"] == 30.0

    after_success = obs.record_call("amap", "search-pois", success=True, latency_ms=5.0)
    assert after_success["last_call_error"] == "rate limited"
    assert after_success["tools"]["search-pois"]["last_error"] == "rate limited"
    assert after_success["call_latency_avg_ms"] == 65.0 / 4
    assert json.loads(json.dumps(after_success, sort_keys=True)) == after_success


def test_servers_are_isolated_and_unknown_servers_are_auto_created() -> None:
    obs = MCPObservability()

    obs.record_call("trip", "search-hotels", success=True, latency_ms=8.0)
    obs.record_call("amap", "search-pois", success=False, latency_ms=4.0, error="down")

    snapshot = obs.snapshot()
    assert list(snapshot) == ["amap", "trip"]
    assert snapshot["trip"]["call_count"] == 1
    assert snapshot["trip"]["call_failures"] == 0
    assert snapshot["amap"]["call_failures"] == 1
    assert list(snapshot["trip"]["tools"]) == ["search-hotels"]

    unknown = obs.server_status("  train  ")
    assert unknown["server_name"] == "train"
    assert unknown["discovery_count"] == 0
    assert unknown["call_count"] == 0
    assert unknown["tools"] == {}
    assert unknown["last_checked_at"] is None
    assert unknown["discovery_latency_avg_ms"] is None
    assert unknown["call_latency_avg_ms"] is None
    assert "train" not in obs.snapshot()

    obs.record_call("  trip  ", "  search-hotels  ", success=True, latency_ms=1.0)
    stored = obs.snapshot()["trip"]
    assert stored["call_count"] == 2
    assert stored["tools"]["search-hotels"]["call_count"] == 2


def test_invalid_inputs_and_latency_normalization() -> None:
    obs = MCPObservability()

    status = obs.record_discovery(
        "trip",
        success=True,
        latency_ms=-5.0,
        tool_count=-3,
        error="   ",
    )
    assert status["discovery_latency_ms"] == 0.0
    assert status["tool_count"] == 0
    assert status["last_error"] is None

    for bad_latency in (float("nan"), float("inf"), float("-inf")):
        obs.record_call("trip", "search-hotels", success=True, latency_ms=bad_latency)
    status = obs.server_status("trip")
    assert status["call_count"] == 3
    assert status["call_latency_ms"] == 0.0
    assert status["call_latency_total_ms"] == 0.0
    assert status["call_latency_avg_ms"] == 0.0
    assert status["tools"]["search-hotels"]["call_latency_avg_ms"] == 0.0

    with pytest.raises(ValueError):
        obs.record_discovery("   ", success=True, latency_ms=1.0)
    with pytest.raises(ValueError):
        obs.record_call("trip", "", success=True, latency_ms=1.0)
    with pytest.raises(ValueError):
        obs.server_status("")


def test_snapshot_copies_are_isolated_from_internal_state() -> None:
    obs = MCPObservability()
    obs.record_discovery("amap", success=True, latency_ms=5.0, tool_count=2)
    obs.record_call("amap", "search-pois", success=True, latency_ms=3.0)

    snapshot = obs.snapshot()
    snapshot["amap"]["discovery_count"] = 999
    snapshot["amap"]["tools"]["search-pois"]["call_count"] = 999
    snapshot["evil"] = {"server_name": "evil"}

    single = obs.server_status("amap")
    single["call_count"] = 777
    single["tools"]["search-pois"]["last_error"] = "tampered"
    single["tools"].clear()

    fresh = obs.snapshot()
    assert list(fresh) == ["amap"]
    assert fresh["amap"]["discovery_count"] == 1
    assert fresh["amap"]["call_count"] == 1
    assert fresh["amap"]["tools"]["search-pois"]["call_count"] == 1
    assert fresh["amap"]["tools"]["search-pois"]["last_error"] is None
    assert list(fresh["amap"]["tools"]) == ["search-pois"]


def test_reset_clears_state_and_clock_continues_advancing() -> None:
    start = datetime(2026, 3, 4, 5, 6, 7, tzinfo=UTC)
    clock = _StepClock(start)
    obs = MCPObservability(now=clock)

    obs.record_discovery("amap", success=True, latency_ms=1.0, tool_count=1)
    obs.record_call("amap", "route", success=True, latency_ms=2.0)
    obs.reset()
    assert obs.snapshot() == {}
    assert obs.server_status("amap")["discovery_count"] == 0

    restarted = obs.record_discovery("amap", success=True, latency_ms=4.0, tool_count=2)
    assert restarted["discovery_count"] == 1
    assert restarted["call_count"] == 0
    assert restarted["last_checked_at"] == (start + timedelta(seconds=2)).isoformat()
    assert restarted["tools"] == {}


def test_concurrent_recording_preserves_totals() -> None:
    fixed = datetime(2026, 4, 5, 6, 7, 8, tzinfo=UTC)
    obs = MCPObservability(now=lambda: fixed)
    threads_count = 8
    iterations = 50
    barrier = threading.Barrier(threads_count)
    errors: list[BaseException] = []
    errors_lock = threading.Lock()

    def worker() -> None:
        try:
            barrier.wait(timeout=5)
            for index in range(iterations):
                obs.record_discovery(
                    "amap",
                    success=index % 2 == 0,
                    latency_ms=1.0,
                    tool_count=index,
                )
                obs.record_call(
                    "amap",
                    "search-pois" if index % 2 else "route",
                    success=index % 4 != 0,
                    latency_ms=2.0,
                    error=None if index % 4 != 0 else "boom",
                )
        except Exception as exc:  # pragma: no cover - asserted below
            with errors_lock:
                errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(threads_count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert errors == []
    assert all(not thread.is_alive() for thread in threads)

    total = threads_count * iterations
    status = obs.server_status("amap")
    assert status["discovery_count"] == total
    assert status["discovery_failures"] == total // 2
    assert status["discovery_latency_total_ms"] == float(total)
    assert status["discovery_latency_avg_ms"] == 1.0
    assert status["call_count"] == total
    assert status["call_failures"] == threads_count * 13
    assert status["call_latency_total_ms"] == float(total * 2)
    assert status["call_latency_avg_ms"] == 2.0
    assert status["last_call_error"] == "boom"
    assert status["last_error"] is None

    tools = status["tools"]
    assert sum(item["call_count"] for item in tools.values()) == total
    assert sum(item["call_failures"] for item in tools.values()) == threads_count * 13
    assert tools["search-pois"]["call_count"] == total // 2
    assert tools["search-pois"]["call_failures"] == 0
    assert tools["search-pois"]["last_error"] is None
    assert tools["route"]["call_count"] == total // 2
    assert tools["route"]["call_failures"] == threads_count * 13
    assert tools["route"]["last_error"] == "boom"
    assert tools["route"]["call_latency_total_ms"] == float(total)
    assert json.loads(json.dumps(status, sort_keys=True)) == status
