"""Frozen source fingerprints detect same-cardinality projection substitution."""

import copy
import struct
from types import SimpleNamespace

import pytest
from postgres_test_support import postgres_projection_engine

from knowledge_docs.errors import (
    CapabilityUnavailableError,
    EvidenceIntegrityError,
    ResourceLimitError,
    ValidationFailure,
)
from knowledge_docs.runtime.projections import ProjectionAccumulator, verify_projection


def row(id="chunk-a", **changes):
    return {
        "chunk_id": id,
        "document_id": "doc",
        "tenant_id": "tenant",
        "text": "evidence text",
        "context_prefix": "policy",
        "acl_terms": ["alice"],
        "evidence_refs": ["evidence-a"],
        "kind": "paragraph",
        "section_path": ["Retention"],
        "ontology_version": "v1",
        **changes,
    }


def fingerprint(rows, **limits):
    with ProjectionAccumulator(**limits, engine=postgres_projection_engine()) as accumulator:
        accumulator.add_rows(rows)
        return accumulator.finish()


def test_disk_accumulator_orders_by_chunk_identity_and_detects_same_count_substitution():
    expected = fingerprint([row("b"), row("a")])
    assert expected == fingerprint([row("a"), row("b")])
    assert expected["count"] == 2
    for change in (
        {"text": "tampered"},
        {"acl_terms": ["mallory"]},
        {"evidence_refs": ["wrong"]},
        {"document_id": "other"},
    ):
        actual = fingerprint([row("a"), row("b", **change)])
        assert actual["count"] == expected["count"]
        assert actual["content_digest"] != expected["content_digest"]
        with pytest.raises(ValidationFailure):
            verify_projection(
                SimpleNamespace(projection_fingerprint=lambda actual=actual: actual), expected
            )


def test_vector_float32_rehydration_is_canonical_and_vector_change_is_detected():
    vector = [0.123456789123, -0.987654321765, 0.25]
    rehydrated = [struct.unpack("!f", struct.pack("!f", item))[0] for item in vector]
    expected = fingerprint([row(vector=vector)], dimensions=3)
    assert expected == fingerprint([row(vector=rehydrated)], dimensions=3)
    assert expected != fingerprint([row(vector=[0.5, -0.5, 0.25])], dimensions=3)


def test_identical_duplicate_is_idempotent_but_changed_duplicate_is_rejected():
    with ProjectionAccumulator(engine=postgres_projection_engine()) as accumulator:
        accumulator.add(row())
        accumulator.add(copy.deepcopy(row()))
        assert accumulator.finish()["count"] == 1
        with pytest.raises(EvidenceIntegrityError):
            accumulator.add(row(text="different"))


def test_expected_accumulation_has_explicit_row_and_byte_limits():
    with ProjectionAccumulator(max_rows=1, engine=postgres_projection_engine()) as accumulator:
        accumulator.add(row("a"))
        with pytest.raises(ResourceLimitError):
            accumulator.add(row("b"))
    with pytest.raises(ResourceLimitError):
        fingerprint([row(text="é" * 1000)], max_row_bytes=100)
    with pytest.raises(ValidationFailure):
        fingerprint([row(vector=[float("nan"), 1])], dimensions=2)


def test_missing_substitute_capability_fails_explicitly():
    with pytest.raises(CapabilityUnavailableError):
        verify_projection(SimpleNamespace(count=lambda: 1), fingerprint([row()]))


def adapter_for(rows, *, malformed=None, sealed=True):
    from knowledge_docs.adapters.elastic import ElasticSearch

    adapter = ElasticSearch.__new__(ElasticSearch)
    adapter.index, adapter.dimensions = "frozen-test", 3

    class Client:
        def __init__(self):
            self.calls = []
            self.indices = SimpleNamespace(
                get_settings=lambda **kwargs: {
                    "frozen-test": {"settings": {"index.blocks.write": str(sealed).lower()}}
                }
            )

        def count(self, **kwargs):
            return {"count": len(rows)}

        def search(self, **kwargs):
            self.calls.append(kwargs)
            selected = [
                item
                for item in sorted(rows, key=lambda value: value["chunk_id"])
                if not kwargs.get("search_after") or item["chunk_id"] > kwargs["search_after"][0]
            ][: kwargs["size"]]
            hits = [
                {
                    "_id": item["chunk_id"],
                    "_index": "frozen-test",
                    "sort": [item["chunk_id"]],
                    "_source": item,
                }
                for item in selected
            ]
            if malformed and hits:
                malformed(hits)
            return {"hits": {"hits": hits}}

    adapter.client = Client()
    return adapter


