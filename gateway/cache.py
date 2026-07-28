"""Response cache — the single biggest LLM cost lever.

v1 is an exact-match cache: identical (model, messages, params) → cached
response, with TTL and LRU eviction. Deterministic, zero dependencies, and
typically kills 20–60% of spend on repetitive production traffic.

Project #2 in the portfolio (Semantic Cache) swaps the key function for an
embedding-similarity lookup — the interface below is deliberately shaped so
that drops in without touching the router.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Sequence

from .schemas import Message, ProviderResult


def cache_key(model: str, messages: Sequence[Message], max_tokens: int | None,
              temperature: float | None) -> str:
    """Stable hash of everything that can change the answer."""
    payload = {
        "model": model,
        "messages": [{"role": m.role, "content": m.content} for m in messages],
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


@dataclass
class _Entry:
    result: ProviderResult
    expires_at: float


class ResponseCache:
    """Thread-safe TTL + LRU cache with hit/miss accounting."""

    def __init__(self, *, ttl_seconds: int = 900, max_entries: int = 5000,
                 enabled: bool = True):
        self.ttl = ttl_seconds
        self.max_entries = max_entries
        self.enabled = enabled
        self._data: OrderedDict[str, _Entry] = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, key: str) -> ProviderResult | None:
        if not self.enabled:
            return None
        now = time.time()
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                self.misses += 1
                return None
            if entry.expires_at < now:
                del self._data[key]
                self.misses += 1
                return None
            self._data.move_to_end(key)       # LRU touch
            self.hits += 1
            return entry.result

    def set(self, key: str, result: ProviderResult) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._data[key] = _Entry(result=result, expires_at=time.time() + self.ttl)
            self._data.move_to_end(key)
            while len(self._data) > self.max_entries:
                self._data.popitem(last=False)   # evict least-recently-used

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    @property
    def hit_rate(self) -> float:
        total = self.hits + self.misses
        return (self.hits / total) if total else 0.0

    def stats(self) -> dict:
        return {
            "enabled": self.enabled,
            "entries": len(self._data),
            "hits": self.hits,
            "misses": self.misses,
            "hit_rate": round(self.hit_rate, 4),
            "ttl_seconds": self.ttl,
        }
