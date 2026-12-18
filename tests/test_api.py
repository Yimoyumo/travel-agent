"""FastAPI endpoint tests using injected fake read tools and local SQLite state."""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from graph_support import make_fake_tools
from mcp_test_helpers import FakeMCPClient, FakeMCPTool, _object_schema

from travel_agent.api.app import create_app
from travel_agent.api.schemas import ResumeRequest
from travel_agent.api.service import TravelService
from travel_agent.config import Settings
from travel_agent.domain.enums import ApprovalDecision, ApprovalStatus
from travel_agent.graph import make_thread_config
from travel_agent.services.idempotency import compute_params_hash
from travel_agent.tools import ToolContext, ToolRegistry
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
        audit_log_path=str(tmp_path / "audit.jsonl"),
    )


def _make_client(tmp_path: Path) -> tuple[TestClient, TravelService]:
    settings = _make_settings(tmp_path)
    tools = make_fake_tools()
    registry = ToolRegistry()
    for tool in tools.values():
        registry.register(tool.spec, tool)
    # Replace the fake write tool with the real save-itinerary tool so package
    # delivery and content-hash checks are exercised locally without network.
    register_write_tool(registry, output_root=tmp_path / "output", settings=settings, replace=True)
    service = TravelService(settings=settings, registry=registry)
    app = create_app(service=service)
    return TestClient(app), service


def test_trip_reads_do_not_block_while_another_trip_lock_is_held(tmp_path: Path) -> None:
    client, service = _make_client(tmp_path)
    created = client.post("/trips", json={"raw_input": "我想去杭州玩"})
    assert created.status_code == 200, created.text
    trip_id = created.json()["trip_id"]
    lock = service._trip_lock(trip_id)
    started = threading.Event()
    release = threading.Event()

    def holder() -> None:
        with lock:
            started.set()
            release.wait(5)

    thread = threading.Thread(target=holder, daemon=True)
    thread.start()
    assert started.wait(1)
    try:
        begin = time.monotonic()
        detail = client.get(f"/trips/{trip_id}")
        listing = client.get("/trips")
        elapsed = time.monotonic() - begin
        assert detail.status_code == 200
        assert listing.status_code == 200
        assert elapsed < 2.0
    finally:
        release.set()
        thread.join(2)


def test_request_context_middleware_adds_headers_and_echoes_request_id(
    tmp_path: Path,
) -> None:
    client, _ = _make_client(tmp_path)

    echoed = client.get("/health", headers={"X-Request-ID": "req-test-123"})
    generated = client.get("/health")

    assert echoed.status_code == 200
    assert echoed.headers["x-request-id"] == "req-test-123"
    assert float(echoed.headers["x-process-time-ms"]) >= 0
    assert generated.headers["x-request-id"]


def test_trip_view_hides_internal_tool_and_model_diagnostics(tmp_path: Path) -> None:
    client, service = _make_client(tmp_path)
    created = client.post("/trips", json={"raw_input": COMPLETE_INPUT})
    assert created.status_code == 200, created.text
    body = created.json()
    trip_id = body["trip_id"]
    snapshot = service.graph.get_state(make_thread_config(body["thread_id"]))
    itinerary = snapshot.values["itinerary"]
    technical = "search_poi 调用失败 [mcp_execution_error]: unhandled errors in a TaskGroup"
    updated = itinerary.model_copy(
        update={
            "risks": [*itinerary.risks, "正常风险提示", technical],
            "pending_confirmations": [
                *itinerary.pending_confirmations,
                "正常待确认提示",
                "MCP 工具 amap/maps_direction_driving 不支持参数 "
                "origin_city, destination_city，已忽略",
            ],
        }
    )
    service.graph.update_state(
        make_thread_config(body["thread_id"]),
        {"itinerary": updated},
    )

    fetched = client.get(f"/trips/{trip_id}")

    assert fetched.status_code == 200
    payload = fetched.json()["itinerary"]
    assert "正常风险提示" in payload["risks"]
    assert "正常待确认提示" in payload["pending_confirmations"]
    assert all("MCP 工具" not in item for item in payload["pending_confirmations"])
    assert all("TaskGroup" not in item for item in payload["risks"])


