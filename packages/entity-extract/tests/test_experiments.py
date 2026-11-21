"""Qualification experiments use public SDK outcomes and reviewable labels."""

import pytest
from chunk_embed.documents import ChunkDocument
from chunk_embed.provenance import ExecutionContext
from entity_extract import ExtractionClient
from entity_extract.evaluation import EvaluationClient
from entity_extract.metadata import MetricDefinition
from test_client import Provider


def metric(name="assertion_count", *, direction="higher", aggregation="mean"):
    return MetricDefinition(
        id=name,
        name=name,
        meaning="Reviewed case score",
        tenant_id="t",
        scorer_revision="fixture-count-v1",
        created_at=None,
        direction=direction,
        aggregation=aggregation,
    )


def test_experiment_retains_sdk_evidence_and_separate_unassessed_categories():
    from entity_extract.qualification import (
        ExperimentRunner,
        ExtractionVariant,
        LabeledCase,
        QualificationDataset,
    )

    client = ExtractionClient({"strategy": "llm_joint"}, provider=Provider())
    variant = ExtractionVariant.from_client("joint", "1", client)
    dataset = QualificationDataset(
        id="reviewable",
        revision="1",
        label_revision="1",
        cases=(
            LabeledCase(
                id="alice",
                source=ChunkDocument.from_text("Alice works at Acme."),
                labels={"extraction": 1},
                slices=("positive",),
            ),
        ),
    )
    evaluator = EvaluationClient(
        [(metric(), lambda result, gold: (1.0 if len(result.assertions) == gold else 0.0, 1, 0))],
        authorize=lambda *args: True,
    )
    report = ExperimentRunner(
        {"joint": client},
        evaluators={"extraction": evaluator},
        authorize=lambda *args: True,
    ).run(dataset, (variant,), context=ExecutionContext(tenant_id="t"))
    assert report.qualified is False
    assert report.scope == "fixture_mechanics"
    assert report.outcomes[0].result.mentions[0].evidence[0].quote == "Alice"
    assert report.outcomes[0].result.metadata.records
    cards = {card.category: card for card in report.scorecards if card.slice is None}
    assert cards["extraction"].metrics[0].value == 1.0
    assert cards["extraction"].labeled_cases == 1
    assert cards["retrieval_evidence"].state == "unassessed"
    assert cards["answer_quality"].state == "unassessed"
    assert report.outcomes[0].duration_seconds >= 0


def test_failed_cases_remain_in_score_denominators_and_quality_slices():
    from entity_extract.qualification import (
        ExperimentRunner,
        ExtractionVariant,
        LabeledCase,
        QualificationDataset,
    )

    class Unavailable(Provider):
        async def complete_json(self, system, user, schema, *, context):
            if "unavailable" in user:
                raise ConnectionError("Protected provider diagnostics must not enter the report")
            return await super().complete_json(system, user, schema, context=context)

    client = ExtractionClient({"strategy": "llm_joint"}, provider=Unavailable())
    dataset = QualificationDataset(
        id="failures",
        revision="1",
        label_revision="1",
        cases=(
            LabeledCase(
                id="ok",
                source=ChunkDocument.from_text("Alice works at Acme."),
                labels={"extraction": 1},
                slices=("all",),
            ),
            LabeledCase(
                id="failed",
                source=ChunkDocument.from_text("unavailable"),
                labels={"extraction": 1},
                slices=("all", "transport"),
            ),
        ),
    )
    evaluator = EvaluationClient(
        [(metric(), lambda result, gold: (1.0, 1, 0))], authorize=lambda *args: True
    )
    report = ExperimentRunner(
        {"joint": client}, evaluators={"extraction": evaluator}, authorize=lambda *args: True
    ).run(
        dataset,
        (ExtractionVariant.from_client("joint", "1", client),),
        context=ExecutionContext(tenant_id="t"),
    )
    aggregate = next(c for c in report.scorecards if c.category == "extraction" and c.slice is None)
    assert aggregate.metrics[0].value == 0.5
    assert aggregate.metrics[0].denominator == 2
    assert aggregate.failed_cases == 1
    failed = report.outcomes[1]
    assert failed.state == "failed" and failed.result is None
    assert failed.error_code == "extraction_failed"
    assert "Protected provider diagnostics" not in report.model_dump_json()
    transport = next(
        c for c in report.scorecards if c.category == "extraction" and c.slice == "transport"
    )
    assert transport.failed_cases == 1
    assert transport.metrics[0].denominator == 1
    assert transport.metrics[0].failures == 1


