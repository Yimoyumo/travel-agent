"""Normalization helpers for heterogeneous MCP tool responses."""

from __future__ import annotations

from travel_agent.tools.normalizing.models import NormalizedMCPResult
from travel_agent.tools.normalizing.payload import extract_structured_payload
from travel_agent.tools.normalizing.result import normalize_mcp_result, normalize_result

__all__ = [
    "NormalizedMCPResult",
    "extract_structured_payload",
    "normalize_mcp_result",
    "normalize_result",
]
