import pytest


@pytest.mark.parametrize(
    "kind,payload",
    [
        ("ontology_version", dict(ontology_version_id="o", content_sha256="a" * 64)),
        (
            "reference_data",
            dict(
                dataset_id="d",
                version="1",
                content_sha256="a" * 64,
                schema_ref="s",
                artifact_ref="a",
            ),
        ),
        ("entitlement_definition", dict(authority_ref="host", policy_revision="1")),
        ("run_item", dict(run_id="r", item_id="i")),
        ("external_service_call", dict(operation_id="op", service="test", action="complete")),
        ("source_record", dict(source_id="s", logical_record_id="l", record_version_id="v")),
        (
            "document_section",
            dict(
                document_id="d",
                document_generation_id="g",
                source_version_id="s",
                block_ids=["b"],
                fingerprint_id="f",
            ),
        ),
        (
            "section_fingerprint",
            dict(source_version_id="s", content_sha256="a" * 64, source_bound_sha256="b" * 64),
        ),
        ("semantic_run", dict(strategy="embedding")),
        (
            "chunk_vector",
            dict(
                chunk_id="c",
                profile_id="p",
                dimensions=2,
                input_sha256="a" * 64,
                vector_sha256="b" * 64,
            ),
        ),
        ("kg_run", dict(strategy="llm_joint")),
        (
            "_kg_delta",
            dict(
                graph_id="g", baseline_revision=0, result_digest="a" * 64, mutation_digest="b" * 64
            ),
        ),
        ("graph_node", dict(node_id="n")),
        ("graph_edge", dict(edge_id="e", subject_id="s", predicate_uri="urn:p", assertion_ref="a")),
        (
            "metric_definition",
            dict(name="precision", meaning="Exact precision", scorer_revision="v1"),
        ),
        (
            "eval_run",
            dict(
                target_ref="t",
                target_digest="a" * 64,
                dataset_ref="d",
                dataset_revision="1",
                label_revision="1",
                scorer_revision="1",
            ),
        ),
        ("review_item", dict(target_ref="t", target_digest="a" * 64)),
        ("run_issue", dict(code="timeout", stage="completion")),
        (
            "approval",
            dict(
                target_ref="t",
                target_digest="a" * 64,
                decision="approved",
                authority_ref="host",
                policy_revision="1",
                approving_actor_ref="u",
                method="human",
            ),
        ),
        (
            "store_key_map",
            dict(
                object_id="o",
                object_version="v",
                store_ref="s",
                namespace="n",
                key_ref="k",
                storage_version="1",
                receipt_ref="r",
            ),
        ),
        (
            "user_feedback",
            dict(target_ref="t", target_version="1", feedback_actor_ref="u", category="evidence"),
        ),
    ],
)
def test_every_metadata_record_roundtrips(kind, payload):
    from entity_extract.metadata import MetadataBundle

    bundle = MetadataBundle.model_validate({"records": [{"record_type": kind, **payload}]})
    assert MetadataBundle.model_validate_json(bundle.model_dump_json()) == bundle
    assert bundle.records[0].record_type == kind
