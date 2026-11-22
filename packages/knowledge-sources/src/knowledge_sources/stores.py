"""Atomic scoped metadata transactions and renewable fenced source ownership."""

from __future__ import annotations

import copy
import math
import threading
import time
from contextlib import AbstractContextManager, contextmanager


class LeaseBusy(RuntimeError):
    pass


class FenceLost(RuntimeError):
    pass


class _Store:
    durable = False

    def __init__(self, *, clock=time.time):
        self.clock = clock

    def transaction(self, tenant, source) -> AbstractContextManager:
        raise NotImplementedError

    def claim(self, tenant, source, owner, *, seconds=120):
        if not owner or not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("Owner and finite positive lease duration required")
        with self.transaction(tenant, source) as tx:
            lease = tx.get("lease", "owner") or {"fence": 0, "until": 0}
            if lease["until"] > self.clock():
                raise LeaseBusy("Source has an active sync worker")
            lease = {"owner": owner, "fence": lease["fence"] + 1, "until": self.clock() + seconds}
            tx.put("lease", "owner", lease)
            return lease["fence"]

    @contextmanager
    def fenced(self, tenant, source, owner, fence):
        with self.transaction(tenant, source) as tx:
            self._check(tx, owner, fence)
            yield tx
            self._check(tx, owner, fence)

    def _check(self, tx, owner, fence):
        lease = tx.get("lease", "owner") or {}
        if (
            lease.get("owner") != owner
            or lease.get("fence") != fence
            or lease.get("until", 0) <= self.clock()
        ):
            raise FenceLost("Source worker lease expired or superseded")

    def renew(self, tenant, source, owner, fence, *, seconds=120):
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("Finite positive lease duration required")
        with self.fenced(tenant, source, owner, fence) as tx:
            lease = tx.get("lease", "owner")
            lease["until"] = self.clock() + seconds
            tx.put("lease", "owner", lease)

    def release(self, tenant, source, owner, fence):
        with self.transaction(tenant, source) as tx:
            lease = tx.get("lease", "owner") or {}
            if lease.get("owner") == owner and lease.get("fence") == fence:
                tx.put("lease", "owner", {**lease, "owner": None, "until": 0})


class MemoryTransaction:
    def __init__(self, rows):
        self.rows = rows

    def get(self, kind, key):
        return copy.deepcopy(self.rows.get((kind, key)))

    def put(self, kind, key, value):
        import json

        self.rows[kind, key] = json.loads(json.dumps(value, allow_nan=False))

    def delete(self, kind, key):
        self.rows.pop((kind, key), None)

    def page(self, kind, *, after="", limit=100):
        if not 1 <= limit <= 10000:
            raise ValueError("Page limit must be between 1 and 10000")
        return [
            (key, copy.deepcopy(value))
            for (row_kind, key), value in sorted(self.rows.items())
            if row_kind == kind and key > after
        ][:limit]


class MemorySyncStore(_Store):
    """Local testing only; the persistent implementation pages rows in PostgreSQL."""

    def __init__(self, *, clock=time.time):
        super().__init__(clock=clock)
        self._rows = {}
        self._lock = threading.RLock()

    @contextmanager
    def transaction(self, tenant, source):
        if not tenant or not source:
            raise ValueError("Tenant and source scope required")
        with self._lock:
            original = self._rows.get((tenant, source), {})
            candidate = copy.deepcopy(original)
            yield MemoryTransaction(candidate)
            self._rows[tenant, source] = candidate
