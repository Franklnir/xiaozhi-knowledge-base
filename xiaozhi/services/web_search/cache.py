"""Thread-safe bounded in-memory TTL caches for web search and article excerpts."""

import time
from collections import OrderedDict
from copy import deepcopy
from threading import RLock
from typing import Any, Callable

SEARCH_CACHE_TTL_SECONDS = 600  # 10 menit untuk pencarian web umum
NEWS_CACHE_TTL_SECONDS = 240    # 4 menit jika hasil memuat berita segar
ARTICLE_CACHE_TTL_SECONDS = 900 # 15 menit untuk isi artikel bersih per URL


class TTLCache:
    """Small LRU+TTL cache that keeps memory strictly bounded."""

    def __init__(
        self,
        max_entries: int = 128,
        default_ttl: float = SEARCH_CACHE_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_entries = max(1, int(max_entries))
        self.default_ttl = max(1.0, float(default_ttl))
        self._clock = clock
        self._lock = RLock()
        self._items: OrderedDict[str, tuple[float, Any]] = OrderedDict()

    def get(self, key: str) -> Any | None:
        now = self._clock()
        with self._lock:
            entry = self._items.get(key)
            if entry is None:
                return None
            expires_at, value = entry
            if now >= expires_at:
                self._items.pop(key, None)
                return None
            self._items.move_to_end(key)
            return deepcopy(value)

    def set(self, key: str, value: Any, ttl: float | None = None) -> None:
        effective_ttl = self.default_ttl if ttl is None else max(1.0, float(ttl))
        expires_at = self._clock() + effective_ttl
        stored = deepcopy(value)
        with self._lock:
            self._items[key] = (expires_at, stored)
            self._items.move_to_end(key)
            self._prune_locked(self._clock())

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def __len__(self) -> int:
        with self._lock:
            self._prune_locked(self._clock())
            return len(self._items)

    def _prune_locked(self, now: float) -> None:
        expired = [k for k, (exp, _) in self._items.items() if now >= exp]
        for key in expired:
            self._items.pop(key, None)
        while len(self._items) > self.max_entries:
            self._items.popitem(last=False)


search_cache = TTLCache(max_entries=128, default_ttl=SEARCH_CACHE_TTL_SECONDS)
article_cache = TTLCache(max_entries=64, default_ttl=ARTICLE_CACHE_TTL_SECONDS)


def clear_web_search_caches() -> None:
    """Clear both in-memory web search caches."""
    search_cache.clear()
    article_cache.clear()
