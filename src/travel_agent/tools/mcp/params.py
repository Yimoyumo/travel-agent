"""Canonical parameter normalization, mapping and validation."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from travel_agent.domain.enums import Capability, ErrorLayer
from travel_agent.tools.base import ToolError, ToolFailure
from travel_agent.tools.mcp.aliases import PARAM_ALIASES
from travel_agent.tools.mcp.compatibility import (
    _schema_properties,
    check_schema_compatibility,
)
from travel_agent.tools.mcp.specs import _CANONICAL_SPECS


def _canonical_default(capability: Capability, key: str) -> Any:
    """Return the canonical schema default for a parameter, if any."""
    properties = _schema_properties(_CANONICAL_SPECS[capability].parameters_schema)
    prop = properties.get(key)
    if isinstance(prop, Mapping) and "default" in prop:
        return prop["default"]
    return None


def _route_point(value: Any, prop_schema: Any, *, field_name: str) -> Any:
    """Convert a route point mapping into the shape expected by an MCP schema."""
    if not isinstance(value, Mapping):
        return value
    prop_type = prop_schema.get("type") if isinstance(prop_schema, Mapping) else None
    if prop_type == "object" or (
        isinstance(prop_schema, Mapping) and isinstance(prop_schema.get("properties"), Mapping)
    ):
        return dict(value)
    lng = next(
        (value[key] for key in ("lng", "lon", "longitude", "经度") if value.get(key) is not None),
        None,
    )
    lat = next(
        (value[key] for key in ("lat", "latitude", "纬度") if value.get(key) is not None),
        None,
    )
    if lng is not None and lat is not None:
        return f"{lng},{lat}"
    name = value.get("name") or value.get("address")
    if isinstance(name, str) and name.strip():
        return name.strip()
    if prop_type in (None, "string"):
        try:
            return json.dumps(dict(value), ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            return str(value)
    raise ToolFailure(
        ToolError(
            layer=ErrorLayer.PARAMETER,
            code="mcp_param_mapping_failed",
            message=f"无法将路径参数 {field_name} 映射到 MCP 输入 Schema",
            retryable=False,
            details={"field": field_name, "value_type": type(value).__name__},
        )
    )


_DISTANCE_MODE_TO_AMAP: dict[str, str] = {
    "straight": "0",
    "driving": "1",
    "walking": "3",
}

_STRING_SCHEMA_TYPES = frozenset({"string"})


def _prop_schema_type(prop_schema: Any) -> Any:
    """Return the declared JSON Schema type for a property schema."""
    if isinstance(prop_schema, Mapping):
        return prop_schema.get("type")
    return None


def _coordinate_to_string(value: Any, prop_schema: Any) -> Any:
    """Stringify numeric coordinates when the MCP schema expects strings."""
    if isinstance(value, str):
        return value
    prop_type = _prop_schema_type(prop_schema)
    if prop_type in {"number", "integer"}:
        return value
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return str(value)
    return value


def _stringify_for_string_schema(value: Any, prop_schema: Any) -> Any:
    """Stringify numeric values for string-typed MCP schema properties."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        prop_type = _prop_schema_type(prop_schema)
        if prop_type in _STRING_SCHEMA_TYPES:
            return str(value)
    return value


def _transform_value(
    capability: Capability,
    canonical_key: str,
    value: Any,
    prop_schema: Any,
) -> Any:
    """Transform a canonical parameter value to fit an MCP property schema."""
    if capability is Capability.ROUTE and canonical_key in {"origin", "destination"}:
        return _route_point(value, prop_schema, field_name=canonical_key)
    if capability is Capability.DISTANCE:
        if canonical_key == "origin":
            return _route_point(value, prop_schema, field_name="origin")
        if canonical_key == "destination":
            return _route_point(value, prop_schema, field_name="destination")
        if canonical_key == "mode":
            return _DISTANCE_MODE_TO_AMAP.get(str(value), value)
    if capability is Capability.NEARBY and canonical_key == "radius":
        return _stringify_for_string_schema(value, prop_schema)
    if capability is Capability.NAV_LINK and canonical_key in {"lon", "lat"}:
        return _coordinate_to_string(value, prop_schema)
    if capability is Capability.TAXI_LINK and canonical_key in {
        "slon",
        "slat",
        "dlon",
        "dlat",
    }:
        return _coordinate_to_string(value, prop_schema)
    return value


