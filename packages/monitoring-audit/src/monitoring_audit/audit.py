"""Durable audit orchestration independent of sampling and telemetry exports."""

from __future__ import annotations

import asyncio
import math
import threading
from collections.abc import Sequence
from typing import Any, Protocol

from .contracts import AuditContext, AuditRecord
from .errors import AuditPersistenceError


class AuditSink(Protocol):
    durable: bool

    def append(self, records: Sequence[AuditRecord]) -> Any: ...

    def append_in_transaction(self, connection: Any, records: Sequence[AuditRecord]) -> Any: ...


class MemoryAuditSink:
    """Thread-safe diagnostic sink; never satisfies required durable audit."""

    durable = False

    def __init__(self) -> None:
        self._records: dict[str, AuditRecord] = {}
        self._lock = threading.Lock()

    @property
    def records(self) -> list[AuditRecord]:
        with self._lock:
            return list(self._records.values())

    def append(self, records: Sequence[AuditRecord]) -> None:
        # Revalidate even model_copy/model_construct input at the destination boundary.
        clean = [AuditRecord.model_validate(record.model_dump(mode="json")) for record in records]
        with self._lock:
            staged = dict(self._records)
            for record in clean:
                prior = staged.get(record.event_id)
                if prior is not None and prior != record:
                    raise AuditPersistenceError("audit event ID conflicts with immutable payload")
                staged[record.event_id] = record
            self._records = staged

    def append_in_transaction(self, connection: Any, records: Sequence[AuditRecord]) -> None:
        raise AuditPersistenceError("memory audit cannot join a durable transaction")


class AuditClient:
    def __init__(
        self,
        sink: AuditSink | None = None,
        *,
        context: AuditContext | None = None,
        required: bool = False,
        timeout_seconds: float = 5.0,
    ) -> None:
        if not math.isfinite(timeout_seconds) or not 0 < timeout_seconds <= 300:
            raise ValueError("audit timeout must be between 0 and 300 seconds")
        self.sink = sink
        self.context = context
        self.required = required
        self.timeout_seconds = timeout_seconds

    def _validate(self, record: AuditRecord) -> AuditRecord:
        if self.required and (self.sink is None or not self.sink.durable):
            raise AuditPersistenceError("required audit needs a durable sink")
        clean = AuditRecord.model_validate(record.model_dump(mode="json"))
        if self.context is not None:
            for field in ("tenant_id", "actor_id", "policy_revision"):
                expected = getattr(self.context, field)
                if expected is not None and getattr(clean.context, field) != expected:
                    raise AuditPersistenceError("audit record conflicts with trusted context")
        return clean

    def append(self, record: AuditRecord) -> Any:
        clean = self._validate(record)
        if self.sink is None:
            return clean
        try:
            return self.sink.append([clean])
        except AuditPersistenceError:
            raise
        except Exception:
            raise AuditPersistenceError("audit checkpoint persistence failed") from None

    async def aappend(self, record: AuditRecord) -> Any:
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(self.append, record), timeout=self.timeout_seconds
            )
        except TimeoutError:
            # A worker/driver may complete after cancellation. Do not claim rollback.
            raise AuditPersistenceError(
                "audit deadline exceeded; persistence outcome unknown"
            ) from None

    def append_in_transaction(self, connection: Any, records: Sequence[AuditRecord]) -> Any:
        clean = [self._validate(record) for record in records]
        if self.sink is None:
            return clean
        try:
            return self.sink.append_in_transaction(connection, clean)
        except AuditPersistenceError:
            raise
        except Exception:
            raise AuditPersistenceError("audit transaction staging failed") from None
