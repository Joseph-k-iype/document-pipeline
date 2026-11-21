from postgres_test_support import postgres_test_url

from knowledge_docs import DocumentClient
from knowledge_docs.runtime.artifacts import FsspecArtifactStore
from knowledge_docs.runtime.extensions import RuntimeAdapters
from knowledge_docs.runtime.ledger import Ledger
from knowledge_docs.workbench.service import Settings, WorkbenchService


def test_runtime_uses_injected_storage_ledger_ontology_and_executor(tmp_path):
    from knowledge_docs.ontology import OntologyManager
    from knowledge_docs.runtime.security import Principal

    class CustomExecutor:
        calls = 0

        def process(self, payload, *, timeout_seconds, **options):
            self.calls += 1
            return DocumentClient().process(payload, **options)

    executor = CustomExecutor()
    ledger = Ledger(postgres_test_url(f"{tmp_path}/injected.db"))
    store = FsspecArtifactStore("memory://kdocs-test")
    ontology = OntologyManager()
    runtime = WorkbenchService(
        Settings(data_dir=tmp_path / "default", database_url=postgres_test_url("runtime")),
        adapters=RuntimeAdapters(
            ledger=ledger, artifacts=store, ontology=ontology, executor=executor
        ),
    )
    actor = Principal(tenant_id="t", actor_id="operator", roles=["operator"])
    runtime.submit_files([("x.txt", "text/plain", b"Adapter conformance.")], actor)
    runtime.run_pending()
    assert executor.calls == 1
    assert (
        runtime.ledger is ledger and runtime.artifacts is store and runtime.ontologies is ontology
    )
    assert runtime.source(runtime.documents(actor)[0]["id"], actor) == b"Adapter conformance."
