"""Structure and import-compatibility tests for split MCP tool modules."""

from __future__ import annotations

import importlib
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parents[1] / "src" / "travel_agent" / "tools"

LEGACY_FACADE_EXPORTS: dict[str, tuple[str, ...]] = {
    "travel_agent.tools.mcp_schemas": (
        "CANONICAL_TOOL_BY_CAPABILITY",
        "CAPABILITY_BY_CANONICAL_TOOL",
        "PARAM_ALIASES",
        "SchemaCompatibility",
        "_CANONICAL_SPECS",
        "_DATE_SCHEMA",
        "build_query",
        "canonical_spec_for",
        "canonical_tool_specs",
        "check_schema_compatibility",
        "map_canonical_params",
        "normalize_canonical_params",
        "validate_canonical_params",
    ),
    "travel_agent.tools.mcp_adapter": (
        "CANONICAL_TOOL_BY_CAPABILITY",
        "CAPABILITY_BY_CANONICAL_TOOL",
        "PARAM_ALIASES",
        "MCPAdapter",
        "MCPClientProtocol",
        "MCPDiscoveryResult",
        "MCPToolAdapter",
        "MCPToolBinding",
        "MCPToolInfo",
        "NormalizedMCPResult",
        "SchemaCompatibility",
        "build_query",
        "canonical_spec_for",
        "canonical_tool_specs",
        "check_schema_compatibility",
        "classify_mcp_error",
        "map_canonical_params",
        "normalize_canonical_params",
        "validate_canonical_params",
        "_CANONICAL_SPECS",
        "_infer_capability",
        "_infer_route_modes",
        "_provider_for_server",
        "_server_priority",
        "_tool_priority",
        "_binding_sort_key",
        "_invoke_mcp_tool",
        "_result_is_error",
    ),
    "travel_agent.tools.normalizers": (
        "NormalizedMCPResult",
        "extract_structured_payload",
        "normalize_mcp_result",
        "normalize_result",
        "_find_items",
        "_parse_content_blocks",
        "_parse_price",
        "_stable_token",
        "_CAPABILITY_LIST_KEYS",
        "_AMAP_URI_RE",
    ),
}


def test_legacy_facades_preserve_import_surface() -> None:
    for module_name, names in LEGACY_FACADE_EXPORTS.items():
        module = importlib.import_module(module_name)
        for name in names:
            assert hasattr(module, name), f"{module_name} missing {name}"


def test_new_packages_expose_core_api() -> None:
    mcp = importlib.import_module("travel_agent.tools.mcp")
    for name in (
        "MCPToolAdapter",
        "MCPToolInfo",
        "canonical_tool_specs",
        "check_schema_compatibility",
        "classify_mcp_error",
        "map_canonical_params",
        "normalize_canonical_params",
        "build_query",
    ):
        assert hasattr(mcp, name)
    normalizing = importlib.import_module("travel_agent.tools.normalizing")
    for name in (
        "NormalizedMCPResult",
        "extract_structured_payload",
        "normalize_mcp_result",
        "normalize_result",
    ):
        assert hasattr(normalizing, name)


def test_split_modules_keep_reasonable_size() -> None:
    new_modules = [
        *sorted((TOOLS_DIR / "mcp").glob("*.py")),
        *sorted((TOOLS_DIR / "normalizing").glob("*.py")),
    ]
    assert new_modules
    for path in new_modules:
        line_count = len(path.read_text(encoding="utf-8").splitlines())
        assert line_count <= 500, f"{path.name} has {line_count} lines"
    for facade in ("mcp_schemas.py", "mcp_adapter.py", "normalizers.py"):
        facade_lines = len((TOOLS_DIR / facade).read_text(encoding="utf-8").splitlines())
        assert facade_lines <= 100, f"{facade} has {facade_lines} lines"
