import httpx
import pytest
from postgres_test_support import postgres_test_url

from knowledge_docs import DocumentClient
from knowledge_docs.contracts import ProcessingContext
from knowledge_docs.errors import ValidationFailure
from knowledge_docs.intelligence.openrouter import OpenRouter, OpenRouterConfig
from knowledge_docs.ontology import OntologyManager


@pytest.mark.asyncio
async def test_ontology_extraction_requires_grounded_quote_and_pinned_terms():
    from knowledge_docs.intelligence.extraction import Extractor

    ontology = OntologyManager().import_bundle(
        "@prefix ex: <https://example.org/> . ex:Company a <http://www.w3.org/2002/07/owl#Class> . ex:supplies a <http://www.w3.org/1999/02/22-rdf-syntax-ns#Property> ."
    )
    document = DocumentClient().process(b"Acme supplies Widget.", media_type="text/plain").document
    block = document.blocks[0]
    response = {
        "entities": [
            {
                "mention_id": "a",
                "label": "Acme",
                "class_uri": "https://example.org/Company",
                "block_id": block.block_id,
                "start": 0,
                "end": 4,
                "quote": "Acme",
            }
        ],
        "assertions": [
            {
                "subject_mention": "a",
                "predicate_uri": "https://example.org/supplies",
                "object_mention": None,
                "literal": "Widget",
                "block_id": block.block_id,
                "start": 0,
                "end": 999,
                "quote": "Acme supplies Widget.",
            }
        ],
    }
    import json

    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={
                "choices": [
                    {"finish_reason": "stop", "message": {"content": json.dumps(response)}}
                ],
                "model": "test",
                "usage": {"total_tokens": 20},
            },
        )
    )
    provider = OpenRouter(OpenRouterConfig(api_key="test", model="test"), transport=transport)
    context = ProcessingContext(
        tenant_id="t",
        workspace_id="w",
        source_policy_ref="p",
        allow_external_processing=True,
        allowed_models=["test"],
    )
    extractor = Extractor(provider, allow_quote_reanchoring=False)
    # An incorrect quote span invalidates the complete model output.
    with pytest.raises(ValidationFailure):
        await extractor.extract(document, ontology, context=context)
    response["assertions"][0]["end"] = len(block.text)
    result = await extractor.extract(document, ontology, context=context)
    assert result.assertions[0].state == "candidate"
    assert result.ontology_version_id == ontology.version_id
    assert result.usage["total_tokens"] == 20
    evidence = result.assertion_grounding[0]
    assert evidence.assertion_id == result.assertions[0].id
    assert evidence.block_id == block.block_id
    assert (evidence.start, evidence.end, evidence.quote) == (0, 21, "Acme supplies Widget.")
    assert evidence.evidence_refs == block.evidence_refs
    response["assertions"][0]["end"] = 999
    aligned = await Extractor(provider).extract(document, ontology, context=context)
    assert len(aligned.grounding) == 1
    assert aligned.grounding[0].resolved_end == len(block.text)
    assert aligned.assertion_grounding == result.assertion_grounding
    response["assertions"][0]["end"] = len(block.text)
    response["assertions"][0]["predicate_uri"] = "https://invented.org/relation"
    with pytest.raises(ValidationFailure):
        await extractor.extract(document, ontology, context=context)


