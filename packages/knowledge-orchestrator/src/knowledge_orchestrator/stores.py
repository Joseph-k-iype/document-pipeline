"""Atomic metadata-only run state, with explicit optional PostgreSQL persistence.

Callbacks execute while the run is locked. They must only modify the provided
JSON state; provider calls and artifact bodies belong outside this transaction.
"""

from __future__ import annotations

import copy
import json
import math
import re
import threading
import time
from collections.abc import Callable
from typing import Any

State = dict[str, Any]
Mutation = Callable[[State], State | None]
_RESERVED = frozenset({"run_id", "tenant_id", "_owner", "_fence", "_lease_until", "_revision"})


class LeaseBusy(RuntimeError):
    """Another worker owns a currently valid lease."""


class FenceLost(RuntimeError):
    """The supplied worker lease is expired or superseded."""


class RunCancelled(RuntimeError):
    """The run has been cancelled and cannot execute further work."""


def _json_state(state: State) -> State:
    if not isinstance(state, dict) or any(not isinstance(key, str) for key in state):
        raise ValueError("Run state must be a JSON object with string keys")
    return json.loads(json.dumps(state, allow_nan=False))


def _initial(run_id: str, tenant_id: str, state: State) -> State:
    if not run_id or not tenant_id:
        raise ValueError("Run and tenant identities are required")
    value = _json_state(state)
    if not value.get("plan_id") or not value.get("source_sha256"):
        raise ValueError("Run state requires plan_id and source_sha256")
    if _RESERVED.intersection(value):
        raise ValueError("Initial state cannot set reserved fields")
    value.update(
        run_id=run_id, tenant_id=tenant_id, _owner=None, _fence=0, _lease_until=0.0, _revision=0
    )
    return value


def _same_run(existing: State, incoming: State) -> None:
    if any(existing[key] != incoming[key] for key in ("plan_id", "source_sha256")):
        raise ValueError("Run identity conflicts with the existing plan or source")


def _duration(seconds: float) -> None:
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("Lease duration must be finite and positive")


def _lease(state: State, owner: str, fence: int) -> None:
    if state["_owner"] != owner or state["_fence"] != fence or state["_lease_until"] <= time.time():
        raise FenceLost("Worker lease is expired or superseded")


class _RunStore:
    durable: bool

    def _change(self, run_id: str, tenant_id: str, change: Callable[[State], State]) -> State:
        raise NotImplementedError

    def update(
        self,
        run_id: str,
        tenant_id: str,
        mutate: Mutation,
        *,
        owner: str | None = None,
        fence: int | None = None,
        allow_cancelled: bool = False,
    ) -> State:
        if (owner is None) != (fence is None):
            raise ValueError("Owner and fence must be supplied together")

        def change(current: State) -> State:
            if current.get("cancelled") and not allow_cancelled:
                raise RunCancelled("Run is cancelled")
            if owner is not None:
                assert fence is not None
                _lease(current, owner, fence)
            candidate = _json_state(current)
            replacement = mutate(candidate)
            if replacement is not None:
                candidate = replacement
            candidate = _json_state(candidate)
            if any(key not in candidate or candidate[key] != current[key] for key in _RESERVED):
                raise ValueError("Callback cannot alter reserved run fields")
            if current.get("cancelled") and not candidate.get("cancelled"):
                raise ValueError("Cancellation is terminal")
            if owner is not None:
                assert fence is not None
                _lease(current, owner, fence)
            return candidate

        return self._change(run_id, tenant_id, change)

    def claim(self, run_id: str, tenant_id: str, owner: str, *, lease_seconds: float = 60) -> int:
        _duration(lease_seconds)
        if not owner:
            raise ValueError("Lease owner is required")

        def change(state: State) -> State:
            if state.get("cancelled"):
                raise RunCancelled("Run is cancelled")
            now = time.time()
            if state["_owner"] is not None and state["_lease_until"] > now:
                if state["_owner"] != owner:
                    raise LeaseBusy("Run has an active worker lease")
            state.update(_owner=owner, _fence=state["_fence"] + 1, _lease_until=now + lease_seconds)
            return state

        return self._change(run_id, tenant_id, change)["_fence"]

    def renew(
        self, run_id: str, tenant_id: str, owner: str, fence: int, *, lease_seconds: float = 60
    ) -> State:
        _duration(lease_seconds)

        def change(state: State) -> State:
            _lease(state, owner, fence)
            if state.get("cancelled"):
                raise RunCancelled("Run is cancelled")
            state["_lease_until"] = time.time() + lease_seconds
            return state

        return self._change(run_id, tenant_id, change)

    def release(self, run_id: str, tenant_id: str, owner: str, fence: int) -> State:
        def change(state: State) -> State:
            if state["_owner"] == owner and state["_fence"] == fence:
                state.update(_owner=None, _lease_until=0.0)
            return state

        return self._change(run_id, tenant_id, change)

    def cancel(self, run_id: str, tenant_id: str) -> State:
        def change(state: State) -> State:
            state.update(cancelled=True, _fence=state["_fence"] + 1, _owner=None, _lease_until=0.0)
            return state

        return self._change(run_id, tenant_id, change)


