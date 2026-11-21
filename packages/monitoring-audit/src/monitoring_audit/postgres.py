"""Explicitly initialized PostgreSQL audit persistence with caller-owned transactions.

SQLAlchemy is imported only when this optional adapter is constructed.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from .contracts import AuditContext, AuditRecord
from .errors import AuditAuthorizationError, AuditPersistenceError, CapabilityUnavailableError


class PostgresAuditSink:
    def __init__(
        self,
        engine: Any = None,
        *,
        db_url: str | None = None,
        tenant_id: str,
        authorize: Callable[..., bool] | None = None,
        timeout_seconds: float = 5.0,
    ) -> None:
        try:
            import sqlalchemy as sa
        except ImportError:
            raise CapabilityUnavailableError("install monitoring-audit[postgres]") from None
        if not tenant_id:
            raise AuditPersistenceError("audit persistence requires a nonempty tenant")
        AuditContext(tenant_id=tenant_id)
        if not math.isfinite(timeout_seconds) or not 0 < timeout_seconds <= 300:
            raise ValueError("audit timeout must be between 0 and 300 seconds")
        if (engine is None) == (db_url is None):
            raise AuditPersistenceError("audit persistence requires exactly one engine or URL")
        # create_engine is lazy: initialization and first connection are explicit.
        if engine is not None:
            self.engine = engine
        else:
            assert db_url is not None
            if db_url.startswith("postgresql://"):
                db_url = db_url.replace("postgresql://", "postgresql+psycopg://", 1)
            try:
                self.engine = sa.create_engine(db_url)
            except ImportError:
                raise CapabilityUnavailableError("install monitoring-audit[postgres]") from None
        if self.engine.dialect.name != "postgresql":
            raise AuditPersistenceError("audit storage requires PostgreSQL")
        self.tenant_id = tenant_id
        self.authorize = authorize
        self.timeout_seconds = timeout_seconds
        self.durable = self.engine.dialect.name == "postgresql"
        self._sa = sa
        self._metadata = sa.MetaData()
        self.table = sa.Table(
            "ma_audit_events",
            self._metadata,
            sa.Column("tenant_id", sa.String(256), primary_key=True),
            sa.Column("event_id", sa.String(36), primary_key=True),
            sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False, index=True),
            sa.Column("event_name", sa.String(256), nullable=False, index=True),
            sa.Column("run_id", sa.String(256), nullable=True),
            sa.Column("target_ref", sa.String(256), nullable=True),
            sa.Column("outcome", sa.String(16), nullable=False),
            sa.Column("payload_digest", sa.String(64), nullable=False),
            sa.Column("payload", sa.JSON, nullable=False),
        )
        self._versions = sa.Table(
            "ma_audit_schema_versions",
            self._metadata,
            sa.Column("version", sa.Integer, primary_key=True),
            sa.Column("installed_at", sa.DateTime(timezone=True), nullable=False),
        )
        sa.Index(
            "ma_audit_history_idx",
            self.table.c.tenant_id,
            self.table.c.occurred_at,
            self.table.c.event_id,
        )

    def initialize(self) -> None:
        """Explicit opt-in schema migration; ordinary construction never executes DDL."""
        try:
            with self.engine.begin() as connection:
                self.initialize_in_transaction(connection)
        except AuditPersistenceError:
            raise
        except Exception:
            raise AuditPersistenceError("audit schema initialization failed") from None

    def _check_connection(self, connection: Any) -> None:
        if connection.engine is not self.engine:
            raise AuditPersistenceError("audit staging requires the bound engine")
        if not connection.in_transaction():
            raise AuditPersistenceError("audit staging requires an active host transaction")

    def initialize_in_transaction(self, connection: Any) -> None:
        """Apply the explicit schema migration inside an existing host transaction."""
        self._check_connection(connection)
        try:
            self._metadata.create_all(connection)
            versions = connection.execute(self._sa.select(self._versions.c.version)).scalars().all()
            if versions and versions != [1]:
                raise AuditPersistenceError("unsupported audit schema version")
            statement = self._insert(self._versions).values(
                version=1, installed_at=datetime.now(UTC)
            )
            connection.execute(statement.on_conflict_do_nothing(index_elements=["version"]))
        except AuditPersistenceError:
            raise
        except Exception:
            raise AuditPersistenceError("audit schema initialization failed") from None

    def _prepare_transaction(self, connection: Any) -> None:
        if self.durable:
            # Local settings belong to this transaction and never change pool defaults.
            desired = max(1, int(self.timeout_seconds * 1000))
            for setting in ("statement_timeout", "lock_timeout"):
                current = int(
                    connection.execute(
                        self._sa.text("SELECT setting FROM pg_settings WHERE name = :setting"),
                        {"setting": setting},
                    ).scalar_one()
                )
                # A stricter host policy must never be weakened by SDK configuration.
                timeout = str(min(current, desired) if current > 0 else desired)
                connection.execute(
                    self._sa.text("SELECT set_config(:setting, :timeout, true)"),
                    {"setting": setting, "timeout": timeout},
                )
        versions = connection.execute(self._sa.select(self._versions.c.version)).scalars().all()
        if versions != [1]:
            raise AuditPersistenceError("unsupported audit schema version")

    def _insert(self, table: Any) -> Any:
        from sqlalchemy.dialects.postgresql import insert

        return insert(table)

    def _validated(self, records: Sequence[AuditRecord]) -> list[tuple[AuditRecord, dict, str]]:
        result = []
        for record in records:
            clean = AuditRecord.model_validate(record.model_dump(mode="json"))
            if clean.context.tenant_id != self.tenant_id:
                raise AuditPersistenceError("audit record tenant does not match bound tenant")
            payload = clean.model_dump(mode="json")
            digest = hashlib.sha256(
                json.dumps(
                    payload,
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                ).encode()
            ).hexdigest()
            result.append((clean, payload, digest))
        return result

    def _stage(self, connection: Any, rows: list[tuple[AuditRecord, dict, str]]) -> None:
        self._prepare_transaction(connection)
        from .persistence import accept_immutable

        accept_immutable(
            connection,
            self.table,
            [
                dict(
                    tenant_id=self.tenant_id,
                    event_id=record.event_id,
                    occurred_at=record.occurred_at,
                    event_name=record.event_name,
                    run_id=record.context.run_id,
                    target_ref=record.target_ref,
                    outcome=record.outcome,
                    payload=payload,
                    payload_digest=digest,
                )
                for record, payload, digest in rows
            ],
            keys=("tenant_id", "event_id"),
            compare=("payload_digest",),
            conflict=lambda: AuditPersistenceError(
                "audit event ID conflicts with immutable payload"
            ),
        )

    def append(self, records: Sequence[AuditRecord]) -> None:
        rows = self._validated(records)
        try:
            with self.engine.begin() as connection:
                self._stage(connection, rows)
        except AuditPersistenceError:
            raise
        except Exception:
            raise AuditPersistenceError("audit checkpoint persistence failed") from None

    def append_in_transaction(self, connection: Any, records: Sequence[AuditRecord]) -> None:
        """Stage a batch atomically; never commit, close or retry the host transaction."""
        rows = self._validated(records)
        self._check_connection(connection)
        try:
            with connection.begin_nested():
                original_settings = {}
                if self.durable:
                    for setting in ("statement_timeout", "lock_timeout"):
                        original_settings[setting] = connection.execute(
                            self._sa.text("SELECT setting FROM pg_settings WHERE name = :setting"),
                            {"setting": setting},
                        ).scalar_one()
                self._stage(connection, rows)
                for setting, value in original_settings.items():
                    connection.execute(
                        self._sa.text("SELECT set_config(:setting, :value, true)"),
                        {"setting": setting, "value": value},
                    )
                # On failure PostgreSQL rolls local changes back with this savepoint.
        except AuditPersistenceError:
            raise
        except Exception:
            raise AuditPersistenceError("audit transaction staging failed") from None

    def _access_record(
        self, context: AuditContext, outcome: Literal["success", "denied"]
    ) -> AuditRecord:
        trusted = AuditContext.model_validate(
            {
                **context.model_dump(),
                "tenant_id": self.tenant_id,
            }
        )
        return AuditRecord(
            event_name="audit.history",
            action="read",
            target_type="audit_history",
            outcome=outcome,
            context=trusted,
            reason_code="authorized" if outcome == "success" else "authorization_denied",
        )

    def _authorize(self, context: AuditContext) -> None:
        allowed = False
        try:
            allowed = (
                context.tenant_id == self.tenant_id
                and self.authorize is not None
                and self.authorize(self.tenant_id, "audit.history", context.actor_id) is True
            )
        except Exception:
            allowed = False
        if not allowed:
            # Internal append bypasses read authorization, preventing audit recursion.
            self.append([self._access_record(context, "denied")])
            raise AuditAuthorizationError("audit history authorization denied")

    @staticmethod
    def _cursor_encode(record: AuditRecord, scope: str) -> str:
        payload = json.dumps(
            [record.occurred_at.isoformat(), record.event_id, scope], separators=(",", ":")
        ).encode()
        return base64.urlsafe_b64encode(payload).decode().rstrip("=")

    @staticmethod
    def _cursor_decode(cursor: str, scope: str) -> tuple[datetime, str]:
        try:
            if len(cursor) > 512:
                raise ValueError
            payload = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
            if not isinstance(payload, list) or len(payload) != 3 or payload[2] != scope:
                raise ValueError
            timestamp = datetime.fromisoformat(payload[0])
            if timestamp.tzinfo is None:
                raise ValueError
            # Reuse the strict event-ID contract rather than accepting arbitrary strings.
            from uuid import UUID

            return timestamp.astimezone(UTC), str(UUID(payload[1]))
        except (ValueError, TypeError, IndexError, UnicodeError):
            raise AuditPersistenceError("invalid audit history cursor") from None

    def history(
        self,
        *,
        context: AuditContext,
        limit: int = 100,
        cursor: str | None = None,
        event_name: str | None = None,
        run_id: str | None = None,
        target_ref: str | None = None,
        outcome: str | None = None,
        after: datetime | None = None,
        before: datetime | None = None,
    ) -> dict[str, Any]:
        self._authorize(context)
        if not 1 <= limit <= 1000:
            raise AuditPersistenceError("audit history limit must be between 1 and 1000")
        sa = self._sa
        query = sa.select(self.table.c.payload).where(self.table.c.tenant_id == self.tenant_id)
        for column, value in (
            (self.table.c.event_name, event_name),
            (self.table.c.run_id, run_id),
            (self.table.c.target_ref, target_ref),
            (self.table.c.outcome, outcome),
        ):
            if value is not None:
                query = query.where(column == value)
        scope = hashlib.sha256(
            json.dumps(
                [
                    self.tenant_id,
                    event_name,
                    run_id,
                    target_ref,
                    outcome,
                    after.isoformat() if after else None,
                    before.isoformat() if before else None,
                ],
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        if cursor is not None:
            timestamp, event_id = self._cursor_decode(cursor, scope)
            query = query.where(
                sa.or_(
                    self.table.c.occurred_at > timestamp,
                    sa.and_(
                        self.table.c.occurred_at == timestamp, self.table.c.event_id > event_id
                    ),
                )
            )
        for boundary in (after, before):
            if boundary is not None and (boundary.tzinfo is None or boundary.utcoffset() is None):
                raise AuditPersistenceError("audit history timestamps must include a timezone")
        if after is not None:
            query = query.where(self.table.c.occurred_at >= after)
        if before is not None:
            query = query.where(self.table.c.occurred_at < before)
        query = query.order_by(self.table.c.occurred_at, self.table.c.event_id).limit(limit + 1)
        try:
            with self.engine.begin() as connection:
                self._prepare_transaction(connection)
                payloads = connection.execute(query).scalars().all()
                records = [AuditRecord.model_validate(payload) for payload in payloads[:limit]]
                # A successful history response depends on recording its access checkpoint.
                access = self._access_record(context, "success").model_copy(
                    update={
                        "attributes": {"count": len(records), "filter_digest": scope},
                    }
                )
                self._stage(connection, self._validated([access]))
        except AuditPersistenceError:
            raise
        except Exception:
            raise AuditPersistenceError("audit history retrieval failed") from None
        next_cursor = (
            self._cursor_encode(records[-1], scope) if len(payloads) > limit and records else None
        )
        return {"records": records, "cursor": next_cursor}
