"""Real native SDK synchronization and update staging without model/network calls."""

from pathlib import Path
from tempfile import TemporaryDirectory

from knowledge_orchestrator import (
    Orchestrator,
    OrchestratorConfig,
    ProductSpec,
    default_workflow,
)
from knowledge_sources import (
    FileArtifactStore,
    SourceRegistration,
    SyncClient,
    SyncContext,
)


def main():
    with TemporaryDirectory() as directory:
        root = Path(directory) / "input"
        root.mkdir()
        context = SyncContext(tenant_id="example", actor_id="operator")
        sources = SyncClient(artifact_store=FileArtifactStore(Path(directory) / "capture"))
        sources.register(
            SourceRegistration(id="local", kind="filesystem", location=str(root)), context=context
        )
        orchestrator = Orchestrator(
            OrchestratorConfig(workflow=default_workflow(), product=ProductSpec(id="example")),
            sources=sources,
        )
        path = root / "terms.md"
        for content in (
            "# Terms\n\nPayment is due within 30 days.",
            "# Terms\n\nPayment is due within 45 days.",
        ):
            path.write_text(content)
            scan = sources.sync_once("local", context=context)
            assert scan.inventory_complete
            for event in sources.pending("local", context=context):
                plan = orchestrator.plan_update(event, context=context)
                report = orchestrator.execute_update(plan, context=context)
                assert report.state == "staged" and report.provider_attempts == 0
                sources.acknowledge(event, context=context, receipt={"update_id": report.update_id})
                print(event.action, report.state, report.document_id)
        assert not sources.sync_once("local", context=context).events


if __name__ == "__main__":
    main()