@pytest.mark.asyncio
async def test_long_block_uses_bounded_parallel_windows_and_reuses_accepted_outputs():
    import asyncio
    import json

    from knowledge_docs.intelligence.extraction import Extractor
    from knowledge_docs.intelligence.openrouter import Completion

    class Provider:
        capabilities = {"model": "fixture"}
        calls = 0
        running = 0
        peak = 0

        async def complete_json(self, system, user, schema, *, context):
            self.calls += 1
            self.running += 1
            self.peak = max(self.peak, self.running)
            await asyncio.sleep(0.005)
            block = json.loads(user)["blocks"][0]
            start = block["text"].find("Acme")
            self.running -= 1
            return Completion(
                content={
                    "entities": []
                    if start < 0
                    else [
                        {
                            "mention_id": "a",
                            "label": "Acme",
                            "class_uri": "urn:Company",
                            "block_id": block["block_id"],
                            "start": start,
                            "end": start + 4,
                            "quote": "Acme",
                        }
                    ],
                    "assertions": [],
                },
                model="fixture",
                usage={"total_tokens": 1},
            )

    class Cache:
        def __init__(self):
            self.values = {}

        def get(self, key):
            return self.values.get(key)

        def accept(self, key, value):
            return self.values.setdefault(key, value)

    ontology = OntologyManager().import_bundle(
        "<urn:Company> a <http://www.w3.org/2002/07/owl#Class> ."
    )
    doc = DocumentClient().parse(("Acme supplies Widget. " * 30).encode(), media_type="text/plain")
    provider = Provider()
    cache = Cache()
    extractor = Extractor(provider, window_chars=128, concurrency=2, accepted_outputs=cache)
    context = ProcessingContext(tenant_id="t", workspace_id="w", source_policy_ref="p")
    first = await extractor.extract(doc, ontology, context=context)
    calls = provider.calls
    second = await extractor.extract(doc, ontology, context=context)
    assert first == second and calls == provider.calls and calls >= 4
    assert provider.peak == 2
    assert len({m.mention_id for m in first.mentions}) == len(first.mentions)
    assert all(doc.blocks[0].text[m.start : m.end] == m.quote for m in first.mentions)


@pytest.mark.asyncio
async def test_assertion_grounding_keeps_unicode_offsets_across_cached_windows(tmp_path):
    import json

    from knowledge_docs.intelligence.extraction import Extractor
    from knowledge_docs.intelligence.openrouter import Completion
    from knowledge_docs.runtime.artifacts import LocalArtifactStore
    from knowledge_docs.runtime.extraction_cache import AcceptedExtractionOutputs
    from knowledge_docs.runtime.ledger import Ledger
    from knowledge_docs.runtime.security import Principal

    class Provider:
        capabilities = {"model": "fixture"}
        available = True

        async def complete_json(self, system, user, schema, *, context):
            if not self.available:
                raise AssertionError("Accepted window output must survive provider unavailability")
            block = json.loads(user)["blocks"][0]
            if "Acme" not in block["text"]:
                content = {"entities": [], "assertions": []}
            else:
                content = {
                    "entities": [
                        {
                            "mention_id": "a",
                            "label": "Acme",
                            "class_uri": "urn:Company",
                            "block_id": block["block_id"],
                            "start": 0,
                            "end": 4,
                            "quote": "Acme",
                        }
                    ],
                    "assertions": [
                        {
                            "subject_mention": "a",
                            "predicate_uri": "urn:supplies",
                            "object_mention": None,
                            "literal": "Widget",
                            "block_id": block["block_id"],
                            "start": 0,
                            "end": 21,
                            "quote": "Acme supplies Widget.",
                        }
                    ],
                }
            return Completion(content=content, model="fixture", usage={})

    ontology = OntologyManager().import_bundle(
        "<urn:Company> a <http://www.w3.org/2002/07/owl#Class> . "
        "<urn:supplies> a <http://www.w3.org/1999/02/22-rdf-syntax-ns#Property> ."
    )
    document = DocumentClient().parse(
        ("é🙂" + "x" * 126 + "Acme supplies Widget.").encode(), media_type="text/plain"
    )
    principal = Principal(tenant_id="t", actor_id="a", roles=["operator"])
    ledger = Ledger(postgres_test_url(f"{tmp_path}/extraction.db"))
    artifacts = LocalArtifactStore(tmp_path / "artifacts")
    context = ProcessingContext(tenant_id="t", workspace_id="w", source_policy_ref="p")
    provider = Provider()
    extractor = Extractor(
        provider,
        window_chars=128,
        accepted_outputs=AcceptedExtractionOutputs(ledger, artifacts, principal),
    )
    first = await extractor.extract(document, ontology, context=context)
    # New cache objects must read the accepted immutable window artifacts.
    provider.available = False
    extractor.accepted_outputs = AcceptedExtractionOutputs(ledger, artifacts, principal)
    second = await extractor.extract(document, ontology, context=context)
    assert second == first
    evidence = second.assertion_grounding[0]
    assert evidence.assertion_id == second.assertions[0].id
    assert (evidence.start, evidence.end) == (128, 149)
    assert evidence.quote == "Acme supplies Widget."
    block = document.blocks[0]
    assert evidence.block_id == block.block_id
    assert block.text[evidence.start : evidence.end] == evidence.quote
    assert evidence.evidence_refs == block.evidence_refs


