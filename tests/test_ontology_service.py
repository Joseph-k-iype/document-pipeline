"""Composition of isolation and immutable ontology projections using fake transports."""

from types import SimpleNamespace

import pytest

from knowledge_docs.errors import EvidenceIntegrityError, ValidationFailure
from knowledge_docs.identity import digest
from knowledge_docs.ontology import OntologyBundle, OntologyManager
from knowledge_docs.ontology.models import DependencyArtifact, ExtractionScope, OntologyTerm
from knowledge_docs.ontology.retrieval import ContextBudget
from knowledge_docs.runtime.artifacts import LocalArtifactStore
from knowledge_docs.runtime.ontology_service import OntologyService


class FakeIndices:
    def __init__(self, client):
        self.client = client

    def create(self, **kwargs):
        self.client.events.append("create")
        self.client.index = kwargs["index"]
        self.client.mapping = kwargs["mappings"]
        return {"acknowledged": True}

    def get_settings(self, **kwargs):
        return {
            kwargs["index"]: {"settings": {"index.blocks.write": str(self.client.sealed).lower()}}
        }

    def refresh(self, **kwargs):
        self.client.events.append("refresh")
        return {"_shards": {"failed": 0}}

    def put_settings(self, **kwargs):
        self.client.events.append("seal")
        self.client.sealed = True
        assert kwargs["settings"] == {"index.blocks.write": True}
        return {"acknowledged": True}


class FakeElastic:
    def __init__(self, *, corrupt=False):
        self.events, self.records = [], []
        self.indices = FakeIndices(self)
        self.corrupt = corrupt
        self.sealed = False

    def bulk(self, **kwargs):
        self.events.append("bulk")
        ops = kwargs["operations"]
        assert len(ops) <= 1000
        self.records.extend(ops[1::2])
        return {"errors": False, "items": [{"index": {"status": 201}} for _ in ops[1::2]]}

    def count(self, **kwargs):
        assert self.sealed
        self.events.append("count")
        return {"count": len(self.records)}

    def search(self, **kwargs):
        assert self.sealed
        self.events.append("verify")
        values = sorted(self.records, key=lambda value: value["uri"])
        after = kwargs.get("search_after")
        if after:
            values = [value for value in values if value["uri"] > after[0]]
        values = values[: kwargs["size"]]
        hits = []
        for record in values:
            source = {**record}
            if self.corrupt:
                source["search_text"] = "tampered"
            hits.append({"_source": source, "sort": [record["uri"]]})
        return {"hits": {"hits": hits}}


def runtime(tmp_path, *, client=None, custom_ontology=None, retriever_factory=None, validator=None):
    result = SimpleNamespace(
        settings=SimpleNamespace(elasticsearch_url="http://elastic.invalid" if client else None),
        artifacts=LocalArtifactStore(tmp_path),
        ontologies=custom_ontology or OntologyManager(),
        adapters=SimpleNamespace(
            ontology=custom_ontology,
            validator=validator,
            ontology_retriever_factory=retriever_factory,
            ontology_elasticsearch_client_factory=(lambda url: client) if client else None,
        ),
        records=[],
    )
    result.validator = validator or result.ontologies
    result._save = lambda kind, id, value, principal, **kwargs: result.records.append(
        (kind, id, value)
    )
    return result


def ontology(count=2):
    return OntologyBundle(
        ontology_id="urn:onto",
        version_id="v1",
        name="Test",
        syntax="turtle",
        content="",
        nquads="",
        blank_node_scope="s",
        terms=[OntologyTerm(uri=f"urn:C{i:04}", label="class", kind="class") for i in range(count)],
    )


principal = SimpleNamespace(tenant_id="test", actor_id="operator")


def test_service_default_import_and_validation_use_real_isolated_worker(tmp_path):
    pytest.importorskip("maplib")
    service = OntologyService(runtime(tmp_path))
    content = "<urn:A> a <http://www.w3.org/2002/07/owl#Class> ."
    bundle = service.import_bundle({"content": content}, principal)
    assert bundle.content == content
    assert service.validate("<urn:s> <urn:p> <urn:o> .", "", "turtle", principal).conforms


