"""Approved metadata-store seam, exercised identically across real adapters."""

import pytest
from entity_extract.errors import ConflictError, SecurityPolicyError
from entity_extract.metadata import KGRun, MetadataBundle, ReviewItem
from entity_extract.storage import MemoryMetadataStore
from postgres_test_support import postgres_test_url


@pytest.fixture(params=["memory", "postgres", "ledger"])
def store(request):
    if request.param == "memory":
        return MemoryMetadataStore(tenant_id="t")
    if request.param == "postgres":
        from entity_extract.postgres import PostgresMetadataStore
        from sqlalchemy import create_engine

        value = PostgresMetadataStore(
            engine=create_engine(postgres_test_url("metadata-conformance")), tenant_id="t"
        )
        value.initialize()
        return value
    from entity_extract.ledger import LedgerMetadataStore

    from knowledge_docs.runtime.ledger import Ledger

    return LedgerMetadataStore(
        Ledger(postgres_test_url("metadata-conformance")),
        tenant_id="t",
        actor="operator",
        authorize=lambda *args: True,
    )


def run(id, **kwargs):
    return KGRun(id=id, strategy="joint", tenant_id="t", **kwargs)


def test_bundle_accepts_ordered_revisions_and_rolls_back_conflicts(store):
    first = run("first", logical_id="run")
    second = run("second", logical_id="run", revision=2, previous_id="first")
    result = store.put_bundle(MetadataBundle(records=(first, second)))
    assert result.records == (first, second)
    assert store.history("run") == [first, second]
    newcomer = run("new")
    stale = run("stale", logical_id="run", revision=2, previous_id="first")
    with pytest.raises(ConflictError):
        store.put_bundle(MetadataBundle(records=(newcomer, stale)))
    assert store.get("new") is None
    assert store.get("run") == second


def test_filtered_pagination_has_identical_snapshot_order(store):
    records = (
        run("z", logical_id="a"),
        ReviewItem(id="y", target_ref="external", target_digest="digest", tenant_id="t"),
        run("a", logical_id="z"),
        run("m"),
    )
    store.put_bundle(MetadataBundle(records=records))
    assert [r.id for r in store.query(record_type="kg_run", limit=1, offset=1)] == ["m"]


def test_lineage_reaches_historical_revisions_beyond_first_thousand(store):
    first = run("zz-original", logical_id="root", input_ids=("upstream",))
    second = run("zz-current", logical_id="root", revision=2, previous_id=first.id)
    records = tuple(run(f"a-{i:04d}") for i in range(1005))
    store.put_bundle(MetadataBundle(records=(*records, first, second)))
    value = store.lineage("upstream", max_depth=8, max_nodes=10)
    assert {r.id for r in value["records"]} == {"zz-original", "zz-current"}
    assert value["truncated"] is False
    assert "upstream" not in value["reference_ids"]
    assert value["unresolved_references"] is True


def test_lineage_does_not_return_references_to_denied_neighbors(store):
    denied = run("secret")
    allowed = run("public", input_ids=("secret",))
    store.put_bundle(MetadataBundle(records=(denied, allowed)))
    store.authorize = lambda action, record: record is None or record.id != "secret"
    with pytest.raises(SecurityPolicyError):
        store.lineage("public")


def test_bundle_revalidates_all_records_before_acceptance(store):
    invalid = run("invalid").model_copy(update={"revision": 2})
    with pytest.raises(ValueError):
        store.put_bundle(MetadataBundle(records=(run("valid"), invalid)))
    assert store.get("valid") is None


def test_bundle_explicit_edges_are_searchable_and_replayable(store):
    from chunk_embed.provenance import ProvenanceEdge

    bundle = MetadataBundle(
        records=(run("left"), run("right")),
        edges=(ProvenanceEdge(parent_id="left", child_id="right", relation="derived_from"),),
    )
    store.put_bundle(bundle)
    store.put_bundle(bundle)
    assert {r.id for r in store.lineage("left")["records"]} == {"left", "right"}
    assert store.lineage("left", max_depth=0)["truncated"] is True
    assert store.lineage("left", max_nodes=1)["truncated"] is True
    assert len(store.history("right")) == 1


