"""Exact structural reuse through ordinary extraction validation and acceptance.

Plans are observations, never authority. Execution recomputes their dependencies
under current policy and delegates candidate acceptance to the configured store.
"""

import asyncio
from copy import copy
from typing import Any, Literal

from chunk_embed.audit import AuditSession
from chunk_embed.client import child_context
from chunk_embed.contracts import Contract
from chunk_embed.provenance import ExecutionContext
from pydantic import Field, model_validator

from .checkpoints import AcceptedWindow, AdmittedSource
from .errors import ConflictError, SecurityPolicyError, ValidationFailure
from .identity import digest, identifier
from .metadata import MetadataBundle
from .models import AssertionProposal, EntityProposal, ExtractionResult, ModelOutput


class SourceRange(Contract):
    block_id: str
    start: int = Field(ge=0)
    end: int = Field(gt=0)

    @model_validator(mode="after")
    def ordered(self):
        if self.end <= self.start:
            raise ValueError("Source range must be nonempty and ordered")
        return self


class SectionMapping(Contract):
    path: tuple[str, ...]
    previous: SourceRange
    target: SourceRange
    content_sha256: str


class WindowDecision(Contract):
    index: int = Field(ge=0)
    window_id: str
    action: Literal["reuse", "extract"]
    reason: str
    previous_window_id: str | None = None
    previous_payload_sha256: str | None = None


class ChangeProposal(Contract):
    id: str
    previous_assertion_id: str
    action: Literal["supersede", "remove"]
    replacement_ids: tuple[str, ...] = ()
    state: Literal["proposed"] = "proposed"


class IncrementalPlan(Contract):
    schema_version: Literal["1.0"] = "1.0"
    id: str
    previous_result_id: str
    previous_result_sha256: str
    target_generation_id: str
    target_source_sha256: str
    fingerprint: str
    computation_fingerprint: str
    mappings: tuple[SectionMapping, ...]
    windows: tuple[WindowDecision, ...]


class IncrementalResult(Contract):
    plan: IncrementalPlan
    result: ExtractionResult
    changes: tuple[ChangeProposal, ...]


def _authorize(client, policy, context, previous, target):
    if previous.provenance.context.tenant_id != context.tenant_id or any(
        d.source.tenant_id not in (None, context.tenant_id) for d in (previous.document, target)
    ):
        raise SecurityPolicyError("Incremental sources cross tenant boundaries")
    # Both versions are protected reads, even when extraction of the target is local.
    for phase, document in (
        ("incremental_previous_read", previous.document),
        ("incremental_target_read", target),
    ):
        policy.check(
            phase, context=context, inputs=document, capabilities=client.provider.capabilities
        )


def _sections(document, allow_block_identity):
    from chunk_embed.provenance import section_fingerprint

    result: dict[tuple[str, ...], list[Any]] = {}
    blocks = {b.block_id: b for b in document.blocks}
    scoped_blocks = set()
    provenance = document.provenance
    if provenance:
        fingerprints = {fp.id: fp for fp in provenance.section_fingerprints}
        for section in provenance.document_sections:
            if (
                section.document_id != document.document_id
                or section.source_version_id != document.source.source_version_id
                or section.structural_origin != "source"
                or not section.path_refs
            ):
                continue
            scoped_blocks.update(section.block_ids)
            fp = fingerprints.get(section.fingerprint_id)
            if fp is None or not section.spans or section.spans != fp.spans:
                continue
            pieces = []
            for span in section.spans:
                block = blocks.get(span.block_id)
                if block is None or span.end > len(block.text) or span.end <= span.start:
                    break
                pieces.append(
                    (span.block_id, span.start, span.end, block.text[span.start : span.end])
                )
            else:
                actual = section_fingerprint(section.source_version_id, pieces)
                if actual != fp:
                    continue
                # Section paths identify structure; repeated identical content alone
                # never identifies which occurrence moved.
                result.setdefault(tuple(section.path_refs), []).append(pieces)
    for block in document.blocks:
        if block.block_id in scoped_blocks:
            continue
        path = tuple(block.section_path)
        if not path and allow_block_identity:
            path = ("block", block.block_id)
        if path:
            result.setdefault(path, []).append([(block.block_id, 0, len(block.text), block.text)])
    return result


