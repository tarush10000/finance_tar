"""Short-lived in-memory TTL cache and in-flight request deduplication."""

import asyncio
import time
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple, TypeVar

T = TypeVar("T")


class TTLCache:
    """Simple in-memory TTL cache for quotes and summary responses."""

    def __init__(self, default_ttl_seconds: int = 60) -> None:
        self.default_ttl = default_ttl_seconds
        self._store: Dict[str, Tuple[float, Any]] = {}

    def get(self, key: str) -> Optional[Any]:
        entry = self._store.get(key)
        if not entry:
            return None
        expires_at, value = entry
        if time.monotonic() > expires_at:
            self._store.pop(key, None)
            return None
        return value

    def set(self, key: str, value: Any, ttl_seconds: Optional[int] = None) -> None:
        ttl = ttl_seconds if ttl_seconds is not None else self.default_ttl
        self._store[key] = (time.monotonic() + ttl, value)

    def invalidate(self, prefix: str = "") -> None:
        if not prefix:
            self._store.clear()
            return
        keys = [k for k in self._store if k.startswith(prefix)]
        for k in keys:
            self._store.pop(k, None)


class RequestDeduplicator:
    """Coalesces simultaneous async requests for the same key into one in-flight call."""

    def __init__(self) -> None:
        self._in_flight: Dict[str, asyncio.Future[Any]] = {}
        self._lock = asyncio.Lock()

    async def coalesce(self, key: str, factory: Callable[[], Awaitable[T]]) -> T:
        async with self._lock:
            existing = self._in_flight.get(key)
            if existing is not None:
                return await existing
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[T] = loop.create_future()
            self._in_flight[key] = fut

        try:
            result = await factory()
            if not fut.done():
                fut.set_result(result)
            return result
        except Exception as exc:
            if not fut.done():
                fut.set_exception(exc)
            raise
        finally:
            async with self._lock:
                self._in_flight.pop(key, None)