def test_adapter_reads_rehydrated_vectors_and_paginates_the_frozen_source():
    rows = [row(f"chunk-{index:04}", vector=[0.1, 0.2, 0.3]) for index in range(1001)]
    adapter = adapter_for(rows)
    actual = adapter.projection_fingerprint(page_size=100)
    assert actual == fingerprint(rows, dimensions=3)
    assert len(adapter.client.calls) == 11
    assert all(call["source_exclude_vectors"] is False for call in adapter.client.calls)


@pytest.mark.parametrize(
    "malformed",
    [
        lambda hits: hits[0].update(_id="wrong"),
        lambda hits: hits[0].update(_index="other-index"),
        lambda hits: hits[0].update(sort=["wrong"]),
    ],
)
def test_adapter_rejects_inconsistent_hit_identity(malformed):
    adapter = adapter_for([row(vector=[0.1, 0.2, 0.3])], malformed=malformed)
    with pytest.raises(ValidationFailure):
        adapter.projection_fingerprint()


def test_adapter_requires_a_sealed_concrete_generation_and_native_limits():
    with pytest.raises(ValidationFailure):
        adapter_for([row()], sealed=False).projection_fingerprint()
    with pytest.raises(ResourceLimitError):
        adapter_for([row("a"), row("b")]).projection_fingerprint(max_rows=1)


def test_failed_expected_batch_rolls_back_rows_and_native_accounting():
    with ProjectionAccumulator(max_rows=2, engine=postgres_projection_engine()) as accumulator:
        with pytest.raises(EvidenceIntegrityError):
            accumulator.add_rows([row("a"), row("a", text="changed")])
        assert accumulator.finish()["count"] == 0
        accumulator.add_rows([row("b"), row("c")])
        assert accumulator.finish()["count"] == 2


def graph_row(**changes):
    return row(
        graph_name="graph-v1",
        graph_revision=7,
        release_id="release-v1",
        corpus_id="default",
        assertion_ids=["assertion-a"],
        entity_ids=["entity-a", "entity-b"],
        **changes,
    )


def test_graph_identity_and_links_are_covered_by_vector_projection_fingerprint():
    source = graph_row(vector=[0.1, 0.2, 0.3])
    expected = fingerprint([source], dimensions=3)
    for field, changed in {
        "graph_name": "another-graph",
        "graph_revision": 8,
        "release_id": "another-release",
        "corpus_id": "another-corpus",
        "assertion_ids": ["substituted-assertion"],
        "entity_ids": ["substituted-entity"],
    }.items():
        actual = fingerprint([{**source, field: changed}], dimensions=3)
        with pytest.raises(ValidationFailure, match="content differs"):
            verify_projection(
                SimpleNamespace(projection_fingerprint=lambda actual=actual: actual), expected
            )


@pytest.mark.parametrize(
    "change",
    [
        {"graph_revision": True},
        {"graph_revision": "7"},
        {"graph_revision": -1},
        {"graph_revision": 2**63},
        {"graph_name": ""},
        {"release_id": ""},
        {"corpus_id": ""},
        {"assertion_ids": [""]},
        {"entity_ids": ["duplicate", "duplicate"]},
    ],
)
def test_graph_projection_fields_require_complete_native_identity_contract(change):
    with pytest.raises(ValidationFailure):
        fingerprint([{**graph_row(), **change}])
    with pytest.raises(ValidationFailure):
        fingerprint([row(assertion_ids=[])])
