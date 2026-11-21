"""Bounded expected search projection and frozen-source fingerprint contracts.

The proof covers Elasticsearch-returned source content, including rehydrated
float32 vectors. It does not inspect or independently attest ANN/HNSW internals.
Elasticsearch documents its float rehydration and explicit vector source option:
https://www.elastic.co/docs/reference/elasticsearch/mapping-reference/dense-vector
"""

import hashlib
import json
import math
import re
import struct
from typing import Any
from uuid import uuid4

from ..errors import (
    CapabilityUnavailableError,
    EvidenceIntegrityError,
    ResourceLimitError,
    ValidationFailure,
)

# Graph fields are an additive schema: legacy source rows retain their canonical
# bytes and fingerprint algorithm; new rows bind every graph identity and link.
ALGORITHM = "projection-canonical-json-float32-be-v1"
PROJECTION_SCHEMA_VERSION = "2.0"
_GRAPH_FIELDS = {
    "graph_name",
    "graph_revision",
    "release_id",
    "corpus_id",
    "assertion_ids",
    "entity_ids",
}
DEFAULT_MAX_ROWS = 2_000_000
DEFAULT_MAX_ROW_BYTES = 1024 * 1024
DEFAULT_MAX_TOTAL_BYTES = 8 * 1024 * 1024 * 1024
_ALLOWED = {
    "chunk_id",
    "document_id",
    "tenant_id",
    "text",
    "context_prefix",
    "acl_terms",
    "evidence_refs",
    "kind",
    "section_path",
    "ontology_version",
    "vector",
} | _GRAPH_FIELDS
_REQUIRED = {"chunk_id", "document_id", "tenant_id", "text", "acl_terms"}
_LISTS = {"acl_terms", "evidence_refs", "section_path", "assertion_ids", "entity_ids"}


