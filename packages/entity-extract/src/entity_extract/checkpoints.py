"""Typed accepted-window snapshots with immutable first-winner acceptance."""

from collections.abc import Callable, Sequence
from copy import deepcopy
from threading import RLock
from typing import Literal

from chunk_embed.contracts import Contract
from chunk_embed.provenance import ProvenanceBundle
from pydantic import Field, model_serializer, model_validator

from .errors import ConflictError, SecurityPolicyError
from .identity import digest
from .models import (
    AssertionProposal,
    Assessment,
    ClaimEvidence,
    EntityProposal,
    EvidenceSpan,
    Mention,
    ModelOutput,
)
from .semantic import AssertionRecord, EntityRecord


class AdmittedSource(Contract):
    block_id: str
    start: int = Field(ge=0)
    text: str


class AcceptedWindow(Contract):
    schema_version: Literal["1.1"] = "1.1"
    key: str
    fingerprint: str
    strategy: str
    source_generation_id: str
    source_digest: str
    index: int = Field(ge=0)
    state: Literal["complete"] = "complete"
    output: ModelOutput
    computation_fingerprint: str | None = None
    source_windows: tuple[AdmittedSource, ...] | None = None
    dependencies_scope: Literal["explicit", "whole_document", "unknown"] | None = None
    accepted: tuple[
        tuple[EntityRecord, ...],
        tuple[Mention, ...],
        tuple[AssertionRecord, ...],
        tuple[ClaimEvidence, ...],
        tuple[str, ...],
    ]
    admitted: tuple[AdmittedSource, ...]
    context_dependencies: tuple[AdmittedSource, ...] = ()
    dependencies_complete: bool = True
    assessments: tuple[Assessment, ...] = ()
    ontology_contexts: tuple[dict, ...] = ()
    actions: tuple[dict, ...] = ()
    out_of_vocabulary: tuple[dict, ...] = ()
    provenance: ProvenanceBundle
    payload_sha256: str | None = None

    @model_serializer(mode="wrap")
    def legacy_shape(self, handler):
        result = handler(self)
        for name in ("computation_fingerprint", "source_windows", "dependencies_scope"):
            if getattr(self, name) is None:
                result.pop(name, None)
        return result

    @model_validator(mode="after")
    def checked(self):
        checksum = digest(self.model_dump(mode="json", exclude={"payload_sha256"}))
        if self.payload_sha256 is not None and self.payload_sha256 != checksum:
            raise ValueError("Accepted window checksum differs")
        object.__setattr__(self, "payload_sha256", checksum)
        assertions = {a.id for a in self.accepted[2]}
        if (
            len({a.assertion_id for a in self.assessments}) != len(self.assessments)
            or not {a.assertion_id for a in self.assessments} <= assertions
        ):
            raise ValueError("Window assessments differ from accepted assertions")
        if {e.assertion_id for e in self.accepted[3]} != assertions:
            raise ValueError("Window evidence omits or invents accepted assertions")
        if (
            self.strategy != "llm_joint"
            and {a.assertion_id for a in self.assessments} != assertions
        ):
            raise ValueError("Completed staged windows require every support assessment")
        return self


