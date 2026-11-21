"""Opt-in embedding cache. No input text is retained in cache keys or receipts."""

from collections import OrderedDict
from dataclasses import dataclass
from threading import RLock
from typing import Protocol

from .identity import digest


@dataclass(frozen=True)
class CacheEntry:
    vector: tuple[float, ...]
    reported_model: str | None
    producer_run_id: str
    producer_item_id: str | None = None
    revision: str | None = None


class EmbeddingCache(Protocol):
    def get(self, key: str) -> CacheEntry | None: ...
    def set(self, key: str, entry: CacheEntry) -> None: ...


def cache_key(
    *, endpoint, model, revision, dimensions, purpose, text, transforms, tenant_scope, policy_scope
):
    return digest(
        dict(
            endpoint=endpoint,
            model=model,
            revision=revision,
            dimensions=dimensions,
            purpose=purpose,
            text=text,
            transforms=transforms,
            tenant_scope=tenant_scope,
            policy_scope=policy_scope,
        )
    )


class MemoryEmbeddingCache:
    def __init__(self, max_entries=1024):
        if isinstance(max_entries, bool) or not isinstance(max_entries, int) or max_entries < 1:
            raise ValueError("max_entries must be positive")
        self.max_entries = max_entries
        self._entries = OrderedDict()
        self._lock = RLock()

    def get(self, key):
        with self._lock:
            value = self._entries.get(key)
            if value is not None:
                self._entries.move_to_end(key)
            return value

    def set(self, key, entry):
        # Copy the vector to prevent a caller mutating accepted cached values.
        entry = CacheEntry(
            tuple(entry.vector),
            entry.reported_model,
            entry.producer_run_id,
            entry.producer_item_id,
            entry.revision,
        )
        with self._lock:
            self._entries[key] = entry
            self._entries.move_to_end(key)
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)