def test_categories_have_independent_thresholds_and_explicit_downstream_observations():
    from entity_extract.qualification import (
        AcceptanceThreshold,
        ExperimentObservation,
        ExperimentRunner,
        ExtractionVariant,
        LabeledCase,
        QualificationDataset,
    )

    client = ExtractionClient({"strategy": "llm_joint"}, provider=Provider())
    dataset = QualificationDataset(
        id="layers",
        revision="1",
        label_revision="1",
        cases=(
            LabeledCase(
                id="alice",
                source=ChunkDocument.from_text("Alice works at Acme."),
                labels={"extraction": 1, "retrieval_evidence": 0.0, "answer_quality": 1.0},
            ),
        ),
    )
    evaluators = {
        "extraction": EvaluationClient(
            [(metric("correct"), lambda p, g: (1.0, 1, 0))], authorize=lambda *args: True
        ),
        "retrieval_evidence": EvaluationClient(
            [(metric("misses", direction="lower"), lambda p, g: (p, 5, 0))],
            authorize=lambda *args: True,
        ),
        "answer_quality": EvaluationClient(
            [(metric("answer"), lambda p, g: (p, 1, 0))], authorize=lambda *args: True
        ),
    }
    report = ExperimentRunner(
        {"joint": client},
        evaluators=evaluators,
        authorize=lambda *args: True,
        observer_revision="fixture-downstream-v1",
        observer=lambda case, result: ExperimentObservation(
            retrieval_evidence=0.2, answer_quality=0.8
        ),
    ).run(
        dataset,
        (ExtractionVariant.from_client("joint", "1", client),),
        context=ExecutionContext(tenant_id="t"),
        thresholds=(
            AcceptanceThreshold(
                category="extraction", metric_id="correct", value=1.0, direction="higher"
            ),
            AcceptanceThreshold(
                category="retrieval_evidence", metric_id="misses", value=0.25, direction="lower"
            ),
            AcceptanceThreshold(
                category="answer_quality", metric_id="answer", value=0.9, direction="higher"
            ),
        ),
    )
    assert [t.met for t in report.threshold_results] == [True, True, False]
    assert report.qualified is False
    assert len({e.provenance.context.run_id for e in report.outcomes[0].evaluations}) == 3
    assert report.outcomes[0].downstream.answer_quality == 0.8
    from entity_extract.identity import digest

    answer_eval = report.outcomes[0].evaluations[2].metadata.records[-1]
    assert answer_eval.target_digest == digest(0.8)
    assert answer_eval.target_ref != report.outcomes[0].result.id