@pytest.mark.asyncio
async def test_extraction_scope_limits_outputs_and_rejects_invalid_pinned_classes_before_calls():
    import json

    from knowledge_docs.errors import InputValidationError
    from knowledge_docs.intelligence.extraction import Extractor
    from knowledge_docs.intelligence.openrouter import Completion
    from knowledge_docs.ontology.models import ExtractionScope

    class Provider:
        capabilities = {"model": "fixture"}
        calls = 0
        chosen_class = "urn:B"
        payload = None

        async def complete_json(self, system, user, schema, *, context):
            self.calls += 1
            self.payload = json.loads(user)
            block = self.payload["blocks"][0]
            return Completion(
                content={
                    "entities": [
                        {
                            "mention_id": "a",
                            "label": "Acme",
                            "class_uri": self.chosen_class,
                            "block_id": block["block_id"],
                            "start": 0,
                            "end": 4,
                            "quote": "Acme",
                        }
                    ],
                    "assertions": [],
                },
                model="fixture",
                usage={},
            )

    manager = OntologyManager()
    bundle = manager.import_bundle(
        "<urn:A> a <http://www.w3.org/2002/07/owl#Class> . "
        "<urn:B> a <http://www.w3.org/2002/07/owl#Class>; "
        "<http://www.w3.org/2000/01/rdf-schema#subClassOf> <urn:A> . "
        "<urn:p> a <http://www.w3.org/1999/02/22-rdf-syntax-ns#Property> ."
    )
    document = DocumentClient().parse(b"Acme", media_type="text/plain")
    context = ProcessingContext(tenant_id="t", workspace_id="w", source_policy_ref="p")
    provider = Provider()
    extractor = Extractor(provider, manager)
    all_classes = await extractor.extract(document, bundle, context=context)
    assert all_classes.extraction_scope == ExtractionScope()
    assert all_classes.entities[0].kind == "urn:B"
    assert provider.payload["allowed_class_uris"] == ["urn:A", "urn:B"]
    selected = ExtractionScope(class_uris=["urn:A"])
    with pytest.raises(ValidationFailure):
        await extractor.extract(document, bundle, context=context, scope=selected)
    provider.chosen_class = "urn:A"
    scoped = await extractor.extract(document, bundle, context=context, scope=selected)
    assert scoped.extraction_scope == selected
    assert scoped.entities[0].kind == "urn:A"
    scope_summary = provider.payload["extraction_scope"]
    assert scope_summary["mode"] == "selected"
    assert scope_summary["selected_count"] == 1
    assert len(scope_summary["scope_digest"]) == 64
    assert "class_uris" not in scope_summary
    assert provider.payload["allowed_class_uris"] == ["urn:A"]
    assert "urn:B" not in {term["uri"] for term in provider.payload["terms"]}
    calls = provider.calls
    for uri in ["urn:missing", "urn:p"]:
        with pytest.raises(InputValidationError):
            await extractor.extract(
                document, bundle, context=context, scope=ExtractionScope(class_uris=[uri])
            )
    stale = manager.import_bundle("<urn:B> a <http://www.w3.org/2002/07/owl#Class> .")
    with pytest.raises(InputValidationError):
        await extractor.extract(document, stale, context=context, scope=selected)
    assert provider.calls == calls


