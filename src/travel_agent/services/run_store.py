"""SQLAlchemy-backed persistent task runs and run events for background execution."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import Field
from sqlalchemy import text

from travel_agent.domain.enums import RunKind, RunStatus
from travel_agent.domain.models import DomainModel, new_id, utc_now
from travel_agent.services.database import create_sqlite_engine

_UNSET: Any = object()


class TripRun(DomainModel):
    """One persisted background trip execution run."""

    run_id: str = Field(default_factory=lambda: new_id("run"), min_length=1)
    trip_id: str = Field(min_length=1)
    thread_id: str = Field(min_length=1)
    kind: RunKind
    status: RunStatus = RunStatus.QUEUED
    current_node: str | None = None
    progress: float = Field(default=0.0, ge=0.0, le=1.0)
    payload: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    recoverable: bool = True
    attempt: int = Field(default=0, ge=0)
    worker_id: str | None = None
    lease_expires_at: float | None = None
    heartbeat_at: datetime | None = None
    created_at: datetime = Field(default_factory=utc_now)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    updated_at: datetime = Field(default_factory=utc_now)


class TripRunEvent(DomainModel):
    """One persisted execution event for SSE replay."""

    id: int = Field(ge=1)
    run_id: str = Field(min_length=1)
    trip_id: str = Field(min_length=1)
    seq: int = Field(ge=1)
    event_type: str = Field(min_length=1)
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utc_now)


class TripRunStore:
    """SQLAlchemy-backed store for persistent task runs and ordered run events."""

    def __init__(self, path: str | Path = "data/runs.sqlite") -> None:
        self.path = str(path)
        self._lock = threading.RLock()
        self._closed = False
        self._engine = create_sqlite_engine(self.path)
        with self._lock, self._engine.begin() as conn:
            conn.execute(
                text(
                    """
                    CREATE TABLE IF NOT EXISTS trip_runs (
                        run_id TEXT PRIMARY KEY,
                        trip_id TEXT NOT NULL,
                        thread_id TEXT NOT NULL,
                        kind TEXT NOT NULL,
                        status TEXT NOT NULL,
                        current_node TEXT,
                        progress REAL NOT NULL DEFAULT 0,
                        payload_json TEXT NOT NULL,
                        error TEXT,
                        recoverable INTEGER NOT NULL DEFAULT 1,
                        attempt INTEGER NOT NULL DEFAULT 0,
                        worker_id TEXT,
                        lease_expires_at REAL,
                        heartbeat_at TEXT,
                        created_at TEXT NOT NULL,
                        started_at TEXT,
                        finished_at TEXT,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS idx_runs_trip_id ON trip_runs(trip_id, created_at)"
                )
            )
            conn.execute(text("CREATE INDEX IF NOT EXISTS idx_runs_status ON trip_runs(status)"))
            conn.execute(
                text(
                    """
                    CREATE TABLE IF NOT EXISTS trip_run_events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        run_id TEXT NOT NULL,
                        trip_id TEXT NOT NULL,
                        seq INTEGER NOT NULL,
                        event_type TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        UNIQUE(trip_id, seq)
                    )
                    """
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS idx_events_trip_seq "
                    "ON trip_run_events(trip_id, seq)"
                )
            )

    def _ensure_open(self) -> None:
        if self._closed:
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")

    def create_run(
        self,
        *,
        trip_id: str,
        thread_id: str,
        kind: RunKind,
        payload: dict[str, Any],
        recoverable: bool = True,
    ) -> TripRun:
        """Persist a new queued run and return it."""

        now = utc_now()
        run = TripRun(
            trip_id=trip_id,
            thread_id=thread_id,
            kind=kind,
            payload=payload,
            recoverable=recoverable,
            created_at=now,
            updated_at=now,
        )
        with self._lock:
            self._ensure_open()
            with self._engine.begin() as conn:
                conn.execute(
                    text(
                        """
                        INSERT INTO trip_runs (
                            run_id, trip_id, thread_id, kind, status, current_node,
                            progress, payload_json, error, recoverable, attempt,
                            worker_id, lease_expires_at, heartbeat_at, created_at,
                            started_at, finished_at, updated_at
                        ) VALUES (
                            :run_id, :trip_id, :thread_id, :kind, :status, :current_node,
                            :progress, :payload_json, :error, :recoverable, :attempt,
                            :worker_id, :lease_expires_at, :heartbeat_at, :created_at,
                            :started_at, :finished_at, :updated_at
                        )
                        """
                    ),
                    {
                        "run_id": run.run_id,
                        "trip_id": run.trip_id,
                        "thread_id": run.thread_id,
                        "kind": run.kind.value,
                        "status": run.status.value,
                        "current_node": run.current_node,
                        "progress": run.progress,
                        "payload_json": json.dumps(
                            run.payload,
                            ensure_ascii=False,
                            sort_keys=True,
                            default=str,
                        ),
                        "error": run.error,
                        "recoverable": int(run.recoverable),
                        "attempt": run.attempt,
                        "worker_id": run.worker_id,
                        "lease_expires_at": run.lease_expires_at,
                        "heartbeat_at": None,
                        "created_at": run.created_at.isoformat(),
                        "started_at": None,
                        "finished_at": None,
                        "updated_at": run.updated_at.isoformat(),
                    },
                )
        return run

    def get_run(self, run_id: str) -> TripRun | None:
        """Return one run by id, or ``None`` when absent."""

        with self._lock:
            self._ensure_open()
            with self._engine.connect() as conn:
                row = (
                    conn.execute(
                        text("SELECT * FROM trip_runs WHERE run_id = :run_id"),
                        {"run_id": run_id},
                    )
                    .mappings()
                    .first()
                )
        return self._row_to_run(row) if row is not None else None

    def get_latest_run(self, trip_id: str) -> TripRun | None:
        """Return the newest run for a trip."""

        with self._lock:
            self._ensure_open()
            with self._engine.connect() as conn:
                row = (
                    conn.execute(
                        text(
                            "SELECT * FROM trip_runs WHERE trip_id = :trip_id "
                            "ORDER BY rowid DESC LIMIT 1"
                        ),
                        {"trip_id": trip_id},
                    )
                    .mappings()
                    .first()
                )
        return self._row_to_run(row) if row is not None else None

    def list_runs(self, trip_id: str, *, limit: int = 50) -> list[TripRun]:
        """Return runs for a trip, newest first."""

        with self._lock:
            self._ensure_open()
            with self._engine.connect() as conn:
                rows = (
                    conn.execute(
                        text(
                            "SELECT * FROM trip_runs WHERE trip_id = :trip_id "
                            "ORDER BY rowid DESC LIMIT :limit"
                        ),
                        {"trip_id": trip_id, "limit": limit},
                    )
                    .mappings()
                    .all()
                )
        return [self._row_to_run(row) for row in rows]

    def delete_trip(self, trip_id: str) -> int:
        """Delete all runs and run events for a trip; return deleted run count."""

        with self._lock:
            self._ensure_open()
            with self._engine.begin() as conn:
                conn.execute(
                    text("DELETE FROM trip_run_events WHERE trip_id = :trip_id"),
                    {"trip_id": trip_id},
                )
                result = conn.execute(
                    text("DELETE FROM trip_runs WHERE trip_id = :trip_id"),
                    {"trip_id": trip_id},
                )
                return int(result.rowcount or 0)

    def list_recoverable_runs(self) -> list[TripRun]:
        """Return queued or interrupted recoverable runs, oldest first."""

        with self._lock:
            self._ensure_open()
            with self._engine.connect() as conn:
                rows = (
                    conn.execute(
                        text(
                            """
                            SELECT * FROM trip_runs
                            WHERE recoverable = 1 AND status IN (:queued, :interrupted)
                            ORDER BY rowid ASC
                            """
                        ),
                        {
                            "queued": RunStatus.QUEUED.value,
                            "interrupted": RunStatus.INTERRUPTED.value,
                        },
                    )
                    .mappings()
                    .all()
                )
        return [self._row_to_run(row) for row in rows]

    def reset_running_runs(self) -> int:
        """Mark runs left in ``running`` state by a previous process interrupted."""

        now = utc_now().isoformat()
        with self._lock:
            self._ensure_open()
            with self._engine.begin() as conn:
                result = conn.execute(
                    text(
                        """
                        UPDATE trip_runs
                        SET status = :interrupted, worker_id = NULL,
                            lease_expires_at = NULL,
                            error = COALESCE(error, :message), updated_at = :now
                        WHERE status = :running AND recoverable = 1
                        """
                    ),
                    {
                        "interrupted": RunStatus.INTERRUPTED.value,
                        "message": "进程中断，等待自动恢复",
                        "now": now,
                        "running": RunStatus.RUNNING.value,
                    },
                )
                return int(result.rowcount or 0)

    def claim_run(
        self,
        run_id: str,
        *,
        worker_id: str,
        lease_seconds: float,
    ) -> TripRun | None:
        """Atomically claim a queued/interrupted run and increment its attempt."""

        now = utc_now()
        lease_until = time.time() + lease_seconds
        with self._lock:
            self._ensure_open()
            with self._engine.begin() as conn:
                result = conn.execute(
                    text(
                        """
                        UPDATE trip_runs
                        SET status = :running, worker_id = :worker_id,
                            lease_expires_at = :lease_expires_at,
                            attempt = attempt + 1,
                            started_at = COALESCE(started_at, :started_at),
                            heartbeat_at = :heartbeat_at, updated_at = :updated_at
                        WHERE run_id = :run_id
                          AND status IN (:queued, :interrupted)
                          AND recoverable = 1
                        """
                    ),
                    {
                        "running": RunStatus.RUNNING.value,
                        "worker_id": worker_id,
                        "lease_expires_at": lease_until,
                        "started_at": now.isoformat(),
                        "heartbeat_at": now.isoformat(),
                        "updated_at": now.isoformat(),
                        "run_id": run_id,
                        "queued": RunStatus.QUEUED.value,
                        "interrupted": RunStatus.INTERRUPTED.value,
                    },
                )
                if int(result.rowcount or 0) <= 0:
                    return None
        return self.get_run(run_id)

    def heartbeat(self, run_id: str, *, worker_id: str, lease_seconds: float) -> None:
        """Refresh the run lease and heartbeat timestamp."""

        now = utc_now()
        with self._lock:
            self._ensure_open()
            with self._engine.begin() as conn:
                conn.execute(
                    text(
                        """
                        UPDATE trip_runs
                        SET heartbeat_at = :heartbeat_at,
                            lease_expires_at = :lease_expires_at, updated_at = :updated_at
                        WHERE run_id = :run_id AND worker_id = :worker_id
                        """
                    ),
                    {
                        "heartbeat_at": now.isoformat(),
                        "lease_expires_at": time.time() + lease_seconds,
                        "updated_at": now.isoformat(),
                        "run_id": run_id,
                        "worker_id": worker_id,
                    },
                )

    def update_run(
        self,
        run_id: str,
        *,
        status: RunStatus | None = None,
        current_node: str | None | Any = _UNSET,
        progress: float | None = None,
        error: str | None | Any = _UNSET,
        recoverable: bool | None = None,
    ) -> TripRun | None:
        """Update mutable fields on a persisted run."""

        existing = self.get_run(run_id)
        if existing is None:
            return None
        changes: dict[str, Any] = {
            "status": status or existing.status,
            "current_node": existing.current_node,
            "progress": progress if progress is not None else existing.progress,
            "error": existing.error,
            "recoverable": (recoverable if recoverable is not None else existing.recoverable),
            "updated_at": utc_now(),
        }
        if current_node is not _UNSET:
            changes["current_node"] = current_node
        if error is not _UNSET:
            changes["error"] = error
        with self._lock:
            self._ensure_open()
            with self._engine.begin() as conn:
                conn.execute(
                    text(
                        """
                        UPDATE trip_runs
                        SET status = :status, current_node = :current_node,
                            progress = :progress, error = :error,
                            recoverable = :recoverable, updated_at = :updated_at
                        WHERE run_id = :run_id
                        """
                    ),
                    {
                        "status": changes["status"].value,
                        "current_node": changes["current_node"],
                        "progress": float(changes["progress"]),
                        "error": changes["error"],
                        "recoverable": int(bool(changes["recoverable"])),
                        "updated_at": changes["updated_at"].isoformat(),
                        "run_id": run_id,
                    },
                )
        return self.get_run(run_id)

    def finish_run(
        self,
        run_id: str,
        *,
        status: RunStatus,
        current_node: str | None = None,
        progress: float | None = None,
        error: str | None = None,
        recoverable: bool | None = None,
    ) -> TripRun | None:
        """Mark a run finished/terminal or waiting for user input."""

        existing = self.get_run(run_id)
        if existing is None:
            return None
        now = utc_now()
        should_recover = (
            recoverable
            if recoverable is not None
            else status in {RunStatus.INTERRUPTED, RunStatus.QUEUED}
        )
        with self._lock:
            self._ensure_open()
            with self._engine.begin() as conn:
                conn.execute(
                    text(
                        """
                        UPDATE trip_runs
                        SET status = :status, current_node = :current_node,
                            progress = :progress, error = :error,
                            recoverable = :recoverable, worker_id = NULL,
                            lease_expires_at = NULL, finished_at = :finished_at,
                            updated_at = :updated_at
                        WHERE run_id = :run_id
                        """
                    ),
                    {
                        "status": status.value,
                        "current_node": (
                            current_node if current_node is not None else existing.current_node
                        ),
                        "progress": float(progress if progress is not None else existing.progress),
                        "error": error,
                        "recoverable": int(should_recover),
                        "finished_at": now.isoformat(),
                        "updated_at": now.isoformat(),
                        "run_id": run_id,
                    },
                )
        return self.get_run(run_id)

    def append_event(
        self,
        *,
        run_id: str,
        trip_id: str,
        event_type: str,
        payload: dict[str, Any],
    ) -> TripRunEvent:
        """Append one ordered event for a trip and return the persisted record."""

        now = utc_now()
        with self._lock:
            self._ensure_open()
            with self._engine.begin() as conn:
                row = conn.execute(
                    text(
                        "SELECT COALESCE(MAX(seq), 0) AS max_seq "
                        "FROM trip_run_events WHERE trip_id = :trip_id"
                    ),
                    {"trip_id": trip_id},
                ).first()
                next_seq = int(row[0]) + 1 if row is not None else 1
                conn.execute(
                    text(
                        """
                        INSERT INTO trip_run_events
                            (run_id, trip_id, seq, event_type, payload_json, created_at)
                        VALUES (
                            :run_id, :trip_id, :seq, :event_type,
                            :payload_json, :created_at
                        )
                        """
                    ),
                    {
                        "run_id": run_id,
                        "trip_id": trip_id,
                        "seq": next_seq,
                        "event_type": event_type,
                        "payload_json": json.dumps(
                            payload,
                            ensure_ascii=False,
                            sort_keys=True,
                            default=str,
                        ),
                        "created_at": now.isoformat(),
                    },
                )
                id_row = conn.execute(text("SELECT last_insert_rowid()")).first()
                event_id = int(id_row[0]) if id_row is not None else 1
        return TripRunEvent(
            id=event_id,
            run_id=run_id,
            trip_id=trip_id,
            seq=next_seq,
            event_type=event_type,
            payload=payload,
            created_at=now,
        )

    def list_events(
        self,
        trip_id: str,
        *,
        after_seq: int = 0,
        limit: int = 500,
    ) -> list[TripRunEvent]:
        """Return persisted events for a trip after ``after_seq`` in order."""

        with self._lock:
            self._ensure_open()
            with self._engine.connect() as conn:
                rows = (
                    conn.execute(
                        text(
                            """
                            SELECT * FROM trip_run_events
                            WHERE trip_id = :trip_id AND seq > :after_seq
                            ORDER BY seq ASC LIMIT :limit
                            """
                        ),
                        {
                            "trip_id": trip_id,
                            "after_seq": after_seq,
                            "limit": limit,
                        },
                    )
                    .mappings()
                    .all()
                )
        return [self._row_to_event(row) for row in rows]

    def close(self) -> None:
        """Close the database engine."""

        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._engine.dispose()

    def _row_to_run(self, row: Mapping[Any, Any]) -> TripRun:
        payload_raw = row["payload_json"]
        return TripRun.model_validate(
            {
                "run_id": row["run_id"],
                "trip_id": row["trip_id"],
                "thread_id": row["thread_id"],
                "kind": row["kind"],
                "status": row["status"],
                "current_node": row["current_node"],
                "progress": row["progress"],
                "payload": json.loads(str(payload_raw)) if payload_raw else {},
                "error": row["error"],
                "recoverable": bool(row["recoverable"]),
                "attempt": row["attempt"],
                "worker_id": row["worker_id"],
                "lease_expires_at": row["lease_expires_at"],
                "heartbeat_at": row["heartbeat_at"],
                "created_at": row["created_at"],
                "started_at": row["started_at"],
                "finished_at": row["finished_at"],
                "updated_at": row["updated_at"],
            }
        )

    def _row_to_event(self, row: Mapping[Any, Any]) -> TripRunEvent:
        payload_raw = row["payload_json"]
        return TripRunEvent.model_validate(
            {
                "id": row["id"],
                "run_id": row["run_id"],
                "trip_id": row["trip_id"],
                "seq": row["seq"],
                "event_type": row["event_type"],
                "payload": json.loads(str(payload_raw)) if payload_raw else {},
                "created_at": row["created_at"],
            }
        )


__all__ = ["TripRun", "TripRunEvent", "TripRunStore"]