def restore_accepted_output(
    snapshot: AcceptedWindow,
    *,
    span_mapper: Callable[[EvidenceSpan], EvidenceSpan] | None = None,
    refs_mapper: Callable[[Sequence[str]], Sequence[str]] | None = None,
) -> ModelOutput:
    """Reconstruct accepted proposals for ordinary source validation.

    Entity order follows first mention occurrence; the last mention for each
    entity supplies its accepted fields. Only the explicit mappers may rebind
    original spans or qualifier/source-time references. Candidate identity and
    source validation remain the caller's responsibility.
    """
    span_mapper = span_mapper or (lambda value: value)
    refs_mapper = refs_mapper or (lambda value: value)
    mentions = {m.entity_id: m for m in snapshot.accepted[1]}
    evidence = {e.assertion_id: e.spans for e in snapshot.accepted[3]}
    assertions = []
    for a in snapshot.accepted[2]:
        q = a.qualifiers
        if q:
            q = q.model_copy(
                update={
                    "supporting_refs": refs_mapper(q.supporting_refs),
                    "quantities": [
                        v.model_copy(update={"supporting_refs": refs_mapper(v.supporting_refs)})
                        for v in q.quantities
                    ],
                }
            )
        validity = a.validity
        if validity:
            validity = validity.model_copy(
                update={
                    "source_times": tuple(
                        v.model_copy(update={"evidence_refs": tuple(refs_mapper(v.evidence_refs))})
                        for v in validity.source_times
                    )
                    if validity.source_times is not None
                    else None
                }
            )
        assertions.append(
            AssertionProposal(
                subject=a.subject_id,
                predicate_uri=a.predicate_uri,
                object=a.object_id,
                literal=a.literal,
                datatype=a.datatype,
                language=a.language,
                evidence=tuple(span_mapper(s) for s in evidence[a.id]),
                qualifiers=q,
                validity=validity,
            )
        )
    return ModelOutput(
        entities=tuple(
            EntityProposal(
                local_id=m.entity_id,
                label=m.label,
                class_uri=m.class_uri,
                evidence=tuple(span_mapper(s) for s in m.evidence),
            )
            for m in mentions.values()
        ),
        assertions=tuple(assertions),
    )


class MemoryCheckpointStore:
    durable = False

    def __init__(self, *, tenant_id=None, authorize=None):
        self.tenant_id, self.authorize = tenant_id, authorize
        self._values = {}
        self._lock = RLock()

    def _check(self, action, value=None):
        if (
            value is not None
            and self.tenant_id is not None
            and value.provenance.context.tenant_id != self.tenant_id
        ):
            raise SecurityPolicyError("Checkpoint belongs to another tenant")
        if self.authorize is not None and self.authorize(action, value) is not True:
            raise SecurityPolicyError("Current checkpoint access denied")

    def _prepare(self, key, value):
        parsed = AcceptedWindow.model_validate(
            value.model_dump(mode="json") if isinstance(value, AcceptedWindow) else value
        )
        if parsed.key != key:
            raise ConflictError("Checkpoint key differs from bound input")
        self._check("write", parsed)
        return parsed

    @staticmethod
    def _winner(old, incoming):
        if (
            old.key,
            old.strategy,
            old.fingerprint,
            old.source_generation_id,
            old.source_digest,
            old.index,
        ) != (
            incoming.key,
            incoming.strategy,
            incoming.fingerprint,
            incoming.source_generation_id,
            incoming.source_digest,
            incoming.index,
        ):
            raise ConflictError("Checkpoint input identity conflicts")
        return old

    def load(self, key):
        self._check("read")
        with self._lock:
            wire = deepcopy(self._values.get(key))
        if wire:
            self._check("read", AcceptedWindow.model_validate(wire))
        return wire

    def accept(self, key, value):
        parsed = self._prepare(key, value)
        with self._lock:
            old = self._values.get(key)
            winner = self._winner(AcceptedWindow.model_validate(old), parsed) if old else parsed
            self._check("read", winner)
            wire = winner.model_dump(mode="json")
            self._values.setdefault(key, wire)
            return deepcopy(wire)

    def save(self, key, value):
        """Compatibility spelling; callers must use the returned accepted winner."""
        return self.accept(key, value)