def test_service_normalizes_and_verifies_registered_typed_dependencies(tmp_path):
    class Adapter:
        def import_bundle(self, **kwargs):
            self.request = kwargs
            return ontology()

    adapter = Adapter()
    service = OntologyService(runtime(tmp_path, custom_ontology=adapter))
    dependency = DependencyArtifact(uri="urn:dep", version_id=digest("data"), content="data")
    assert (
        service.import_bundle(
            {"content": "root", "dependencies": {"urn:dep": dependency.model_dump()}}, principal
        ).version_id
        == "v1"
    )
    assert adapter.request["dependencies"] == {"urn:dep": "data"}
    with pytest.raises(EvidenceIntegrityError):
        service.import_bundle(
            {
                "content": "root",
                "dependencies": {"urn:dep": {**dependency.model_dump(), "version_id": "wrong"}},
            },
            principal,
        )


def test_service_builds_bounded_sealed_verified_projection_then_marks_ready(tmp_path):
    client = FakeElastic()
    sdk = runtime(tmp_path, client=client)
    service = OntologyService(sdk)
    retriever = service.retriever(ontology(1001), principal)
    assert client.events[:5] == ["create", "bulk", "bulk", "bulk", "refresh"]
    assert client.events.index("seal") < client.events.index("count")
    assert all(record["tenant_id"] == "test" for record in client.records)
    receipt = sdk.records[-1][2]
    assert receipt["state"] == "ready" and receipt["term_count"] == 1001
    assert receipt["projection_digest"]
    assert retriever.index.index == client.index
    assert service.retriever(ontology(1001), principal) is retriever
    assert client.events.count("create") == 1


def test_projection_attempts_never_share_mutable_concrete_index(tmp_path):
    first, second = FakeElastic(), FakeElastic()
    OntologyService(runtime(tmp_path / "a", client=first)).retriever(ontology(), principal)
    OntologyService(runtime(tmp_path / "b", client=second)).retriever(ontology(), principal)
    assert first.index != second.index


def test_projection_digest_failure_has_no_readiness_or_local_fallback(tmp_path):
    client = FakeElastic(corrupt=True)
    sdk = runtime(tmp_path, client=client)
    with pytest.raises(ValidationFailure):
        OntologyService(sdk).retriever(ontology(), principal)
    assert sdk.records == []


def test_custom_retriever_factory_and_validator_are_used(tmp_path):
    class Validator:
        def validate(self, *args, **kwargs):
            self.args = args
            return "custom-validation"

    validator = Validator()
    expected = object()
    sdk = runtime(tmp_path, retriever_factory=lambda bundle, user: expected, validator=validator)
    service = OntologyService(sdk)
    assert service.retriever(ontology(), principal) is expected
    assert service.validate("data", "shapes", "turtle", principal) == "custom-validation"
    assert validator.args == ("data", "shapes")


def test_no_elasticsearch_configuration_uses_explicit_local_baseline(tmp_path):
    retriever = OntologyService(runtime(tmp_path)).retriever(ontology(), principal)
    view = retriever.retrieve(
        ontology_version_id="v1", scope=ExtractionScope(), query="class", budget=ContextBudget()
    )
    assert view.retrieval_revision == "local-unicode-overlap-v2-vocabulary-fallback"


class ReceiptLedger:
    def __init__(self, records):
        self.records, self.calls = records, 0

    def scan_records(self, kind, *, tenant, state, cursor=None, limit=100):
        self.calls += 1
        start = int(cursor or 0)
        records = [
            record
            for record in self.records
            if record[0] == kind and record[2].get("state") == state
        ]
        selected = records[start : start + limit]
        end = start + len(selected)
        return SimpleNamespace(
            items=[{"id": id, "payload": value} for _, id, value in selected],
            next_cursor=str(end) if end < len(records) else None,
            complete=end == len(records),
        )


