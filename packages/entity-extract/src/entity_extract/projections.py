"""Downstream evidence projections, independent of GraphRAG and graph engines.

The BYOG interchange reifies assertions as source-claim nodes. Its relationship
rows express structural roles, never positive semantic shortcuts or approvals.
"""

import base64
import json
from typing import Literal

from chunk_embed.contracts import Contract
from chunk_embed.documents import ChunkDocument
from pydantic import Field

from .errors import ConflictError, SecurityPolicyError, ValidationFailure
from .identity import digest, identifier
from .models import Assessment, ClaimEvidence, ExtractionResult, Mention
from .semantic import AssertionRecord, EntityRecord
from .writing import validate_grounding


class EvidenceProjection(Contract):
    schema_version: Literal["1.0"] = "1.0"
    id: str
    result_digest: str
    source_digest: str
    result: ExtractionResult
    kind: Literal["derived_evidence_projection"] = "derived_evidence_projection"


class GraphRAGEntityRow(Contract):
    id: str
    human_readable_id: int = Field(ge=0)
    title: str
    type: str
    description: str
    text_unit_ids: tuple[str, ...]


class GraphRAGRelationshipRow(Contract):
    id: str
    human_readable_id: int = Field(ge=0)
    source: str
    target: str
    description: str
    weight: float = Field(default=1.0, ge=1.0, le=1.0)
    text_unit_ids: tuple[str, ...]


class GraphRAGTextUnitRow(Contract):
    id: str
    human_readable_id: int = Field(ge=0)
    text: str
    document_id: str
    entity_ids: tuple[str, ...]
    relationship_ids: tuple[str, ...]


class GraphRAGTables(Contract):
    entities: tuple[GraphRAGEntityRow, ...]
    relationships: tuple[GraphRAGRelationshipRow, ...]
    text_units: tuple[GraphRAGTextUnitRow, ...]


class CanonicalMapping(Contract):
    table: Literal["entities", "relationships"]
    table_id: str
    canonical_kind: Literal["entity", "assertion"]
    canonical_id: str
    role: Literal["subject", "object"] | None = None


class EvidenceMapping(Contract):
    text_unit_id: str
    document_id: str
    document_generation_id: str
    source_version_id: str
    block_id: str
    start: int
    end: int
    evidence_refs: tuple[str, ...]


class GraphRAGExport(Contract):
    schema_version: Literal["1.0"] = "1.0"
    id: str
    supported_scope: Literal["graphrag_byog_structural_claims_v1"] = (
        "graphrag_byog_structural_claims_v1"
    )
    relationship_weight_meaning: Literal["structural_unit_weight_not_confidence"] = (
        "structural_unit_weight_not_confidence"
    )
    tables: GraphRAGTables
    tables_digest: str
    mappings: tuple[CanonicalMapping, ...]
    evidence_mappings: tuple[EvidenceMapping, ...]
    sidecar: EvidenceProjection


class ProjectionStatus(Contract):
    stale: bool
    reasons: tuple[Literal["source_changed", "extraction_changed"], ...]


class NeighborhoodLimits(Contract):
    max_hops: int = Field(default=1, ge=0, le=8)
    max_entities: int = Field(default=50, ge=1, le=1000)
    max_assertions: int = Field(default=100, ge=0, le=2000)
    max_evidence_chars: int = Field(default=10000, ge=1, le=128000)
    max_evidence_bytes: int = Field(default=40000, ge=1, le=512000)


class EntityNeighborhood(Contract):
    schema_version: Literal["1.0"] = "1.0"
    kind: Literal["derived_entity_neighborhood"] = "derived_entity_neighborhood"
    result_id: str
    result_digest: str
    source_digest: str
    document_id: str
    document_generation_id: str
    source_version_id: str
    producer_run_id: str
    root_ids: tuple[str, ...]
    entities: tuple[EntityRecord, ...]
    mentions: tuple[Mention, ...]
    assertions: tuple[AssertionRecord, ...]
    evidence: tuple[ClaimEvidence, ...]
    assessments: tuple[Assessment, ...]
    limits: NeighborhoodLimits
    evidence_chars: int
    evidence_bytes: int
    truncated: bool


def _source_digest(source):
    # Producer provenance remains pinned by result_digest, but is not source text.
    return digest(source.model_dump(mode="json", exclude={"provenance"}))


def _title(label, kind, canonical_id):
    encoded = base64.urlsafe_b64encode(canonical_id.encode()).decode().rstrip("=")
    return f"{label} [{kind}:{encoded}]"


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _mentions_by_entity(result):
    mentions: dict[str, list[Mention]] = {}
    for mention in result.mentions:
        mentions.setdefault(mention.entity_id, []).append(mention)
    return mentions


