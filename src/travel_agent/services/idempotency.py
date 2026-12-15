"""Canonical parameter hashing and idempotency storage for write tools."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any, Protocol

from pydantic import Field

from travel_agent.domain.models import DomainModel, utc_now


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
    """Canonical JSON representation of tool parameters."""

    return canonical_json(dict(params))


def compute_idempotency_key(tool_name: str, params: Mapping[str, Any]) -> str:
    """Return sha256(tool_name + canonical_json_params(params)) as lowercase hex."""

    payload = f"{tool_name}{canonical_json_params(params)}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def compute_params_hash(params: Mapping[str, Any]) -> str:
    """Return a prefixed ``sha256:...`` digest of parameters for audit logs."""

    digest = hashlib.sha256(canonical_json_params(params).encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def compute_value_hash(value: Any) -> str:
    """Hash an arbitrary value when raw params are not a mapping."""

    digest = hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


class IdempotencyRecord(DomainModel):
    """First successful result stored for one idempotency key."""

    key: str = Field(min_length=1)
    tool_name: str = Field(min_length=1)
    params_hash: str = Field(min_length=1)
    result_data: Any = None
    result_status: str = "success"
    latency_ms: int = Field(default=0, ge=0)
    created_at: datetime = Field(default_factory=utc_now)


class IdempotencyStore(Protocol):
    """Storage interface for idempotent tool results."""

    def get(self, key: str) -> IdempotencyRecord | None: ...

    def put(self, record: IdempotencyRecord) -> None: ...


class InMemoryIdempotencyStore:
    """Thread-safe in-memory idempotency store with optional record TTL."""

    def __init__(
        self,
        *,
        ttl_seconds: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if ttl_seconds is not None and ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive when provided")
        self._ttl_seconds = ttl_seconds
        self._clock = clock
        self._records: dict[str, tuple[IdempotencyRecord, float | None]] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> IdempotencyRecord | None:
        now = float(self._clock())
        with self._lock:
            stored = self._records.get(key)
            if stored is None:
                return None
            record, expires_at = stored
            if expires_at is not None and expires_at <= now:
                del self._records[key]
                return None
            return record.model_copy(deep=True)

    def put(self, record: IdempotencyRecord) -> None:
        expires_at = (
            None if self._ttl_seconds is None else float(self._clock()) + self._ttl_seconds
        )
        with self._lock:
            self._records[record.key] = (record.model_copy(deep=True), expires_at)

    def delete(self, key: str) -> bool:
        with self._lock:
            return self._records.pop(key, None) is not None

    def clear(self) -> None:
        with self._lock:
            self._records.clear()

    def __len__(self) -> int:
        return len(self._records)


__all__ = [
    "IdempotencyRecord",
    "IdempotencyStore",
    "InMemoryIdempotencyStore",
    "canonical_json",
    "canonical_json_params",
    "compute_idempotency_key",
    "compute_params_hash",
    "compute_value_hash",
]
