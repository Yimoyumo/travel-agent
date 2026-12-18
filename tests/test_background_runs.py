"""Tests for persisted background trip runs, SSE events and recovery."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from graph_support import make_fake_tools

from travel_agent.api.app import create_app
from travel_agent.api.schemas import CreateTripRequest
from travel_agent.api.service import TravelService
from travel_agent.config import Settings
from travel_agent.domain.enums import RunKind, RunStatus
from travel_agent.services.run_store import TripRunStore
from travel_agent.tools import ToolRegistry
from travel_agent.tools.write_itinerary import register_write_tool

COMPLETE_INPUT = (
    "2026-12-20 至 2026-12-24 从上海去杭州玩5天，2个人，预算5000，"
    "高铁往返，市内公交，节奏轻松，喜欢美食和博物馆"
)


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=str(tmp_path / "data"),
        output_dir=str(tmp_path / "output"),
        checkpoint_db_path=str(tmp_path / "checkpoints.sqlite"),
        approval_db_path=str(tmp_path / "approvals.sqlite"),
        idempotency_db_path=str(tmp_path / "idempotency.sqlite"),
        run_db_path=str(tmp_path / "runs.sqlite"),
        audit_log_path=str(tmp_path / "audit.jsonl"),
    )


def _make_service(tmp_path: Path, settings: Settings | None = None) -> TravelService:
    resolved = settings if settings is not None else _make_settings(tmp_path)
    tools = make_fake_tools()
    registry = ToolRegistry()
    for tool in tools.values():
        registry.register(tool.spec, tool)
    register_write_tool(
        registry,
        output_root=tmp_path / "output",
        settings=resolved,
        replace=True,
    )
    return TravelService(settings=resolved, registry=registry)


def _wait_latest_run(
    client: TestClient,
    trip_id: str,
    statuses: set[str],
    *,
    timeout: float = 20.0,
) -> dict[str, Any]:
    deadline = time.time() + timeout
    last: dict[str, Any] | None = None
    while time.time() < deadline:
        response = client.get(f"/trips/{trip_id}/runs/latest")
        if response.status_code == 200:
            last = response.json()
            if last["status"] in statuses:
                return last
        time.sleep(0.05)
    raise AssertionError(f"run did not reach {statuses}: {last}")


def _parse_sse(text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for block in text.strip().split("\n\n"):
        data_lines = [
            line[len("data:") :].strip() for line in block.splitlines() if line.startswith("data:")
        ]
        if data_lines:
            events.append(json.loads("\n".join(data_lines)))
    return events


def test_background_create_and_resume_with_sse_events(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    service = _make_service(tmp_path, settings)
    app = create_app(service=service, settings=settings)
    with TestClient(app) as client:
        created = client.post("/trips?background=true", json={"raw_input": COMPLETE_INPUT})
        assert created.status_code == 200, created.text
        trip_id = created.json()["trip_id"]
        assert created.json()["status"] == "planning"

        waiting = _wait_latest_run(client, trip_id, {RunStatus.WAITING_APPROVAL.value})
        assert waiting["kind"] == RunKind.CREATE.value
        assert waiting["current_node"]

        trip = client.get(f"/trips/{trip_id}").json()
        assert trip["status"] == "awaiting_approval"
        assert trip["interrupts"][0]["type"] == "approval"

        events_response = client.get(f"/trips/{trip_id}/events?follow=false")
        assert events_response.status_code == 200
        assert events_response.headers["content-type"].startswith("text/event-stream")
        events = _parse_sse(events_response.text)
        event_types = [event["type"] for event in events]
        assert "run_started" in event_types
        assert "node_started" in event_types
        assert "node_finished" in event_types
        assert "tool_call" in event_types
        assert "approval_required" in event_types
        sequences = [event["seq"] for event in events]
        assert sequences == sorted(sequences)

        resumed_sse = client.get(
            f"/trips/{trip_id}/events?follow=false",
            headers={"Last-Event-ID": str(events[0]["seq"])},
        )
        resumed_events = _parse_sse(resumed_sse.text)
        assert resumed_events
        assert resumed_events[0]["seq"] > events[0]["seq"]

        approved = client.post(
            f"/trips/{trip_id}/resume?background=true",
            json={"decision": "approve"},
        )
        assert approved.status_code == 200, approved.text
        _wait_latest_run(client, trip_id, {RunStatus.SUCCEEDED.value})
        final_trip = client.get(f"/trips/{trip_id}").json()
        assert final_trip["status"] == "completed"
        package = client.get(f"/trips/{trip_id}/package")
        assert package.status_code == 200
        assert package.json()["available"] is True

        resumed_events = _parse_sse(client.get(f"/trips/{trip_id}/events?follow=false").text)
        resumed_types = [event["type"] for event in resumed_events]
        assert "run_resumed" in resumed_types or "run_started" in resumed_types
        assert "run_completed" in resumed_types


def test_persisted_running_run_is_recovered_after_restart(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    first_service = _make_service(tmp_path, settings)
    request = CreateTripRequest(raw_input=COMPLETE_INPUT)
    trip_id, request_id, thread_id = first_service.resolve_trip_ids(request)
    enriched = request.model_copy(
        update={"trip_id": trip_id, "request_id": request_id, "thread_id": thread_id}
    )
    store = TripRunStore(settings.run_db_path)
    run = store.create_run(
        trip_id=trip_id,
        thread_id=thread_id,
        kind=RunKind.CREATE,
        payload={"request": enriched.model_dump(mode="json")},
        recoverable=True,
    )
    claimed = store.claim_run(run.run_id, worker_id="crashed-worker", lease_seconds=60.0)
    assert claimed is not None
    assert claimed.status is RunStatus.RUNNING
    store.close()
    first_service.close()

    second_service = _make_service(tmp_path, settings)
    app = create_app(service=second_service, settings=settings)
    with TestClient(app) as client:
        recovered = _wait_latest_run(client, trip_id, {RunStatus.WAITING_APPROVAL.value})
        assert recovered["attempt"] == 2
        assert recovered["run_id"] == run.run_id
        trip = client.get(f"/trips/{trip_id}")
        assert trip.status_code == 200
        assert trip.json()["status"] == "awaiting_approval"

        events = _parse_sse(client.get(f"/trips/{trip_id}/events?follow=false").text)
        assert any(event["type"] == "run_resumed" for event in events)


def test_run_store_persists_events_after_reopen(tmp_path: Path) -> None:
    path = tmp_path / "runs.sqlite"
    store = TripRunStore(path)
    run = store.create_run(
        trip_id="trip-demo",
        thread_id="trip-demo",
        kind=RunKind.CREATE,
        payload={"request": {"raw_input": "demo"}},
    )
    event = store.append_event(
        run_id=run.run_id,
        trip_id=run.trip_id,
        event_type="run_started",
        payload={"status": "running"},
    )
    store.close()

    reopened = TripRunStore(path)
    try:
        loaded = reopened.get_run(run.run_id)
        assert loaded is not None
        assert loaded.trip_id == "trip-demo"
        events = reopened.list_events("trip-demo", after_seq=0)
        assert [item.seq for item in events] == [event.seq]
        assert events[0].event_type == "run_started"
    finally:
        reopened.close()


def test_run_store_deletes_trip_runs_and_events(tmp_path: Path) -> None:
    store = TripRunStore(tmp_path / "runs.sqlite")
    run = store.create_run(
        trip_id="trip-delete",
        thread_id="trip-delete",
        kind=RunKind.CREATE,
        payload={"request": {}},
    )
    store.append_event(
        run_id=run.run_id,
        trip_id=run.trip_id,
        event_type="run_started",
        payload={"status": "running"},
    )
    other = store.create_run(
        trip_id="trip-keep",
        thread_id="trip-keep",
        kind=RunKind.CREATE,
        payload={"request": {}},
    )

    deleted = store.delete_trip("trip-delete")

    assert deleted == 1
    assert store.get_latest_run("trip-delete") is None
    assert store.list_events("trip-delete") == []
    assert store.get_run(other.run_id) is not None