def test_revision_pins_prevent_overwrite_and_comparison_identity_tracks_drift():
    import pytest
    from entity_extract.qualification import (
        ExperimentRunner,
        ExtractionVariant,
        LabeledCase,
        QualificationDataset,
    )

    client = ExtractionClient({"strategy": "llm_joint"}, provider=Provider())
    variant = ExtractionVariant.from_client("joint", "1", client)
    dataset = QualificationDataset(
        id="pins",
        revision="1",
        label_revision="1",
        cases=(LabeledCase(id="alice", source=ChunkDocument.from_text("Alice works at Acme.")),),
    )
    runner = ExperimentRunner({"joint": client}, authorize=lambda *args: True)
    first = runner.run(dataset, (variant,))
    again = runner.run(dataset, (variant,))
    assert first.comparison_id == again.comparison_id
    assert first.id != again.id
    changed = dataset.model_copy(
        update={
            "cases": (
                dataset.cases[0].model_copy(
                    update={"source": ChunkDocument.from_text("Alice works at Acme. Again.")}
                ),
            )
        }
    )
    with pytest.raises(ValueError, match="Immutable experiment pin"):
        runner.run(changed, (variant,))
    revised = runner.run(changed.model_copy(update={"revision": "2"}), (variant,))
    assert revised.comparison_id != first.comparison_id
    client.config = client.config.model_copy(update={"prompt_revision": "reviewed-v2"})
    changed_variant = ExtractionVariant.from_client("joint", "1", client)
    with pytest.raises(ValueError, match="Immutable experiment pin"):
        runner.run(dataset, (changed_variant,))
    updated = runner.run(dataset, (changed_variant.model_copy(update={"revision": "2"}),))
    assert updated.comparison_id != first.comparison_id


def test_three_strategy_comparison_reports_actual_usage_without_invented_cost():
    from entity_extract.qualification import (
        AcceptanceThreshold,
        ExperimentRunner,
        ExtractionVariant,
        LabeledCase,
        QualificationDataset,
    )

    class Metered(Provider):
        async def complete_json(self, *args, **kwargs):
            response = await super().complete_json(*args, **kwargs)
            response.usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
            return response

    clients = {
        strategy: ExtractionClient({"strategy": strategy}, provider=Metered())
        for strategy in ("llm_joint", "llm_staged", "agentic_deep")
    }
    variants = tuple(
        ExtractionVariant.from_client(name, "1", client) for name, client in clients.items()
    )
    dataset = QualificationDataset(
        id="strategies",
        revision="1",
        label_revision="1",
        cases=(
            LabeledCase(
                id="alice",
                source=ChunkDocument.from_text("Alice works at Acme."),
                labels={"extraction": 1},
            ),
        ),
    )
    evaluator = EvaluationClient(
        [(metric(), lambda p, g: (1.0, 1, 0))], authorize=lambda *args: True
    )
    report = ExperimentRunner(
        clients, evaluators={"extraction": evaluator}, authorize=lambda *args: True
    ).run(
        dataset,
        variants,
        context=ExecutionContext(tenant_id="t"),
        thresholds=(
            AcceptanceThreshold(
                category="extraction", metric_id="assertion_count", direction="higher", value=1.0
            ),
        ),
    )
    assert report.usage_totals == {
        "prompt_tokens": 80,
        "completion_tokens": 40,
        "total_tokens": 120,
    }
    assert "cost" not in report.usage_totals
    assert report.usage_complete is True
    assert len({row.source_digest for row in report.outcomes}) == 1
    assert all(row.result.provenance.external_service_calls for row in report.outcomes)
    assert all(threshold.met for threshold in report.threshold_results)
    assert report.qualified is False


def test_invalid_scorer_result_is_recorded_as_a_failed_case_without_fabricated_evaluation():
    from entity_extract.qualification import (
        ExperimentRunner,
        ExtractionVariant,
        LabeledCase,
        QualificationDataset,
    )

    client = ExtractionClient({"strategy": "llm_joint"}, provider=Provider())
    evaluator = EvaluationClient(
        [(metric(), lambda p, g: (float("nan"), 1, 0))], authorize=lambda *args: True
    )
    dataset = QualificationDataset(
        id="scorer-failure",
        revision="1",
        label_revision="1",
        cases=(
            LabeledCase(
                id="alice",
                source=ChunkDocument.from_text("Alice works at Acme."),
                labels={"extraction": 1},
            ),
        ),
    )
    report = ExperimentRunner(
        {"joint": client}, evaluators={"extraction": evaluator}, authorize=lambda *args: True
    ).run(
        dataset,
        (ExtractionVariant.from_client("joint", "1", client),),
        context=ExecutionContext(tenant_id="t"),
    )
    evaluation = report.outcomes[0].evaluations[0]
    assert evaluation.state == "failed"
    assert evaluation.metadata is None and evaluation.metrics == ()
    assert evaluation.provenance.status == "failed"
    assert evaluation.provenance.external_service_calls == ()
    assert report.outcomes[0].result.assertions
    aggregate = next(c for c in report.scorecards if c.category == "extraction" and c.slice is None)
    assert aggregate.metrics[0].denominator == 1
    assert aggregate.failed_cases == 1


