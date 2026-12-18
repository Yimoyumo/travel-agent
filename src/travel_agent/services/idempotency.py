"""Canonical parameter hashing and idempotency storage for write tools."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol

from pydantic import Field
from sqlalchemy import text

from travel_agent.core.hashing import (
    canonical_json,
    canonical_json_params,
    compute_idempotency_key,
    compute_params_hash,
    compute_value_hash,
)
from travel_agent.domain.models import DomainModel, utc_now
from travel_agent.services.database import create_sqlite_engine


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

    def get(self, key: str) -> IdempotencyRecord | None:
        """Return the stored record for ``key``, or None when absent."""
        ...

    def put(self, record: IdempotencyRecord) -> None:
        """Store or replace the record for its idempotency key."""
        ...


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
        """Return a defensive copy of a live record, or None when absent/expired."""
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
        """Store a defensive copy of ``record`` with the configured TTL."""
        expires_at = None if self._ttl_seconds is None else float(self._clock()) + self._ttl_seconds
        with self._lock:
            self._records[record.key] = (record.model_copy(deep=True), expires_at)

    def delete(self, key: str) -> bool:
        """Remove one record and return whether it was present."""
        with self._lock:
            return self._records.pop(key, None) is not None

    def clear(self) -> None:
        """Remove all stored records."""
        with self._lock:
            self._records.clear()

    def __len__(self) -> int:
        """Return the number of stored records."""
        return len(self._records)


class SqliteIdempotencyStore:
    """SQLite-backed idempotency store that survives process restarts.

    Records are stored as JSON documents in one table keyed by idempotency key.
    Multiple store instances may point at the same database file; each instance
    keeps a thread-safe connection and can be closed/reopened explicitly.
    """

    def __init__(
        self,
        path: str | Path = "data/idempotency.sqlite",
        *,
        ttl_seconds: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if ttl_seconds is not None and ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive when provided")
        self.path = str(path)
        self._ttl_seconds = ttl_seconds
        self._clock = clock
        self._lock = threading.RLock()
        self._closed = False
        self._engine = create_sqlite_engine(self.path)
        with self._lock, self._engine.begin() as conn:
            conn.execute(
                text(
                    """
                    CREATE TABLE IF NOT EXISTS idempotency_records (
                        key TEXT PRIMARY KEY,
                        tool_name TEXT NOT NULL,
                        params_hash TEXT NOT NULL,
                        record_json TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        expires_at REAL
                    )
                    """
                )
            )

    def _ensure_open(self) -> None:
        if self._closed:
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")

    def get(self, key: str) -> IdempotencyRecord | None:
        """Fetch a live record from SQLite, deleting it when expired."""
        now = float(self._clock())
        with self._lock:
            self._ensure_open()
            with self._engine.connect() as conn:
                row = (
                    conn.execute(
                        text(
                            "SELECT record_json, expires_at "
                            "FROM idempotency_records WHERE key = :key"
                        ),
                        {"key": key},
                    )
                    .mappings()
                    .first()
                )
            if row is None:
                return None
            expires_at = row["expires_at"]
            if expires_at is not None and float(expires_at) <= now:
                with self._engine.begin() as conn:
                    conn.execute(
                        text("DELETE FROM idempotency_records WHERE key = :key"),
                        {"key": key},
                    )
                return None
            return IdempotencyRecord.model_validate_json(str(row["record_json"]))

    def put(self, record: IdempotencyRecord) -> None:
        """Upsert a record into SQLite with the configured TTL."""
        record_json = record.model_dump_json()
        expires_at = None if self._ttl_seconds is None else float(self._clock()) + self._ttl_seconds
        with self._lock:
            self._ensure_open()
            with self._engine.begin() as conn:
                conn.execute(
                    text(
                        """
                        INSERT INTO idempotency_records
                            (key, tool_name, params_hash, record_json, created_at, expires_at)
                        VALUES (
                            :key, :tool_name, :params_hash, :record_json,
                            :created_at, :expires_at
                        )
                        ON CONFLICT(key) DO UPDATE SET
                            tool_name = excluded.tool_name,
                            params_hash = excluded.params_hash,
                            record_json = excluded.record_json,
                            created_at = excluded.created_at,
                            expires_at = excluded.expires_at
                        """
                    ),
                    {
                        "key": record.key,
                        "tool_name": record.tool_name,
                        "params_hash": record.params_hash,
                        "record_json": record_json,
                        "created_at": record.created_at.isoformat(),
                        "expires_at": expires_at,
                    },
                )

    def delete(self, key: str) -> bool:
        """Delete one record from SQLite and return whether a row was removed."""
        with self._lock:
            self._ensure_open()
            with self._engine.begin() as conn:
                result = conn.execute(
                    text("DELETE FROM idempotency_records WHERE key = :key"),
                    {"key": key},
                )
                return int(result.rowcount or 0) > 0

    def clear(self) -> None:
        """Delete all idempotency records from SQLite."""
        with self._lock:
            self._ensure_open()
            with self._engine.begin() as conn:
                conn.execute(text("DELETE FROM idempotency_records"))

    def close(self) -> None:
        """Close the underlying database engine."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._engine.dispose()

    def __enter__(self) -> SqliteIdempotencyStore:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        del exc_type, exc, traceback
        self.close()

    def __len__(self) -> int:
        with self._lock:
            self._ensure_open()
            with self._engine.connect() as conn:
                row = conn.execute(text("SELECT COUNT(*) FROM idempotency_records")).first()
            return int(row[0]) if row is not None else 0


__all__ = [
    "IdempotencyRecord",
    "IdempotencyStore",
    "InMemoryIdempotencyStore",
    "SqliteIdempotencyStore",
    "canonical_json",
    "canonical_json_params",
    "compute_idempotency_key",
    "compute_params_hash",
    "compute_value_hash",
]
