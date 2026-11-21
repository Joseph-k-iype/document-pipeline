"""Portable projection consumers at the approved public interchange seams."""

import json
from types import SimpleNamespace

import pytest
from entity_extract import ExtractionClient
from entity_extract.errors import ConflictError, SecurityPolicyError, ValidationFailure


class ClaimProvider:
    capabilities = {"provider": "fixture", "model": "fixture", "remote": False}

    async def complete_json(self, system, user, schema, **kwargs):
        block = json.loads(user)["blocks"][0]
        text = block["text"]

        def span(start, end):
            return dict(block_id=block["block_id"], start=start, end=end, quote=text[start:end])

        acme = text.index("Acme")
        second = text.rindex("Éva")
        return SimpleNamespace(
            model="fixture",
            usage={},
            content={
                "entities": [
                    dict(
                        local_id="eva1",
                        label="Éva",
                        class_uri="urn:knowledge-docs:open:class:person",
                        evidence=[span(0, 3)],
                    ),
                    dict(
                        local_id="acme",
                        label="Acme",
                        class_uri="urn:knowledge-docs:open:class:organization",
                        evidence=[span(acme, acme + 4)],
                    ),
                    dict(
                        local_id="eva2",
                        label="Éva",
                        class_uri="urn:knowledge-docs:open:class:person",
                        evidence=[span(second, second + 3)],
                    ),
                ],
                "assertions": [
                    dict(
                        subject="eva1",
                        object="acme",
                        predicate_uri="urn:knowledge-docs:open:property:join",
                        evidence=[span(0, acme), span(acme, acme + 4)],
                        qualifiers={"polarity": "negative", "modality": "asserted"},
                    ),
                    dict(
                        subject="eva2",
                        literal="7",
                        datatype="http://www.w3.org/2001/XMLSchema#integer",
                        predicate_uri="urn:knowledge-docs:open:property:owns",
                        evidence=[span(second, len(text))],
                        qualifiers={
                            "polarity": "positive",
                            "modality": "asserted",
                            "quantities": [{"value": "7", "unit": "units"}],
                        },
                    ),
                ],
            },
        )


@pytest.fixture
def extracted():
    return ExtractionClient({"strategy": "llm_joint"}, provider=ClaimProvider()).extract(
        "Éva did not join Acme. Éva owns 7 units."
    )


def test_host_and_byog_consumers_preserve_source_claims(extracted):
    from entity_extract.projections import ProjectionClient

    client = ProjectionClient()
    projection = client.project(extracted)
    candidate = client.to_candidate_set(projection)
    assert candidate == extracted.as_candidate_set()
    assert len(candidate.assertion_grounding) == 3
    exported = client.export_graphrag(projection)
    assert len(exported.tables.entities) == 5  # Three entities and two source claims.
    assert len({r.title for r in exported.tables.entities}) == 5
    claims = {a.id for a in extracted.assertions}
    assert {r.id for r in exported.tables.entities if r.type == "source_claim"} == claims
    assert all(r.source.startswith("Source claim [") for r in exported.tables.relationships)
    assert all(r.weight == 1.0 for r in exported.tables.relationships)
    assert exported.relationship_weight_meaning == "structural_unit_weight_not_confidence"
    assert "n_tokens" not in exported.tables.model_dump_json()
    restored = client.import_graphrag(exported, source=extracted.document)
    assert restored.model_dump(mode="json") == extracted.model_dump(mode="json")