def test_mark_trip_failed_updates_runtime_status(tmp_path: Path) -> None:
    client, service = _make_client(tmp_path)
    created = client.post("/trips", json={"raw_input": COMPLETE_INPUT})
    assert created.status_code == 200, created.text
    trip_id = created.json()["trip_id"]

    service.mark_trip_failed(trip_id, "RuntimeError: boom")
    updated = client.get(f"/trips/{trip_id}")

    assert updated.status_code == 200
    assert updated.json()["status"] == "failed"
    assert updated.json()["runtime"]["node_trace"][-1]["event"] == "failed"


def test_create_trip_returns_approval_interrupt_and_persists_pending(
    tmp_path: Path,
) -> None:
    client, service = _make_client(tmp_path)
    response = client.post("/trips", json={"raw_input": COMPLETE_INPUT})
    assert response.status_code == 200, response.text
    body = response.json()
    trip_id = body["trip_id"]
    assert body["status"] == "awaiting_approval"
    assert body["approval_status"] == "pending"
    assert body["revision"] == 1
    assert body["interrupts"][0]["type"] == "approval"
    interrupt = body["interrupts"][0]
    assert interrupt["action"] == "save-itinerary"
    params = interrupt["params"]
    assert params["trip_id"] == trip_id
    assert params["revision"] == 1
    assert params["content_hash"].startswith("sha256:")
    assert body["itinerary"]["trip_id"] == trip_id
    assert body["runtime"]["metrics"]["tool_calls"] > 0

    record = service.approval_store.get(interrupt["approval_id"])
    assert record is not None
    assert record.status is ApprovalStatus.PENDING
    assert record.trip_id == trip_id
    assert record.thread_id == body["thread_id"]
    assert record.tool_name == "save-itinerary"
    assert record.params_hash == compute_params_hash(params)

    fetched = client.get(f"/trips/{trip_id}")
    assert fetched.status_code == 200
    assert fetched.json()["interrupts"][0]["approval_id"] == interrupt["approval_id"]
    assert fetched.json()["status"] == "awaiting_approval"


def test_clarification_interrupt_and_resume(tmp_path: Path) -> None:
    client, service = _make_client(tmp_path)
    created = client.post("/trips", json={"raw_input": "我想去杭州玩"})
    assert created.status_code == 200, created.text
    body = created.json()
    trip_id = body["trip_id"]
    assert body["status"] == "clarifying"
    clar = body["interrupts"][0]
    assert clar["type"] == "clarification"
    assert {q["field"] for q in clar["questions"]} == {
        "origin",
        "date_range",
        "trip_days",
        "travelers",
    }

    resumed = client.post(
        f"/trips/{trip_id}/resume",
        json={
            "answers": {
                "origin": "上海",
                "date_range": "2026-12-20",
                "trip_days": "5",
                "travelers": "2",
            }
        },
    )
    assert resumed.status_code == 200, resumed.text
    resumed_body = resumed.json()
    assert resumed_body["status"] == "awaiting_approval"
    assert resumed_body["interrupts"][0]["type"] == "approval"
    assert resumed_body["request"]["constraints"]["origin"] == "上海"
    assert resumed_body["request"]["constraints"]["travelers"] == 2
    assert resumed_body["request"]["constraints"]["trip_days"] == 5
    assert resumed_body["request"]["constraints"]["date_range"]["start_date"] == "2026-12-20"
    assert resumed_body["request"]["constraints"]["date_range"]["end_date"] == "2026-12-24"
    assert resumed_body["request"]["constraints"]["budget_range"]["max_amount"] == 5000
    assert resumed_body["request"]["default_assumptions"]
    assert service.approval_store.list_for_trip(trip_id)


