"""Tests for non-blocking MCP warmup and /tools/status refresh behavior."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mcp_test_helpers import FakeMCPClient, FakeMCPTool, _build_client, _object_schema

from travel_agent.api.app import create_app
from travel_agent.api.service import TravelService
from travel_agent.config import Settings
from travel_agent.tools.mcp_adapter import MCPDiscoveryResult


def _make_settings(tmp_path: Path, *, warmup: bool = True) -> Settings:
    return Settings(
        data_dir=str(tmp_path / "data"),
        output_dir=str(tmp_path / "output"),
        checkpoint_db_path=str(tmp_path / "checkpoints.sqlite"),
        approval_db_path=str(tmp_path / "approvals.sqlite"),
        idempotency_db_path=str(tmp_path / "idempotency.sqlite"),
        audit_log_path=str(tmp_path / "audit.jsonl"),
        mcp_warmup_enabled=warmup,
    )


def _no_adapter_settings(tmp_path: Path) -> Settings:
    return _make_settings(tmp_path).model_copy(
        update={
            "train_mcp_url": "",
            "amap_api_key": "",
            "tavily_api_key": "",
            "fliggy_mcp_command": "definitely-not-a-real-command",
            "trip_mcp_command": "definitely-not-a-real-command",
        }
    )


def _hotel_tool() -> FakeMCPTool:
    return FakeMCPTool(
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


class _BlockingMCPClient:
    """Fake MCP client whose discovery waits until the test releases it."""

    def __init__(self, tool: FakeMCPTool) -> None:
        self._tool = tool
        self.connections: dict[str, dict[str, Any]] = {"fliggy": {}}
        self.started = threading.Event()
        self.release = threading.Event()

    async def get_tools(self, *, server_name: str | None = None) -> list[Any]:
        del server_name
        self.started.set()
        while not self.release.is_set():
            await asyncio.sleep(0.01)
        return [self._tool]


def test_lifespan_warmup_does_not_block_health_and_completes(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    blocking = _BlockingMCPClient(_hotel_tool())
    service = TravelService(settings=settings, mcp_client=blocking)
    app = create_app(service=service, settings=settings)

    with TestClient(app) as client:
        assert blocking.started.wait(2.0)
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}

        blocking.release.set()
        deadline = time.monotonic() + 3.0
        body: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            response = client.get("/tools/status")
            assert response.status_code == 200
            candidate = response.json()
            if candidate["availability"]["hotel"]["available"]:
                body = candidate
                break
            time.sleep(0.02)
        assert body is not None
        assert body["availability"]["hotel"]["servers"] == ["fliggy"]
        assert "search-hotel" in body["registered"] or "search-hotels" in body["registered"]

    assert service._mcp_warmup_task is None


def test_lifespan_warmup_disabled_skips_discovery(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, warmup=False)
    mcp_client = FakeMCPClient({"fliggy": [_hotel_tool()]})
    service = TravelService(settings=settings, mcp_client=mcp_client)
    app = create_app(service=service, settings=settings)

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200

    assert service._mcp_warmup_task is None
    assert service.mcp_adapter is not None
    assert service.mcp_adapter.discovery is None
    assert mcp_client.calls == []


async def test_start_mcp_warmup_returns_none_when_disabled_or_no_adapter(
    tmp_path: Path,
) -> None:
    disabled = TravelService(
        settings=_make_settings(tmp_path / "disabled", warmup=False),
        mcp_client=FakeMCPClient({"fliggy": [_hotel_tool()]}),
    )
    try:
        assert disabled.start_mcp_warmup() is None
        assert disabled._mcp_warmup_task is None
    finally:
        disabled.close()

    no_adapter = TravelService(settings=_no_adapter_settings(tmp_path / "no-adapter"))
    try:
        assert no_adapter.mcp_adapter is None
        assert no_adapter.start_mcp_warmup() is None
        assert no_adapter._mcp_warmup_task is None
    finally:
        no_adapter.close()


async def test_repeated_start_returns_same_task_and_stop_cancels_idempotently(
    tmp_path: Path,
) -> None:
    settings = _make_settings(tmp_path)
    blocking = _BlockingMCPClient(_hotel_tool())
    service = TravelService(settings=settings, mcp_client=blocking)
    try:
        first = service.start_mcp_warmup()
        second = service.start_mcp_warmup()

        assert first is not None
        assert first is second
        deadline = time.monotonic() + 2.0
        while not blocking.started.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        assert blocking.started.is_set()

        await service.stop_mcp_warmup()
        assert first.cancelled() or first.done()
        assert service._mcp_warmup_task is None

        await service.stop_mcp_warmup()
        assert service._mcp_warmup_task is None
    finally:
        blocking.release.set()
        service.close()


def test_warmup_exception_is_logged_without_crashing_app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = _make_settings(tmp_path)
    service = TravelService(
        settings=settings,
        mcp_client=FakeMCPClient({"fliggy": [_hotel_tool()]}),
    )
    raised = threading.Event()

    async def failing_discover(*, force: bool = False) -> MCPDiscoveryResult | None:
        del force
        raised.set()
        raise RuntimeError("warmup boom")

    monkeypatch.setattr(service, "discover_mcp_tools", failing_discover)
    caplog.set_level(logging.WARNING, logger="travel_agent.api.bootstrap")
    app = create_app(service=service, settings=settings)

    with TestClient(app) as client:
        assert raised.wait(2.0)
        assert client.get("/health").status_code == 200

    assert service._mcp_warmup_task is None
    messages = [record.getMessage() for record in caplog.records]
    assert "MCP warmup failed: RuntimeError" in messages
    assert all("warmup boom" not in message for message in messages)


def test_tools_status_refresh_flag_controls_force(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _make_settings(tmp_path)
    service = TravelService(settings=settings, mcp_client=_build_client())
    calls: list[bool] = []
    original = service.discover_mcp_tools

    async def spy_discover(*, force: bool = False) -> MCPDiscoveryResult | None:
        calls.append(force)
        return await original(force=force)

    monkeypatch.setattr(service, "discover_mcp_tools", spy_discover)
    try:
        app = create_app(service=service, settings=settings)
        client = TestClient(app)

        plain = client.get("/tools/status")
        assert plain.status_code == 200
        assert calls == [False]
        plain_body = plain.json()
        assert set(plain_body) == {"registered", "availability", "servers"}
        assert "fliggy" in plain_body["servers"]

        refreshed = client.get("/tools/status?refresh=true")
        assert refreshed.status_code == 200
        assert calls == [False, True]
        refreshed_body = refreshed.json()
        assert set(refreshed_body) == {"registered", "availability", "servers"}
        assert refreshed_body["availability"]["hotel"]["available"] is True

        invalid = client.get("/tools/status?refresh=not-a-bool")
        assert invalid.status_code == 422
    finally:
        service.close()


def test_ensure_mcp_discovery_retries_even_when_discovery_exists(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _make_settings(tmp_path)
    service = TravelService(settings=settings, mcp_client=_build_client())
    try:
        adapter = service.mcp_adapter
        assert adapter is not None
        first = asyncio.run(adapter.discover())
        assert adapter.discovery is first

        calls: list[bool] = []
        original = adapter.discover

        async def spy_discover(*, force: bool = False) -> MCPDiscoveryResult:
            calls.append(force)
            return await original(force=force)

        monkeypatch.setattr(adapter, "discover", spy_discover)
        service.ensure_mcp_discovery()

        assert calls == [False]
    finally:
        service.close()


def test_ensure_mcp_discovery_no_adapter_is_noop(tmp_path: Path) -> None:
    service = TravelService(settings=_no_adapter_settings(tmp_path))
    try:
        assert service.mcp_adapter is None
        service.ensure_mcp_discovery()
    finally:
        service.close()