def _mappings(previous, target):
    from chunk_embed.provenance import section_fingerprint

    if previous.document_id != target.document_id:
        return ()
    stable_source = previous.source == target.source
    old = _sections(previous, stable_source)
    new = _sections(target, stable_source)
    mappings = []
    for path, sections in old.items():
        targets = new.get(path, [])
        if len(sections) != 1 or len(targets) != 1:
            continue
        pieces, target_pieces = sections[0], targets[0]
        if len(pieces) != len(target_pieces) or [p[3] for p in pieces] != [
            p[3] for p in target_pieces
        ]:
            continue
        for a, b in zip(pieces, target_pieces, strict=True):
            mappings.append(
                SectionMapping(
                    path=path,
                    previous=SourceRange(block_id=a[0], start=a[1], end=a[2]),
                    target=SourceRange(block_id=b[0], start=b[1], end=b[2]),
                    content_sha256=section_fingerprint(
                        previous.source.source_version_id, [a]
                    ).content_sha256,
                )
            )
    return tuple(mappings)


def _piece(piece, mappings):
    matches = [
        m
        for m in mappings
        if m.previous.block_id == piece.block_id
        and m.previous.start <= piece.start
        and piece.start + len(piece.text) <= m.previous.end
    ]
    if len(matches) != 1:
        raise ValidationFailure("Source dependency has no exact unambiguous section mapping")
    m = matches[0]
    return AdmittedSource(
        block_id=m.target.block_id,
        start=m.target.start + piece.start - m.previous.start,
        text=piece.text,
    )