def test_approve_then_query_delivery_package(tmp_path: Path) -> None:
    client, service = _make_client(tmp_path)
    created = client.post("/trips", json={"raw_input": COMPLETE_INPUT}).json()
    trip_id = created["trip_id"]
    approval_id = created["interrupts"][0]["approval_id"]

    # Package is unavailable before approval.
    early = client.get(f"/trips/{trip_id}/package")
    assert early.status_code == 404

    approved = client.post(
        f"/trips/{trip_id}/resume",
        json={"decision": "approve", "approval_id": approval_id},
    )
    assert approved.status_code == 200, approved.text
    body = approved.json()
    assert body["status"] == "completed"
    assert body["approval_status"] == "approved"
    assert body["interrupts"] == []
    record = service.approval_store.get(approval_id)
    assert record is not None
    assert record.status is ApprovalStatus.APPROVED
    assert record.response is not None
    assert record.response["decision"] == "approve"
    assert "itinerary:write" in record.response["granted_scopes"]

    events = [event for event in service.gateway.audit.events if event.tool == "save-itinerary"]
    assert any(event.event == "approval" for event in events)
    assert any(event.event == "execute" for event in events)

    package_response = client.get(f"/trips/{trip_id}/package")
    assert package_response.status_code == 200, package_response.text
    package = package_response.json()
    assert package["available"] is True
    assert package["trip_id"] == trip_id
    assert package["revision"] == 1
    assert package["output_dir"].endswith(trip_id)
    for filename in (
        "itinerary.md",
        "itinerary.html",
        "itinerary.ics",
        "trip.json",
        "evidence.json",
        "budget.md",
        "booking-checklist.md",
        "manifest.json",
    ):
        assert filename in package["files"]
        assert Path(package["output_dir"], filename).is_file()
    assert package["manifest"]["trip_id"] == trip_id
    assert package["manifest"]["revision"] == 1
    assert package["manifest"]["content_hash"] == created["interrupts"][0]["params"]["content_hash"]
    assert {entry["path"] for entry in package["file_entries"]} == {
        "itinerary.md",
        "itinerary.html",
        "itinerary.ics",
        "trip.json",
        "evidence.json",
        "budget.md",
        "booking-checklist.md",
    }
    assert Path(package["output_dir"], "itinerary.md").is_file()


def test_reject_flight_feedback_triggers_revision_and_second_approval(
    tmp_path: Path,
) -> None:
    client, service = _make_client(tmp_path)
    created = client.post("/trips", json={"raw_input": COMPLETE_INPUT}).json()
    trip_id = created["trip_id"]
    first_approval_id = created["interrupts"][0]["approval_id"]

    rejected = client.post(
        f"/trips/{trip_id}/resume",
        json={
            "decision": "reject",
            "feedback": "把酒店换成更便宜的选项",
        },
    )
    assert rejected.status_code == 200, rejected.text
    body = rejected.json()
    assert body["status"] == "awaiting_approval"
    assert body["revision"] == 2
    assert body["itinerary"]["revision"] == 2
    assert body["interrupts"][0]["type"] == "approval"
    assert body["interrupts"][0]["round"] == 2
    assert body["interrupts"][0]["approval_id"] != first_approval_id
    assert body["interrupts"][0]["params"]["revision"] == 2
    assert "把酒店换成更便宜的选项" in (
        (body["itinerary"].get("change_reason") or "")
        + " ".join(body["itinerary"].get("risks") or [])
    )

    first_record = service.approval_store.get(first_approval_id)
    assert first_record is not None
    assert first_record.status is ApprovalStatus.REJECTED
    second_approval_id = body["interrupts"][0]["approval_id"]
    second_record = service.approval_store.get(second_approval_id)
    assert second_record is not None
    assert second_record.status is ApprovalStatus.PENDING

    # A rejection without feedback is invalid and must not be accepted.
    invalid = client.post(
        f"/trips/{trip_id}/resume",
        json={"decision": "reject"},
    )
    assert invalid.status_code == 422

    approved = client.post(
        f"/trips/{trip_id}/resume",
        json={"decision": "approve"},
    )
    assert approved.status_code == 200, approved.text
    final = approved.json()
    assert final["status"] == "completed"
    assert final["approval_status"] == "approved"
    package = client.get(f"/trips/{trip_id}/package")
    assert package.status_code == 200
    assert package.json()["revision"] == 2


