"""Deterministic JSON serialization and SHA-256 hashing helpers."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any


def canonical_json(value: Any) -> str:
    """Serialize a JSON-compatible value deterministically for hashing."""

    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )


def canonical_json_params(params: Mapping[str, Any]) -> str:
    """Return the canonical JSON representation of tool parameters."""

    return canonical_json(dict(params))


def sha256_hex(text: str) -> str:
    """Return the lowercase SHA-256 hex digest of UTF-8 encoded text."""

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_prefixed(text: str) -> str:
    """Return a ``sha256:...`` prefixed digest of UTF-8 encoded text."""

    return f"sha256:{sha256_hex(text)}"


def compute_idempotency_key(tool_name: str, params: Mapping[str, Any]) -> str:
    """Return sha256(tool_name + canonical_json_params(params)) as lowercase hex."""

    payload = f"{tool_name}{canonical_json_params(params)}"
    return sha256_hex(payload)


def compute_params_hash(params: Mapping[str, Any]) -> str:
    """Return a prefixed ``sha256:...`` digest of parameters for audit logs."""

    return sha256_prefixed(canonical_json_params(params))


def compute_value_hash(value: Any) -> str:
    """Hash an arbitrary value when raw params are not a mapping."""

    return sha256_prefixed(canonical_json(value))