async def _plan_incremental(
    client,
    previous,
    source,
    *,
    context=None,
    policy=None,
    ontology=None,
    class_uris=None,
    reference_data=(),
    entitlement_definitions=(),
    sink=None,
):
    if client.provider is None:
        from .errors import CapabilityUnavailableError

        raise CapabilityUnavailableError("Configure a completion provider explicitly")
    previous = ExtractionResult.model_validate(previous)
    context = context or ExecutionContext(tenant_id="local", actor_id="local-operator")
    policy = policy or client.policy
    target = client._input(source)
    target_windows = client._windows(target)
    _authorize(client, policy, context, previous, target)
    if any(
        r.tenant_id not in (None, context.tenant_id)
        for r in (*reference_data, *entitlement_definitions)
    ):
        raise SecurityPolicyError("Incremental context metadata crosses tenant boundaries")
    upstream: list[Any] = []
    for item in (source, getattr(source, "chunking", None), getattr(source, "embeddings", None)):
        records = getattr(item, "metadata", ())
        upstream.extend(records.records if isinstance(records, MetadataBundle) else records)
    inputs = client._identity_inputs(
        source,
        target,
        client.config,
        context,
        policy,
        ontology,
        class_uris,
        reference_data,
        entitlement_definitions,
        upstream,
    )
    # Opaque retrievers are never invoked merely to preview reuse eligibility.
    opaque = any(
        (
            client.planner,
            client.verifier,
            client.resolver,
            client.context_reader,
            client.ontology_retriever,
        )
    ) or bool(client.strategies)
    ontology_payload = None
    if not client.ontology_retriever:
        ontology_payload, _ = await asyncio.to_thread(
            client._ontology,
            ontology,
            class_uris,
            " ".join(b.text[:200] for b in target.blocks[:10]),
        )
    fingerprint = digest({"plan": digest(inputs), "ontology_context": ontology_payload})
    computation = digest(
        {
            **{k: v for k, v in inputs.items() if k not in {"source", "source_content"}},
            "source_context": {
                k: getattr(target.source, k)
                for k in ("tenant_id", "workspace_id", "policy_refs", "classification")
            },
            "ontology_context": ontology_payload,
            "ontology_query": digest(" ".join(b.text[:200] for b in target.blocks[:10]))
            if ontology
            else None,
        }
    )
    mappings = _mappings(previous.document, target)
    accepted = []
    eligible = (
        previous.computation_fingerprint == computation
        and not opaque
        and client.checkpoint_store is not None
        and len(previous.coverage) <= client.config.max_windows
    )
    if eligible:
        for coverage in previous.coverage:
            if coverage.state != "accepted":
                continue
            value = await asyncio.to_thread(client.checkpoint_store.load, coverage.window_id)
            if value:
                accepted.append(AcceptedWindow.model_validate(value))
    decisions = []
    deep_layout_changed = client.config.strategy == "agentic_deep" and (
        len(previous.coverage) != len(target_windows)
        or len(mappings) != len(previous.document.blocks)
        or [m.path for m in mappings] != [tuple(b.section_path) for b in target.blocks]
    )
    fallback_reason = (
        "missing_computation_pin"
        if previous.computation_fingerprint is None
        else "opaque_context_dependencies"
        if opaque
        else "computation_context_changed"
        if previous.computation_fingerprint != computation
        else "global_preview_dependencies_changed"
        if deep_layout_changed
        else "accepted_window_unavailable"
        if not accepted
        else "changed_or_unproven_dependencies"
    )
    for index, blocks in enumerate(target_windows):
        key = identifier("window", fingerprint, index, blocks)
        winner = None
        for snapshot in accepted:
            if (
                snapshot.fingerprint != previous.fingerprint
                or snapshot.computation_fingerprint != computation
                or snapshot.out_of_vocabulary
                or not snapshot.dependencies_complete
                or snapshot.dependencies_scope != "explicit"
                or snapshot.source_windows is None
                or deep_layout_changed
                or snapshot.source_generation_id != previous.document.generation_id
                or snapshot.source_digest
                != digest(previous.document.model_dump(exclude={"provenance"}))
            ):
                continue
            try:
                rebound = tuple(_piece(p, mappings) for p in snapshot.source_windows)
                for piece in (*snapshot.admitted, *snapshot.context_dependencies):
                    _piece(piece, mappings)
                if [p.model_dump() for p in rebound] != blocks:
                    continue
                if client.config.strategy == "agentic_deep" and snapshot.index != index:
                    continue
                winner = snapshot
                break
            except ValidationFailure:
                continue
        decisions.append(
            WindowDecision(
                index=index,
                window_id=key,
                action="reuse" if winner else "extract",
                reason="exact_dependencies" if winner else fallback_reason,
                previous_window_id=winner.key if winner else None,
                previous_payload_sha256=winner.payload_sha256 if winner else None,
            )
        )
    _authorize(client, policy, context, previous, target)
    values = dict(
        previous_result_id=previous.id,
        previous_result_sha256=digest(previous),
        target_generation_id=target.generation_id,
        target_source_sha256=digest(target.model_dump(exclude={"provenance"})),
        fingerprint=fingerprint,
        computation_fingerprint=computation,
        mappings=mappings,
        windows=tuple(decisions),
    )
    return IncrementalPlan(id=identifier("incremental-plan", values), **values)


async def plan_incremental(client, previous, source, **kwargs):
    from .errors import ResourceLimitError

    try:
        async with asyncio.timeout(client.config.deadline_seconds):
            return await _plan_incremental(client, previous, source, **kwargs)
    except TimeoutError as exc:
        raise ResourceLimitError("Incremental planning deadline exhausted") from exc


def _restored(snapshot, span_mapper=lambda value: value, refs_mapper=lambda value: value):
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