def test_evaluation_metadata_acceptance_is_atomic_when_eval_run_is_denied():
    import pytest
    from entity_extract.errors import SecurityPolicyError
    from entity_extract.storage import MemoryMetadataStore

    store = MemoryMetadataStore(
        tenant_id="t",
        authorize=lambda action, record: record is None or record.record_type != "eval_run",
    )
    evaluator = EvaluationClient(
        [(metric(), lambda p, g: (1.0, 1, 0))], store=store, authorize=lambda *args: True
    )
    with pytest.raises(SecurityPolicyError):
        evaluator.evaluate(
            [],
            [],
            target_ref="r",
            target_digest="a" * 64,
            dataset_ref="fixtures",
            dataset_revision="1",
            label_revision="1",
            context=ExecutionContext(tenant_id="t"),
        )
    assert store.query() == []


def test_micro_scores_use_reviewed_denominators_instead_of_case_mean():
    from entity_extract.qualification import (
        ExperimentRunner,
        ExtractionVariant,
        LabeledCase,
        QualificationDataset,
    )

    client = ExtractionClient({"strategy": "llm_joint"}, provider=Provider())
    dataset = QualificationDataset(
        id="micro",
        revision="1",
        label_revision="1",
        cases=tuple(
            LabeledCase(
                id=str(i),
                source=ChunkDocument.from_text("Alice works at Acme."),
                labels={"extraction": i},
            )
            for i in (1, 2)
        ),
    )
    evaluator = EvaluationClient(
        [(metric(aggregation="micro"), lambda p, g: (1.0 if g == 1 else 0.5, g, 0))],
        authorize=lambda *args: True,
    )
    report = ExperimentRunner(
        {"joint": client}, evaluators={"extraction": evaluator}, authorize=lambda *args: True
    ).run(
        dataset,
        (ExtractionVariant.from_client("joint", "1", client),),
        context=ExecutionContext(tenant_id="t"),
    )
    score = next(
        c for c in report.scorecards if c.category == "extraction" and c.slice is None
    ).metrics[0]
    assert score.value == 2 / 3
    assert score.denominator == 3


def test_child_executions_retain_the_full_host_scope():
    from entity_extract.qualification import (
        ExperimentRunner,
        ExtractionVariant,
        LabeledCase,
        QualificationDataset,
    )

    client = ExtractionClient({"strategy": "llm_joint"}, provider=Provider())
    context = ExecutionContext(
        tenant_id="t",
        workspace_id="w",
        corpus_id="c",
        actor_id="a",
        policy_id="policy",
        policy_ref="policy-v2",
        source_refs=("source",),
    )
    dataset = QualificationDataset(
        id="scope",
        revision="1",
        label_revision="1",
        cases=(
            LabeledCase(
                id="alice",
                source=ChunkDocument.from_text("Alice works at Acme."),
                labels={"extraction": 1},
            ),
        ),
    )
    evaluator = EvaluationClient(
        [(metric(), lambda p, g: (1.0, 1, 0))], authorize=lambda *args: True
    )
    report = ExperimentRunner(
        {"joint": client}, evaluators={"extraction": evaluator}, authorize=lambda *args: True
    ).run(dataset, (ExtractionVariant.from_client("joint", "1", client),), context=context)
    children = [
        report.outcomes[0].result.provenance.context,
        report.outcomes[0].evaluations[0].provenance.context,
    ]
    for child in children:
        assert (
            child.workspace_id,
            child.corpus_id,
            child.actor_id,
            child.policy_ref,
            child.source_refs,
        ) == ("w", "c", "a", "policy-v2", ("source",))
        assert child.parent_run_id == context.run_id
        assert child.run_id != context.run_id