def test_cancel_ends_trip_without_executing_write_tool(tmp_path: Path) -> None:
    client, service = _make_client(tmp_path)
    created = client.post("/trips", json={"raw_input": COMPLETE_INPUT}).json()
    trip_id = created["trip_id"]
    approval_id = created["interrupts"][0]["approval_id"]

    cancelled = client.post(
        f"/trips/{trip_id}/resume",
        json={"decision": "cancel"},
    )
    assert cancelled.status_code == 200, cancelled.text
    body = cancelled.json()
    assert body["status"] == "cancelled"
    assert body["approval_status"] == "cancelled"
    assert body["interrupts"] == []

    record = service.approval_store.get(approval_id)
    assert record is not None
    assert record.status is ApprovalStatus.CANCELLED
    write_events = [
        event
        for event in service.gateway.audit.events
        if event.tool == "save-itinerary" and event.event == "execute"
    ]
    assert write_events == []
    assert client.get(f"/trips/{trip_id}/package").status_code == 404


def test_unapproved_write_tool_is_blocked_fail_closed(tmp_path: Path) -> None:
    client, service = _make_client(tmp_path)
    created = client.post("/trips", json={"raw_input": COMPLETE_INPUT}).json()
    approval_id = created["interrupts"][0]["approval_id"]
    params = created["interrupts"][0]["params"]

    assert service.verify_approval("approval-unknown", "save-itinerary", params) is False
    assert service.verify_approval(approval_id, "save-itinerary", params) is False

    context = ToolContext(
        trip_id=created["trip_id"],
        node="save_itinerary",
        scopes=["travel:read", "itinerary:write"],
        approval_id=approval_id,
    )
    import asyncio

    blocked_pending = asyncio.run(service.gateway.execute("save-itinerary", params, context))
    assert blocked_pending.success is False
    assert blocked_pending.error is not None
    assert blocked_pending.error.code == "approval_required"

    blocked_unknown = asyncio.run(
        service.gateway.execute(
            "save-itinerary",
            params,
            context.model_copy(update={"approval_id": "approval-unknown"}),
        )
    )
    assert blocked_unknown.success is False
    assert blocked_unknown.error is not None
    assert blocked_unknown.error.code == "approval_required"

    # Even a stored approval cannot authorize different write parameters.
    service.approval_store.update(
        approval_id,
        status=ApprovalStatus.APPROVED,
        response={"decision": "approve", "granted_scopes": ["itinerary:write"]},
    )
    assert service.verify_approval(approval_id, "save-itinerary", params) is True
    changed = dict(params, revision=99)
    assert service.verify_approval(approval_id, "save-itinerary", changed) is False
    blocked_mismatch = asyncio.run(service.gateway.execute("save-itinerary", changed, context))
    assert blocked_mismatch.success is False
    assert blocked_mismatch.error is not None
    assert blocked_mismatch.error.code == "approval_required"


def test_replan_endpoint_from_awaiting_approval_and_completed(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)
    created = client.post("/trips", json={"raw_input": COMPLETE_INPUT}).json()
    trip_id = created["trip_id"]

    replanned = client.post(
        f"/trips/{trip_id}/replan",
        json={"feedback": "希望第二天更轻松"},
    )
    assert replanned.status_code == 200, replanned.text
    replanned_body = replanned.json()
    assert replanned_body["status"] == "awaiting_approval"
    assert replanned_body["revision"] == 2
    assert replanned_body["interrupts"][0]["round"] == 2

    approved = client.post(f"/trips/{trip_id}/resume", json={"decision": "approve"})
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "completed"

    # Replan from a completed round-1 trip still produces a new revision.
    second_trip = client.post("/trips", json={"raw_input": COMPLETE_INPUT}).json()
    second_id = second_trip["trip_id"]
    completed = client.post(
        f"/trips/{second_id}/resume",
        json={"decision": "approve"},
    )
    assert completed.status_code == 200
    assert completed.json()["status"] == "completed"
    replanned_after = client.post(
        f"/trips/{second_id}/replan",
        json={"feedback": "替换一个景点"},
    )
    assert replanned_after.status_code == 200, replanned_after.text
    body = replanned_after.json()
    assert body["status"] == "awaiting_approval"
    assert body["revision"] == 2
    assert body["interrupts"][0]["type"] == "approval"