class _RebindingStore:
    def __init__(self, client, previous, target, plan, context, policy, ontology, class_uris):
        self.client, self.store = client, client.checkpoint_store
        self.previous, self.target, self.plan = previous, target, plan
        self.context, self.policy, self.ontology, self.class_uris = (
            context,
            policy,
            ontology,
            class_uris,
        )
        self.durable = getattr(self.store, "durable", False)

    def load(self, key):
        _authorize(self.client, self.policy, self.context, self.previous, self.target)
        existing = self.store.load(key)
        decision = next(
            (d for d in self.plan.windows if d.window_id == key and d.action == "reuse"), None
        )
        if existing or decision is None:
            return existing
        old = AcceptedWindow.model_validate(self.store.load(decision.previous_window_id))
        if old.payload_sha256 != decision.previous_payload_sha256 or old.source_windows is None:
            raise ConflictError("Incremental source checkpoint changed")
        restored = _restored(old)
        checked = self.client._validate(
            restored,
            self.previous.document,
            [v.model_dump() for v in old.admitted],
            self.ontology,
            self.class_uris,
        )
        if digest(checked[0]) != digest(old.accepted[0]) or digest(checked[2]) != digest(
            old.accepted[2]
        ):
            raise ValidationFailure("Incremental checkpoint candidates differ from original source")
        blocks = {b.block_id: b for b in self.target.blocks}
        refmap: dict[str, tuple[str, ...]] = {}
        for m in self.plan.mappings:
            original = next(
                b for b in self.previous.document.blocks if b.block_id == m.previous.block_id
            )
            # A source reference shared across sections is ambiguous and cannot be rebound.
            for ref in original.evidence_refs:
                value = tuple(blocks[m.target.block_id].evidence_refs)
                if ref in refmap and refmap[ref] != value:
                    raise ValidationFailure("Ambiguous source evidence reference")
                refmap[ref] = value

        def refs(values):
            if any(v not in refmap for v in values):
                raise ValidationFailure("Unmapped source evidence reference")
            return list(dict.fromkeys(r for v in values for r in refmap[v]))

        def span(value):
            piece = _piece(
                AdmittedSource(block_id=value.block_id, start=value.start, text=value.quote),
                self.plan.mappings,
            )
            if (
                blocks[piece.block_id].text[piece.start : piece.start + len(piece.text)]
                != piece.text
            ):
                raise ValidationFailure("Rebound source quote differs")
            return value.model_copy(
                update={
                    "block_id": piece.block_id,
                    "start": piece.start,
                    "end": piece.start + len(piece.text),
                    "evidence_refs": tuple(refs(value.evidence_refs)),
                }
            )

        output = _restored(old, span, refs)
        admitted = tuple(_piece(v, self.plan.mappings) for v in old.admitted)
        values = self.client._validate(
            output, self.target, [v.model_dump() for v in admitted], self.ontology, self.class_uris
        )
        assertion_ids = {a.id: b.id for a, b in zip(old.accepted[2], values[2], strict=True)}
        session = AuditSession(child_context(self.context))
        session.import_provenance(old.provenance)
        session.event(
            "entity_extract.incremental_reuse",
            subject_id=key,
            details={"plan_id": self.plan.id, "previous_window_id": old.key},
        )
        session.finish("complete")
        rebound = AcceptedWindow(
            key=key,
            fingerprint=self.plan.fingerprint,
            strategy=old.strategy,
            source_generation_id=self.target.generation_id,
            source_digest=self.plan.target_source_sha256,
            index=decision.index,
            output=output,
            accepted=(
                tuple(values[0]),
                tuple(values[1]),
                tuple(values[2]),
                tuple(values[3]),
                tuple(values[4]),
            ),
            admitted=admitted,
            context_dependencies=tuple(
                _piece(v, self.plan.mappings) for v in old.context_dependencies
            ),
            computation_fingerprint=self.plan.computation_fingerprint,
            source_windows=tuple(_piece(v, self.plan.mappings) for v in old.source_windows),
            dependencies_scope="explicit",
            assessments=tuple(
                a.model_copy(update={"assertion_id": assertion_ids[a.assertion_id]})
                for a in old.assessments
            ),
            ontology_contexts=old.ontology_contexts,
            provenance=session.bundle,
            actions=({"stage": "incremental_reuse", "plan_id": self.plan.id},),
        )
        _authorize(self.client, self.policy, self.context, self.previous, self.target)
        return self.store.accept(key, rebound.model_dump(mode="json"))

    def accept(self, key, value):
        return self.store.accept(key, value)

    save = accept