def test_mid_case_client_drift_cannot_be_accepted_under_the_pinned_variant():
    import pytest
    from entity_extract.qualification import (
        ExperimentRunner,
        ExtractionVariant,
        LabeledCase,
        QualificationDataset,
    )

    class Changing(Provider):
        async def complete_json(self, *args, **kwargs):
            response = await super().complete_json(*args, **kwargs)
            client.config = client.config.model_copy(update={"prompt_revision": "changed"})
            return response

    client = ExtractionClient({"strategy": "llm_joint"}, provider=Changing())
    dataset = QualificationDataset(
        id="drift",
        revision="1",
        label_revision="1",
        cases=(LabeledCase(id="alice", source=ChunkDocument.from_text("Alice works at Acme.")),),
    )
    with pytest.raises(ValueError, match="variant"):
        ExperimentRunner({"joint": client}, authorize=lambda *args: True).run(
            dataset, (ExtractionVariant.from_client("joint", "1", client),)
        )


def test_conflicting_metric_snapshot_ids_across_categories_are_rejected():
    import pytest
    from entity_extract.qualification import (
        ExperimentRunner,
        ExtractionVariant,
        LabeledCase,
        QualificationDataset,
    )

    client = ExtractionClient({"strategy": "llm_joint"}, provider=Provider())
    other = metric().model_copy(
        update={"scorer_revision": "different-v2", "meaning": "Different metric"}
    )
    evaluators = {
        category: EvaluationClient(
            [(definition, lambda p, g: (1.0, 1, 0))], authorize=lambda *args: True
        )
        for category, definition in (("extraction", metric()), ("answer_quality", other))
    }
    dataset = QualificationDataset(
        id="metrics",
        revision="1",
        label_revision="1",
        cases=(LabeledCase(id="alice", source=ChunkDocument.from_text("Alice works at Acme.")),),
    )
    with pytest.raises(ValueError, match="Metric definition ID"):
        ExperimentRunner(
            {"joint": client}, evaluators=evaluators, authorize=lambda *args: True
        ).run(
            dataset,
            (ExtractionVariant.from_client("joint", "1", client),),
            context=ExecutionContext(tenant_id="t"),
        )
    assert client.provider.stages == []


def test_partial_sdk_results_cannot_pass_a_threshold_as_complete_cases():
    from entity_extract.qualification import (
        AcceptanceThreshold,
        ExperimentRunner,
        ExtractionVariant,
        LabeledCase,
        QualificationDataset,
    )

    class Partial(Provider):
        async def complete_json(self, system, user, schema, *, context):
            if "unavailable" in user:
                raise ConnectionError("Unavailable window")
            return await super().complete_json(system, user, schema, context=context)

    client = ExtractionClient(
        {"strategy": "llm_joint", "window_chars": 128, "allow_partial": True}, provider=Partial()
    )
    dataset = QualificationDataset(
        id="partial",
        revision="1",
        label_revision="1",
        cases=(
            LabeledCase(
                id="alice",
                source=ChunkDocument.from_text("Alice works at Acme." + "." * 108 + "unavailable"),
                labels={"extraction": 1},
            ),
        ),
    )
    evaluator = EvaluationClient(
        [(metric(), lambda p, g: (1.0, 1, 0))], authorize=lambda *args: True
    )
    report = ExperimentRunner(
        {"joint": client}, evaluators={"extraction": evaluator}, authorize=lambda *args: True
    ).run(
        dataset,
        (ExtractionVariant.from_client("joint", "1", client),),
        context=ExecutionContext(tenant_id="t"),
        thresholds=(
            AcceptanceThreshold(
                category="extraction", metric_id="assertion_count", direction="higher", value=1.0
            ),
        ),
    )
    assert report.outcomes[0].result.state == "partial"
    assert report.threshold_results[0].met is False
    assert report.threshold_results[0].reason == "failed_cases"
    assert report.scorecards[0].failed_cases == 1
    assert report.scorecards[0].metrics[0].denominator == 1


