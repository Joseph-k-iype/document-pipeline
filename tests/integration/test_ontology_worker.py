"""Local subprocess RDF execution: no provider or external service required."""

import shutil
import sys

import pytest

from knowledge_docs.errors import (
    CapabilityUnavailableError,
    DeadlineExceededError,
    EvidenceIntegrityError,
    ResourceLimitError,
    SecurityPolicyError,
)
from knowledge_docs.ontology.models import OntologyBundle, ValidationReport
from knowledge_docs.runtime.artifacts import LocalArtifactStore
from knowledge_docs.runtime.ontology_worker import (
    OntologyExecutor,
    WorkerLimits,
    egress_sandbox_prefix,
)

pytest.importorskip("maplib")
pytest.importorskip("pyoxigraph")


@pytest.fixture
def executor(tmp_path):
    artifacts = LocalArtifactStore(tmp_path / "artifacts")
    return OntologyExecutor(
        artifacts, tenant_id="test", limits=WorkerLimits(wall_seconds=20)
    ), artifacts


def artifact(store, text):
    return store.put(
        text.encode(), tenant_id="test", kind="rdf", content_type="application/n-quads"
    )


def test_worker_artifact_exchange_preserves_named_graphs_and_source(executor):
    worker, store = executor
    text = '<urn:g> { <urn:s> <urn:p> "01"^^<http://www.w3.org/2001/XMLSchema#integer>; <urn:q> "été"@fr . }'
    output = worker.import_bundle(artifact(store, text), syntax="trig")
    bundle = OntologyBundle.model_validate_json(store.get(output))
    assert bundle.content == text
    assert "<urn:g>" in bundle.nquads and '"été"@fr' in bundle.nquads
    assert output.sha256 and output.content_type == "application/json"


def test_worker_cross_document_validation_streams_fragment_staging(executor):
    worker, store = executor
    data = [artifact(store, "<urn:a> <urn:p> 1 ."), artifact(store, "<urn:a> <urn:p> 2 .")]
    shapes = artifact(
        store,
        "<urn:S> <http://www.w3.org/ns/shacl#targetNode> <urn:a>; <http://www.w3.org/ns/shacl#property> [ <http://www.w3.org/ns/shacl#path> <urn:p>; <http://www.w3.org/ns/shacl#maxCount> 1 ] .",
    )
    output = worker.validate(data, shapes, syntax="turtle")
    report = ValidationReport.model_validate_json(store.get(output))
    assert not report.conforms
    assert report.violations[0].constraint.endswith("MaxCountConstraintComponent")
    assert report.profile == "sdk-shacl-subset-v1"


def test_worker_registered_imports_handle_cycles_without_network(executor):
    worker, store = executor
    prefix = "@prefix owl: <http://www.w3.org/2002/07/owl#> . "
    root = artifact(
        store, prefix + '<urn:root> a owl:Ontology; owl:versionInfo "1"; owl:imports <urn:dep> .'
    )
    dependency = artifact(
        store, prefix + '<urn:dep> a owl:Ontology; owl:versionInfo "1"; owl:imports <urn:root> .'
    )
    output = worker.import_bundle(root, dependencies={"urn:dep": dependency, "urn:root": root})
    bundle = OntologyBundle.model_validate_json(store.get(output))
    assert set(bundle.imports) == {"urn:dep"}
    with pytest.raises(SecurityPolicyError):
        worker.import_bundle(root)


def test_executor_rejects_mutated_content_addressed_artifacts(executor):
    worker, store = executor
    source = artifact(store, "<urn:s> <urn:p> <urn:o> .")
    store._path(source.key).write_text("changed")
    with pytest.raises(EvidenceIntegrityError):
        worker.import_bundle(source)


def test_worker_limits_stop_native_stage_and_combined_staging(tmp_path):
    store = LocalArtifactStore(tmp_path)
    worker = OntologyExecutor(store, tenant_id="test", limits=WorkerLimits(max_input_bytes=10))
    with pytest.raises(ResourceLimitError):
        worker.import_bundle(artifact(store, "<urn:s> <urn:p> <urn:o> ."))
    worker = OntologyExecutor(
        store, tenant_id="test", limits=WorkerLimits(max_triples=1, wall_seconds=20)
    )
    with pytest.raises(ResourceLimitError):
        worker.import_bundle(artifact(store, "<urn:s> <urn:p> <urn:o>, <urn:q> ."))


def test_killable_deadline_and_os_egress_denial(executor, tmp_path):
    worker, _ = executor
    # The same process launcher encloses native operations and their children.
    with pytest.raises(DeadlineExceededError):
        worker.run_isolated(
            [sys.executable, "-c", "import time; time.sleep(30)"], cwd=tmp_path, wall_seconds=0.1
        )
    result = worker.run_isolated(
        [sys.executable, "-c", "import socket; socket.create_connection(('127.0.0.1', 9), .2)"],
        cwd=tmp_path,
    )
    assert result.returncode != 0
    assert "Operation not permitted" in result.stderr or "Permission denied" in result.stderr


def test_egress_sandbox_unavailable_fails_closed(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda command: None)
    with pytest.raises(CapabilityUnavailableError):
        egress_sandbox_prefix()


