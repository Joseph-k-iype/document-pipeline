import pytest
from knowledge_orchestrator import Orchestrator, OrchestratorConfig, ProductSpec, default_workflow
from knowledge_orchestrator.dependencies import DependencyIndex, DependencyRecord
from knowledge_sources import (
    FileArtifactStore,
    MemorySyncStore,
    SourceRegistration,
    SyncClient,
    SyncContext,
)


def setup(tmp_path, **kwargs):
    root = tmp_path / "input"
    root.mkdir()
    sources = SyncClient(artifact_store=FileArtifactStore(tmp_path / "source-artifacts"))
    context = SyncContext(tenant_id="tenant", actor_id="operator")
    sources.register(
        SourceRegistration(id="files", kind="filesystem", location=str(root)), context=context
    )
    orchestrator = Orchestrator(
        OrchestratorConfig(workflow=default_workflow(), product=ProductSpec(id="product")),
        sources=sources,
        **kwargs,
    )
    return root, sources, context, orchestrator


def event(sources, context):
    for _ in range(10):
        report = sources.sync_once("files", context=context)
        if report.events:
            return report.events[0]
    raise AssertionError("No event")


def test_dependency_index_preserves_records_pages_and_marks_incomplete():
    index = DependencyIndex(MemorySyncStore())
    for i in range(4):
        index.record(
            DependencyRecord(
                id=f"node-{i}",
                tenant_id="tenant",
                entity_id=f"page-{i}",
                version="v1",
                kind="wiki",
                inputs=("source:v1",),
                producer_pin="wiki-v1",
            )
        )
    first = index.dependents("source:v1", tenant_id="tenant", limit=2)
    assert len(first) == 2
    assert len(index.dependents("source:v1", tenant_id="tenant", after=first[-1].id, limit=2)) == 2
    impact = index.impact("source:v1", tenant_id="tenant", max_nodes=2)
    assert not impact.complete and len(impact.records) == 2
    assert index.impact("source:v1", tenant_id="other").records == ()


def test_expanded_impact_preview_has_distinct_identity_and_can_execute(tmp_path):
    root, sources, context, orchestrator = setup(tmp_path)
    (root / "a.txt").write_text("source")
    added = event(sources, context)
    index = orchestrator._update_coordinator().dependencies
    for i in range(2):
        index.record(
            DependencyRecord(
                id=f"wiki-{i}",
                tenant_id="tenant",
                entity_id=f"page-{i}",
                version="v1",
                kind="wiki",
                inputs=(f"source:{added.document_id}:1",),
                producer_pin="wiki-v1",
            )
        )
    small = orchestrator.plan_update(added, context=context, max_nodes=1)
    expanded = orchestrator.plan_update(added, context=context, max_nodes=10)
    assert not small.impact_complete and expanded.impact_complete
    assert small.id != expanded.id
    assert orchestrator.execute_update(expanded, context=context).state == "staged"


def test_plan_is_model_free_stages_native_outputs_and_retries_are_stable(tmp_path):
    root, sources, context, orchestrator = setup(tmp_path)
    (root / "a.txt").write_text("Northwind supplies sensors.")
    added = event(sources, context)
    plan = orchestrator.plan_update(added, context=context)
    assert plan.actions[0].action == "recompute"
    assert plan.unknown_work
    report = orchestrator.execute_update(plan, context=context)
    assert report.state == "staged"
    assert report.provider_attempts == 0
    assert report.document_id == added.document_id
    assert report.refined_plan
    assert orchestrator.execute_update(plan, context=context) == report
    assert orchestrator.plan_update(added, context=context) == plan
    outputs = orchestrator.result_outputs(
        orchestrator.get_report(report.run_id, tenant_id="tenant"), tenant_id="tenant"
    )
    parsed = outputs["parse.result"]
    document = parsed.document if hasattr(parsed, "document") else parsed["document"]
    assert (
        document.document_id if hasattr(document, "document_id") else document["document_id"]
    ) == added.document_id


def test_new_source_version_invalidates_an_old_plan(tmp_path):
    root, sources, context, orchestrator = setup(tmp_path)
    path = root / "a.txt"
    path.write_text("first")
    old = event(sources, context)
    plan = orchestrator.plan_update(old, context=context)
    path.write_text("second")
    event(sources, context)
    with pytest.raises(ValueError, match="source|stale"):
        orchestrator.execute_update(plan, context=context)


def test_metadata_only_changes_reuse_and_retaining_both_consumer_identities(tmp_path):
    root, sources, context, orchestrator = setup(tmp_path)
    path = root / "a.txt"
    path.write_text("same source")
    initial = orchestrator.execute_update(
        orchestrator.plan_update(event(sources, context), context=context), context=context
    )
    path.touch()
    changed = event(sources, context)
    assert not changed.content_changed
    plan = orchestrator.plan_update(changed, context=context)
    second = orchestrator.execute_update(plan, context=context)
    assert second.state == "staged" and second.update_id != initial.update_id
    assert second.reused_from == initial.update_id
    assert second.provider_attempts == 0


def test_withdrawal_requires_host_serving_receipt(tmp_path):
    root, sources, context, orchestrator = setup(tmp_path)
    path = root / "a.txt"
    path.write_text("source")
    event(sources, context)
    path.unlink()
    removed = event(sources, context)
    plan = orchestrator.plan_update(removed, context=context)
    report = orchestrator.execute_update(plan, context=context)
    assert report.state == "blocked" and report.reason == "withdrawal_handler_required"