class ProjectionClient:
    def __init__(self, *, authorize=None):
        """Host permission callback: ``(phase=..., context=..., inputs=...)``.

        With no callback this is local in-memory processing; tenant matching is
        still enforced. Hosts must configure their current source-access authority.
        No permission is granted by an extraction result, digest, or projection.
        """
        self.authorize = authorize

    def _allow(self, phase, context, value):
        return (
            self.authorize is None
            or self.authorize(phase=phase, context=context, inputs=value) is True
        )

    def _check(self, phase, context, value):
        if not self._allow(phase, context, value):
            raise SecurityPolicyError("Current projection access denied")

    def _authorize_source(self, source, context):
        if (
            source.provenance is not None
            and source.provenance.context.tenant_id != context.tenant_id
        ):
            raise SecurityPolicyError("Projection source read crosses tenant scope")
        self._check("source_read", context, source)
        for block in source.blocks:
            self._check("source_block_read", context, block)
        for region in source.evidence:
            self._check("source_evidence_read", context, region)

    def _authorize(self, result, context, phase):
        context = context or result.provenance.context
        if context.tenant_id != result.provenance.context.tenant_id:
            raise SecurityPolicyError("Projection read crosses tenant scope")
        self._check(phase, context, result)
        self._authorize_source(result.document, context)
        self._check("provenance_read", context, result.provenance)
        for entity in result.entities:
            self._check("entity_read", context, entity)
        for assertion in result.assertions:
            self._check("assertion_read", context, assertion)
        for span in (
            *(span for mention in result.mentions for span in mention.evidence),
            *(span for evidence in result.evidence for span in evidence.spans),
        ):
            self._check("evidence_read", context, span)
        result.metadata.authorized_dump(
            context=context,
            authorize=lambda action, value: self._allow("projection_" + action, context, value),
        )
        return context

    @staticmethod
    def _snapshot(result):
        value = ExtractionResult.model_validate(result.model_dump(mode="json"))
        for records, key in (
            (value.entities, "id"),
            (value.assertions, "id"),
            (value.mentions, "mention_id"),
            (value.evidence, "assertion_id"),
            (value.document.blocks, "block_id"),
        ):
            identifiers = [getattr(r, key) for r in records]
            if len(identifiers) != len(set(identifiers)):
                raise ValidationFailure("Projection source contains duplicate identities")
        validate_grounding(value)
        return value

    def project(self, result, *, context=None):
        result = self._snapshot(result)
        self._authorize(result, context, "projection_create")
        checksum = digest(result)
        source_checksum = _source_digest(result.document)
        return EvidenceProjection(
            id=identifier("evidence-projection-v1", checksum, source_checksum),
            result_digest=checksum,
            source_digest=source_checksum,
            result=result,
        )

    def _restore(self, projection, *, source=None, context=None, phase="projection_read"):
        projection = EvidenceProjection.model_validate(projection.model_dump(mode="json"))
        result = self._snapshot(projection.result)
        current = self._authorize(result, context, phase)
        if (
            digest(result) != projection.result_digest
            or _source_digest(result.document) != projection.source_digest
            or projection.id
            != identifier(
                "evidence-projection-v1", projection.result_digest, projection.source_digest
            )
        ):
            raise ValidationFailure("Projection checksums differ from their canonical sidecar")
        if source is not None:
            source = ChunkDocument.model_validate(source.model_dump(mode="json"))
            self._authorize_source(source, current)
            if _source_digest(source) != projection.source_digest:
                raise ConflictError("Projection source version is stale")
            # Check evidence offsets/quotes and generation-derived IDs against the
            # supplied original source, not only an attacker-supplied sidecar hash.
            validate_grounding(result.model_copy(update={"document": source}))
        return result, current

    def to_candidate_set(self, projection, *, source=None, context=None):
        """Concrete host consumer, reusing the existing rich compatibility DTO."""
        result, _ = self._restore(
            projection, source=source, context=context, phase="projection_host_read"
        )
        return result.as_candidate_set()

    def status(self, projection, *, source=None, result=None, context=None):
        stored, current = self._restore(projection, context=context)
        reasons: list[Literal["source_changed", "extraction_changed"]] = []
        if source is not None:
            source = ChunkDocument.model_validate(source.model_dump(mode="json"))
            self._authorize_source(source, current)
            if _source_digest(source) != projection.source_digest:
                reasons.append("source_changed")
        if result is not None:
            result = self._snapshot(result)
            self._authorize(result, current, "projection_read")
            if digest(result) != digest(stored):
                reasons.append("extraction_changed")
        return ProjectionStatus(stale=bool(reasons), reasons=tuple(reasons))

    def neighborhood(
        self,
        projection,
        *,
        root_ids,
        max_hops=1,
        max_entities=50,
        max_assertions=100,
        max_evidence_chars=10000,
        max_evidence_bytes=40000,
        source=None,
        context=None,
    ):
        """A bounded retrieval structure with intact, separately represented claims.

        Quote budgets count every returned mention/support quote, including repeated
        quotes. A claim and all its support spans are included together or omitted.
        This result carries no full-source sidecar and creates no approval.
        """
        limits = NeighborhoodLimits(
            max_hops=max_hops,
            max_entities=max_entities,
            max_assertions=max_assertions,
            max_evidence_chars=max_evidence_chars,
            max_evidence_bytes=max_evidence_bytes,
        )
        roots = tuple(sorted(set(root_ids)))
        if (
            not roots
            or len(roots) > limits.max_entities
            or any(not isinstance(r, str) for r in roots)
        ):
            raise ValueError("Neighborhood roots exceed the entity budget")
        result, _ = self._restore(
            projection, source=source, context=context, phase="projection_neighborhood"
        )
        entity_map = {entity.id: entity for entity in result.entities}
        if set(roots) - entity_map.keys():
            raise ValueError("Neighborhood root is not a canonical entity")
        mentions = _mentions_by_entity(result)
        supports = {e.assertion_id: e for e in result.evidence}
        selected: set[str] = set()
        claims: set[str] = set()
        chars = byte_count = 0
        truncated = False

        def fits(spans):
            extra_chars = sum(len(span.quote) for span in spans)
            extra_bytes = sum(len(span.quote.encode("utf-8")) for span in spans)
            return (
                chars + extra_chars <= limits.max_evidence_chars
                and byte_count + extra_bytes <= limits.max_evidence_bytes,
                extra_chars,
                extra_bytes,
            )

        for key in roots:
            spans = [s for mention in mentions[key] for s in mention.evidence]
            accepted, cost_chars, cost_bytes = fits(spans)
            if accepted:
                selected.add(key)
                chars += cost_chars
                byte_count += cost_bytes
            else:
                truncated = True
        frontier = set(selected)
        ordered = sorted(result.assertions, key=lambda a: a.id)
        for _ in range(limits.max_hops):
            upcoming = set()
            for assertion in ordered:
                endpoints = {v for v in (assertion.subject_id, assertion.object_id) if v}
                if assertion.id in claims or not endpoints & frontier:
                    continue
                new_entities = endpoints - selected
                spans = [
                    s
                    for key in sorted(new_entities)
                    for mention in mentions[key]
                    for s in mention.evidence
                ]
                spans.extend(supports[assertion.id].spans)
                accepted, cost_chars, cost_bytes = fits(spans)
                if (
                    len(selected | endpoints) > limits.max_entities
                    or len(claims) >= limits.max_assertions
                    or not accepted
                ):
                    truncated = True
                    continue
                selected.update(new_entities)
                upcoming.update(new_entities)
                claims.add(assertion.id)
                chars += cost_chars
                byte_count += cost_bytes
            frontier = upcoming
            if not frontier:
                break
        truncated |= any(
            a.id not in claims and {a.subject_id, a.object_id} & selected for a in ordered
        )
        return EntityNeighborhood(
            result_id=result.id,
            result_digest=projection.result_digest,
            source_digest=projection.source_digest,
            document_id=result.document.document_id,
            document_generation_id=result.document.generation_id,
            source_version_id=result.document.source.source_version_id,
            producer_run_id=result.provenance.context.run_id,
            root_ids=roots,
            entities=tuple(entity_map[key] for key in sorted(selected)),
            mentions=tuple(
                sorted((m for key in selected for m in mentions[key]), key=lambda m: m.mention_id)
            ),
            assertions=tuple(a for a in ordered if a.id in claims),
            evidence=tuple(supports[key] for key in sorted(claims)),
            assessments=tuple(
                sorted(
                    (a for a in result.assessments if a.assertion_id in claims),
                    key=lambda a: a.assertion_id,
                )
            ),
            limits=limits,
            evidence_chars=chars,
            evidence_bytes=byte_count,
            truncated=truncated,
        )

    def export_graphrag(self, projection, *, source=None, context=None):
        result, _ = self._restore(
            projection, source=source, context=context, phase="projection_export"
        )
        return self._graphrag(projection, result)

    @staticmethod
    def _graphrag(projection, result):
        document = result.document
        units, entity_units, claim_units = {}, {}, {}
        mentions = _mentions_by_entity(result)

        def add_span(span, owner):
            key = identifier("evidence-text-unit-v1", document.generation_id, span)
            if key not in units:
                units[key] = {"span": span, "owners": set(), "relationships": set()}
            units[key]["owners"].add(owner)
            return key

        for entity in result.entities:
            entity_units[entity.id] = sorted(
                {
                    add_span(span, entity.id)
                    for mention in mentions[entity.id]
                    for span in mention.evidence
                }
            )
        for evidence in result.evidence:
            claim_units[evidence.assertion_id] = sorted(
                {add_span(span, evidence.assertion_id) for span in evidence.spans}
            )
        titles = {e.id: _title(e.label, "entity", e.id) for e in result.entities}
        titles.update({a.id: _title("Source claim", "assertion", a.id) for a in result.assertions})
        entities, relationships, mappings = [], [], []
        for entity in result.entities:
            keys = entity_units[entity.id]
            entities.append(
                dict(
                    id=entity.id,
                    title=titles[entity.id],
                    type=entity.kind,
                    description="\n".join(units[k]["span"].quote for k in keys),
                    text_unit_ids=tuple(keys),
                )
            )
            mappings.append(
                CanonicalMapping(
                    table="entities",
                    table_id=entity.id,
                    canonical_kind="entity",
                    canonical_id=entity.id,
                )
            )
        evidence_by_id = {e.assertion_id: e for e in result.evidence}
        assessments = {a.assertion_id: a.verdict for a in result.assessments}
        for assertion in result.assertions:
            keys = claim_units[assertion.id]
            description = _json(
                {
                    "kind": "source_claim",
                    "assertion": assertion.model_dump(mode="json"),
                    "support_assessment": assessments.get(assertion.id, "unassessed"),
                    "source_quotes": [s.quote for s in evidence_by_id[assertion.id].spans],
                    "projection_grants_approval": False,
                }
            )
            entities.append(
                dict(
                    id=assertion.id,
                    title=titles[assertion.id],
                    type="source_claim",
                    description=description,
                    text_unit_ids=tuple(keys),
                )
            )
            mappings.append(
                CanonicalMapping(
                    table="entities",
                    table_id=assertion.id,
                    canonical_kind="assertion",
                    canonical_id=assertion.id,
                )
            )
            roles: tuple[tuple[Literal["subject", "object"], str | None], ...] = (
                ("subject", assertion.subject_id),
                ("object", assertion.object_id),
            )
            for role, endpoint in roles:
                if endpoint is None:
                    continue
                key = identifier("claim-role-v1", assertion.id, role)
                relationships.append(
                    dict(
                        id=key,
                        source=titles[assertion.id],
                        target=titles[endpoint],
                        description=f"Structural source-claim {role} reference; conveys no semantic truth or approval.",
                        text_unit_ids=tuple(keys),
                    )
                )
                mappings.append(
                    CanonicalMapping(
                        table="relationships",
                        table_id=key,
                        canonical_kind="assertion",
                        canonical_id=assertion.id,
                        role=role,
                    )
                )
                for unit in keys:
                    units[unit]["relationships"].add(key)
        tables = GraphRAGTables(
            entities=tuple(
                GraphRAGEntityRow(**r, human_readable_id=i)
                for i, r in enumerate(sorted(entities, key=lambda r: r["id"]))
            ),
            relationships=tuple(
                GraphRAGRelationshipRow(**r, human_readable_id=i)
                for i, r in enumerate(sorted(relationships, key=lambda r: r["id"]))
            ),
            text_units=tuple(
                GraphRAGTextUnitRow(
                    id=key,
                    human_readable_id=i,
                    text=value["span"].quote,
                    document_id=document.document_id,
                    entity_ids=tuple(sorted(value["owners"])),
                    relationship_ids=tuple(sorted(value["relationships"])),
                )
                for i, (key, value) in enumerate(sorted(units.items()))
            ),
        )
        evidence_mappings = tuple(
            EvidenceMapping(
                text_unit_id=key,
                document_id=document.document_id,
                document_generation_id=document.generation_id,
                source_version_id=document.source.source_version_id,
                **value["span"].model_dump(exclude={"quote"}),
            )
            for key, value in sorted(units.items())
        )
        checksum = digest(tables)
        return GraphRAGExport(
            id=identifier("graphrag-byog-v1", projection.id, checksum),
            tables=tables,
            tables_digest=checksum,
            mappings=tuple(sorted(mappings, key=lambda r: (r.table, r.table_id))),
            evidence_mappings=evidence_mappings,
            sidecar=projection,
        )

    def import_graphrag(self, exported, *, source, context=None):
        """Lossless import requires the canonical sidecar and trusted original source.

        It does not infer semantic claims from framework relationship tables.
        """
        exported = GraphRAGExport.model_validate(exported.model_dump(mode="json"))
        result, _ = self._restore(
            exported.sidecar, source=source, context=context, phase="projection_import"
        )
        expected = self._graphrag(exported.sidecar, result)
        if exported != expected:
            raise ValidationFailure("GraphRAG tables or mappings differ from the canonical sidecar")
        return result