def test_host_scorer_evidence_retains_its_original_producer_and_metadata():
    from entity_extract.evaluation import ScoredObservation

    upstream = ExtractionClient({"strategy": "llm_joint"}, provider=Provider()).extract(
        "Alice works at Acme.", context=ExecutionContext(tenant_id="t")
    )
    context = ExecutionContext(tenant_id="t")
    evaluator = EvaluationClient(
        [
            (
                metric(),
                lambda p, g: ScoredObservation(
                    value=0.5,
                    denominator=2,
                    provenance=upstream.provenance,
                    metadata=upstream.metadata,
                ),
            )
        ],
        authorize=lambda *args: True,
    )
    evaluation = evaluator.evaluate(
        [],
        [],
        target_ref="evaluated",
        target_digest="a" * 64,
        dataset_ref="fixtures",
        dataset_revision="1",
        label_revision="1",
        context=context,
        judge_ref="host-judge-run",
    )
    assert evaluation.provenance.context.run_id == context.run_id
    assert {call.id for call in upstream.provenance.external_service_calls} <= {
        call.id for call in evaluation.provenance.external_service_calls
    }
    assert {record.id for record in upstream.metadata.records} <= {
        record.id for record in evaluation.metadata.records
    }
    assert evaluation.metadata.records[-1].judge_ref == "host-judge-run"
    assert evaluation.metadata.records[-1].results[0].value == 0.5


def test_reviewable_fixture_labels_exercise_all_modes_without_semantic_qualification():
    import importlib.util
    from pathlib import Path

    from entity_extract.qualification import QualificationDataset

    example = Path(__file__).parents[1] / "examples" / "qualification.py"
    spec = importlib.util.spec_from_file_location("entity_qualification_example", example)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    dataset = QualificationDataset.model_validate_json(
        (example.parent / "fixtures" / "qualification-v1.json").read_text()
    )
    assert dataset.label_status == "reviewable" and dataset.review_refs == ()
    assert {label for case in dataset.cases for label in case.slices} >= {
        "negation",
        "unicode",
        "repeated_quote",
        "multi_span",
        "distant_support",
        "temporal_precision",
        "ontology_guidance",
        "ontology_strict",
    }
    report = module.run_fixture(dataset)
    assert len(report.outcomes) == 36
    assert all(t.met is True for t in report.threshold_results)
    assert report.scope == "fixture_mechanics" and report.qualified is False
    assert report.usage_totals == {} and report.usage_complete is False
    assert all(o.result.state == "complete" for o in report.outcomes)


