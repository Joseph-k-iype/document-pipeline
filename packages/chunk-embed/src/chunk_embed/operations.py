"""Explicit governed embedding execution for trusted host integrations.

An operation binds inputs and authority, not a permanent authorization grant.
The host still verifies protected artifacts and owns durable output acceptance.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from .audit import AuditSession, AuditSink
from .errors import ValidationFailure
from .governance import GovernancePolicy
from .identity import digest, identifier
from .provenance import ExecutionContext, ProvenanceBundle, RunItem

if TYPE_CHECKING:
    from .embeddings import EmbeddingClient, EmbeddingInput, EmbeddingResult


@dataclass(frozen=True)
class EmbeddingOperation:
    """One embedding activity with explicit host authority and result transport.

    Create through ``EmbeddingClient.operation``. ``authorize`` rechecks current
    policy before a host's protected receipt lookup/acceptance; it is not a token.
    ``record_reuse`` audits a host-verified receipt, without reading its artifact
    or asserting that arbitrary vectors match these inputs. The host must verify
    its trusted input/producer identity, artifact digest and vector contract.
    """

    _client: EmbeddingClient = field(repr=False)
    _values: object = field(repr=False)
    context: ExecutionContext
    purpose: Literal["document", "query"]
    _policy: GovernancePolicy = field(repr=False)
    _sink: AuditSink | None = field(default=None, repr=False)

    def __post_init__(self):
        # Freeze the caller's input associations across awaits and concurrent calls.
        # Typed provenance is already deeply frozen; its mapping proxies are not
        # pickleable and must retain their original immutable record identities.
        from .embeddings import EmbeddingInput

        memo = (
            {
                id(item.provenance): item.provenance
                for item in self._values
                if isinstance(item, EmbeddingInput)
                and isinstance(item.provenance, ProvenanceBundle)
            }
            if isinstance(self._values, (tuple, list))
            else {}
        )
        object.__setattr__(self, "_values", deepcopy(self._values, memo))

    @property
    def policy_fingerprint(self) -> str:
        return self._policy.fingerprint

    def _inputs(
        self, session: AuditSession, *, producer_provenance: ProvenanceBundle | None = None
    ) -> list[EmbeddingInput]:
        from .embeddings import EmbeddingInput

        if self.purpose not in ("document", "query"):
            raise ValidationFailure("Invalid embedding purpose", stage="embedding")
        inputs = self._client._inputs(self._values)
        if self.purpose == "query" and len(inputs) != 1:
            raise ValidationFailure("A query operation requires one input", stage="embedding")
        histories = (
            [*inputs, EmbeddingInput("", provenance=producer_provenance)]
            if producer_provenance is not None
            else inputs
        )
        self._client._import_provenance(session, histories)
        return inputs

    def _session(self) -> AuditSession:
        return self._client._session(self.context, self._sink, self._policy)

    def authorize(self, *, phase: Literal["cache_reuse", "accept"] = "cache_reuse") -> None:
        """Reauthorize exact inputs before host artifact access or acceptance."""
        session = self._session()
        try:
            if phase not in ("cache_reuse", "accept"):
                raise ValidationFailure("Invalid host authorization phase", stage="governance")
            inputs = self._inputs(session)
            self._client._check(session, self._policy, self.purpose, phase, inputs)
        except BaseException as exc:
            session.fail(exc)
            raise

    def execute(self) -> EmbeddingResult:
        """Return vectors, exact mappings and provenance together."""
        return self._client._run_sync(self.aexecute())

    async def aexecute(self) -> EmbeddingResult:
        # Validate task cardinality inside an audited operation, before disclosure.
        if self.purpose not in ("document", "query") or (
            self.purpose == "query"
            and (not isinstance(self._values, (list, tuple)) or len(self._values) != 1)
        ):
            session = self._session()
            try:
                self._inputs(session)
            except BaseException as exc:
                session.fail(exc)
                raise
        return await self._client._aembed(
            self._values, self.purpose, self.context, self._policy, self._sink
        )

    def record_reuse(
        self,
        producer_id: str,
        *,
        producer_provenance: ProvenanceBundle | None = None,
    ) -> ProvenanceBundle:
        """Return current-consumer evidence for an already host-verified output.

        Historical producer evidence is preserved, never relabeled as a new call.
        Missing history remains explicitly partial. Durable sinks validate imported
        event identities under their trusted tenant before accepting this history.
        """
        session = self._session()
        try:
            if producer_provenance is not None and not isinstance(
                producer_provenance, ProvenanceBundle
            ):
                raise ValidationFailure("Producer provenance must be typed", stage="embedding")
            inputs = self._inputs(session, producer_provenance=producer_provenance)
            self._client._check(session, self._policy, self.purpose, "cache_reuse", inputs)
            if not isinstance(producer_id, str) or not producer_id:
                raise ValidationFailure("A producer reference is required", stage="embedding")
            if producer_provenance is not None:
                self._client._verify_staged(producer_provenance)
            else:
                session._update(completeness="partial")
                session.event("cache.provenance_unavailable", subject_id=producer_id)
            # A batch receipt can consume repeated text from distinct sources.
            # Preserve the current positional association without modifying the
            # original producer's immutable parent run items.
            for index, item in enumerate(inputs):
                run_item = RunItem(
                    id=identifier(
                        "reuse-item", self.context.run_id, self.context.operation_id, index
                    ),
                    run_id=self.context.run_id,
                    item_id=item.input_id or identifier("reuse-input", self.context.run_id, index),
                    ordinal=index,
                    status="accepted",
                    output_ids=(producer_id,),
                    annotations={"input_digest": digest(item.text), "purpose": self.purpose},
                )
                session.record(run_item)
                session.edge(self.context.run_id, run_item.id, "contains")
                session.edge(run_item.id, producer_id, "reuses")
                for source in (
                    item.source_version_id,
                    item.source_object_version_id,
                    item.chunk_id,
                ):
                    if source:
                        session.edge(source, run_item.id, "consumed_from")
                if item.run_item_id:
                    session.edge(item.run_item_id, run_item.id, "consumed_by")
            session.edge(producer_id, self.context.run_id, "reused_by")
            session.event("cache.reused", subject_id=producer_id, details={"purpose": self.purpose})
            self._client._check(session, self._policy, self.purpose, "accept", inputs)
            return session.finish(output_ids=[producer_id])
        except BaseException as exc:
            session.fail(exc)
            raise
