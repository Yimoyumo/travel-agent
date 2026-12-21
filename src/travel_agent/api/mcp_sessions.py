"""Construction and shutdown helpers for persistent MCP session managers."""

from __future__ import annotations

import logging
from typing import Any

from travel_agent.config import Settings
from travel_agent.tools.mcp.session_manager import MCPSessionManager

logger = logging.getLogger(__name__)


def build_session_manager(
    client: Any | None,
    settings: Settings,
) -> MCPSessionManager | None:
    """Create a persistent session manager for clients exposing ``session``."""
    if client is None or not callable(getattr(client, "session", None)):
        return None
    return MCPSessionManager(
        client,
        connect_timeout_seconds=settings.mcp_discovery_timeout_seconds,
    )


def shutdown_session_manager(manager: MCPSessionManager | None) -> None:
    """Shut down ``manager`` if present, logging failures without raising."""
    if manager is None:
        return
    try:
        manager.shutdown()
    except Exception as exc:  # noqa: BLE001 - shutdown must stay best-effort
        logger.warning("MCP session manager shutdown failed: %s", type(exc).__name__)