@pytest.mark.asyncio
async def test_canonical_scope_separates_window_cache_and_aggregate_candidate_identity(tmp_path):
    from knowledge_docs.intelligence.extraction import Extractor
    from knowledge_docs.intelligence.openrouter import Completion
    from knowledge_docs.ontology.models import ExtractionScope
    from knowledge_docs.runtime.artifacts import LocalArtifactStore
    from knowledge_docs.runtime.extraction_cache import AcceptedExtractionOutputs
    from knowledge_docs.runtime.ledger import Ledger
    from knowledge_docs.runtime.security import Principal

    class Provider:
        capabilities = {"model": "fixture"}
        calls = 0

        async def complete_json(self, system, user, schema, *, context):
            self.calls += 1
            return Completion(content={"entities": [], "assertions": []}, model="fixture", usage={})

    manager = OntologyManager()
    bundle = manager.import_bundle(
        "<urn:A> a <http://www.w3.org/2002/07/owl#Class> . "
        "<urn:B> a <http://www.w3.org/2002/07/owl#Class> ."
    )
    document = DocumentClient().parse(b"x" * 256, media_type="text/plain")
    provider = Provider()
    ledger = Ledger(postgres_test_url(f"{tmp_path}/scope.db"))
    cache = AcceptedExtractionOutputs(
        ledger,
        LocalArtifactStore(tmp_path / "artifacts"),
        Principal(tenant_id="t", actor_id="a", roles=["operator"]),
    )
    extractor = Extractor(provider, manager, window_chars=128, accepted_outputs=cache)
    context = ProcessingContext(tenant_id="t", workspace_id="w", source_policy_ref="p")
    default = await extractor.extract(document, bundle, context=context)
    selected = await extractor.extract(
        document,
        bundle,
        context=context,
        scope=ExtractionScope(class_uris=["urn:B", "urn:A", "urn:B"]),
    )
    replay = await extractor.extract(
        document, bundle, context=context, scope=ExtractionScope(class_uris=["urn:A", "urn:B"])
    )
    assert provider.calls == 4
    assert default.id != selected.id
    assert selected == replay
    assert selected.extraction_scope.class_uris == ["urn:A", "urn:B"]
    windows = ledger.list("extraction_window", tenant="t")
    assert len(windows) == 4
    from knowledge_docs.intelligence.extraction import CandidateAssertionSet
    from knowledge_docs.runtime.artifacts import ArtifactRef

    outputs = [
        CandidateAssertionSet.model_validate_json(
            cache.artifacts.get(ArtifactRef.model_validate(row["payload"]["artifact"]))
        )
        for row in windows
    ]
    assert len({output.id for output in outputs}) == 4
    assert sum(output.extraction_scope.class_uris is None for output in outputs) == 2


@pytest.mark.asyncio
async def test_default_large_ontology_keeps_model_class_candidates_bounded():
    import json

    from knowledge_docs.intelligence.extraction import Extractor
    from knowledge_docs.intelligence.openrouter import Completion
    from knowledge_docs.ontology.models import ExtractionScope

    class Provider:
        capabilities = {"model": "fixture"}
        payload = None

        async def complete_json(self, system, user, schema, *, context):
            self.payload = json.loads(user)
            return Completion(content={"entities": [], "assertions": []}, model="fixture", usage={})

    bundle = OntologyManager().import_bundle(
        "\n".join(
            f"<https://example.org/{'long_class_name_' * 10}{i:03}> "
            "a <http://www.w3.org/2002/07/owl#Class> ."
            for i in range(300)
        )
    )
    document = DocumentClient().parse(b"Acme", media_type="text/plain")
    provider = Provider()
    selection = ExtractionScope(class_uris=[term.uri for term in bundle.terms])
    for scope in [None, selection]:
        result = await Extractor(provider).extract(
            document,
            bundle,
            context=ProcessingContext(tenant_id="t", workspace_id="w", source_policy_ref="p"),
            scope=scope,
        )
        terms = provider.payload["terms"]
        assert len(terms) <= 40
        assert provider.payload["allowed_class_uris"] == [
            term["uri"] for term in terms if term["kind"] == "class"
        ]
        assert len(json.dumps(provider.payload)) < 12000
        assert result.extraction_scope == (scope or ExtractionScope())
        assert provider.payload["extraction_scope"]["mode"] == (
            "all" if scope is None else "selected"
        )
        assert provider.payload["extraction_scope"]["selected_count"] == (
            None if scope is None else 300
        )
