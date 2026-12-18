"""SQLAlchemy engine helpers for SQLite-backed service stores."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.pool import StaticPool


def create_sqlite_engine(path: str | Path, *, busy_timeout_ms: int = 10000) -> Engine:
    """Create a thread-safe SQLAlchemy engine for one SQLite database."""

    location = str(path)
    timeout_seconds = busy_timeout_ms / 1000.0
    if location == ":memory:":
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
    else:
        db_path = Path(location).resolve()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(
            f"sqlite:///{db_path.as_posix()}",
            connect_args={"check_same_thread": False, "timeout": timeout_seconds},
        )

    @event.listens_for(engine, "connect")
    def _configure_sqlite(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
        if location != ":memory:":
            cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()

    return engine


__all__ = ["create_sqlite_engine"]
