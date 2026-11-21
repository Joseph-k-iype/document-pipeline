"""Durable claim identities and bounded cooperative lease renewal.

A lease fences operational acceptance. It cannot recall an external request.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import dataclass

from ..errors import ConflictError


@dataclass(frozen=True)
class WorkClaim:
    id: str
    tenant_id: str
    owner: str
    fence: int
    lease_until: float

    @classmethod
    def from_row(cls, value: WorkClaim | Mapping) -> WorkClaim:
        if isinstance(value, WorkClaim):
            return value
        return cls(
            value["id"],
            value.get("tenant_id", value.get("tenant")),
            value["owner"],
            value["fence"],
            value["lease_until"],
        )


@dataclass(frozen=True)
class ExpiryReceipt:
    expired: list[str]
    exhausted: list[str]


class ClaimHeartbeat:
    """Renew until exit or ownership loss; callers must check before effects.

    Renewal ends at max_duration even if a caller neglects to exit. Acceptance
    still checks SQL ownership and expiry in its transaction.
    """

    def __init__(self, ledger, claim, *, lease_seconds=60, interval=None, max_duration=3600):
        if lease_seconds <= 0 or max_duration <= 0:
            raise ValueError("Lease and heartbeat duration must be positive")
        self.ledger = ledger
        self.claim = WorkClaim.from_row(claim)
        self.lease_seconds = lease_seconds
        self.interval = interval if interval is not None else lease_seconds / 3
        if not 0 < self.interval < lease_seconds:
            raise ValueError("Heartbeat interval must be shorter than lease")
        self.max_duration = max_duration
        self.cancelled = threading.Event()
        self._stop = threading.Event()
        self._error = None

    def __enter__(self):
        self._started = self.ledger.clock()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def _run(self):
        while not self._stop.wait(self.interval):
            try:
                if self.ledger.clock() - self._started >= self.max_duration:
                    raise ConflictError("Claim heartbeat maximum duration exceeded")
                self.claim = self.ledger.renew_claim(self.claim, lease_seconds=self.lease_seconds)
            except Exception as exc:
                self._error = exc
                self.cancelled.set()
                return

    def check(self):
        if self.cancelled.is_set():
            raise ConflictError("Claim heartbeat lost ownership") from self._error
        self.ledger.assert_claim(self.claim)

    def __exit__(self, *args):
        self._stop.set()
        self._thread.join(timeout=self.interval + 1)
