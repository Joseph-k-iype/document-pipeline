"""Explicit real-PostgreSQL test schemas, isolated by test and logical database key."""

from __future__ import annotations

import contextvars
import os
from collections.abc import Iterator
from contextlib import contextmanager
from uuid import uuid4

import pytest

_LISTENER_INSTALLED = False

_ACTIVE: contextvars.ContextVar[PostgresTestDatabases | None] = contextvars.ContextVar(
    "postgres_test_databases", default=None
)


class PostgresTestDatabases:
    def __init__(self):
        self.base_url = (
            os.getenv("KDOCS_TEST_POSTGRES_URL")
            or os.getenv("MA_TEST_DATABASE_URL")
            or os.getenv("CHUNK_EMBED_TEST_POSTGRES_URL")
        )
        self.schemas: dict[str, tuple[str, str]] = {}
        self.admin = None
        self.engines = set()

    def url(self, key="main") -> str:
        logical = str(key)
        if logical in self.schemas:
            return self.schemas[logical][1]
        if not self.base_url:
            pytest.skip("set KDOCS_TEST_POSTGRES_URL to a disposable PostgreSQL test database")
        from sqlalchemy import create_engine, event, text
        from sqlalchemy.engine import Engine, make_url

        global _LISTENER_INSTALLED
        if not _LISTENER_INSTALLED:

            def track(connection):
                active = _ACTIVE.get()
                options = connection.engine.url.query.get("options", "")
                if active is not None and "pgtest_" in options:
                    active.engines.add(connection.engine)

            event.listen(Engine, "engine_connect", track)
            _LISTENER_INSTALLED = True
        from sqlalchemy.pool import NullPool

        parsed = make_url(self.base_url)
        if parsed.get_backend_name() != "postgresql":
            pytest.fail("test persistence requires PostgreSQL")
        if parsed.drivername == "postgresql":
            parsed = parsed.set(drivername="postgresql+psycopg")
        if self.admin is None:
            self.admin = create_engine(parsed, poolclass=NullPool)
        schema = "pgtest_" + uuid4().hex
        with self.admin.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        # A schema-only search path prevents accidental access to existing public tables.
        options = parsed.query.get("options", "")
        scoped = parsed.update_query_dict({"options": f"{options} -csearch_path={schema}".strip()})
        value = scoped.render_as_string(hide_password=False)
        self.schemas[logical] = (schema, value)
        return value

    def close(self):
        if self.admin is None:
            return
        from sqlalchemy import text

        for engine in self.engines:
            engine.dispose()
        try:
            with self.admin.begin() as conn:
                conn.execute(text("SET LOCAL statement_timeout = '5s'"))
                for schema, _ in self.schemas.values():
                    conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        finally:
            self.admin.dispose()


@contextmanager
def isolated_postgres_tests() -> Iterator[PostgresTestDatabases]:
    databases = PostgresTestDatabases()
    token = _ACTIVE.set(databases)
    try:
        yield databases
    finally:
        _ACTIVE.reset(token)
        databases.close()


def postgres_test_url(key="main") -> str:
    databases = _ACTIVE.get()
    if databases is None:
        raise RuntimeError("PostgreSQL test URLs require the isolated pytest fixture")
    return databases.url(key)


def postgres_projection_engine():
    from sqlalchemy import create_engine

    return create_engine(postgres_test_url("projection"))


def install_outbox_failure(engine, *, memory_only=False):
    """Install a real PostgreSQL fault at the transaction's outbox write."""
    from sqlalchemy import text

    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE FUNCTION fail_outbox_insert() RETURNS trigger LANGUAGE plpgsql AS $$ "
                "BEGIN RAISE EXCEPTION USING ERRCODE = '23514', MESSAGE = 'injected outbox failure'; "
                "END $$"
            )
        )
        condition = "WHEN (NEW.kind LIKE '%.memory.purge') " if memory_only else ""
        connection.execute(
            text(
                "CREATE TRIGGER fail_outbox_insert BEFORE INSERT ON outbox FOR EACH ROW "
                + condition
                + "EXECUTE FUNCTION fail_outbox_insert()"
            )
        )
