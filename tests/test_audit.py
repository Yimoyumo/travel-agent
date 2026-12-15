"""Tests for structured JSONL audit logging."""

from __future__ import annotations

import json
from pathlib import Path

from travel_agent.domain import Capability, ErrorLayer
from travel_agent.services.audit import AuditEvent, AuditLogger
from travel_agent.tools import ToolContext, ToolGateway, ToolRegistry, make_fake_tool


def test_audit_event_schema_defaults_and_roundtrip() -> None:
    event = AuditEvent(
        trip_id="trip-2026-001",
        thread_id="thread-1",
        node="save_itinerary",
        tool="save-itinerary",
        params_hash="sha256:abc",
        event="execute",
        approval_id="approval-1",
        result_status="success",
        latency_ms=12,
    )

    assert event.event_id.startswith("evt-")
    assert event.timestamp.tzinfo is not None
    assert event.error_layer is None

    payload = json.loads(event.model_dump_json())
    assert payload["trip_id"] == "trip-2026-001"
    assert payload["thread_id"] == "thread-1"
    assert payload["node"] == "save_itinerary"
    assert payload["tool"] == "save-itinerary"
    assert payload["params_hash"] == "sha256:abc"
    assert payload["event"] == "execute"
    assert payload["approval_id"] == "approval-1"
    assert payload["result_status"] == "success"
    assert payload["latency_ms"] == 12
    assert payload["error_layer"] is None
    assert AuditEvent.model_validate_json(event.model_dump_json()) == event


def test_audit_logger_writes_one_json_object_per_line(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "audit.jsonl"
    logger = AuditLogger(path)

    first = logger.record(
        event="blocked",
        tool="save-itinerary",
        result_status="blocked",
        error_layer=ErrorLayer.ROUTING,
        detail="scope_denied",
    )
    second = logger.record(
        event="execute",
        tool="search-pois",
        result_status="success",
        latency_ms=5,
    )

    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert all(line.strip() for line in lines)
    payloads = [json.loads(line) for line in lines]
    assert payloads[0]["event"] == "blocked"
    assert payloads[0]["error_layer"] == "routing"
    assert payloads[0]["result_status"] == "blocked"
    assert payloads[1]["event"] == "execute"
    assert payloads[1]["tool"] == "search-pois"
    assert payloads[1]["latency_ms"] == 5
    assert payloads[1]["error_layer"] is None

    assert logger.read_events() == [first, second]
    assert logger.events == [first, second]


async def test_gateway_writes_structured_jsonl_audit(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    registry = ToolRegistry()
    tool = make_fake_tool(
        name="search-pois",
        capability=Capability.POI,
        properties={"city": {"type": "string"}},
        required=["city"],
        default_response=[{"id": "poi-1"}],
    )
    registry.register(tool.spec, tool)
    logger = AuditLogger(path)
    gateway = ToolGateway(registry, audit_logger=logger)

    blocked = await gateway.execute(
        "search-pois",
        {"city": "杭州"},
        ToolContext(trip_id="trip-9", thread_id="thread-9", node="research", scopes=[]),
    )
    success = await gateway.execute(
        "search-pois",
        {"city": "杭州"},
        ToolContext(trip_id="trip-9", thread_id="thread-9", node="research"),
    )

    assert blocked.success is False
    assert success.success is True
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    payloads = [json.loads(line) for line in lines]
    assert [payload["event"] for payload in payloads] == ["blocked", "execute"]
    assert payloads[0]["tool"] == "search-pois"
    assert payloads[0]["trip_id"] == "trip-9"
    assert payloads[0]["thread_id"] == "thread-9"
    assert payloads[0]["result_status"] == "blocked"
    assert payloads[0]["error_layer"] == "routing"
    assert payloads[1]["result_status"] == "success"
    assert payloads[1]["latency_ms"] is not None
    assert payloads[1]["params_hash"].startswith("sha256:")
    assert all(payload["event_id"].startswith("evt-") for payload in payloads)