def test_resume_rolls_back_approval_when_graph_invoke_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, service = _make_client(tmp_path)
    created = client.post("/trips", json={"raw_input": COMPLETE_INPUT}).json()
    trip_id = created["trip_id"]
    approval_id = created["interrupts"][0]["approval_id"]

    def failing_invoke(*args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        raise RuntimeError("simulated graph failure")

    monkeypatch.setattr(service.graph, "invoke", failing_invoke)
    with pytest.raises(RuntimeError, match="simulated graph failure"):
        service.resume_trip(
            trip_id,
            ResumeRequest(decision=ApprovalDecision.APPROVE, approval_id=approval_id),
        )

    record = service.approval_store.get(approval_id)
    assert record is not None
    assert record.status is ApprovalStatus.PENDING
    assert record.response is None
    assert client.get(f"/trips/{trip_id}").json()["status"] == "awaiting_approval"

    # Restoring the graph allows the same pending approval to be approved again.
    original_invoke = type(service.graph).invoke
    monkeypatch.setattr(service.graph, "invoke", original_invoke.__get__(service.graph))
    retried = client.post(
        f"/trips/{trip_id}/resume",
        json={"decision": "approve", "approval_id": approval_id},
    )
    assert retried.status_code == 200, retried.text
    assert retried.json()["status"] == "completed"
    final_record = service.approval_store.get(approval_id)
    assert final_record is not None
    assert final_record.status is ApprovalStatus.APPROVED
    assert final_record.response is not None


def test_lifespan_calls_service_close_on_shutdown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, service = _make_client(tmp_path)
    calls: list[bool] = []
    original_close = service.close

    def tracking_close() -> None:
        calls.append(True)
        original_close()

    monkeypatch.setattr(service, "close", tracking_close)
    app = create_app(service=service)
    with TestClient(app) as scoped_client:
        assert scoped_client.get("/health").status_code == 200
    assert calls == [True]


def test_service_close_closes_owned_idempotency_store(tmp_path: Path) -> None:
    _, service = _make_client(tmp_path)
    store = service._owned_idempotency_store
    assert store is not None
    service.close()
    assert service._owned_idempotency_store is None
    with pytest.raises(sqlite3.ProgrammingError):
        store.get("missing")


def test_unknown_trip_returns_404(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)
    assert client.get("/trips/trip-missing").status_code == 404
    assert client.get("/trips/trip-missing/package").status_code == 404
    assert client.post("/trips/trip-missing/resume", json={"decision": "cancel"}).status_code == 404


def test_default_app_without_external_keys_starts_and_reports_unavailable(
    tmp_path: Path,
) -> None:
    settings = _make_settings(tmp_path).model_copy(
        update={
            "amap_api_key": "",
            "tavily_api_key": "",
            "train_mcp_url": "",
            "fliggy_mcp_command": "definitely-not-a-real-command",
            "trip_mcp_command": "definitely-not-a-real-command",
        }
    )
    app = create_app(settings=settings)
    client = TestClient(app)
    assert client.get("/health").json() == {"status": "ok"}
    status = client.get("/tools/status")
    assert status.status_code == 200
    availability: dict[str, Any] = status.json()["availability"]
    assert availability["route"]["available"] is False
    assert availability["route"]["status"] == "unavailable"
    assert "AMAP_API_KEY" in availability["route"]["reason"]
    assert availability["web"]["available"] is False
    assert "TAVILY_API_KEY" in availability["web"]["reason"]
    assert availability["train"]["available"] is False

    # Incomplete requests pause for clarification without touching MCP.
    created = client.post("/trips", json={"raw_input": "我想去杭州玩"})
    assert created.status_code == 200, created.text
    assert created.json()["interrupts"][0]["type"] == "clarification"


def test_tools_status_uses_discovered_bindings_not_only_server_config(
    tmp_path: Path,
) -> None:
    hotel_tool = FakeMCPTool(
        "search_hotel",
        _object_schema(
            {
                "dest_name": {"type": "string"},
                "check_in_date": {"type": "string"},
                "check_out_date": {"type": "string"},
            },
            ["dest_name"],
        ),
        description="Fliggy hotel search",
    )
    mcp_client = FakeMCPClient({"fliggy": [hotel_tool]})
    settings = _make_settings(tmp_path)
    service = TravelService(settings=settings, mcp_client=mcp_client)
    app = create_app(service=service, settings=settings)
    client = TestClient(app)

    response = client.get("/tools/status")

    assert response.status_code == 200, response.text
    body = response.json()
    availability: dict[str, Any] = body["availability"]
    assert availability["hotel"]["available"] is True
    assert availability["hotel"]["servers"] == ["fliggy"]
    assert availability["ticket"]["available"] is False
    assert availability["ticket"]["status"] == "unavailable"
    assert "未发现可用于 ticket" in availability["ticket"]["reason"]
    assert "search_hotel" in body["registered"]
    assert "search-hotels" in body["registered"]
    service.close()


def test_list_trips_and_package_file_delivery(tmp_path: Path) -> None:
    client, service = _make_client(tmp_path)
    created = client.post("/trips", json={"raw_input": COMPLETE_INPUT}).json()
    trip_id = created["trip_id"]

    listed = client.get("/trips")
    assert listed.status_code == 200, listed.text
    items = listed.json()
    assert len(items) == 1
    summary = items[0]
    assert summary["trip_id"] == trip_id
    assert summary["status"] == "awaiting_approval"
    assert summary["package_available"] is False
    assert summary["title"]
    assert summary["destinations"]

    approved = client.post(
        f"/trips/{trip_id}/resume",
        json={"decision": "approve"},
    )
    assert approved.status_code == 200, approved.text

    completed_items = client.get("/trips").json()
    assert completed_items[0]["status"] == "completed"
    assert completed_items[0]["package_available"] is True

    html = client.get(f"/trips/{trip_id}/package/files/itinerary.html")
    assert html.status_code == 200, html.text
    assert "text/html" in html.headers["content-type"]
    assert "attachment" not in html.headers.get("content-disposition", "")

    manifest = client.get(
        f"/trips/{trip_id}/package/files/manifest.json",
        params={"download": 1},
    )
    assert manifest.status_code == 200
    assert "attachment" in manifest.headers.get("content-disposition", "")
    assert manifest.json()["trip_id"] == trip_id

    missing = client.get(f"/trips/{trip_id}/package/files/missing.txt")
    assert missing.status_code == 404


def test_replan_resets_repair_budget_after_blocked_state(tmp_path: Path) -> None:
    client, service = _make_client(tmp_path)
    created = client.post("/trips", json={"raw_input": COMPLETE_INPUT}).json()
    trip_id = created["trip_id"]
    thread_id = created["thread_id"]
    config = make_thread_config(thread_id)
    snapshot = service.graph.get_state(config)
    runtime = snapshot.values["runtime"].model_copy(update={"repair_count": 1})
    service.graph.update_state(config, {"runtime": runtime})

    replanned = client.post(
        f"/trips/{trip_id}/replan",
        json={"feedback": "继续修复"},
    )

    assert replanned.status_code == 200, replanned.text
    body = replanned.json()
    assert body["status"] == "awaiting_approval"
    assert body["runtime"]["repair_count"] == 1


def test_delete_trip_removes_state_approvals_and_package(tmp_path: Path) -> None:
    client, service = _make_client(tmp_path)
    created = client.post("/trips", json={"raw_input": COMPLETE_INPUT}).json()
    trip_id = created["trip_id"]
    approved = client.post(f"/trips/{trip_id}/resume", json={"decision": "approve"})
    assert approved.status_code == 200, approved.text
    package = client.get(f"/trips/{trip_id}/package").json()
    package_dir = Path(package["output_dir"])
    assert package_dir.is_dir()
    assert service.approval_store.list_for_trip(trip_id)
    assert service.approval_store.get_thread_id(trip_id) == created["thread_id"]

    deleted = client.delete(f"/trips/{trip_id}")

    assert deleted.status_code == 204, deleted.text
    assert client.get(f"/trips/{trip_id}").status_code == 404
    assert all(trip["trip_id"] != trip_id for trip in client.get("/trips").json())
    assert not package_dir.exists()
    assert service.approval_store.list_for_trip(trip_id) == []
    assert service.approval_store.get_thread_id(trip_id) is None


def test_delete_unknown_trip_returns_404(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)

    response = client.delete("/trips/trip-does-not-exist")

    assert response.status_code == 404