def test_neighborhood_limits_keep_all_spans_of_each_selected_claim(extracted):
    from entity_extract.projections import ProjectionClient

    client = ProjectionClient()
    projection = client.project(extracted)
    first = next(m.entity_id for m in extracted.mentions if m.evidence[0].start == 0)
    neighborhood = client.neighborhood(
        projection,
        root_ids=(first,),
        max_hops=1,
        max_entities=2,
        max_assertions=1,
        max_evidence_chars=100,
        max_evidence_bytes=200,
    )
    assert len(neighborhood.entities) == 2
    assert len(neighborhood.assertions) == 1
    assert neighborhood.assertions[0].qualifiers.polarity == "negative"
    assert len(neighborhood.evidence[0].spans) == 2
    assert "result" not in type(neighborhood).model_fields
    assert neighborhood.kind == "derived_entity_neighborhood"
    bounded = client.neighborhood(
        projection,
        root_ids=(first,),
        max_hops=1,
        max_entities=1,
        max_evidence_chars=3,
        max_evidence_bytes=4,
    )
    assert [e.id for e in bounded.entities] == [first]
    assert not bounded.assertions
    assert bounded.truncated is True
    spans = [s for m in bounded.mentions for s in m.evidence]
    assert sum(len(s.quote) for s in spans) <= 3
    assert sum(len(s.quote.encode("utf-8")) for s in spans) <= 4


def test_projection_status_and_import_detect_source_and_configuration_drift(extracted):
    from entity_extract.projections import ProjectionClient

    client = ProjectionClient()
    projection = client.project(extracted)
    changed = extracted.document.model_copy(deep=True)
    changed.blocks[0] = changed.blocks[0].model_copy(
        update={"text": changed.blocks[0].text + " Added source."}
    )
    assert client.status(projection, source=changed).reasons == ("source_changed",)
    with pytest.raises(ConflictError):
        client.import_graphrag(client.export_graphrag(projection), source=changed)
    # Extraction output may be unchanged while a pinned strategy/model changes.
    from entity_extract.identity import identifier

    drifted = extracted.model_copy(update={"fingerprint": "different-context"})
    drifted = drifted.model_copy(
        update={
            "id": identifier(
                "extraction",
                drifted.fingerprint,
                list(drifted.entities),
                list(drifted.assertions),
                list(drifted.evidence),
            )
        }
    )
    assert client.status(projection, result=drifted).reasons == ("extraction_changed",)


def test_export_serialization_is_deterministic_and_round_trip_checks_actual_evidence(extracted):
    from entity_extract.identity import digest, identifier
    from entity_extract.projections import GraphRAGExport, ProjectionClient

    client = ProjectionClient()
    projection = client.project(extracted)
    first = client.export_graphrag(projection)
    second = client.export_graphrag(projection)
    assert first.model_dump_json() == second.model_dump_json()
    encoded = GraphRAGExport.model_validate_json(first.model_dump_json())
    assert client.import_graphrag(encoded, source=extracted.document).model_dump(
        mode="json"
    ) == extracted.model_dump(mode="json")
    rows = list(encoded.tables.text_units)
    rows[0] = rows[0].model_copy(update={"text": "Changed evidence"})
    tables = encoded.tables.model_copy(update={"text_units": tuple(rows)})
    changed = encoded.model_copy(
        update={
            "tables": tables,
            "tables_digest": digest(tables),
            "id": identifier("graphrag-byog-v1", projection.id, digest(tables)),
        }
    )
    with pytest.raises(ValidationFailure):
        client.import_graphrag(changed, source=extracted.document)
    evidence = list(extracted.evidence)
    spans = list(evidence[0].spans)
    spans[0] = spans[0].model_copy(update={"quote": "X" * len(spans[0].quote)})
    evidence[0] = evidence[0].model_copy(update={"spans": tuple(spans)})
    corrupted = extracted.model_copy(update={"evidence": tuple(evidence)})
    # Rehashing arbitrary content cannot repair its original-source support.
    with pytest.raises(ValidationFailure):
        client.project(corrupted)


@pytest.mark.parametrize(
    "operation", ["project", "host", "export", "import", "status", "neighborhood"]
)
def test_every_read_rechecks_current_source_evidence_permission(extracted, operation):
    from entity_extract.projections import ProjectionClient

    state = {"deny": False}
    client = ProjectionClient(
        authorize=lambda **kw: not (state["deny"] and kw["phase"] == "source_evidence_read")
    )
    projection = client.project(extracted)
    exported = client.export_graphrag(projection)
    root = extracted.entities[0].id
    state["deny"] = True
    actions = {
        "project": lambda: client.project(extracted),
        "host": lambda: client.to_candidate_set(projection),
        "export": lambda: client.export_graphrag(projection),
        "import": lambda: client.import_graphrag(exported, source=extracted.document),
        "status": lambda: client.status(projection),
        "neighborhood": lambda: client.neighborhood(projection, root_ids=(root,)),
    }
    with pytest.raises(SecurityPolicyError, match="Current projection access denied"):
        actions[operation]()