class PostgresCheckpointStore(MemoryCheckpointStore):
    """Optional explicit PostgreSQL storage; construction performs no DDL."""

    durable = True

    def __init__(self, *, engine, tenant_id, authorize=None):
        super().__init__(tenant_id=tenant_id, authorize=authorize)
        if engine.dialect.name != "postgresql":
            raise ValueError("Checkpoint storage requires PostgreSQL")
        import sqlalchemy as sa

        self.engine, self.sa = engine, sa
        self.schema = sa.MetaData()
        self.table = sa.Table(
            "entity_extract_windows",
            self.schema,
            sa.Column("tenant", sa.String(256), primary_key=True),
            sa.Column("key", sa.String(512), primary_key=True),
            sa.Column("fingerprint", sa.String(64), nullable=False),
            sa.Column("payload_sha256", sa.String(64), nullable=False),
            sa.Column("payload", sa.Text, nullable=False),
        )

    def initialize(self):
        with self.engine.begin() as connection:
            self.schema.create_all(connection)

    @staticmethod
    def _decode(row):
        if row is None:
            return None
        value = AcceptedWindow.model_validate_json(row.payload)
        if (value.fingerprint, value.payload_sha256) != (row.fingerprint, row.payload_sha256):
            raise ConflictError("Checkpoint receipt checksum differs")
        return value

    def load(self, key):
        self._check("read")
        with self.engine.connect() as connection:
            row = connection.execute(
                self.sa.select(self.table).where(
                    self.table.c.tenant == self.tenant_id, self.table.c.key == key
                )
            ).first()
        value = self._decode(row)
        if value is not None:
            self._check("read", value)
        return value.model_dump(mode="json") if value is not None else None

    def accept(self, key, value):
        from sqlalchemy.dialects.postgresql import insert

        parsed = self._prepare(key, value)
        with self.engine.begin() as connection:
            connection.execute(
                insert(self.table)
                .values(
                    tenant=self.tenant_id,
                    key=key,
                    fingerprint=parsed.fingerprint,
                    payload_sha256=parsed.payload_sha256,
                    payload=parsed.model_dump_json(),
                )
                .on_conflict_do_nothing(index_elements=["tenant", "key"])
            )
            old = self._decode(
                connection.execute(
                    self.sa.select(self.table).where(
                        self.table.c.tenant == self.tenant_id, self.table.c.key == key
                    )
                ).first()
            )
            if old is None:
                raise ConflictError("Accepted checkpoint is unavailable")
            winner = self._winner(old, parsed)
            self._check("read", winner)
            return winner.model_dump(mode="json")


class LedgerCheckpointStore(MemoryCheckpointStore):
    """Host-owned first acceptance and fencing, without runtime dependencies."""

    durable = True

    def __init__(self, ledger, *, tenant_id, actor, authorize, claim=None):
        super().__init__(tenant_id=tenant_id, authorize=authorize)
        self.ledger, self.actor, self.claim = ledger, actor, claim
        self.durable = ledger.engine.dialect.name == "postgresql"

    def _fence(self):
        claim = self.claim() if callable(self.claim) else self.claim
        if claim is not None:
            self.ledger.assert_claim(claim)
        return claim

    def load(self, key):
        self._check("read")
        self._fence()
        row = self.ledger.get("extraction_sdk_window", key, tenant=self.tenant_id)
        value = AcceptedWindow.model_validate(row["payload"]["checkpoint"]) if row else None
        if value is not None:
            self._check("read", value)
        self._fence()
        return value.model_dump(mode="json") if value is not None else None

    def accept(self, key, value):
        parsed = self._prepare(key, value)
        claim = self._fence()
        row = dict(
            kind="extraction_sdk_window",
            id=key,
            tenant=self.tenant_id,
            payload={"checkpoint": parsed.model_dump(mode="json")},
            expected_revision=0,
            parents=[parsed.source_generation_id],
        )
        try:
            if claim is not None:
                self.ledger.commit_claim(claim, records=[row], actor=self.actor)
            else:
                self.ledger.put(**row, actor=self.actor)
        except ConflictError:
            self._fence()
        winner = self.load(key)
        if winner is None:
            raise ConflictError("No accepted checkpoint is available under the current claim")
        return self._winner(AcceptedWindow.model_validate(winner), parsed).model_dump(mode="json")
