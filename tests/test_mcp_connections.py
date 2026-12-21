"""Tests for MCP connection configuration built from Settings."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest
from langchain_mcp_adapters.client import MultiServerMCPClient

from travel_agent.api.service import TravelService
from travel_agent.config import Settings
from travel_agent.tools.mcp_connections import (
    PROJECT_ROOT,
    SERVER_AMAP,
    SERVER_FLIGGY,
    SERVER_NAMES,
    SERVER_TAVILY,
    SERVER_TRAIN,
    SERVER_TRIP,
    build_connections,
    create_mcp_client,
    resolve_executable,
    resolve_stdio_args,
    resolve_stdio_connection,
    split_command_args,
    stdio_connection_issue,
)


def _settings(**overrides: Any) -> Settings:
    return Settings(**overrides)


def test_build_connections_http_and_stdio_from_settings() -> None:
    settings = _settings(
        train_mcp_url="https://train.example/mcp",
        amap_api_key="amap-secret",
        amap_mcp_url="https://mcp.amap.com/mcp?foo=bar",
        tavily_api_key="tvly-secret",
        tavily_mcp_url="https://mcp.tavily.com/mcp/",
        flyai_api_key="flyai-secret",
        fliggy_mcp_command="npx",
        fliggy_mcp_args="-y https://github.com/ptbsare/flyai-mcp-server",
        trip_mcp_command="uvx",
        trip_mcp_args="china-travel-mcp==1.0.2",
    )

    connections = build_connections(settings)
    assert list(connections) == list(SERVER_NAMES)

    train = cast(dict[str, Any], connections[SERVER_TRAIN])
    assert train["transport"] == "streamable_http"
    assert train["url"] == "https://train.example/mcp"

    amap = cast(dict[str, Any], connections[SERVER_AMAP])
    assert amap["transport"] == "streamable_http"
    assert "key=amap-secret" in amap["url"]
    assert "foo=bar" in amap["url"]
    assert "amap-secret" not in str(amap.get("headers", {}))

    tavily = cast(dict[str, Any], connections[SERVER_TAVILY])
    assert tavily["transport"] == "streamable_http"
    assert tavily["url"] == "https://mcp.tavily.com/mcp/"
    assert tavily["headers"] == {"Authorization": "Bearer tvly-secret"}

    fliggy = cast(dict[str, Any], connections[SERVER_FLIGGY])
    assert fliggy["transport"] == "stdio"
    assert fliggy["command"] == "npx"
    assert fliggy["args"] == ["-y", "https://github.com/ptbsare/flyai-mcp-server"]
    assert fliggy["env"] == {"FLYAI_API_KEY": "flyai-secret"}

    trip = cast(dict[str, Any], connections[SERVER_TRIP])
    assert trip["transport"] == "stdio"
    assert trip["command"] == "uvx"
    assert trip["args"] == ["china-travel-mcp==1.0.2"]
    assert "env" not in trip


def test_trip_mcp_default_version_is_pinned() -> None:
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    trip = cast(dict[str, Any], build_connections(settings)[SERVER_TRIP])
    assert trip["args"] == ["china-travel-mcp==1.0.2"]


def test_empty_secrets_are_not_embedded_in_connections() -> None:
    settings = _settings(
        amap_api_key="",
        amap_mcp_url="https://mcp.amap.com/mcp",
        tavily_api_key="",
        flyai_api_key="",
        fliggy_api_key="",
    )
    connections = build_connections(settings)

    amap = cast(dict[str, Any], connections[SERVER_AMAP])
    assert amap["url"] == "https://mcp.amap.com/mcp"
    assert "headers" not in amap

    tavily = cast(dict[str, Any], connections[SERVER_TAVILY])
    assert "headers" not in tavily

    fliggy = cast(dict[str, Any], connections[SERVER_FLIGGY])
    assert "env" not in fliggy


def test_flyai_key_is_preferred_and_legacy_fliggy_key_is_supported() -> None:
    preferred = build_connections(
        _settings(flyai_api_key="formal-key", fliggy_api_key="legacy-key")
    )[SERVER_FLIGGY]
    legacy = build_connections(_settings(flyai_api_key="", fliggy_api_key="legacy-key"))[
        SERVER_FLIGGY
    ]
    assert cast(dict[str, Any], preferred)["env"] == {"FLYAI_API_KEY": "formal-key"}
    assert cast(dict[str, Any], legacy)["env"] == {"FLYAI_API_KEY": "legacy-key"}


def test_amap_key_replaces_existing_query_key() -> None:
    settings = _settings(
        amap_api_key="new-key",
        amap_mcp_url="https://mcp.amap.com/mcp?key=old&x=1",
    )
    connections = build_connections(settings)
    amap = cast(dict[str, Any], connections[SERVER_AMAP])
    assert "key=new-key" in amap["url"]
    assert "key=old" not in amap["url"]
    assert "x=1" in amap["url"]


def test_custom_stdio_args_with_quotes_are_split() -> None:
    assert split_command_args("-y 'https://example.com/a b' --flag") == [
        "-y",
        "https://example.com/a b",
        "--flag",
    ]
    assert split_command_args("   ") == []


def test_create_mcp_client_uses_connections_from_settings() -> None:
    settings = _settings(amap_api_key="k")
    client = create_mcp_client(settings)
    assert isinstance(client, MultiServerMCPClient)
    assert set(client.connections) == set(SERVER_NAMES)
    assert client.handle_tool_errors is False


def _write_executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def test_default_flyai_settings_use_local_node_script() -> None:
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    fliggy = cast(dict[str, Any], build_connections(settings)[SERVER_FLIGGY])
    assert fliggy["command"] == "node"
    assert fliggy["args"] == [
        "tools/mcp_servers/flyai/node_modules/flyai-mcp-server/src/index.js"
    ]


def test_resolve_executable_expands_user_and_explicit_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    home_tool = _write_executable(tmp_path / ".local" / "bin" / "uvx")
    relative_tool = _write_executable(tmp_path / "bin" / "local-tool")

    assert resolve_executable("~/.local/bin/uvx") == str(home_tool.resolve())
    assert resolve_executable("bin/local-tool", project_root=tmp_path) == str(
        relative_tool.resolve()
    )
    assert resolve_executable(str(tmp_path / "bin" / "missing"), project_root=tmp_path) is None


def test_resolve_executable_finds_user_local_bin_fallbacks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "")
    uvx = _write_executable(tmp_path / ".local" / "bin" / "uvx")
    cargo_tool = _write_executable(tmp_path / ".cargo" / "bin" / "cargo-mcp")

    found_uvx = resolve_executable("uvx")
    found_cargo = resolve_executable("cargo-mcp")

    assert found_uvx == str(uvx.resolve())
    assert found_cargo == str(cargo_tool.resolve())
    assert resolve_executable("definitely-not-a-real-command-p0a") is None


def test_resolve_stdio_args_resolves_project_and_user_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))

    resolved = resolve_stdio_args(
        [
            "tools/mcp_servers/flyai/node_modules/flyai-mcp-server/src/index.js",
            "~/scripts/run.mjs",
            "--config=config/app.json",
            "china-travel-mcp==1.0.2",
            "https://example.com/a.js",
            "-y",
        ],
        project_root=tmp_path,
    )

    expected_script = tmp_path / (
        "tools/mcp_servers/flyai/node_modules/flyai-mcp-server/src/index.js"
    )
    assert resolved == [
        str(expected_script.resolve()),
        str((tmp_path / "scripts" / "run.mjs").resolve()),
        f"--config={(tmp_path / 'config' / 'app.json').resolve()}",
        "china-travel-mcp==1.0.2",
        "https://example.com/a.js",
        "-y",
    ]


def test_resolve_stdio_connection_resolves_command_and_args(tmp_path: Path) -> None:
    node = _write_executable(tmp_path / "bin" / "node")
    connection = {
        "transport": "stdio",
        "command": "bin/node",
        "args": ["scripts/server.js", "plain-arg"],
        "env": {"FLYAI_API_KEY": "secret"},
    }

    resolved = resolve_stdio_connection(connection, project_root=tmp_path)

    assert resolved == {
        "transport": "stdio",
        "command": str(node.resolve()),
        "args": [str((tmp_path / "scripts" / "server.js").resolve()), "plain-arg"],
        "env": {"FLYAI_API_KEY": "secret"},
    }
    assert connection["command"] == "bin/node"


def test_create_mcp_client_resolves_default_flyai_script_without_node(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "")
    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    client = create_mcp_client(settings)
    connections = cast(dict[str, dict[str, Any]], client.connections)
    fliggy = connections[SERVER_FLIGGY]

    assert fliggy["command"] == "node"
    assert fliggy["args"] == [
        str(
            PROJECT_ROOT
            / "tools/mcp_servers/flyai/node_modules/flyai-mcp-server/src/index.js"
        )
    ]


def test_create_mcp_client_preserves_custom_overrides() -> None:
    settings = _settings(
        fliggy_mcp_command="definitely-not-a-real-command-p0a",
        fliggy_mcp_args="-y https://github.com/ptbsare/flyai-mcp-server",
        trip_mcp_command="definitely-not-a-real-command-p0a",
        trip_mcp_args="china-travel-mcp==1.0.2",
    )

    client = create_mcp_client(settings)
    connections = cast(dict[str, dict[str, Any]], client.connections)

    assert connections[SERVER_FLIGGY]["command"] == "definitely-not-a-real-command-p0a"
    assert connections[SERVER_FLIGGY]["args"] == [
        "-y",
        "https://github.com/ptbsare/flyai-mcp-server",
    ]
    assert connections[SERVER_TRIP]["args"] == ["china-travel-mcp==1.0.2"]


def test_stdio_connection_issue_reports_missing_command_and_script(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "")
    node = _write_executable(tmp_path / ".local" / "bin" / "node")

    missing_command = stdio_connection_issue(
        {"transport": "stdio", "command": "", "args": []},
        label="FlyAI",
    )
    unresolved_command = stdio_connection_issue(
        {"transport": "stdio", "command": "missing-node-p0a", "args": []},
        label="FlyAI",
    )
    missing_script = stdio_connection_issue(
        {"transport": "stdio", "command": str(node), "args": ["missing-server.js"]},
        label="FlyAI",
        project_root=tmp_path,
    )
    assert missing_command is not None and "命令不可用" in missing_command
    assert unresolved_command is not None and "missing-node-p0a" in unresolved_command
    assert missing_script is not None
    assert "FlyAI MCP 脚本不存在" in missing_script
    assert "make install-mcp" in missing_script

    _write_executable(tmp_path / "missing-server.js")
    assert (
        stdio_connection_issue(
            {"transport": "stdio", "command": str(node), "args": ["missing-server.js"]},
            label="FlyAI",
            project_root=tmp_path,
        )
        is None
    )


def test_server_availability_uses_local_bin_fallback_and_missing_script_reason(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "")
    _write_executable(tmp_path / ".local" / "bin" / "uvx")
    _write_executable(tmp_path / ".local" / "bin" / "node")
    settings = _settings(
        fliggy_mcp_command="node",
        fliggy_mcp_args="tools/mcp_servers/flyai/node_modules/.missing-preflight.js",
        trip_mcp_command="uvx",
        trip_mcp_args="china-travel-mcp==1.0.2",
    )
    service = object.__new__(TravelService)
    service.settings = settings

    reasons = service._server_availability()

    assert reasons[SERVER_TRIP] is None
    flyai_reason = reasons[SERVER_FLIGGY]
    assert flyai_reason is not None
    assert "FlyAI MCP 脚本不存在" in flyai_reason
    assert "make install-mcp" in flyai_reason
