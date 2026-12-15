"""Tests for MCP connection configuration built from Settings."""

from __future__ import annotations

from typing import Any, cast

from langchain_mcp_adapters.client import MultiServerMCPClient

from travel_agent.config import Settings
from travel_agent.tools.mcp_connections import (
    SERVER_AMAP,
    SERVER_FLIGGY,
    SERVER_NAMES,
    SERVER_TAVILY,
    SERVER_TRAIN,
    SERVER_TRIP,
    build_connections,
    create_mcp_client,
    split_command_args,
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