def test_source_version_and_every_exact_span_are_mapped(extracted):
    from entity_extract.projections import ProjectionClient

    client = ProjectionClient()
    exported = client.export_graphrag(client.project(extracted))
    rows = {row.id: row for row in exported.tables.text_units}
    block = extracted.document.blocks[0]
    for mapping in exported.evidence_mappings:
        assert rows[mapping.text_unit_id].text == block.text[mapping.start : mapping.end]
        assert mapping.source_version_id == extracted.document.source.source_version_id
        assert mapping.document_generation_id == extracted.document.generation_id
        assert set(mapping.evidence_refs) == set(block.evidence_refs)
    for span in [s for evidence in extracted.evidence for s in evidence.spans]:
        assert any(
            (m.block_id, m.start, m.end) == (span.block_id, span.start, span.end)
            for m in exported.evidence_mappings
        )


def test_projection_requires_same_tenant_and_current_scoped_reference_permissions(extracted):
    from chunk_embed.provenance import ExecutionContext, LineageReference, UserFeedback
    from entity_extract.metadata import MetadataBundle
    from entity_extract.projections import ProjectionClient

    client = ProjectionClient()
    projection = client.project(extracted)
    with pytest.raises(SecurityPolicyError, match="tenant"):
        client.export_graphrag(projection, context=ExecutionContext(tenant_id="other"))
    feedback = UserFeedback(
        id="protected-feedback",
        signal="flag",
        flag_code="review",
        targets=(
            LineageReference(
                scope="host", namespace="protected", kind="answer", identity="private-answer"
            ),
        ),
    )
    result = extracted.model_copy(
        update={"metadata": MetadataBundle(records=(*extracted.metadata.records, feedback))}
    )
    state = {"allow": True}
    protected = ProjectionClient(
        authorize=lambda **kw: state["allow"] or kw["phase"] != "projection_serialize_reference"
    )
    projection = protected.project(result)
    state["allow"] = False
    with pytest.raises(SecurityPolicyError, match="reference"):
        protected.export_graphrag(projection)


def test_parser_chunk_pipeline_provenance_survives_both_consumers():
    from entity_extract import ExtractionPipeline
    from entity_extract.projections import ProjectionClient
    from test_client import Provider

    pipeline = ExtractionPipeline(
        extraction=ExtractionClient({"strategy": "llm_joint"}, provider=Provider())
    )
    result = pipeline.process(b"Alice works at Acme.", media_type="text/plain").extraction
    client = ProjectionClient()
    projection = client.project(result)
    restored = client.import_graphrag(client.export_graphrag(projection), source=result.document)
    assert restored.provenance.model_dump(mode="json") == result.provenance.model_dump(mode="json")
    assert {r.record_type for r in restored.metadata.records} >= {
        "source_record",
        "document_section",
        "section_fingerprint",
    }
    assert (
        client.to_candidate_set(projection).document_generation_id == result.document.generation_id
    )


def test_import_rechecks_supplied_original_source_tenant(extracted):
    from chunk_embed.provenance import ExecutionContext, ProvenanceBundle
    from entity_extract.projections import ProjectionClient

    client = ProjectionClient()
    exported = client.export_graphrag(client.project(extracted))
    other_tenant_source = extracted.document.model_copy(
        update={
            "provenance": ProvenanceBundle(context=ExecutionContext(tenant_id="other")),
        }
    )
    with pytest.raises(SecurityPolicyError, match="tenant"):
        client.import_graphrag(exported, source=other_tenant_source)