class MemoryRunStore(_RunStore):
    """Thread-safe process-local run metadata; never advertises durability."""

    # Stored metadata is normalized JSON. Round-trip copies preserve independent
    # mutable snapshots without Python deepcopy walking every growing capture graph.
    durable = False

    def __init__(self):
        self._states: dict[tuple[str, str], State] = {}
        self._lock = threading.Lock()

    def create(self, run_id: str, tenant_id: str, state: State) -> State:
        incoming = _initial(run_id, tenant_id, state)
        with self._lock:
            key = tenant_id, run_id
            existing = self._states.get(key)
            if existing is None:
                self._states[key] = incoming
                existing = incoming
            else:
                _same_run(existing, incoming)
            return _json_state(existing)

    def get(self, run_id: str, tenant_id: str) -> State:
        with self._lock:
            return _json_state(self._states[tenant_id, run_id])

    def _change(self, run_id: str, tenant_id: str, change: Callable[[State], State]) -> State:
        with self._lock:
            current = self._states[tenant_id, run_id]
            updated = change(_json_state(current))
            updated["_revision"] = current["_revision"] + 1
            self._states[tenant_id, run_id] = _json_state(updated)
            return _json_state(updated)


class PostgresRunStore(_RunStore):
    """Injected SQLAlchemy PostgreSQL engine, without implicit DDL or connections.

    ``initialize`` explicitly creates the table in the host's selected schema.
    If ``schema`` is supplied, the host must create that schema beforehand.
    """

    durable = True

    def __init__(self, engine, *, table_name: str = "ko_runs", schema: str | None = None):
        for identifier in (table_name, schema):
            if identifier is not None and not re.fullmatch(
                r"[A-Za-z_][A-Za-z0-9_]{0,62}", identifier
            ):
                raise ValueError("Invalid PostgreSQL identifier")
        if engine.dialect.name != "postgresql":
            raise ValueError("Run persistence requires PostgreSQL")
        from sqlalchemy import Column, DateTime, Index, MetaData, Table, Text, func
        from sqlalchemy.dialects.postgresql import JSONB

        self.engine = engine
        self._metadata = MetaData(schema=schema)
        self._table = Table(
            table_name,
            self._metadata,
            Column("tenant_id", Text, primary_key=True),
            Column("run_id", Text, primary_key=True),
            Column("state", JSONB, nullable=False),
            Column(
                "updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()
            ),
        )
        Index(
            f"{table_name[:45]}_tenant_updated_idx",
            self._table.c.tenant_id,
            self._table.c.updated_at,
        )

    def initialize(self) -> None:
        self._metadata.create_all(self.engine)

    def _select(self, run_id: str, tenant_id: str):
        from sqlalchemy import select

        return select(self._table.c.state).where(
            self._table.c.tenant_id == tenant_id, self._table.c.run_id == run_id
        )

    def create(self, run_id: str, tenant_id: str, state: State) -> State:
        from sqlalchemy.dialects.postgresql import insert

        incoming = _initial(run_id, tenant_id, state)
        with self.engine.begin() as connection:
            connection.execute(
                insert(self._table)
                .values(tenant_id=tenant_id, run_id=run_id, state=incoming)
                .on_conflict_do_nothing(
                    index_elements=[self._table.c.tenant_id, self._table.c.run_id]
                )
            )
            existing = connection.execute(
                self._select(run_id, tenant_id).with_for_update()
            ).scalar_one()
            _same_run(existing, incoming)
            return copy.deepcopy(existing)

    def get(self, run_id: str, tenant_id: str) -> State:
        with self.engine.connect() as connection:
            state = connection.execute(self._select(run_id, tenant_id)).scalar_one_or_none()
            if state is None:
                raise KeyError((tenant_id, run_id))
            return copy.deepcopy(state)

    def _change(self, run_id: str, tenant_id: str, change: Callable[[State], State]) -> State:
        from sqlalchemy import func, update

        with self.engine.begin() as connection:
            current = connection.execute(
                self._select(run_id, tenant_id).with_for_update()
            ).scalar_one_or_none()
            if current is None:
                raise KeyError((tenant_id, run_id))
            updated = change(copy.deepcopy(current))
            updated["_revision"] = current["_revision"] + 1
            connection.execute(
                update(self._table)
                .where(self._table.c.tenant_id == tenant_id, self._table.c.run_id == run_id)
                .values(state=updated, updated_at=func.now())
            )
            return copy.deepcopy(updated)