def test_concurrent_atomic_bundles_have_one_winner_and_no_losing_prefix(store):
    from concurrent.futures import ThreadPoolExecutor

    first = run("initial", logical_id="shared")
    store.put(first, expected_revision=0)

    def advance(number):
        prefix = run(f"prefix-{number}")
        next_revision = run(
            f"advance-{number}", logical_id="shared", revision=2, previous_id="initial"
        )
        try:
            store.put_bundle(MetadataBundle(records=(prefix, next_revision)))
            return number
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        winners = [n for n in pool.map(advance, [1, 2]) if n is not None]
    assert len(winners) == 1
    loser = 2 if winners == [1] else 1
    assert store.get(f"prefix-{loser}") is None
    assert len(store.history("shared")) == 2


def test_long_canonical_identities_do_not_become_backend_key_limits(store):
    first = run("a" * 300, logical_id="logical" * 60)
    second = run(
        "z" * 300,
        logical_id=first.logical_id,
        revision=2,
        previous_id=first.id,
        parent_id="parent" * 70,
    )
    store.put_bundle(MetadataBundle(records=(first, second)))
    assert store.get(first.logical_id) == second
    assert store.history(first.logical_id) == [first, second]
    assert {r.id for r in store.lineage(first.id)["records"]} == {first.id, second.id}


def test_immutable_replay_accepts_equivalent_mapping_order_without_rewriting(store):
    first = run("same", annotations={"alpha": 1, "beta": 2})
    store.put(first, expected_revision=0)
    reordered = first.model_copy(update={"annotations": {"beta": 2, "alpha": 1}})
    store.put(reordered, expected_revision=0)
    assert store.get("same") == first
    assert len(store.history("same")) == 1


def test_shared_scoped_reference_permissions_are_rechecked_on_reads(store):
    from chunk_embed.provenance import LineageReference, UserFeedback

    feedback = UserFeedback(
        id="feedback",
        tenant_id="t",
        signal="flag",
        flag_code="incorrect",
        actor_ref="reviewer",
        targets=(
            LineageReference(
                scope="host", namespace="protected", kind="answer", identity="secret-answer"
            ),
        ),
    )
    store.put(feedback, expected_revision=0)
    store.authorize = lambda action, subject: action != "read_reference"
    with pytest.raises(SecurityPolicyError):
        store.get("feedback")
    with pytest.raises(SecurityPolicyError):
        store.lineage("feedback")


def test_lineage_follows_nested_metric_and_stage_references(store):
    from entity_extract.metadata import EvalRun, MetricDefinition, MetricResult, StageOutcome

    metric = MetricDefinition(
        id="metric",
        name="precision",
        meaning="Exact precision",
        scorer_revision="v1",
        tenant_id="t",
    )
    evaluated = EvalRun(
        id="evaluation",
        target_ref="result",
        target_digest="digest",
        dataset_ref="labels",
        dataset_revision="v1",
        label_revision="v1",
        scorer_revision="v1",
        tenant_id="t",
        results=(MetricResult(metric_id="metric", value=1.0, denominator=1),),
    )
    extraction = run(
        "extraction",
        stage_outcomes=(StageOutcome(stage="verify", state="complete", attempt_ref="evaluation"),),
    )
    store.put_bundle(MetadataBundle(records=(metric, evaluated, extraction)))
    assert {r.id for r in store.lineage("metric")["records"]} == {
        "metric",
        "evaluation",
        "extraction",
    }


def test_edge_only_bundle_requires_current_write_authority(store):
    from chunk_embed.provenance import ProvenanceEdge

    store.put_bundle(MetadataBundle(records=(run("a"), run("b"))))
    store.authorize = lambda action, subject: action != "write"
    edge = ProvenanceEdge(parent_id="a", child_id="b", relation="derived_from")
    with pytest.raises(SecurityPolicyError):
        store.put_bundle(MetadataBundle(edges=(edge,)))
    assert {record.id for record in store.lineage("a")["records"]} == {"a"}


@pytest.mark.parametrize("include_record", [False, True])
def test_denied_explicit_edge_does_not_accept_any_bundle_mutations(store, include_record):
    from chunk_embed.provenance import ProvenanceEdge

    store.put_bundle(MetadataBundle(records=(run("a"), run("b"))))
    store.authorize = lambda action, subject: (
        action != "write" or not isinstance(subject, ProvenanceEdge)
    )
    edge = ProvenanceEdge(parent_id="a", child_id="b", relation="derived_from")
    with pytest.raises(SecurityPolicyError):
        store.put_bundle(
            MetadataBundle(records=(run("new"),) if include_record else (), edges=(edge,))
        )
    assert store.get("new") is None
    assert {record.id for record in store.lineage("a")["records"]} == {"a"}
