"""Tool registry with capability lookup and JSON Schema parameter validation."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from travel_agent.domain.enums import Capability, ErrorLayer, ToolSource
from travel_agent.tools.base import ToolError, ToolFailure, ToolHandler, ToolSpec
from travel_agent.tools.mcp_schemas import normalize_canonical_params


@dataclass(frozen=True, slots=True)
class RegisteredTool:
    """A tool specification paired with its executable handler."""

    spec: ToolSpec
    handler: ToolHandler


class ToolRegistry:
    """Registry indexed by tool name and external data capability."""

    def __init__(self) -> None:
        self._tools: dict[str, RegisteredTool] = {}
        self._validators: dict[str, Draft202012Validator] = {}

    def register(
        self,
        spec: ToolSpec,
        handler: ToolHandler,
        *,
        replace: bool = False,
    ) -> RegisteredTool:
        """Register a tool after checking its schema and name uniqueness."""

        if spec.name in self._tools and not replace:
            raise ValueError(f"tool already registered: {spec.name}")
        if not spec.parameters_schema:
            raise ValueError(f"tool {spec.name} must declare a parameter JSON Schema")
        try:
            Draft202012Validator.check_schema(spec.parameters_schema)
        except SchemaError as exc:
            raise ValueError(f"invalid JSON Schema for {spec.name}: {exc.message}") from exc
        validator = Draft202012Validator(spec.parameters_schema)
        registered = RegisteredTool(spec=spec, handler=handler)
        self._tools[spec.name] = registered
        self._validators[spec.name] = validator
        return registered

    def get(self, tool_name: str) -> RegisteredTool:
        """Look up one registered tool, raising a routing ToolFailure if unknown."""

        registered = self._tools.get(tool_name)
        if registered is None:
            raise ToolFailure(
                ToolError(
                    layer=ErrorLayer.ROUTING,
                    code="unknown_tool",
                    message=f"未注册的工具: {tool_name}",
                    details={"tool": tool_name},
                )
            )
        return registered

    def find(self, tool_name: str) -> RegisteredTool | None:
        """Return the registered tool for ``tool_name``, or None if absent."""
        return self._tools.get(tool_name)

    def validate_params(self, tool_name: str, params: Any) -> dict[str, Any]:
        """Validate params against the tool JSON Schema before any execution.

        Non-object or non-JSON input is a parsing error; schema violations are
        parameter errors.
        """

        spec = self.get(tool_name).spec
        if not isinstance(params, Mapping):
            raise ToolFailure(
                ToolError(
                    layer=ErrorLayer.PARSING,
                    code="invalid_params_object",
                    message="工具参数必须是 JSON 对象",
                    details={"actual_type": type(params).__name__},
                )
            )
        normalized: dict[str, Any] = dict(params)
        if any(not isinstance(key, str) for key in normalized):
            raise ToolFailure(
                ToolError(
                    layer=ErrorLayer.PARSING,
                    code="invalid_params_key",
                    message="工具参数键必须是字符串",
                )
            )
        try:
            json.dumps(normalized, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ToolFailure(
                ToolError(
                    layer=ErrorLayer.PARSING,
                    code="invalid_json_params",
                    message="工具参数必须是合法 JSON 值",
                    details={"reason": str(exc)},
                )
            ) from exc

        validator = self._validators[tool_name]
        if spec.capability is not None and spec.source is not ToolSource.MCP_NATIVE:
            normalized = normalize_canonical_params(spec.capability, normalized)
        errors = sorted(
            validator.iter_errors(normalized),
            key=lambda error: [str(part) for part in error.absolute_path],
        )
        if errors:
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
        return normalized

    def find_by_capability(self, capability: Capability) -> list[RegisteredTool]:
        """Return all tools registered for one capability in registration order."""

        return [entry for entry in self._tools.values() if entry.spec.capability is capability]

    def specs_by_capability(self, capability: Capability) -> list[ToolSpec]:
        """Return tool specs registered for one capability in registration order."""
        return [entry.spec for entry in self.find_by_capability(capability)]

    def get_by_capability(self, capability: Capability) -> list[ToolSpec]:
        """Compatibility alias returning specs for capability-based lookup."""

        return self.specs_by_capability(capability)

    def list_specs(self) -> list[ToolSpec]:
        """Return all registered tool specs in registration order."""
        return [entry.spec for entry in self._tools.values()]

    def names(self) -> list[str]:
        """Return all registered tool names in registration order."""
        return list(self._tools)

    def __contains__(self, tool_name: object) -> bool:
        return isinstance(tool_name, str) and tool_name in self._tools

    def __len__(self) -> int:
        return len(self._tools)