async def extract_incremental(client, previous, source, *, plan=None, **kwargs):
    current = await plan_incremental(client, previous, source, **kwargs)
    if plan is not None and IncrementalPlan.model_validate(plan) != current:
        raise ConflictError("Incremental plan differs from current inputs or dependencies")
    previous = ExtractionResult.model_validate(previous)
    target = client._input(source)
    clone = copy(client)
    parent = kwargs.get("context") or ExecutionContext(tenant_id="local", actor_id="local-operator")
    lineage = AuditSession(child_context(parent))
    lineage.import_provenance(previous.provenance)
    if target.provenance:
        lineage.import_provenance(target.provenance)
    bound_target = target.model_copy(update={"provenance": lineage.finish("complete")})
    clone._input = lambda value: bound_target
    if client.checkpoint_store is not None:
        clone.checkpoint_store = _RebindingStore(
            client,
            previous,
            target,
            current,
            kwargs.get("context") or ExecutionContext(tenant_id="local", actor_id="local-operator"),
            kwargs.get("policy") or client.policy,
            kwargs.get("ontology"),
            kwargs.get("class_uris"),
        )
    execution_kwargs = {
        **kwargs,
        "context": child_context(
            kwargs.get("context") or ExecutionContext(tenant_id="local", actor_id="local-operator")
        ),
    }
    result = await clone.aextract(source, **execution_kwargs)

    def signature(a, entities):
        def endpoint(key):
            entity = entities.get(key)
            return (entity.label, entity.kind) if entity else None

        q = a.qualifiers.model_dump(exclude={"supporting_refs"}) if a.qualifiers else None
        if q:
            q["quantities"] = [
                {k: v for k, v in item.items() if k != "supporting_refs"}
                for item in q["quantities"]
            ]
        validity = a.validity.model_dump() if a.validity else None
        if validity:
            validity["source_times"] = [
                {k: v for k, v in item.items() if k != "evidence_refs"}
                for item in validity.get("source_times", ()) or ()
            ]
        return digest(
            (
                endpoint(a.subject_id),
                a.predicate_uri,
                endpoint(a.object_id),
                a.literal,
                a.datatype,
                a.language,
                q,
                validity,
            )
        )

    old_entities = {e.id: e for e in previous.entities}
    new_entities = {e.id: e for e in result.entities}
    old_evidence = {e.assertion_id: e.spans for e in previous.evidence}
    new_evidence = {e.assertion_id: e.spans for e in result.evidence}

    def support(spans, rebind=False):
        values = []
        for span in spans:
            piece = AdmittedSource(block_id=span.block_id, start=span.start, text=span.quote)
            if rebind:
                piece = _piece(piece, current.mappings)
            values.append(piece.model_dump())
        return digest(values)

    changes = []
    for old in previous.assertions:
        try:
            mapped_support = support(old_evidence[old.id], rebind=True)
        except ValidationFailure:
            mapped_support = None
        replacements = tuple(
            a.id
            for a in result.assertions
            if mapped_support is not None
            and mapped_support == support(new_evidence[a.id])
            and signature(old, old_entities) == signature(a, new_entities)
        )
        changes.append(
            ChangeProposal(
                id=identifier("incremental-change", current.id, old.id, replacements),
                previous_assertion_id=old.id,
                action="supersede" if replacements else "remove",
                replacement_ids=replacements,
            )
        )
    return IncrementalResult(plan=current, result=result, changes=tuple(changes))
