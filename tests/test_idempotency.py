"""Tests for canonical idempotency keys and duplicate write-tool calls."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from travel_agent.services.idempotency import (
    IdempotencyRecord,
    InMemoryIdempotencyStore,
    SqliteIdempotencyStore,
    canonical_json_params,
    compute_idempotency_key,
    compute_params_hash,
)
from travel_agent.tools import (
    SideEffectLevel,
    ToolContext,
    ToolGateway,
    ToolRegistry,
    make_fake_tool,
)


def test_canonical_json_and_idempotency_key_are_deterministic() -> None:
    first = {
        "trip_id": "trip-2026-001",
        "revision": 1,
        "nested": {"b": 2, "a": 1},
        "formats": ["md", "json"],
    }
    reordered = {
        "formats": ["md", "json"],
        "nested": {"a": 1, "b": 2},
        "revision": 1,
        "trip_id": "trip-2026-001",
    }

    assert canonical_json_params(first) == canonical_json_params(reordered)
    expected = hashlib.sha256(
        ("save-itinerary" + canonical_json_params(first)).encode("utf-8")
    ).hexdigest()
    key = compute_idempotency_key("save-itinerary", first)
    assert key == expected
    assert len(key) == 64
    assert compute_idempotency_key("save-itinerary", reordered) == key
    assert compute_idempotency_key("save-itinerary", {**first, "revision": 2}) != key
    assert compute_idempotency_key("other-tool", first) != key

    params_digest = hashlib.sha256(canonical_json_params(first).encode()).hexdigest()
    assert compute_params_hash(first) == f"sha256:{params_digest}"


def test_in_memory_idempotency_store_ttl_and_isolation() -> None:
    now = [0.0]
    store = InMemoryIdempotencyStore(ttl_seconds=10.0, clock=lambda: now[0])
    record = IdempotencyRecord(
        key="key-1",
        tool_name="save-itinerary",
        params_hash="sha256:abc",
        result_data={"files": ["itinerary.md"]},
    )
    store.put(record)

    loaded = store.get("key-1")
    assert loaded is not None
    assert loaded.result_data == {"files": ["itinerary.md"]}
    assert loaded is not record
    loaded.result_data["files"].append("trip.json")
    again = store.get("key-1")
    assert again is not None
    assert again.result_data == {"files": ["itinerary.md"]}

    now[0] = 10.0
    assert store.get("key-1") is None
    assert len(store) == 0


async def test_write_tool_duplicate_call_replays_first_result() -> None:
    calls = 0

    def handler(params: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        del context
        nonlocal calls
        calls += 1
        return {"call": calls, "trip_id": params["trip_id"]}

    registry = ToolRegistry()
    tool = make_fake_tool(
        name="save-itinerary",
        side_effect=SideEffectLevel.WRITE,
        properties={
            "trip_id": {"type": "string"},
            "revision": {"type": "integer", "minimum": 1},
        },
        required=["trip_id", "revision"],
        responses=[handler],
        max_retries=0,
    )
    registry.register(tool.spec, tool)
    gateway = ToolGateway(
        registry,
        approval_verifier=lambda approval_id, tool_name, params: approval_id == "approval-1",
    )
    context = ToolContext(
        trip_id="trip-1",
        thread_id="thread-1",
        node="save_itinerary",
        scopes=["travel:read", "itinerary:write"],
        approval_id="approval-1",
    )
    params = {"trip_id": "trip-1", "revision": 1}

    first = await gateway.execute("save-itinerary", params, context)
    second = await gateway.execute(
        "save-itinerary",
        {"revision": 1, "trip_id": "trip-1"},
        context,
    )

    assert first.success is True
    assert first.idempotent_replay is False
    assert first.data == {"call": 1, "trip_id": "trip-1"}
    assert second.success is True
    assert second.idempotent_replay is True
    assert second.data == first.data
    assert second.cache_hit is False
    assert calls == 1
    assert tool.call_count == 1

    third = await gateway.execute(
        "save-itinerary",
        {"trip_id": "trip-1", "revision": 2},
        context,
    )
    assert third.success is True
    assert third.idempotent_replay is False
    assert third.data == {"call": 2, "trip_id": "trip-1"}
    assert calls == 2
    assert tool.call_count == 2

    events = gateway.audit.events
    replay_events = [event for event in events if event.event == "idempotent_replay"]
    assert len(replay_events) == 1
    assert replay_events[0].result_status == "success"
    assert replay_events[0].approval_id == "approval-1"
    summary = gateway.metrics.summary()
    assert summary.tool_calls == 3
    assert sum(1 for record in gateway.metrics.records if record.idempotent_replay) == 1


async def test_failed_write_is_not_replayed() -> None:
    registry = ToolRegistry()
    tool = make_fake_tool(
        name="save-itinerary",
        side_effect=SideEffectLevel.WRITE,
        properties={"trip_id": {"type": "string"}},
        required=["trip_id"],
        responses=[RuntimeError("write failed"), {"saved": True}],
        max_retries=0,
    )
    registry.register(tool.spec, tool)
    gateway = ToolGateway(
        registry,
        max_retries=0,
        approval_verifier=lambda approval_id, tool_name, params: approval_id == "approval-1",
    )
    context = ToolContext(
        scopes=["itinerary:write"],
        approval_id="approval-1",
        trip_id="trip-1",
    )

    first = await gateway.execute("save-itinerary", {"trip_id": "trip-1"}, context)
    second = await gateway.execute("save-itinerary", {"trip_id": "trip-1"}, context)

    assert first.success is False
    assert first.error is not None
    assert first.error.code == "execution_error"
    assert second.success is True
    assert second.idempotent_replay is False
    assert second.data == {"saved": True}
    assert tool.call_count == 2


def test_sqlite_idempotency_store_persists_and_supports_crud(tmp_path: Path) -> None:
    db_path = tmp_path / "state" / "idempotency.sqlite"
    record = IdempotencyRecord(
        key="key-1",
        tool_name="save-itinerary",
        params_hash="sha256:abc",
        result_data={"files": ["itinerary.md", "trip.json"], "revision": 2},
        result_status="success",
        latency_ms=17,
    )
    store = SqliteIdempotencyStore(db_path)
    store.put(record)

    loaded = store.get("key-1")
    assert loaded is not None
    assert loaded.result_data == {"files": ["itinerary.md", "trip.json"], "revision": 2}
    assert loaded.result_status == "success"
    assert loaded.latency_ms == 17
    assert len(store) == 1
    store.close()

    reopened = SqliteIdempotencyStore(db_path)
    persisted = reopened.get("key-1")
    assert persisted is not None
    assert persisted.result_data == record.result_data
    assert persisted.created_at == record.created_at
    assert reopened.delete("key-1") is True
    assert reopened.get("key-1") is None
    assert reopened.delete("missing") is False

    reopened.put(record)
    assert reopened.get("key-1") is not None
    reopened.clear()
    assert reopened.get("key-1") is None
    assert len(reopened) == 0
    reopened.close()


async def test_sqlite_idempotency_replays_after_gateway_restart(tmp_path: Path) -> None:
    calls = 0

    def handler(params: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        del context
        nonlocal calls
        calls += 1
        return {"call": calls, "trip_id": params["trip_id"]}

    registry = ToolRegistry()
    tool = make_fake_tool(
        name="save-itinerary",
        side_effect=SideEffectLevel.WRITE,
        properties={"trip_id": {"type": "string"}, "revision": {"type": "integer"}},
        required=["trip_id", "revision"],
        responses=[handler],
        max_retries=0,
    )
    registry.register(tool.spec, tool)
    db_path = tmp_path / "idempotency.sqlite"
    context = ToolContext(
        trip_id="trip-1",
        thread_id="thread-1",
        node="save_itinerary",
        scopes=["itinerary:write"],
        approval_id="approval-1",
    )
    def verifier(approval_id: str, tool_name: str, params: dict[str, Any]) -> bool:
        del tool_name, params
        return approval_id == "approval-1"

    params = {"trip_id": "trip-1", "revision": 1}

    first_store = SqliteIdempotencyStore(db_path)
    first_gateway = ToolGateway(
        registry,
        idempotency_store=first_store,
        approval_verifier=verifier,
    )
    first = await first_gateway.execute("save-itinerary", params, context)
    first_store.close()

    second_store = SqliteIdempotencyStore(db_path)
    second_gateway = ToolGateway(
        registry,
        idempotency_store=second_store,
        approval_verifier=verifier,
    )
    second = await second_gateway.execute("save-itinerary", params, context)
    second_store.close()

    assert first.success is True
    assert first.idempotent_replay is False
    assert second.success is True
    assert second.idempotent_replay is True
    assert second.data == first.data == {"call": 1, "trip_id": "trip-1"}
    assert calls == 1
    assert tool.call_count == 1
    assert any(
        event.event == "idempotent_replay" for event in second_gateway.audit.events
    )