def test_restart_reuses_verified_ready_projection_after_paged_snapshot_scan(tmp_path):
    client = FakeElastic()
    sdk = runtime(tmp_path, client=client)
    first = OntologyService(sdk).retriever(ontology(), principal)
    sdk.records[:0] = [
        (
            "ontology_projection",
            f"old-{i}",
            {"state": "ready", "ontology_version_id": "old", "projection_revision": "old"},
        )
        for i in range(1001)
    ]
    sdk.ledger = ReceiptLedger(sdk.records)
    second = OntologyService(sdk).retriever(ontology(), principal)
    assert first.index.index == second.index.index
    assert client.events.count("create") == 1
    assert sdk.ledger.calls > 1
    assert client.events.count("count") == 2


def test_restart_refuses_receipt_when_projection_is_no_longer_sealed(tmp_path):
    client = FakeElastic()
    sdk = runtime(tmp_path, client=client)
    OntologyService(sdk).retriever(ontology(), principal)
    sdk.ledger = ReceiptLedger(sdk.records)
    client.sealed = False
    with pytest.raises(ValidationFailure, match="sealed"):
        OntologyService(sdk).retriever(ontology(), principal)
    assert client.events.count("create") == 1


def test_local_service_fallback_marks_unmatched_vocabulary_as_guidance(tmp_path):
    retriever = OntologyService(runtime(tmp_path)).retriever(ontology(), principal)
    view = retriever.retrieve(
        ontology_version_id="v1", scope=ExtractionScope(), query="unrelated", budget=ContextBudget()
    )
    assert view.retrieved_iris == ["urn:C0000", "urn:C0001"]
    assert view.guidance_iris == view.retrieved_iris
    assert {item.reason for item in view.unresolved_candidates} == {
        "vocabulary_guidance_without_query_overlap"
    }
    assert not view.complete


def test_fragment_validation_uses_default_worker_without_whole_dataset_materialization(tmp_path):
    sdk = runtime(tmp_path)
    service = OntologyService(sdk)
    refs = (
        sdk.artifacts.put(value.encode(), tenant_id="test", kind="rdf")
        for value in ('<urn:a> <urn:p> "one" <urn:doc1> .', '<urn:a> <urn:p> "two" <urn:doc2> .')
    )
    shapes = "<urn:S> <http://www.w3.org/ns/shacl#targetNode> <urn:a>; <http://www.w3.org/ns/shacl#property> [ <http://www.w3.org/ns/shacl#path> <urn:p>; <http://www.w3.org/ns/shacl#maxCount> 1 ] ."
    shape_bundle = OntologyManager().import_bundle(shapes)
    report = service.validate_fragments(refs, shape_bundle.nquads, "nquads", principal)
    assert not report.conforms
    assert report.violations[0].constraint.endswith("MaxCountConstraintComponent")


def test_custom_validator_without_explicit_fragment_capability_fails_closed(tmp_path):
    from knowledge_docs.errors import CapabilityUnavailableError

    class Validator:
        def validate(self, *args, **kwargs):
            pytest.fail("must not join fragments for a string-only substitute")

    service = OntologyService(runtime(tmp_path, validator=Validator()))
    with pytest.raises(CapabilityUnavailableError):
        service.validate_fragments(iter(()), "", "nquads", principal)


def test_custom_fragment_validator_receives_refs_and_artifact_capability(tmp_path):
    from knowledge_docs.ontology.models import ValidationReport
    from knowledge_docs.runtime.artifacts import ArtifactRef

    class Validator:
        def validate_fragments(self, refs, shapes, *, syntax, artifacts, tenant_id):
            self.refs = list(refs)
            assert isinstance(shapes, ArtifactRef) and artifacts.get(shapes) == b""
            assert syntax == "nquads" and tenant_id == "test"
            return ValidationReport(conforms=True, profile="injected-fragment-v1")

    validator = Validator()
    sdk = runtime(tmp_path, validator=validator)
    source = sdk.artifacts.put(b"<urn:s> <urn:p> <urn:o> .", tenant_id="test", kind="rdf")
    report = OntologyService(sdk).validate_fragments(iter([source]), "", "nquads", principal)
    assert report.profile == "injected-fragment-v1" and validator.refs == [source]