def test_changed_markdown_sections_reuse_existing_extraction_checkpoints(tmp_path):
    from entity_extract import ExtractionClient
    from entity_extract.checkpoints import MemoryCheckpointStore
    from entity_extract.providers import Completion
    from knowledge_orchestrator import builtin_registry

    class Provider:
        capabilities = {"model": "local", "provider": "fixture", "remote": False}
        calls = 0

        async def complete_json(self, system, user, schema, *, context):
            self.calls += 1
            return Completion({"entities": [], "assertions": []}, "local", {})

    root, sources, context, _ = setup(tmp_path)
    provider = Provider()
    extraction = ExtractionClient(
        {"strategy": "llm_joint", "window_chars": 132},
        provider=provider,
        checkpoint_store=MemoryCheckpointStore(),
    )
    orchestrator = Orchestrator(
        OrchestratorConfig(
            workflow=default_workflow(include_extraction=True),
            product=ProductSpec(id="product", goals=("retrieval", "extraction")),
        ),
        registry=builtin_registry(extraction=extraction),
        sources=sources,
    )
    path = root / "a.md"
    path.write_text(
        "# Alpha\n\n" + "Alpha evidence. " * 8 + "\n\n# Beta\n\n" + "Beta evidence. " * 8
    )
    first = orchestrator.execute_update(
        orchestrator.plan_update(event(sources, context), context=context), context=context
    )
    assert first.state == "staged"
    original_calls = provider.calls
    provider.calls = 0
    path.write_text(
        "# Alpha\n\n" + "Alpha evidence. " * 8 + "\n\n# Beta\n\n" + "New evidence. " * 8
    )
    second = orchestrator.execute_update(
        orchestrator.plan_update(event(sources, context), context=context), context=context
    )
    assert second.state == "staged"
    assert 0 < provider.calls < original_calls
    assert second.refined_plan["state"] == "ready_for_model"


def test_cancelled_update_cannot_start_processing(tmp_path):
    root, sources, context, orchestrator = setup(tmp_path)
    (root / "a.txt").write_text("source")
    plan = orchestrator.plan_update(event(sources, context), context=context)
    orchestrator.cancel_update(plan.id, context=context)
    assert orchestrator.execute_update(plan, context=context).state == "cancelled"


def test_recovery_after_dependency_acceptance_does_not_repeat_processing(tmp_path, monkeypatch):
    root, sources, context, orchestrator = setup(tmp_path)
    (root / "a.txt").write_text("source")
    plan = orchestrator.plan_update(event(sources, context), context=context)
    coordinator = orchestrator._update_coordinator()
    original = coordinator.dependencies.record_many
    calls = [0]

    def crash(records, **kwargs):
        original(records, **kwargs)
        calls[0] += 1
        if calls[0] == 1:
            raise RuntimeError("lost acknowledgement")

    monkeypatch.setattr(coordinator.dependencies, "record_many", crash)
    with pytest.raises(RuntimeError, match="acknowledgement"):
        orchestrator.execute_update(plan, context=context)
    monkeypatch.setattr(
        orchestrator, "aadvance", lambda *a, **kw: pytest.fail("accepted processing repeated")
    )
    assert orchestrator.resume_update(plan.id, context=context).state == "staged"


def test_postgres_restart_after_dependency_acceptance(tmp_path, postgres_engine, monkeypatch):
    from knowledge_orchestrator import CapturePolicy
    from knowledge_orchestrator.capture import FileArtifactStore as RunArtifacts
    from knowledge_orchestrator.stores import PostgresRunStore
    from knowledge_sources import PostgresSyncStore

    source_store = PostgresSyncStore(postgres_engine)
    source_store.initialize()
    run_store = PostgresRunStore(postgres_engine)
    run_store.initialize()
    root = tmp_path / "input"
    root.mkdir()
    context = SyncContext(tenant_id="tenant", actor_id="operator")
    sources = SyncClient(store=source_store, artifact_store=FileArtifactStore(tmp_path / "capture"))
    sources.register(
        SourceRegistration(id="files", kind="filesystem", location=str(root)), context=context
    )
    config = OrchestratorConfig(
        workflow=default_workflow(),
        product=ProductSpec(id="product"),
        capture=CapturePolicy(retention_seconds=86400),
    )
    orchestrator = Orchestrator(
        config, sources=sources, run_store=run_store, artifact_store=RunArtifacts(tmp_path / "runs")
    )
    (root / "a.txt").write_text("durable source")
    plan = orchestrator.plan_update(event(sources, context), context=context)
    index = orchestrator._update_coordinator().dependencies
    original = index.record_many

    def crash(records, **kwargs):
        original(records, **kwargs)
        raise RuntimeError("lost acknowledgement")

    monkeypatch.setattr(index, "record_many", crash)
    with pytest.raises(RuntimeError, match="acknowledgement"):
        orchestrator.execute_update(plan, context=context)
    fresh = Orchestrator(
        config,
        sources=SyncClient(
            store=PostgresSyncStore(postgres_engine),
            artifact_store=FileArtifactStore(tmp_path / "capture"),
        ),
        run_store=PostgresRunStore(postgres_engine),
        artifact_store=RunArtifacts(tmp_path / "runs"),
    )
    monkeypatch.setattr(
        fresh, "aadvance", lambda *a, **kw: pytest.fail("accepted processing repeated")
    )
    recovered = fresh.resume_update(plan.id, context=context)
    assert recovered.state == "staged" and recovered.durability == "durable"
