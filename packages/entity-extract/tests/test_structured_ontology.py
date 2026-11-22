"""Ontology guidance participates in every real structured completion stage."""

import json

from entity_extract import ExtractionClient
from entity_extract.ontology.product_schema import resolve_product_schema
from test_structured_strategy import StructuredFixture


def test_structured_requests_and_repair_use_pinned_ontology():
    class Observed(StructuredFixture):
        def __init__(self):
            super().__init__(wrong_endpoint=True)
            self.requests = []

        async def complete_json(self, system, user, schema, **kwargs):
            self.requests.append(json.loads(user))
            return await super().complete_json(system, user, schema, **kwargs)

    schema = resolve_product_schema()
    provider = Observed()
    result = ExtractionClient({"strategy": "structured"}, provider=provider).extract(
        "Alice works at Acme.",
        ontology=schema.bundle,
        class_uris=schema.class_uris,
    )
    assert result.assertions
    assert {
        "structured_generate",
        "structured_assess",
        "structured_repair",
        "structured_coverage",
    } <= {p["stage"] for p in provider.requests}
    for request in provider.requests:
        assert request["ontology"]["version_id"] == schema.bundle.version_id
        assert request["ontology"]["schema_identity"] == schema.identity
        assert request["ontology"]["terms"]


def test_incremental_reuse_is_invalidated_by_changed_shapes():
    from entity_extract.checkpoints import MemoryCheckpointStore

    client = ExtractionClient(
        {"strategy": "structured"},
        provider=StructuredFixture(),
        checkpoint_store=MemoryCheckpointStore(),
    )
    first = resolve_product_schema()
    result = client.extract("Alice works at Acme.", ontology=first.bundle)
    changed = resolve_product_schema(
        {"shapes": "<urn:domain:S> a <http://www.w3.org/ns/shacl#NodeShape> ."}
    )
    plan = client.plan_incremental(result, result.document, ontology=changed.bundle)
    assert all(window.action == "extract" for window in plan.windows)
    assert changed.identity != first.identity


def test_exact_scope_keeps_explicit_bound_domain_definitions_in_requests():
    class Observed(StructuredFixture):
        requests = None

        def __init__(self):
            super().__init__()
            self.requests = []

        async def complete_json(self, system, user, schema, **kwargs):
            self.requests.append(json.loads(user))
            return await super().complete_json(system, user, schema, **kwargs)

    schema = resolve_product_schema(
        {
            "ontology": """@prefix owl: <http://www.w3.org/2002/07/owl#> .
<urn:domain:Human> a owl:Class ; <http://www.w3.org/2004/02/skos/core#definition> "Human employee interpretation" .""",
            "class_bindings": {"person": "urn:domain:Human"},
            "class_uris": ["urn:domain:Human", "urn:knowledge-docs:open:class:organization"],
        }
    )
    provider = Observed()
    result = ExtractionClient({"strategy": "structured"}, provider=provider).extract(
        "Alice works at Acme.", ontology=schema.bundle, class_uris=schema.class_uris
    )
    assert result.assertions
    for request in provider.requests:
        human = next(
            (t for t in request["ontology"]["terms"] if t["uri"] == "urn:domain:Human"), None
        )
        assert human is not None and human["definition"] == "Human employee interpretation"
