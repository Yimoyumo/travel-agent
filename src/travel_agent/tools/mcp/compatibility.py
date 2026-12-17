"""Schema compatibility checks between canonical and MCP tool schemas."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import BaseModel, Field

from travel_agent.domain.enums import Capability
from travel_agent.tools.mcp.aliases import PARAM_ALIASES
from travel_agent.tools.mcp.specs import _CANONICAL_SPECS


class SchemaCompatibility(BaseModel):
    """Result of checking an MCP input schema against a canonical tool schema."""

    capability: Capability
    compatible: bool = True
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    property_map: dict[str, str] = Field(default_factory=dict)


def _schema_properties(schema: Mapping[str, Any]) -> dict[str, Any]:
    """Extract an object schema's ``properties`` mapping."""
    properties = schema.get("properties")
    if isinstance(properties, Mapping):
        return {str(key): value for key, value in properties.items()}
    return {}


def _schema_required(schema: Mapping[str, Any]) -> list[str]:
    """Extract an object schema's required property names."""
    required = schema.get("required")
    if isinstance(required, list):
        return [str(item) for item in required]
    return []


def _target_property(
    property_names: Sequence[str],
    canonical_key: str,
    aliases: Sequence[str],
) -> str | None:
    """Find the MCP property name matching a canonical key or alias."""
    if not property_names:
        return canonical_key
    lower_lookup = {name.casefold(): name for name in property_names}
    for alias in (canonical_key, *aliases):
        if alias in property_names:
            return alias
        matched = lower_lookup.get(alias.casefold())
        if matched is not None:
            return matched
    return None


def check_schema_compatibility(
    capability: Capability,
    mcp_schema: Mapping[str, Any],
) -> SchemaCompatibility:
    """Map canonical fields to MCP input properties and report schema conflicts."""

    result = SchemaCompatibility(capability=capability)
    if not isinstance(mcp_schema, Mapping) or not mcp_schema:
        result.warnings.append("MCP tool did not declare an input schema; using canonical names.")
        for key in PARAM_ALIASES[capability]:
            result.property_map[key] = key
        return result

    try:
        Draft202012Validator.check_schema(dict(mcp_schema))
    except SchemaError as exc:
        result.compatible = False
        result.errors.append(f"invalid MCP input JSON Schema: {exc.message}")
        return result

    schema_type = mcp_schema.get("type")
    if schema_type is not None and schema_type != "object":
        result.compatible = False
        result.errors.append(f"MCP input schema must be an object schema, got {schema_type!r}")
        return result

    properties = _schema_properties(mcp_schema)
    property_names = list(properties)
    aliases_map = PARAM_ALIASES[capability]
    for canonical_key, aliases in aliases_map.items():
        target = _target_property(property_names, canonical_key, aliases)
        if target is not None:
            result.property_map[canonical_key] = target

    required_mcp = _schema_required(mcp_schema)
    accepted_targets = set(result.property_map.values())
    if not property_names:
        accepted_targets.update(required_mcp)
    for required_name in required_mcp:
        if required_name not in accepted_targets:
            result.compatible = False
            result.errors.append(
                f"MCP required property {required_name!r} cannot be supplied by "
                f"{capability.value} canonical parameters"
            )

    canonical_spec = _CANONICAL_SPECS[capability]
    canonical_required = _schema_required(canonical_spec.parameters_schema)
    for canonical_key in canonical_required:
        if canonical_key in result.property_map:
            continue
        if capability is Capability.ROUTE and canonical_key == "mode":
            continue
        result.warnings.append(
            f"canonical required property {canonical_key!r} is not accepted by MCP "
            f"schema for {capability.value}"
        )

    return result