def canonical_projection_row(row, *, dimensions=None, max_row_bytes=DEFAULT_MAX_ROW_BYTES):
    if not isinstance(row, dict) or not _REQUIRED <= row.keys() or row.keys() - _ALLOWED:
        raise ValidationFailure("Projection row has invalid or unsupported source fields")
    if row.keys() & _GRAPH_FIELDS and not _GRAPH_FIELDS <= row.keys():
        raise ValidationFailure(
            "Projection graph references require their complete release identity"
        )
    result: dict[str, Any] = {}
    for key, value in row.items():
        if key == "vector":
            if (
                not isinstance(value, list)
                or not 1 <= len(value) <= 4096
                or dimensions is not None
                and len(value) != dimensions
            ):
                raise ValidationFailure("Projection vector dimensions do not match the contract")
            bits = []
            for component in value:
                if (
                    isinstance(component, bool)
                    or not isinstance(component, (int, float))
                    or not math.isfinite(component)
                ):
                    raise ValidationFailure(
                        "Projection vectors require finite native numeric values"
                    )
                try:
                    encoded = struct.pack("!f", component)
                except (OverflowError, struct.error) as exc:
                    raise ValidationFailure(
                        "Projection vector exceeds float32 precision range"
                    ) from exc
                if not math.isfinite(struct.unpack("!f", encoded)[0]):
                    raise ValidationFailure("Projection vector exceeds finite float32 range")
                bits.append(encoded.hex())
            if not any(struct.unpack("!f", bytes.fromhex(item))[0] for item in bits):
                raise ValidationFailure("Projection vectors must have nonzero float32 norm")
            result[key] = {"float32_be": bits}
        elif key == "graph_revision":
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < 2**63:
                raise ValidationFailure(
                    "Projection graph revision requires a native nonnegative long"
                )
            result[key] = value
        elif key in _LISTS:
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise ValidationFailure("Projection list fields require string members")
            if key == "acl_terms" and not value:
                raise ValidationFailure("Projection authorization scope cannot be empty")
            if key in {"assertion_ids", "entity_ids"} and (
                any(not item for item in value) or len(set(value)) != len(value)
            ):
                raise ValidationFailure("Projection graph lists require unique nonempty identities")
            result[key] = value
        else:
            if (
                not isinstance(value, str)
                or key
                in {"chunk_id", "document_id", "tenant_id", "graph_name", "release_id", "corpus_id"}
                and not value
            ):
                raise ValidationFailure(
                    "Projection source identity and text fields must be strings"
                )
            result[key] = value
    try:
        payload = json.dumps(
            result, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except (ValueError, UnicodeError) as exc:
        raise ValidationFailure("Projection row is not canonical Unicode JSON") from exc
    if len(payload) > max_row_bytes:
        raise ResourceLimitError("Projection row exceeds its native byte budget")
    return payload


class ProjectionDigest:
    """Streaming canonical rows in strictly increasing chunk identity order."""

    def __init__(
        self,
        *,
        dimensions=None,
        max_rows=DEFAULT_MAX_ROWS,
        max_row_bytes=DEFAULT_MAX_ROW_BYTES,
        max_total_bytes=DEFAULT_MAX_TOTAL_BYTES,
    ):
        if min(max_rows, max_row_bytes, max_total_bytes) <= 0:
            raise ValueError("Projection fingerprint budgets must be positive")
        self.dimensions, self.max_rows = dimensions, max_rows
        self.max_row_bytes, self.max_total_bytes = max_row_bytes, max_total_bytes
        self.count, self.bytes, self.after = 0, 0, None
        self.hasher = hashlib.sha256()

    def add(self, row):
        payload = canonical_projection_row(
            row, dimensions=self.dimensions, max_row_bytes=self.max_row_bytes
        )
        self.add_canonical(row["chunk_id"], payload)

    def add_canonical(self, chunk_id, payload):
        if self.after is not None and chunk_id <= self.after:
            raise ValidationFailure("Projection scan did not advance by unique chunk identity")
        if self.count + 1 > self.max_rows or self.bytes + len(payload) + 1 > self.max_total_bytes:
            raise ResourceLimitError(
                "Projection fingerprint exceeds its explicit row or byte budget"
            )
        self.hasher.update(payload)
        self.hasher.update(b"\n")
        self.count += 1
        self.bytes += len(payload) + 1
        self.after = chunk_id

    def finish(self):
        return {
            "count": self.count,
            "content_digest": self.hasher.hexdigest(),
            "algorithm": ALGORITHM,
        }


class ProjectionAccumulator:
    """Session-local PostgreSQL rows; duplicates are immutable and retry-safe."""

    def __init__(
        self,
        *,
        engine,
        dimensions=None,
        max_rows=DEFAULT_MAX_ROWS,
        max_row_bytes=DEFAULT_MAX_ROW_BYTES,
        max_total_bytes=DEFAULT_MAX_TOTAL_BYTES,
    ):
        from sqlalchemy import Column, LargeBinary, MetaData, Table, Text

        if engine.dialect.name != "postgresql":
            raise ValueError("Projection accumulation requires PostgreSQL")
        self.options = dict(
            dimensions=dimensions,
            max_rows=max_rows,
            max_row_bytes=max_row_bytes,
            max_total_bytes=max_total_bytes,
        )
        ProjectionDigest(**self.options)
        self.table = Table(
            "projection_" + uuid4().hex,
            MetaData(),
            Column("chunk_id", Text(collation="C"), primary_key=True),
            Column("canonical", LargeBinary, nullable=False),
            prefixes=["TEMPORARY"],
            postgresql_on_commit="PRESERVE ROWS",
        )
        self.connection = engine.connect()
        try:
            with self.connection.begin():
                self.table.create(self.connection)
        except BaseException:
            self.connection.close()
            raise
        self.count, self.bytes = 0, 0
        self._closed = False

    def add_rows(self, rows):
        from monitoring_audit.persistence import accept_immutable, batches

        def canonical_rows():
            for row in rows:
                yield {
                    "chunk_id": row["chunk_id"],
                    "canonical": canonical_projection_row(
                        row,
                        dimensions=self.options["dimensions"],
                        max_row_bytes=self.options["max_row_bytes"],
                    ),
                }

        def conflict():
            return EvidenceIntegrityError(
                "Expected projection chunk identity was reused for different content"
            )

        count, byte_count = self.count, self.bytes
        with self.connection.begin():
            # Stream the input into bounded batches; never retain the whole projection.
            for batch in batches(self.connection, self.table, canonical_rows()):
                inserted = accept_immutable(
                    self.connection,
                    self.table,
                    batch,
                    keys=("chunk_id",),
                    compare=("canonical",),
                    conflict=conflict,
                )
                count += len(inserted)
                byte_count += sum(len(row["canonical"]) + 1 for row in inserted)
                if count > self.options["max_rows"] or byte_count > self.options["max_total_bytes"]:
                    raise ResourceLimitError(
                        "Expected projection exceeds its explicit row or byte budget"
                    )
        self.count, self.bytes = count, byte_count

    def add(self, row):
        self.add_rows([row])

    def finish(self):
        from sqlalchemy import select

        result = ProjectionDigest(**self.options)
        with self.connection.begin():
            query = (
                select(self.table).order_by(self.table.c.chunk_id).execution_options(yield_per=1000)
            )
            with self.connection.execute(query) as cursor:
                for chunk_id, payload in cursor:
                    result.add_canonical(chunk_id, payload)
        return result.finish()

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            # Return no temporary source content to an injected connection pool.
            self.connection.execution_options(yield_per=None, stream_results=False)
            with self.connection.begin():
                self.table.drop(self.connection)
        finally:
            self.connection.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def verify_projection(adapter, expected, **budgets):
    fingerprint = getattr(adapter, "projection_fingerprint", None)
    if not callable(fingerprint):
        raise CapabilityUnavailableError(
            "Search adapter does not implement frozen projection content fingerprints"
        )
    if (
        set(expected) != {"count", "content_digest", "algorithm"}
        or expected["algorithm"] != ALGORITHM
        or not isinstance(expected["count"], int)
        or isinstance(expected["count"], bool)
        or expected["count"] < 0
        or not isinstance(expected["content_digest"], str)
        or not re.fullmatch(r"[0-9a-f]{64}", expected["content_digest"])
    ):
        raise ValidationFailure("Expected projection fingerprint is malformed or unsupported")
    actual = fingerprint(**budgets)
    if actual != expected:
        raise ValidationFailure(
            "Frozen search projection content differs from its expected artifact rows"
        )
    return actual
