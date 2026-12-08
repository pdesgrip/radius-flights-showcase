"""Caching layer.

Two things are slow and worth caching, with very different lifetimes:

* **Drive times** rarely change — the road from your house to Schiphol is the
  same next month. Long TTL. Caching these makes the airport board feel
  instant when you drag the radius slider, because you re-filter a known list
  instead of re-calling Openrouteservice.
* **Flight fares** move, but this is a comparison tool, not a booking
  engine: a quarter of an hour is long enough that a session of slider
  nudges, filter changes and a second look never spends the provider's
  search quota twice on the same question, and the prices shown were
  already refreshed from the single-offer GET when the search ran.

The ``Cache`` protocol is the seam for the future. Today the only backend is
``MemoryCache`` (per-process, clears on restart — fine for development). When
you deploy, a ``RedisCache`` implementing the same three methods drops in with
no change to any call site; pick it via an env var in ``get_cache()``.
"""

from __future__ import annotations

import time
from threading import Lock
from typing import Any, Protocol


class Cache(Protocol):
    def get(self, key: str) -> Any | None: ...
    def set(self, key: str, value: Any, ttl_seconds: int) -> None: ...
    def clear(self) -> None: ...


class MemoryCache(Cache):
    """Thread-safe in-process TTL cache with a size cap. Good for one machine.

    The cap stops unbounded growth (every unique location/route otherwise
    accumulates for its TTL). Eviction: expired entries first, then oldest
    inserted — dicts preserve insertion order, which is good enough here."""

    def __init__(self, max_entries: int = 2048) -> None:
        self._store: dict[str, tuple[float, Any]] = {}
        self._lock = Lock()
        self._max = max_entries

    def get(self, key: str) -> Any | None:
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return None
            expires_at, value = entry
            if time.monotonic() >= expires_at:
                del self._store[key]
                return None
            return value

    def set(self, key: str, value: Any, ttl_seconds: int) -> None:
        with self._lock:
            if len(self._store) >= self._max and key not in self._store:
                now = time.monotonic()
                expired = [k for k, (exp, _) in self._store.items() if exp <= now]
                for k in expired:
                    del self._store[k]
                while len(self._store) >= self._max:
                    del self._store[next(iter(self._store))]  # oldest inserted
            self._store[key] = (time.monotonic() + ttl_seconds, value)

    def clear(self) -> None:
        with self._lock:
            self._store.clear()


# --- TTLs (seconds) -------------------------------------------------------
DRIVE_TIME_TTL = 60 * 60 * 24 * 7   # a week; roads don't move
FLIGHT_TTL = 60 * 15                # fifteen minutes; a comparison tool, and the quota is 10 searches a minute


_cache: Cache | None = None


def get_cache() -> Cache:
    """The process-wide cache. Swap MemoryCache for RedisCache here later."""
    global _cache
    if _cache is None:
        _cache = MemoryCache()
    return _cache
