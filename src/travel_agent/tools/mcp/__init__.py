"""MCP tool schemas, discovery, adapter and error classification package."""

from __future__ import annotations

from travel_agent.tools.mcp.adapter import MCPAdapter, MCPToolAdapter
from travel_agent.tools.mcp.aliases import PARAM_ALIASES
from travel_agent.tools.mcp.circuit_breaker import CircuitBreaker, CircuitBreakerConfig
from travel_agent.tools.mcp.compatibility import SchemaCompatibility, check_schema_compatibility
from travel_agent.tools.mcp.discovery import (
    MCPClientProtocol,
    MCPDiscoveryResult,
    MCPServerDiscoveryStatus,
    MCPToolBinding,
    MCPToolInfo,
)
from travel_agent.tools.mcp.errors import classify_mcp_error
from travel_agent.tools.mcp.observability import MCPObservability
from travel_agent.tools.mcp.params import (
    map_canonical_params,
    normalize_canonical_params,
    validate_canonical_params,
)
from travel_agent.tools.mcp.queries import build_query
from travel_agent.tools.mcp.session_manager import (
    MCPSessionClientProtocol,
    MCPSessionManager,
    MCPSessionProtocol,
    MCPSessionUnavailableError,
    PersistentMCPTool,
)
from travel_agent.tools.mcp.session_models import MCPSessionManagerProtocol
from travel_agent.tools.mcp.specs import (
    CANONICAL_TOOL_BY_CAPABILITY,
    CAPABILITY_BY_CANONICAL_TOOL,
    canonical_spec_for,
    canonical_tool_specs,
)

__all__ = [
    "CANONICAL_TOOL_BY_CAPABILITY",
    "CAPABILITY_BY_CANONICAL_TOOL",
    "CircuitBreaker",
    "CircuitBreakerConfig",
    "MCPAdapter",
    "MCPClientProtocol",
    "MCPDiscoveryResult",
    "MCPObservability",
    "MCPServerDiscoveryStatus",
    "MCPSessionClientProtocol",
    "MCPSessionManager",
    "MCPSessionManagerProtocol",
    "MCPSessionProtocol",
    "MCPSessionUnavailableError",
    "MCPToolAdapter",
    "MCPToolBinding",
    "MCPToolInfo",
    "PARAM_ALIASES",
    "PersistentMCPTool",
    "SchemaCompatibility",
    "build_query",
    "canonical_spec_for",
    "canonical_tool_specs",
    "check_schema_compatibility",
    "classify_mcp_error",
    "map_canonical_params",
    "normalize_canonical_params",
    "validate_canonical_params",
]
