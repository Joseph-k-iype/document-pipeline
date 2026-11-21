"""Synthetic, isolated real Elasticsearch vocabulary projection qualification."""

import os
from types import SimpleNamespace

import pytest
from postgres_test_support import postgres_test_url

pytestmark = pytest.mark.integration


def test_real_elastic_projection_seal_retrieval_and_restart_reverification(tmp_path):
    if not os.getenv("KDOCS_INTEGRATION"):
        pytest.skip("Requires isolated local Elasticsearch")
    from elasticsearch import Elasticsearch

    from knowledge_docs.configuration import read_env
    from knowledge_docs.ontology import ExtractionScope, OntologyBundle, OntologyManager
    from knowledge_docs.ontology.models import OntologyTerm
    from knowledge_docs.ontology.retrieval import ContextBudget
    from knowledge_docs.runtime.artifacts import LocalArtifactStore
    from knowledge_docs.runtime.ledger import Ledger
    from knowledge_docs.runtime.ontology_service import OntologyService

    url = read_env(".env").get("ELASTICSEARCH_URL")
    if not url:
        pytest.skip("ELASTICSEARCH_URL must be configured in .env")
    transport = Elasticsearch(url, request_timeout=10, max_retries=0)
    manager = OntologyManager()
    sdk = SimpleNamespace(
        settings=SimpleNamespace(elasticsearch_url=url),
        artifacts=LocalArtifactStore(tmp_path / "artifacts"),
        ledger=Ledger(postgres_test_url(f"{tmp_path / 'operations.db'}")),
        ontologies=manager,
        validator=manager,
        adapters=SimpleNamespace(
            ontology=None,
            validator=None,
            ontology_retriever_factory=None,
            ontology_elasticsearch_client_factory=lambda url: transport,
        ),
    )
    sdk._save = lambda kind, id, value, principal, **kwargs: sdk.ledger.put(
        kind, id, value, tenant=principal.tenant_id, **kwargs
    )
    principal = SimpleNamespace(tenant_id="test-ontology-projection", actor_id="test")
    terms = [OntologyTerm(uri=f"urn:C{i:04}", label="Class", kind="class") for i in range(1001)]
    terms += [
        OntologyTerm(
            uri="urn:Bank", label="bank", kind="class", definition="financial institution"
        ),
        OntologyTerm(
            uri="urn:z",
            label="Doctor",
            kind="class",
            labels=['"médecin"@fr'],
            definitions=['"soins"@fr'],
        ),
    ]
    bundle = OntologyBundle(
        ontology_id="urn:test",
        version_id="synthetic-v1",
        name="Synthetic",
        syntax="turtle",
        content="",
        nquads="",
        blank_node_scope="test",
        terms=terms,
    )
    index = None
    try:
        retriever = OntologyService(sdk).retriever(bundle, principal)
        index = retriever.index.index
        view = retriever.retrieve(
            ontology_version_id=bundle.version_id,
            scope=ExtractionScope(),
            query="médecin soins",
            budget=ContextBudget(),
        )
        assert view.retrieved_iris == ["urn:z"]
        plural = retriever.retrieve(
            ontology_version_id=bundle.version_id,
            scope=ExtractionScope(),
            query="banks",
            budget=ContextBudget(),
        )
        assert plural.retrieved_iris == ["urn:Bank"]
        repeated = OntologyService(sdk).retriever(bundle, principal)
        assert repeated.index.index == index
        assert sdk.ledger.scan_records("ontology_projection", tenant=principal.tenant_id).total == 1
        # The concrete vocabulary generation rejects later writes.
        with pytest.raises(Exception) as failure:
            transport.index(index=index, id="unexpected", document={"uri": "urn:bad"})
        assert getattr(failure.value, "status_code", None) == 403
    finally:
        if index is not None:
            transport.indices.delete(index=index)
        sdk.ledger.engine.dispose()
        transport.close()
