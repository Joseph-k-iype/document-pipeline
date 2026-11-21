"""Optional PostgreSQL batch primitives; the independent core never imports this module.

Acceptance is derived from the current transaction on every call. No process-local
cursor can mistake a rolled-back checkpoint for persisted evidence. Callers own
transaction/savepoint boundaries and the domain-specific conflict exception.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence
from typing import Any

# Stay well below PostgreSQL's bind limit, and bound encoded payload per statement.
MAX_PARAMETERS = 12_000
MAX_BATCH_BYTES = 1_000_000
MAX_BATCH_ROWS = 500


def _bind_size(connection: Any, table: Any) -> Callable[[dict[str, Any]], int]:
    """Measure column-processed binds with the connection's effective encoding.

    Psycopg's connection adapter registry includes SQLAlchemy's configured JSON
    serializer (and connection-local adapters). Using its transformer also accounts
    for default JSON ASCII escaping and the selected binary/text primitive format.
    """
    dialect = connection.dialect
    processors = {
        column.name: column.type.dialect_impl(dialect).bind_processor(dialect)
        for column in table.columns
    }
    transform = None
    if dialect.driver == "psycopg":
        from psycopg.adapt import PyFormat, Transformer

        transform = Transformer(connection.connection.driver_connection)

    def size(row: dict[str, Any]) -> int:
        total = 0
        for name, value in row.items():
            processor = processors[name]
            bound = processor(value) if processor else value
            if bound is None:
                continue
            if transform is not None:
                encoded = transform.get_dumper(bound, PyFormat.AUTO).dump(bound)
                total += len(encoded) if encoded is not None else 0
            elif isinstance(bound, str):
                # Other PostgreSQL drivers receive JSON already serialized by
                # their SQLAlchemy column processor, including engine custom JSON.
                total += len(bound.encode("utf-8"))
            elif isinstance(bound, (bytes, bytearray, memoryview)):
                total += len(bound)
            else:
                # Conservatively cover binary primitive widths as well as text.
                total += max(16, len(str(bound).encode("utf-8")))
        return total

    return size


def batches(
    connection: Any, table: Any, rows: Iterable[dict[str, Any]]
) -> Iterator[list[dict[str, Any]]]:
    bind_size = _bind_size(connection, table)
    batch: list[dict[str, Any]] = []
    parameters = size = 0
    for row in rows:
        row_size = bind_size(row)
        if batch and (
            parameters + len(row) > MAX_PARAMETERS
            or size + row_size > MAX_BATCH_BYTES
            or len(batch) >= MAX_BATCH_ROWS
        ):
            yield batch
            batch, parameters, size = [], 0, 0
        # An indivisible oversized row is submitted alone; no public payload limit changes.
        batch.append(row)
        parameters += len(row)
        size += row_size
    if batch:
        yield batch


def _key(row: Any, keys: Sequence[str]) -> tuple:
    return tuple(row[name] for name in keys)


def read_rows(
    connection: Any, table: Any, rows: list[dict], keys: Sequence[str], compare: Sequence[str]
) -> dict:
    """Read a bounded collection by its complete (including tenant) identity."""
    import sqlalchemy as sa

    if not rows:
        return {}
    columns = [table.c[name] for name in keys]
    predicate = sa.tuple_(*columns).in_([_key(row, keys) for row in rows])
    selected = [table.c[name] for name in dict.fromkeys((*keys, *compare))]
    return {
        _key(row, keys): row
        for row in connection.execute(sa.select(*selected).where(predicate)).mappings()
    }


def require_existing(
    connection: Any,
    table: Any,
    rows: Iterable[dict],
    *,
    keys: Sequence[str],
    compare: Sequence[str],
    conflict: Callable[[], Exception],
) -> None:
    """Verify trusted historical evidence without granting authority by inserting it."""
    for batch in batches(connection, table, sorted(rows, key=lambda row: _key(row, keys))):
        existing = read_rows(connection, table, batch, keys, compare)
        for row in batch:
            prior = existing.get(_key(row, keys))
            if prior is None or any(prior[name] != row[name] for name in compare):
                raise conflict()


def accept_immutable(
    connection: Any,
    table: Any,
    rows: Iterable[dict],
    *,
    keys: Sequence[str],
    compare: Sequence[str],
    conflict: Callable[[], Exception],
) -> list[dict]:
    """Accept identical retries without rewriting rows; return only our new inserts.

    Sort the entire collection before chunking so competing transactions acquire
    unique-key locks in the same order. ON CONFLICT handles the race after SELECT;
    a new READ COMMITTED statement observes the winner and validates its payload.
    Stronger isolation can abort the host transaction, never silently accept a conflict.
    """
    from sqlalchemy.dialects.postgresql import insert

    unique: dict[tuple, dict] = {}
    for row in rows:
        identity = _key(row, keys)
        prior = unique.get(identity)
        if prior is not None and any(prior[name] != row[name] for name in compare):
            raise conflict()
        unique[identity] = row
    accepted: list[dict] = []
    for batch in batches(connection, table, (unique[key] for key in sorted(unique))):
        existing = read_rows(connection, table, batch, keys, compare)
        missing = []
        for row in batch:
            prior = existing.get(_key(row, keys))
            if prior is None:
                missing.append(row)
            elif any(prior[name] != row[name] for name in compare):
                raise conflict()
        if not missing:
            continue
        inserted = set(
            connection.execute(
                insert(table)
                .values(missing)
                .on_conflict_do_nothing(index_elements=list(keys))
                .returning(*(table.c[name] for name in keys))
            )
        )
        accepted.extend(row for row in missing if _key(row, keys) in inserted)
        raced = [row for row in missing if _key(row, keys) not in inserted]
        if raced:
            require_existing(
                connection, table, raced, keys=keys, compare=compare, conflict=conflict
            )
    return accepted
