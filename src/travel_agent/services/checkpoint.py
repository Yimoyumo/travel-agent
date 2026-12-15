"""SQLite checkpointer helper with configurable database path."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver


def open_sqlite_checkpointer(path: str | Path) -> tuple[SqliteSaver, sqlite3.Connection]:
    """Open a persistent SqliteSaver and return it with its owned connection."""

    location = str(path)
    if location != ":memory:":
        Path(location).parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(location, check_same_thread=False)
    return SqliteSaver(connection), connection


__all__ = ["open_sqlite_checkpointer"]
