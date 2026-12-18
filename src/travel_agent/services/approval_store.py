"""SQLite-backed persistent approval records for ``save-itinerary`` writes."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import Any

from pydantic import BaseModel, Field, field_validator

from travel_agent.domain.enums import ApprovalStatus
from travel_agent.domain.models import DomainModel, utc_now

_UNSET: Any = object()


class ApprovalRecord(DomainModel):
    """One persisted write-approval request and its latest decision."""

    approval_id: str = Field(min_length=1)
    trip_id: str = Field(min_length=1)
    thread_id: str = Field(min_length=1)
    tool_name: str = Field(min_length=1)
    params_hash: str = Field(min_length=1)
    status: ApprovalStatus = ApprovalStatus.PENDING
    response: dict[str, Any] | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @field_validator("response", mode="before")
    @classmethod
    def _coerce_response(cls, value: Any) -> Any:
        return _normalize_response(value)


def _normalize_response(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, Mapping):
        rendered: dict[str, Any] = {}
        for key, item in value.items():
            if isinstance(item, BaseModel):
                rendered[str(key)] = item.model_dump(mode="json")
            else:
                rendered[str(key)] = item
        return rendered
    raise TypeError(f"unsupported approval response type: {type(value).__name__}")


class ApprovalStore:
    """SQLite store for approvals that survives process restarts.

    Only approvals persisted in this store can pass the gateway approval
    verifier. Missing, pending, rejected, cancelled or parameter-mismatched
    records fail closed.
    """

    def __init__(self, path: str | Path = "data/approvals.sqlite") -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        with self._lock, self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS approvals (
                    approval_id TEXT PRIMARY KEY,
                    trip_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    params_hash TEXT NOT NULL,
                    status TEXT NOT NULL,
                    response_json TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_approvals_trip_id ON approvals(trip_id)"
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS trip_threads (
                    trip_id TEXT PRIMARY KEY,
                    thread_id TEXT NOT NULL
                )
                """
            )

    def create(
        self,
        record: ApprovalRecord | Mapping[str, Any] | None = None,
        **fields: Any,
    ) -> ApprovalRecord:
        """Insert a new approval record and return the persisted value."""

        if isinstance(record, ApprovalRecord):
            payload: dict[str, Any] = record.model_dump(mode="python")
            payload.update(fields)
        elif isinstance(record, Mapping):
            payload = dict(record)
            payload.update(fields)
        elif record is None:
            payload = dict(fields)
        else:
            raise TypeError(f"unsupported approval record type: {type(record).__name__}")
        if "response" in payload:
            payload["response"] = _normalize_response(payload["response"])
        parsed = ApprovalRecord.model_validate(payload)
        with self._lock, self._conn:
            try:
                self._conn.execute(
                    """
                    INSERT INTO approvals (
                        approval_id, trip_id, thread_id, tool_name, params_hash,
                        status, response_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        parsed.approval_id,
                        parsed.trip_id,
                        parsed.thread_id,
                        parsed.tool_name,
                        parsed.params_hash,
                        parsed.status.value,
                        json.dumps(parsed.response, ensure_ascii=False, sort_keys=True)
                        if parsed.response is not None
                        else None,
                        parsed.created_at.isoformat(),
                        parsed.updated_at.isoformat(),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"approval already exists: {parsed.approval_id}") from exc
        return parsed

    def get(self, approval_id: str) -> ApprovalRecord | None:
        """Fetch one approval record by id, or ``None`` when not stored."""

        with self._lock:
            row = self._conn.execute(
                """
                SELECT approval_id, trip_id, thread_id, tool_name, params_hash,
                       status, response_json, created_at, updated_at
                FROM approvals WHERE approval_id = ?
                """,
                (approval_id,),
            ).fetchone()
        if row is None:
            return None
        return self._row_to_record(row)

    def update(
        self,
        approval_id: str | ApprovalRecord,
        *,
        status: ApprovalStatus | str | None = None,
        response: Any = _UNSET,
        **fields: Any,
    ) -> ApprovalRecord:
        """Update the status/response (or other mutable fields) of a record."""

        if isinstance(approval_id, ApprovalRecord):
            record_id = approval_id.approval_id
            changes: dict[str, Any] = approval_id.model_dump(mode="python")
            changes.pop("approval_id", None)
            changes.pop("created_at", None)
            if status is not None:
                changes["status"] = status
            if response is not _UNSET:
                changes["response"] = response
            changes.update(fields)
            existing = self.get(record_id)
        else:
            record_id = approval_id
            existing = self.get(record_id)
            changes = dict(fields)
            if status is not None:
                changes["status"] = status
            if response is not _UNSET:
                changes["response"] = response
        if existing is None:
            raise KeyError(f"approval not found: {record_id}")

        if "response" in changes:
            changes["response"] = _normalize_response(changes["response"])
        if "status" in changes:
            changes["status"] = ApprovalStatus(changes["status"])
        allowed = {
            "trip_id",
            "thread_id",
            "tool_name",
            "params_hash",
            "status",
            "response",
        }
        merged = existing.model_dump(mode="python")
        for key, value in changes.items():
            if key in allowed:
                merged[key] = value
        merged["updated_at"] = utc_now()
        updated = ApprovalRecord.model_validate(merged)
        with self._lock, self._conn:
            self._conn.execute(
                """
                UPDATE approvals SET
                    trip_id = ?, thread_id = ?, tool_name = ?, params_hash = ?,
                    status = ?, response_json = ?, updated_at = ?
                WHERE approval_id = ?
                """,
                (
                    updated.trip_id,
                    updated.thread_id,
                    updated.tool_name,
                    updated.params_hash,
                    updated.status.value,
                    json.dumps(updated.response, ensure_ascii=False, sort_keys=True)
                    if updated.response is not None
                    else None,
                    updated.updated_at.isoformat(),
                    updated.approval_id,
                ),
            )
        return updated

    def register_trip_thread(self, trip_id: str, thread_id: str) -> None:
        """Persist the thread id used for a trip so restarts can recover it."""

        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO trip_threads (trip_id, thread_id) VALUES (?, ?)
                ON CONFLICT(trip_id) DO UPDATE SET thread_id = excluded.thread_id
                """,
                (trip_id, thread_id),
            )

    def get_thread_id(self, trip_id: str) -> str | None:
        """Return the persisted thread id for a trip, defaulting to trip id."""

        with self._lock:
            row = self._conn.execute(
                "SELECT thread_id FROM trip_threads WHERE trip_id = ?",
                (trip_id,),
            ).fetchone()
        if row is None:
            return None
        return str(row[0])

    def list_trip_threads(self) -> list[tuple[str, str]]:
        """Return all registered ``(trip_id, thread_id)`` pairs, newest first."""

        with self._lock:
            rows = self._conn.execute(
                "SELECT trip_id, thread_id FROM trip_threads ORDER BY rowid DESC"
            ).fetchall()
        return [(str(row[0]), str(row[1])) for row in rows]

    def delete_trip(self, trip_id: str) -> str | None:
        """Delete a trip registration and all its approvals; return its thread id."""

        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT thread_id FROM trip_threads WHERE trip_id = ?",
                (trip_id,),
            ).fetchone()
            self._conn.execute("DELETE FROM approvals WHERE trip_id = ?", (trip_id,))
            self._conn.execute("DELETE FROM trip_threads WHERE trip_id = ?", (trip_id,))
        return str(row[0]) if row is not None else None

    def list_for_trip(self, trip_id: str) -> list[ApprovalRecord]:
        """Return all approvals for one trip in creation order."""

        with self._lock:
            rows = self._conn.execute(
                """
                SELECT approval_id, trip_id, thread_id, tool_name, params_hash,
                       status, response_json, created_at, updated_at
                FROM approvals WHERE trip_id = ?
                ORDER BY created_at ASC, approval_id ASC
                """,
                (trip_id,),
            ).fetchall()
        return [self._row_to_record(row) for row in rows]

    def is_approved(self, approval_id: str) -> bool:
        """Return whether ``approval_id`` exists and is currently approved."""

        record = self.get(approval_id)
        return record is not None and record.status is ApprovalStatus.APPROVED

    def _row_to_record(self, row: tuple[Any, ...]) -> ApprovalRecord:
        response_raw = row[6]
        response = json.loads(str(response_raw)) if response_raw else None
        return ApprovalRecord.model_validate(
            {
                "approval_id": row[0],
                "trip_id": row[1],
                "thread_id": row[2],
                "tool_name": row[3],
                "params_hash": row[4],
                "status": row[5],
                "response": response,
                "created_at": row[7],
                "updated_at": row[8],
            }
        )

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> ApprovalStore:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        del exc_type, exc, traceback
        self.close()


__all__ = ["ApprovalRecord", "ApprovalStore"]