def normalize_canonical_params(
    capability: Capability,
    params: Mapping[str, Any],
) -> dict[str, Any]:
    """Resolve alias input keys (for example camelCase) to canonical names."""

    normalized = dict(params)
    aliases_map = PARAM_ALIASES.get(capability, {})
    for canonical_key, aliases in aliases_map.items():
        if canonical_key in normalized and normalized[canonical_key] is not None:
            continue
        for alias in aliases:
            if alias == canonical_key:
                continue
            if alias in normalized and normalized[alias] is not None:
                normalized[canonical_key] = normalized.pop(alias)
                break
    return normalized


def map_canonical_params(
    capability: Capability,
    params: Mapping[str, Any],
    mcp_schema: Mapping[str, Any],
    *,
    dropped: list[str] | None = None,
) -> dict[str, Any]:
    """Translate canonical tool parameters into MCP tool arguments and validate.

    Parameters accepted by the canonical schema but absent from the concrete
    MCP tool schema are recorded in ``dropped`` instead of disappearing
    silently, so callers can surface them in warnings and query provenance.
    """

    params = normalize_canonical_params(capability, params)
    compatibility = check_schema_compatibility(capability, mcp_schema)
    if not compatibility.compatible:
        raise ToolFailure(
            ToolError(
                layer=ErrorLayer.PARAMETER,
                code="mcp_schema_incompatible",
                message=(
                    f"{capability.value} 的 MCP Schema 与规范参数不兼容: "
                    + "; ".join(compatibility.errors)
                ),
                retryable=False,
                details={"errors": compatibility.errors},
            )
        )

    properties = _schema_properties(mcp_schema)
    aliases_map = PARAM_ALIASES[capability]
    mapped: dict[str, Any] = {}
    for canonical_key in aliases_map:
        if canonical_key in params:
            value = params[canonical_key]
        else:
            default = _canonical_default(capability, canonical_key)
            if default is None:
                continue
            value = default
        if value is None:
            continue
        target = compatibility.property_map.get(canonical_key)
        if target is None:
            if properties:
                if dropped is not None:
                    dropped.append(canonical_key)
                continue
            target = canonical_key
        prop_schema = properties.get(target)
        mapped[target] = _transform_value(capability, canonical_key, value, prop_schema)

    _validate_mcp_arguments(mapped, mcp_schema, capability)
    return mapped


def _validate_mcp_arguments(
    arguments: Mapping[str, Any],
    schema: Mapping[str, Any],
    capability: Capability,
) -> None:
    """Validate mapped MCP arguments against the MCP input schema."""
    if not schema:
        return
    try:
        validator = Draft202012Validator(dict(schema))
        errors = sorted(
            validator.iter_errors(dict(arguments)),
            key=lambda error: [str(part) for part in error.absolute_path],
        )
    except SchemaError as exc:
        raise ToolFailure(
            ToolError(
                layer=ErrorLayer.ROUTING,
                code="mcp_schema_invalid",
                message=f"MCP 输入 Schema 无效: {exc.message}",
                retryable=False,
                details={"capability": capability.value},
            )
        ) from exc
    if not errors:
        return
    rendered = [
        {
            "path": "/".join(str(part) for part in error.absolute_path) or "$",
            "message": error.message,
            "validator": error.validator,
        }
        for error in errors
    ]
    summary = "; ".join(f"{item['path']}: {item['message']}" for item in rendered[:3])
    raise ToolFailure(
        ToolError(
            layer=ErrorLayer.PARAMETER,
            code="mcp_parameter_validation_failed",
            message=f"MCP 工具参数校验失败: {summary}",
            retryable=False,
            details={"capability": capability.value, "errors": rendered},
        )
    )


def validate_canonical_params(capability: Capability, params: Mapping[str, Any]) -> None:
    """Validate parameters against the canonical schema (for direct handler calls)."""

    spec = _CANONICAL_SPECS[capability]
    validator = Draft202012Validator(spec.parameters_schema)
    normalized_params = normalize_canonical_params(capability, params)
    errors = sorted(
        validator.iter_errors(normalized_params),
        key=lambda error: [str(part) for part in error.absolute_path],
    )
    if not errors:
        return
    rendered = [
        {
            "path": "/".join(str(part) for part in error.absolute_path) or "$",
            "message": error.message,
            "validator": error.validator,
        }
        for error in errors
    ]
    summary = "; ".join(f"{item['path']}: {item['message']}" for item in rendered[:3])
    raise ToolFailure(
        ToolError(
            layer=ErrorLayer.PARAMETER,
            code="invalid_parameters",
            message=f"工具参数校验失败: {summary}",
            retryable=False,
            details={"errors": rendered},
        )
    )