def test_negative_reported_usage_is_rejected_and_threshold_direction_is_pinned():
    import pytest
    from entity_extract.qualification import (
        AcceptanceThreshold,
        ExperimentRunner,
        ExtractionVariant,
        LabeledCase,
        QualificationDataset,
    )

    class NegativeUsage(Provider):
        async def complete_json(self, *args, **kwargs):
            response = await super().complete_json(*args, **kwargs)
            response.usage = {"total_tokens": -1}
            return response

    client = ExtractionClient({"strategy": "llm_joint"}, provider=NegativeUsage())
    dataset = QualificationDataset(
        id="usage",
        revision="1",
        label_revision="1",
        cases=(
            LabeledCase(
                id="alice",
                source=ChunkDocument.from_text("Alice works at Acme."),
                labels={"extraction": 1},
            ),
        ),
    )
    evaluator = EvaluationClient(
        [(metric(), lambda p, g: (1.0, 1, 0))], authorize=lambda *args: True
    )
    runner = ExperimentRunner(
        {"joint": client}, evaluators={"extraction": evaluator}, authorize=lambda *args: True
    )
    variant = ExtractionVariant.from_client("joint", "1", client)
    with pytest.raises(ValueError, match="direction"):
        runner.run(
            dataset,
            (variant,),
            context=ExecutionContext(tenant_id="t"),
            thresholds=(
                AcceptanceThreshold(
                    category="extraction", metric_id="assertion_count", direction="lower", value=1.0
                ),
            ),
        )
    assert client.provider.stages == []
    report = runner.run(dataset, (variant,), context=ExecutionContext(tenant_id="t"))
    assert report.usage_totals == {} and report.usage_complete is False
    assert report.qualified is False


def test_host_scorer_cannot_import_another_tenants_evidence():
    import pytest
    from chunk_embed.errors import GovernanceError
    from entity_extract.evaluation import ScoredObservation
    from entity_extract.storage import MemoryMetadataStore

    foreign = ExtractionClient({"strategy": "llm_joint"}, provider=Provider()).extract(
        "Alice works at Acme.", context=ExecutionContext(tenant_id="other")
    )
    store = MemoryMetadataStore(tenant_id="t", authorize=lambda *args: True)
    evaluator = EvaluationClient(
        [
            (
                metric(),
                lambda p, g: ScoredObservation(
                    value=1.0,
                    denominator=1,
                    provenance=foreign.provenance,
                    metadata=foreign.metadata,
                ),
            )
        ],
        store=store,
        authorize=lambda *args: True,
    )
    with pytest.raises(GovernanceError, match="tenant"):
        evaluator.evaluate(
            [],
            [],
            target_ref="r",
            target_digest="a" * 64,
            dataset_ref="fixture",
            dataset_revision="1",
            label_revision="1",
            context=ExecutionContext(tenant_id="t"),
        )
    assert store.query() == []


@pytest.mark.parametrize("allow_failure_evidence", [True, False])
def test_failed_experiment_evaluation_retains_prior_governed_judge_evidence(allow_failure_evidence):
    from entity_extract.evaluation import ScoredObservation
    from entity_extract.qualification import (
        ExperimentRunner,
        ExtractionVariant,
        LabeledCase,
        QualificationDataset,
    )

    client = ExtractionClient({"strategy": "llm_joint"}, provider=Provider())
    judge = ExtractionClient({"strategy": "llm_joint"}, provider=Provider()).extract(
        "Alice works at Acme.", context=ExecutionContext(tenant_id="t")
    )
    assert judge.provenance.external_service_calls

    def unavailable(result, labels):
        raise RuntimeError("Protected scorer diagnostics and source text")

    evaluator = EvaluationClient(
        [
            (
                metric("observed"),
                lambda p, g: ScoredObservation(
                    value=1.0, denominator=1, provenance=judge.provenance
                ),
            ),
            (metric("unavailable"), unavailable),
        ],
        authorize=lambda *args: True,
    )
    dataset = QualificationDataset(
        id="failure-evidence",
        revision="1",
        label_revision="1",
        cases=(
            LabeledCase(
                id="alice",
                source=ChunkDocument.from_text("Alice works at Acme."),
                labels={"extraction": 1},
            ),
        ),
    )
    context = ExecutionContext(tenant_id="t", actor_id="reviewer", policy_ref="policy-v1")
    accesses = []

    def authorize(action, target):
        accesses.append(action)
        return allow_failure_evidence if action == "read_evaluation_failure" else True

    runner = ExperimentRunner(
        {"joint": client}, evaluators={"extraction": evaluator}, authorize=authorize
    )
    variant = ExtractionVariant.from_client("joint", "1", client)
    if not allow_failure_evidence:
        from entity_extract.errors import SecurityPolicyError

        with pytest.raises(SecurityPolicyError):
            runner.run(dataset, (variant,), context=context)
        assert "read_evaluation_failure" in accesses
        return
    report = runner.run(dataset, (variant,), context=context)
    failed = report.outcomes[0].evaluations[0]
    assert failed.state == "failed" and failed.error_code == "evaluation_failed"
    assert failed.provenance is not None
    assert failed.provenance.status == "failed"
    assert failed.provenance.context.parent_run_id == context.run_id
    assert failed.provenance.context.actor_id == "reviewer"
    assert failed.provenance.context.policy_ref == "policy-v1"
    assert {call.id for call in judge.provenance.external_service_calls} <= {
        call.id for call in failed.provenance.external_service_calls
    }
    assert failed.metadata is None and failed.metrics == ()
    assert any(event.event_type == "operation.failed" for event in failed.provenance.events)
    assert "read_evaluation_failure" in accesses
    assert "Protected scorer diagnostics" not in report.model_dump_json()
    assert not report.qualified
    card = next(card for card in report.scorecards if card.category == "extraction")
    assert card.failed_cases == 1 and card.assessed_cases == 0


