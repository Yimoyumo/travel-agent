"""SQLite-backed persistent task runs and run events for background execution."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import Field

from travel_agent.domain.enums import RunKind, RunStatus
from travel_agent.domain.models import DomainModel, new_id, utc_now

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
    """SQLite store for persistent task runs and ordered run events."""

    def __init__(self, path: str | Path = "data/runs.sqlite") -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        with self._lock, self._conn:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=10000")
            self._conn.execute(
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
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_runs_trip_id ON trip_runs(trip_id, created_at)"
            )
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_status ON trip_runs(status)")
            self._conn.execute(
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
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_events_trip_seq ON trip_run_events(trip_id, seq)"
            )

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
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO trip_runs (
                    run_id, trip_id, thread_id, kind, status, current_node,
                    progress, payload_json, error, recoverable, attempt,
                    worker_id, lease_expires_at, heartbeat_at, created_at,
                    started_at, finished_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run.run_id,
                    run.trip_id,
                    run.thread_id,
                    run.kind.value,
                    run.status.value,
                    run.current_node,
                    run.progress,
                    json.dumps(run.payload, ensure_ascii=False, sort_keys=True, default=str),
                    run.error,
                    int(run.recoverable),
                    run.attempt,
                    run.worker_id,
                    run.lease_expires_at,
                    None,
                    run.created_at.isoformat(),
                    None,
                    None,
                    run.updated_at.isoformat(),
                ),
            )
        return run

    def get_run(self, run_id: str) -> TripRun | None:
        """Return one run by id, or ``None`` when absent."""

        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM trip_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        return self._row_to_run(row) if row is not None else None

    def get_latest_run(self, trip_id: str) -> TripRun | None:
        """Return the newest run for a trip."""

        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM trip_runs WHERE trip_id = ? ORDER BY rowid DESC LIMIT 1",
                (trip_id,),
            ).fetchone()
        return self._row_to_run(row) if row is not None else None

    def list_runs(self, trip_id: str, *, limit: int = 50) -> list[TripRun]:
        """Return runs for a trip, newest first."""

        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM trip_runs WHERE trip_id = ? ORDER BY rowid DESC LIMIT ?",
                (trip_id, limit),
            ).fetchall()
        return [self._row_to_run(row) for row in rows]

    def delete_trip(self, trip_id: str) -> int:
        """Delete all runs and run events for a trip; return deleted run count."""

        with self._lock, self._conn:
            self._conn.execute(
                "DELETE FROM trip_run_events WHERE trip_id = ?",
                (trip_id,),
            )
            cursor = self._conn.execute(
                "DELETE FROM trip_runs WHERE trip_id = ?",
                (trip_id,),
            )
        return int(cursor.rowcount or 0)

    def list_recoverable_runs(self) -> list[TripRun]:
        """Return queued or interrupted recoverable runs, oldest first."""

        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM trip_runs
                WHERE recoverable = 1 AND status IN (?, ?)
                ORDER BY rowid ASC
                """,
                (RunStatus.QUEUED.value, RunStatus.INTERRUPTED.value),
            ).fetchall()
        return [self._row_to_run(row) for row in rows]

    def reset_running_runs(self) -> int:
        """Mark runs left in ``running`` state by a previous process interrupted."""

        now = utc_now().isoformat()
        with self._lock, self._conn:
            cursor = self._conn.execute(
                """
                UPDATE trip_runs
                SET status = ?, worker_id = NULL, lease_expires_at = NULL,
                    error = COALESCE(error, ?), updated_at = ?
                WHERE status = ? AND recoverable = 1
                """,
                (
                    RunStatus.INTERRUPTED.value,
                    "进程中断，等待自动恢复",
                    now,
                    RunStatus.RUNNING.value,
                ),
            )
        return int(cursor.rowcount)

    def claim_run(self, run_id: str, *, worker_id: str, lease_seconds: float) -> TripRun | None:
        """Atomically claim a queued/interrupted run and increment its attempt."""

        now = utc_now()
        lease_until = time.time() + lease_seconds
        with self._lock, self._conn:
            cursor = self._conn.execute(
                """
                UPDATE trip_runs
                SET status = ?, worker_id = ?, lease_expires_at = ?,
                    attempt = attempt + 1,
                    started_at = COALESCE(started_at, ?),
                    heartbeat_at = ?, updated_at = ?
                WHERE run_id = ? AND status IN (?, ?) AND recoverable = 1
                """,
                (
                    RunStatus.RUNNING.value,
                    worker_id,
                    lease_until,
                    now.isoformat(),
                    now.isoformat(),
                    now.isoformat(),
                    run_id,
                    RunStatus.QUEUED.value,
                    RunStatus.INTERRUPTED.value,
                ),
            )
            if cursor.rowcount <= 0:
                return None
        return self.get_run(run_id)

    def heartbeat(self, run_id: str, *, worker_id: str, lease_seconds: float) -> None:
        """Refresh the run lease and heartbeat timestamp."""

        now = utc_now()
        with self._lock, self._conn:
            self._conn.execute(
                """
                UPDATE trip_runs
                SET heartbeat_at = ?, lease_expires_at = ?, updated_at = ?
                WHERE run_id = ? AND worker_id = ?
                """,
                (
                    now.isoformat(),
                    time.time() + lease_seconds,
                    now.isoformat(),
                    run_id,
                    worker_id,
                ),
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
        with self._lock, self._conn:
            self._conn.execute(
                """
                UPDATE trip_runs
                SET status = ?, current_node = ?, progress = ?, error = ?,
                    recoverable = ?, updated_at = ?
                WHERE run_id = ?
                """,
                (
                    changes["status"].value,
                    changes["current_node"],
                    float(changes["progress"]),
                    changes["error"],
                    int(bool(changes["recoverable"])),
                    changes["updated_at"].isoformat(),
                    run_id,
                ),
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
        with self._lock, self._conn:
            self._conn.execute(
                """
                UPDATE trip_runs
                SET status = ?, current_node = ?, progress = ?, error = ?,
                    recoverable = ?, worker_id = NULL, lease_expires_at = NULL,
                    finished_at = ?, updated_at = ?
                WHERE run_id = ?
                """,
                (
                    status.value,
                    current_node if current_node is not None else existing.current_node,
                    float(progress if progress is not None else existing.progress),
                    error,
                    int(should_recover),
                    now.isoformat(),
                    now.isoformat(),
                    run_id,
                ),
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
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM trip_run_events WHERE trip_id = ?",
                (trip_id,),
            ).fetchone()
            next_seq = int(row["max_seq"]) + 1 if row is not None else 1
            cursor = self._conn.execute(
                """
                INSERT INTO trip_run_events
                    (run_id, trip_id, seq, event_type, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    trip_id,
                    next_seq,
                    event_type,
                    json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str),
                    now.isoformat(),
                ),
            )
            event_id = int(cursor.lastrowid or 1)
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
            rows = self._conn.execute(
                """
                SELECT * FROM trip_run_events
                WHERE trip_id = ? AND seq > ?
                ORDER BY seq ASC LIMIT ?
                """,
                (trip_id, after_seq, limit),
            ).fetchall()
        return [self._row_to_event(row) for row in rows]

    def close(self) -> None:
        """Close the SQLite connection."""

        with self._lock:
            self._conn.close()

    def _row_to_run(self, row: sqlite3.Row) -> TripRun:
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

    def _row_to_event(self, row: sqlite3.Row) -> TripRunEvent:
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