def test_jena_adapter_encloses_native_staging_and_cli_in_os_egress_denial(tmp_path):
    from knowledge_docs.ontology.validators import JenaValidator

    executable = tmp_path / "fake-jena"
    executable.write_text(
        f"#!{__import__('os').path.realpath(sys.executable)}\n"
        "import socket, sys\n"
        "try:\n"
        "    socket.create_connection(('127.0.0.1', 9), .1)\n"
        "except PermissionError:\n"
        "    print('@prefix sh: <http://www.w3.org/ns/shacl#> . <urn:r> sh:conforms true .')\n"
        "    sys.exit(0)\n"
        "except OSError:\n"
        "    sys.exit(2)\n"
        "sys.exit(2)\n"
    )
    executable.chmod(0o700)
    assert JenaValidator(str(executable)).validate('<urn:a> <urn:p> "one" .', "").conforms


def test_process_group_memory_limit_kills_native_allocation(executor, tmp_path):
    worker, _ = executor
    worker.limits = WorkerLimits(wall_seconds=20, resident_memory_bytes=64 * 1024 * 1024)
    with pytest.raises(ResourceLimitError, match="resident memory"):
        worker.run_isolated(
            [sys.executable, "-c", "import time; payload=bytearray(256*1024*1024); time.sleep(10)"],
            cwd=tmp_path,
        )


def test_worker_fragment_blank_nodes_are_document_scoped(executor):
    worker, store = executor
    data = [
        artifact(store, "<urn:a> <urn:p> _:same ."),
        artifact(store, "<urn:a> <urn:p> _:same ."),
    ]
    shapes = artifact(
        store,
        "<urn:S> <http://www.w3.org/ns/shacl#targetNode> <urn:a>; <http://www.w3.org/ns/shacl#property> [ <http://www.w3.org/ns/shacl#path> <urn:p>; <http://www.w3.org/ns/shacl#maxCount> 1 ] .",
    )
    report = ValidationReport.model_validate_json(store.get(worker.validate(data, shapes)))
    assert not report.conforms


def test_real_jena_validates_cross_fragment_core_constraints_from_disk(tmp_path):
    executable = __import__("pathlib").Path(".tools/apache-jena-6.2.0/bin/shacl").resolve()
    if not executable.is_file():
        pytest.skip("Requires the pinned local Jena executable")
    from knowledge_docs.ontology.validators import JenaValidator

    store = LocalArtifactStore(tmp_path)
    refs = [
        artifact(store, '<urn:a> <urn:p> "one" <urn:doc1> .'),
        artifact(store, '<urn:a> <urn:p> "two" <urn:doc2> .'),
    ]
    shapes = artifact(
        store,
        '<urn:S> <http://www.w3.org/ns/shacl#targetNode> <urn:a> .\n<urn:S> <http://www.w3.org/ns/shacl#property> _:p .\n_:p <http://www.w3.org/ns/shacl#path> <urn:p> .\n_:p <http://www.w3.org/ns/shacl#maxCount> "1"^^<http://www.w3.org/2001/XMLSchema#integer> .',
    )
    validator = JenaValidator(str(executable))
    report = validator.validate_fragments(
        iter(refs), shapes, syntax="nquads", artifacts=store, tenant_id="test"
    )
    assert not report.conforms
    assert report.violations[0].constraint.endswith("MaxCountConstraintComponent>")
    assert all("<urn:doc" in store.get(ref).decode() for ref in refs)


def test_fragment_count_shape_and_combined_native_budgets_stop_staging(tmp_path):
    store = LocalArtifactStore(tmp_path)
    fragment = artifact(store, '<urn:a> <urn:p> "one" .')
    shapes = artifact(store, "")
    worker = OntologyExecutor(store, tenant_id="test", limits=WorkerLimits(max_fragments=1))
    with pytest.raises(ResourceLimitError):
        worker.validate(iter([fragment, fragment]), shapes)
    worker = OntologyExecutor(store, tenant_id="test", limits=WorkerLimits(max_fragment_bytes=1))
    with pytest.raises(ResourceLimitError):
        worker.validate(iter([fragment]), shapes)
    worker = OntologyExecutor(store, tenant_id="test", limits=WorkerLimits(max_shape_bytes=1))
    with pytest.raises(ResourceLimitError):
        worker.validate(iter(()), fragment)


def test_real_jena_keeps_blank_nodes_independent_between_fragments(tmp_path):
    from pathlib import Path

    executable = Path(".tools/apache-jena-6.2.0/bin/shacl").resolve()
    if not executable.is_file():
        pytest.skip("Requires the pinned local Jena executable")
    from knowledge_docs.ontology.validators import JenaValidator

    store = LocalArtifactStore(tmp_path)
    refs = [
        artifact(store, "<urn:a> <urn:p> _:same <urn:doc1> ."),
        artifact(store, "<urn:a> <urn:p> _:same <urn:doc2> ."),
    ]
    shapes = artifact(
        store,
        '<urn:S> <http://www.w3.org/ns/shacl#targetNode> <urn:a> .\n<urn:S> <http://www.w3.org/ns/shacl#property> _:p .\n_:p <http://www.w3.org/ns/shacl#path> <urn:p> .\n_:p <http://www.w3.org/ns/shacl#maxCount> "1"^^<http://www.w3.org/2001/XMLSchema#integer> .',
    )
    report = JenaValidator(str(executable)).validate_fragments(
        iter(refs), shapes, syntax="nquads", artifacts=store, tenant_id="test"
    )
    assert not report.conforms
