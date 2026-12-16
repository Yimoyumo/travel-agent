"""Generic helpers for nested mappings, aliases and JSON-compatible values."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


def alias_get(mapping: Mapping[str, Any], aliases: Sequence[str]) -> Any:
    """Return the first non-empty value matching an alias, case-insensitively."""

    for alias in aliases:
        if alias in mapping and mapping[alias] not in (None, ""):
            return mapping[alias]
    lowered = {str(key).casefold(): value for key, value in mapping.items()}
    for alias in aliases:
        value = lowered.get(alias.casefold())
        if value not in (None, ""):
            return value
    return None


def first_string(data: Mapping[str, Any], keys: Sequence[str]) -> str | None:
    """Return the first non-empty string field among keys."""

    for key in keys:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def first_float(data: Mapping[str, Any], keys: Sequence[str]) -> float | None:
    """Return the first numeric or numeric-string field among keys."""

    for key in keys:
        value = data.get(key)
        if isinstance(value, bool) or value is None:
            continue
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str):
            try:
                return float(value.strip())
            except ValueError:
                continue
    return None


def jsonable(value: Any) -> Any:
    """Convert a nested value into JSON-compatible Python primitives."""

    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        return model_dump(mode="json")
    if isinstance(value, Mapping):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)