@pytest.mark.parametrize("deny_at", [None, "evaluator", "experiment", "foreign_tenant"])
def test_failed_experiment_preserves_metadata_only_judge_observations(deny_at):
    from entity_extract.errors import SecurityPolicyError
    from entity_extract.evaluation import ScoredObservation
    from entity_extract.metadata import MetadataBundle
    from entity_extract.qualification import (
        ExperimentRunner,
        ExtractionVariant,
        LabeledCase,
        QualificationDataset,
    )

    client = ExtractionClient({"strategy": "llm_joint"}, provider=Provider())
    judge = ExtractionClient({"strategy": "llm_joint"}, provider=Provider()).extract(
        "Alice works at Acme.",
        context=ExecutionContext(tenant_id="other" if deny_at == "foreign_tenant" else "t"),
    )
    observed = MetadataBundle(schema_version="1.2", records=judge.provenance.external_service_calls)
    assert observed.records

    def unavailable(result, labels):
        raise RuntimeError("Protected metadata-only scorer diagnostics")

    evaluator = EvaluationClient(
        [
            (
                metric("observed"),
                lambda p, g: ScoredObservation(value=1.0, denominator=1, metadata=observed),
            ),
            (metric("unavailable"), unavailable),
        ],
        authorize=lambda action, target: (
            action != "read_evaluation_failure" or deny_at != "evaluator"
        ),
    )
    dataset = QualificationDataset(
        id="metadata-only-failure",
        revision="1",
        label_revision="1",
        cases=(
            LabeledCase(
                id="alice",
                source=ChunkDocument.from_text("Alice works at Acme."),
                labels={"extraction": 1},
            ),
        ),
    )
    runner = ExperimentRunner(
        {"joint": client},
        evaluators={"extraction": evaluator},
        authorize=lambda action, target: (
            action != "read_evaluation_failure" or deny_at != "experiment"
        ),
    )
    variant = ExtractionVariant.from_client("joint", "1", client)
    context = ExecutionContext(tenant_id="t")
    if deny_at:
        with pytest.raises(SecurityPolicyError):
            runner.run(dataset, (variant,), context=context)
        return
    report = runner.run(dataset, (variant,), context=context)
    failure = report.outcomes[0].evaluations[0]
    assert failure.state == "failed" and failure.metrics == ()
    assert failure.metadata == observed
    assert failure.provenance.status == "failed"
    assert failure.provenance.external_service_calls == ()
    assert all(record.record_type == "external_service_call" for record in failure.metadata.records)
    assert "Protected metadata-only scorer diagnostics" not in report.model_dump_json()
    assert report.scorecards[0].failed_cases == 1
    assert report.scorecards[0].assessed_cases == 0
