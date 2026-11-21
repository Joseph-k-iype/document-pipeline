import importlib.util

import pytest


def test_independent_package_exists():
    assert importlib.util.find_spec("entity_extract") is not None


def test_metadata_catalog_and_alias():
    from entity_extract.metadata import METADATA_TYPES, MetadataBundle

    expected = "ontology_version reference_data entitlement_definition run_item external_service_call source_record document_section section_fingerprint semantic_run chunk_vector kg_run _kg_delta graph_node graph_edge metric_definition eval_run review_item run_issue approval store_key_map user_feedback".split()
    assert set(METADATA_TYPES) == set(expected) | {"_run_issue", "interaction"}
    record = dict(
        record_type="chunck_vector",
        id="v1",
        logical_id="v",
        chunk_id="c",
        profile_id="p",
        dimensions=2,
        input_sha256="a" * 64,
        vector_sha256="b" * 64,
    )
    result = MetadataBundle.model_validate({"records": [record]})
    assert result.records[0].record_type == "chunk_vector"
    assert result.records[0].storage_state == "returned_only"


def test_revisions_and_tenant_queries():
    from entity_extract.errors import ConflictError, SecurityPolicyError
    from entity_extract.metadata import KGRun
    from entity_extract.storage import MemoryMetadataStore

    store = MemoryMetadataStore(tenant_id="t", authorize=lambda action, record: True)
    first = KGRun(id="r1", logical_id="kg", tenant_id="t", strategy="llm_joint")
    store.put(first, expected_revision=0)
    second = KGRun(
        id="r2",
        logical_id="kg",
        revision=2,
        previous_id="r1",
        tenant_id="t",
        strategy="llm_joint",
        state="complete",
    )
    store.put(second, expected_revision=1)
    assert store.get("kg").id == "r2"
    assert [v.id for v in store.history("kg")] == ["r1", "r2"]
    with pytest.raises(ConflictError):
        store.put(second.model_copy(update={"id": "conflict"}), expected_revision=1)
    with pytest.raises(SecurityPolicyError):
        store.put(
            first.model_copy(update={"id": "other", "logical_id": "other", "tenant_id": "other"}),
            expected_revision=0,
        )
    assert store.get("kg", revision=1) == first


def test_unverified_vector_cannot_claim_materialization():
    from entity_extract.metadata import MetadataBundle
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        MetadataBundle.model_validate(
            {
                "records": [
                    dict(
                        record_type="chunk_vector",
                        chunk_id="c",
                        profile_id="p",
                        dimensions=2,
                        input_sha256="a" * 64,
                        vector_sha256="b" * 64,
                        storage_state="materialized",
                    )
                ]
            }
        )
