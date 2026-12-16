"""In-memory TTL cache used by the tool gateway for read-only tool results."""

from __future__ import annotations

import copy
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass(slots=True)
class CacheEntry:
    """Stored cache value with its monotonic expiry timestamp."""

    value: Any
    created_at: float
    expires_at: float


class TTLCache:
    """Small thread-safe LRU TTL cache with an injectable clock."""

    def __init__(
        self,
        *,
        max_entries: int = 1024,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1")
        self._max_entries = max_entries
        self._clock = clock
        self._entries: OrderedDict[str, CacheEntry] = OrderedDict()
        self._lock = threading.Lock()

    def _now(self) -> float:
        return float(self._clock())

    def _evict_locked(self, now: float) -> None:
        expired = [key for key, entry in self._entries.items() if entry.expires_at <= now]
        for key in expired:
            del self._entries[key]
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)

    def get_entry(self, key: str) -> CacheEntry | None:
        """Return a defensive copy of a live entry, or None when absent/expired."""

        now = self._now()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if entry.expires_at <= now:
                del self._entries[key]
                return None
            self._entries.move_to_end(key)
            return CacheEntry(
                value=copy.deepcopy(entry.value),
                created_at=entry.created_at,
                expires_at=entry.expires_at,
            )

    def get(self, key: str) -> Any | None:
        """Return the cached value for ``key``, or None when absent or expired."""
        entry = self.get_entry(key)
        return None if entry is None else entry.value

    def set(self, key: str, value: Any, ttl_seconds: float) -> None:
        """Store a value when ttl_seconds is positive; non-positive TTL is a no-op."""

        if ttl_seconds <= 0:
            return
        now = self._now()
        with self._lock:
            self._entries[key] = CacheEntry(
                value=copy.deepcopy(value),
                created_at=now,
                expires_at=now + ttl_seconds,
            )
            self._entries.move_to_end(key)
            self._evict_locked(now)

    def invalidate(self, key: str) -> bool:
        """Remove one entry and return whether it was present."""
        with self._lock:
            return self._entries.pop(key, None) is not None

    def clear(self) -> None:
        """Remove all cache entries."""
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        now = self._now()
        with self._lock:
            self._evict_locked(now)
            return len(self._entries)
