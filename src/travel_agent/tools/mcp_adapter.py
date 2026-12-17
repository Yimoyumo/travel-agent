"""Compatibility facade for MCP discovery, schema mapping and handlers.

The implementation lives in :mod:`travel_agent.tools.mcp` submodules; this
module preserves the historical import surface.
"""

from __future__ import annotations

from travel_agent.tools.mcp.adapter import (
    MCPAdapter,
    MCPToolAdapter,
)
from travel_agent.tools.mcp.adapter import _invoke_mcp_tool as _invoke_mcp_tool
from travel_agent.tools.mcp.adapter import _result_is_error as _result_is_error
from travel_agent.tools.mcp.aliases import PARAM_ALIASES
from travel_agent.tools.mcp.compatibility import SchemaCompatibility, check_schema_compatibility
from travel_agent.tools.mcp.discovery import _AMAP_CAPABILITIES as _AMAP_CAPABILITIES
from travel_agent.tools.mcp.discovery import _ROUTE_MODE_TOKENS as _ROUTE_MODE_TOKENS
from travel_agent.tools.mcp.discovery import _SERVER_KEYWORDS as _SERVER_KEYWORDS
from travel_agent.tools.mcp.discovery import (
    MCPClientProtocol,
    MCPDiscoveryResult,
    MCPToolBinding,
    MCPToolInfo,
)
from travel_agent.tools.mcp.discovery import _binding_sort_key as _binding_sort_key
from travel_agent.tools.mcp.discovery import _extract_schema_from_tool as _extract_schema_from_tool
from travel_agent.tools.mcp.discovery import _infer_capability as _infer_capability
from travel_agent.tools.mcp.discovery import _infer_route_modes as _infer_route_modes
from travel_agent.tools.mcp.discovery import _jsonable_schema as _jsonable_schema
from travel_agent.tools.mcp.discovery import _provider_for_server as _provider_for_server
from travel_agent.tools.mcp.discovery import _server_priority as _server_priority
from travel_agent.tools.mcp.discovery import _tool_priority as _tool_priority
from travel_agent.tools.mcp.errors import _error_message_from_content as _error_message_from_content
from travel_agent.tools.mcp.errors import classify_mcp_error
from travel_agent.tools.mcp.params import (
    map_canonical_params,
    validate_canonical_params,
)
from travel_agent.tools.mcp.params import normalize_canonical_params as normalize_canonical_params
from travel_agent.tools.mcp.queries import build_query
from travel_agent.tools.mcp.specs import _CANONICAL_SPECS as _CANONICAL_SPECS
from travel_agent.tools.mcp.specs import (
    CANONICAL_TOOL_BY_CAPABILITY,
    CAPABILITY_BY_CANONICAL_TOOL,
    canonical_spec_for,
    canonical_tool_specs,
)
from travel_agent.tools.normalizing import NormalizedMCPResult as NormalizedMCPResult
from travel_agent.tools.normalizing import normalize_mcp_result as normalize_mcp_result

__all__ = [
    "CANONICAL_TOOL_BY_CAPABILITY",
    "CAPABILITY_BY_CANONICAL_TOOL",
    "PARAM_ALIASES",
    "MCPAdapter",
    "MCPClientProtocol",
    "MCPDiscoveryResult",
    "MCPToolAdapter",
    "MCPToolBinding",
    "MCPToolInfo",
    "SchemaCompatibility",
    "build_query",
    "canonical_spec_for",
    "canonical_tool_specs",
    "check_schema_compatibility",
    "classify_mcp_error",
    "map_canonical_params",
    "validate_canonical_params",
]
