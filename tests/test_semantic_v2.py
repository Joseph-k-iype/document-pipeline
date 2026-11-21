"""Versioned meaning must preserve original identities and conservative unknowns."""

import pytest
from pydantic import ValidationError

from knowledge_docs import semantic
from knowledge_docs.identity import digest


def legacy_assertion():
    return dict(
        id="a",
        subject_id="s",
        predicate_uri="urn:owns",
        object_id="o",
        literal=None,
        datatype=None,
        language=None,
        state="candidate",
        document_ids=["d"],
        evidence_refs=["e"],
        ontology_version="",
    )


def test_legacy_assertion_and_operation_serialization_remain_byte_compatible():
    payload = legacy_assertion()
    assertion = semantic.AssertionRecord(**payload)
    assert assertion.model_dump(mode="json") == payload
    mutation_payload = dict(
        operation_id="op",
        expected_revision=0,
        entities=[],
        assertions=[payload],
        decisions=[],
        approval_refs=[],
    )
    mutation = semantic.GraphMutation(**mutation_payload)
    assert mutation.model_dump(mode="json") == mutation_payload
    assert digest(mutation) == digest(mutation_payload)


def test_v2_unknowns_do_not_invent_positive_meaning_and_roundtrip_unicode():
    assertion = semantic.AssertionRecord(**legacy_assertion(), schema_version=2)
    assert not semantic.permits_positive_shortcut(assertion)
    qualified = assertion.model_copy(
        update={
            "qualifiers": semantic.AssertionQualifiers(
                polarity="negative",
                modality="possible",
                attribution="Équipe",
                conditions=["if approved"],
                quantities=[
                    semantic.QualifiedQuantity(value="₹ 25", unit="INR", supporting_refs=["e"])
                ],
                supporting_refs=["e"],
            )
        }
    )
    assert semantic.AssertionRecord.model_validate_json(qualified.model_dump_json()) == qualified
    assert not semantic.permits_positive_shortcut(qualified)
    plain = assertion.model_copy(
        update={
            "qualifiers": semantic.AssertionQualifiers(polarity="positive", modality="asserted")
        }
    )
    assert semantic.permits_positive_shortcut(plain)
    assert semantic.permits_positive_shortcut(semantic.AssertionRecord(**legacy_assertion()))


@pytest.mark.parametrize(
    "interval",
    [
        dict(start="2026-11-21T00:00:00Z", end="2026-11-20T00:00:00Z"),
        dict(start="2026-11-20T00:00:00"),
    ],
)
def test_temporal_intervals_reject_reversed_or_ambiguous_times(interval):
    with pytest.raises(ValidationError):
        semantic.TemporalInterval(**interval)


def test_valid_and_recorded_times_stay_distinct_and_unknown():
    value = semantic.AssertionValidity(
        valid_time=semantic.TemporalInterval(start="2026-01-01T00:00:00Z")
    )
    assert value.recorded_time is None
    assert value.valid_time.end is None


@pytest.mark.parametrize("payload", ["not json", '{"x":NaN}', "[1]"])
def test_semantic_records_require_finite_json_objects(payload):
    with pytest.raises(ValidationError):
        semantic.SemanticRecord(id="record", kind="memory", payload_json=payload)


def test_semantic_records_roundtrip_and_reject_unbounded_mutation():
    record = semantic.SemanticRecord(
        id="m",
        kind="memory",
        payload_json='{"text":"été"}',
        document_ids=["d"],
        evidence_refs=["e"],
    )
    mutation = semantic.GraphMutation(operation_id="op", expected_revision=0, records=[record])
    assert semantic.GraphMutation.model_validate_json(mutation.model_dump_json()) == mutation
    with pytest.raises(ValidationError):
        semantic.GraphMutation(operation_id="op", expected_revision=0, purge_record_ids=["x"] * 201)


@pytest.mark.parametrize("value", [1700000000, True, 1.5])
def test_temporal_intervals_do_not_guess_numeric_timestamp_units(value):
    with pytest.raises(ValidationError):
        semantic.TemporalInterval(start=value)


def test_semantic_records_reject_overflowing_json_numbers():
    with pytest.raises(ValidationError):
        semantic.SemanticRecord(id="r", kind="memory", payload_json='{"quantity":1e999}')


def test_qualified_assertions_cannot_silently_use_legacy_schema():
    with pytest.raises(ValidationError):
        semantic.AssertionRecord(
            **legacy_assertion(), qualifiers=semantic.AssertionQualifiers(polarity="negative")
        )
