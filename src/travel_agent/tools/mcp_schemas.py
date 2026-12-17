"""Compatibility facade for MCP canonical schemas and parameter mapping.

The implementation lives in :mod:`travel_agent.tools.mcp` submodules; this
module preserves the historical import surface.
"""

from __future__ import annotations

from travel_agent.tools.mcp.aliases import PARAM_ALIASES
from travel_agent.tools.mcp.compatibility import (
    SchemaCompatibility,
    check_schema_compatibility,
)
from travel_agent.tools.mcp.compatibility import _schema_properties as _schema_properties
from travel_agent.tools.mcp.compatibility import _schema_required as _schema_required
from travel_agent.tools.mcp.compatibility import _target_property as _target_property
from travel_agent.tools.mcp.params import _DISTANCE_MODE_TO_AMAP as _DISTANCE_MODE_TO_AMAP
from travel_agent.tools.mcp.params import _STRING_SCHEMA_TYPES as _STRING_SCHEMA_TYPES
from travel_agent.tools.mcp.params import _canonical_default as _canonical_default
from travel_agent.tools.mcp.params import _coordinate_to_string as _coordinate_to_string
from travel_agent.tools.mcp.params import _prop_schema_type as _prop_schema_type
from travel_agent.tools.mcp.params import _route_point as _route_point
from travel_agent.tools.mcp.params import (
    _stringify_for_string_schema as _stringify_for_string_schema,
)
from travel_agent.tools.mcp.params import _transform_value as _transform_value
from travel_agent.tools.mcp.params import _validate_mcp_arguments as _validate_mcp_arguments
from travel_agent.tools.mcp.params import (
    map_canonical_params,
    normalize_canonical_params,
    validate_canonical_params,
)
from travel_agent.tools.mcp.queries import build_query
from travel_agent.tools.mcp.specs import _CANONICAL_SPECS as _CANONICAL_SPECS
from travel_agent.tools.mcp.specs import _DATE_SCHEMA as _DATE_SCHEMA
from travel_agent.tools.mcp.specs import (
    CANONICAL_TOOL_BY_CAPABILITY,
    CAPABILITY_BY_CANONICAL_TOOL,
    canonical_spec_for,
    canonical_tool_specs,
)

__all__ = [
    "CANONICAL_TOOL_BY_CAPABILITY",
    "CAPABILITY_BY_CANONICAL_TOOL",
    "PARAM_ALIASES",
    "SchemaCompatibility",
    "build_query",
    "canonical_spec_for",
    "canonical_tool_specs",
    "check_schema_compatibility",
    "map_canonical_params",
    "normalize_canonical_params",
    "validate_canonical_params",
]
