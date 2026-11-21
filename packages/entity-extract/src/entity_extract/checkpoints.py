"""Caller-owned checkpoint protocol and process-local implementation."""

from copy import deepcopy
from threading import RLock

from .errors import ConflictError
from .identity import digest


class MemoryCheckpointStore:
    durable = False

    def __init__(self):
        self._values = {}
        self._lock = RLock()

    def load(self, key):
        with self._lock:
            return deepcopy(self._values.get(key))

    def save(self, key, value):
        with self._lock:
            old = self._values.get(key)
            if old and (
                old["fingerprint"] != value["fingerprint"]
                or digest(old["output"]) != digest(value["output"])
            ):
                raise ConflictError("Checkpoint identity conflicts")
            self._values.setdefault(key, deepcopy(value))
