"""Tool infrastructure: contracts, registry, gateway and fake tools."""

from travel_agent.tools.base import (
    ApprovalVerifier,
    RateLimit,
    SideEffectLevel,
    ToolContext,
    ToolError,
    ToolFailure,
    ToolHandler,
    ToolResult,
    ToolSpec,
)
from travel_agent.tools.fake import FakeResponse, FakeTool, make_fake_tool
from travel_agent.tools.gateway import ToolGateway
from travel_agent.tools.mcp_adapter import (
    MCPAdapter,
    MCPToolAdapter,
    MCPToolBinding,
    MCPToolInfo,
    build_query,
    canonical_tool_specs,
    check_schema_compatibility,
    classify_mcp_error,
    map_canonical_params,
)
from travel_agent.tools.mcp_connections import (
    SERVER_NAMES,
    build_connections,
    create_mcp_client,
)
from travel_agent.tools.normalizers import (
    NormalizedMCPResult,
    normalize_mcp_result,
    normalize_result,
)
from travel_agent.tools.registry import RegisteredTool, ToolRegistry

__all__ = [
    "ApprovalVerifier",
    "FakeResponse",
    "FakeTool",
    "MCPAdapter",
    "MCPToolAdapter",
    "MCPToolBinding",
    "MCPToolInfo",
    "NormalizedMCPResult",
    "RateLimit",
    "RegisteredTool",
    "SERVER_NAMES",
    "SideEffectLevel",
    "ToolContext",
    "ToolError",
    "ToolFailure",
    "ToolGateway",
    "ToolHandler",
    "ToolRegistry",
    "ToolResult",
    "ToolSpec",
    "build_connections",
    "build_query",
    "canonical_tool_specs",
    "check_schema_compatibility",
    "classify_mcp_error",
    "create_mcp_client",
    "make_fake_tool",
    "map_canonical_params",
    "normalize_mcp_result",
    "normalize_result",
]
