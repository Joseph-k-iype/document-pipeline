import pytest
from test_client import Provider


def test_ontology_guidance_retains_unmapped_and_exact_selection():
    from entity_extract import ExtractionClient
    from entity_extract.ontology import OntologyManager

    ontology = OntologyManager().import_bundle(
        "@prefix owl: <http://www.w3.org/2002/07/owl#> . <urn:test:Person> a owl:Class .",
        syntax="turtle",
    )
    c = ExtractionClient({"strategy": "llm_joint"}, provider=Provider())
    r = c.extract("Alice works at Acme.", ontology=ontology)
    assert r.unmapped_terms
    strict = ExtractionClient(
        {"strategy": "llm_joint", "ontology_mode": "strict"}, provider=Provider()
    ).extract("Alice works at Acme.", ontology=ontology)
    assert strict.assertions == () and strict.entities == ()
    assert len(strict.out_of_vocabulary) == 3


def test_changed_policy_denies_cache_reuse():
    from entity_extract import ExtractionClient, ExtractionPolicy
    from entity_extract.checkpoints import MemoryCheckpointStore
    from entity_extract.errors import SecurityPolicyError

    p = Provider()
    denied = False

    def authorize(**kwargs):
        return not denied

    c = ExtractionClient(
        {"strategy": "llm_joint"},
        provider=p,
        checkpoint_store=MemoryCheckpointStore(),
        policy=ExtractionPolicy(authorizer=authorize),
    )
    c.extract("Alice works at Acme.")
    denied = True
    with pytest.raises(SecurityPolicyError):
        c.extract("Alice works at Acme.")
    assert p.stages == ["extract"]


@pytest.mark.asyncio
async def test_provider_timeout_records_unknown_outcome():
    import asyncio

    from entity_extract import ExtractionClient

    class Slow(Provider):
        async def complete_json(self, *args, **kwargs):
            await asyncio.Event().wait()

    with pytest.raises(TimeoutError) as error:
        await ExtractionClient(
            {"strategy": "llm_joint", "request_timeout_seconds": 0.01}, provider=Slow()
        ).aextract("Alice works at Acme.")
    calls = error.value.provenance.external_service_calls
    assert any(c.status == "unknown" for c in calls)


def test_metadata_lineage_reaches_original_source():
    from entity_extract.metadata import GraphNode, KGRun
    from entity_extract.storage import MemoryMetadataStore

    store = MemoryMetadataStore(tenant_id="t")
    store.put(
        KGRun(
            id="kg",
            strategy="llm_joint",
            input_ids=("source1",),
            output_ids=("entity1",),
            tenant_id="t",
        ),
        expected_revision=0,
    )
    store.put(
        GraphNode(id="node", node_id="entity1", class_uris=("urn:Person",), tenant_id="t"),
        expected_revision=0,
    )
    traced = store.lineage("entity1")
    assert "kg" in {r.id for r in traced["records"]}
    assert "source1" not in traced["reference_ids"]
    assert traced["unresolved_references"] is True


def test_unicode_repeated_quotes_and_multispan_qualifiers_survive_write():
    import json
    from types import SimpleNamespace

    from entity_extract import ExtractionClient
    from entity_extract.graphs.memory import MemoryGraph

    text = "Éva met Acme. Éva did not join Acme."

    class UnicodeProvider(Provider):
        async def complete_json(self, system, user, schema, **kwargs):
            b = json.loads(user)["blocks"][0]

            def span(start, end):
                return {
                    "block_id": b["block_id"],
                    "start": start,
                    "end": end,
                    "quote": text[start:end],
                }

            start = text.rindex("Éva")
            acme = text.rindex("Acme")
            return SimpleNamespace(
                model="test-model",
                usage={},
                content={
                    "entities": [
                        {
                            "local_id": "a",
                            "label": "Éva",
                            "class_uri": "urn:knowledge-docs:open:class:person",
                            "evidence": [span(start, start + 3)],
                        },
                        {
                            "local_id": "b",
                            "label": "Acme",
                            "class_uri": "urn:knowledge-docs:open:class:organization",
                            "evidence": [span(acme, acme + 4)],
                        },
                    ],
                    "assertions": [
                        {
                            "subject": "a",
                            "object": "b",
                            "predicate_uri": "urn:knowledge-docs:open:property:join",
                            "evidence": [span(start, acme), span(acme, acme + 4)],
                            "qualifiers": {"polarity": "negative", "modality": "asserted"},
                        }
                    ],
                },
            )

    c = ExtractionClient(
        {"strategy": "llm_joint"}, provider=UnicodeProvider(), graph=MemoryGraph("unicode")
    )
    r = c.extract(text)
    assert r.mentions[0].evidence[0].start == text.rindex("Éva")
    assert len(r.evidence[0].spans) == 2
    assert r.assertions[0].qualifiers.polarity == "negative"
    assert c.write(r).receipts


def test_metadata_serialization_rechecks_current_authority():
    from chunk_embed.provenance import ExecutionContext
    from entity_extract.errors import SecurityPolicyError
    from entity_extract.metadata import KGRun, MetadataBundle

    bundle = MetadataBundle(records=(KGRun(strategy="joint", tenant_id="t"),))
    with pytest.raises(SecurityPolicyError):
        bundle.authorized_dump(
            context=ExecutionContext(tenant_id="t"), authorize=lambda *args: False
        )


def test_concurrent_metadata_head_has_one_winner():
    from concurrent.futures import ThreadPoolExecutor

    from entity_extract.errors import ConflictError
    from entity_extract.metadata import KGRun
    from entity_extract.storage import MemoryMetadataStore

    s = MemoryMetadataStore(tenant_id="t")
    first = KGRun(id="first", logical_id="run", strategy="joint", tenant_id="t")
    s.put(first, expected_revision=0)

    def advance(n):
        try:
            s.put(
                first.model_copy(update={"id": str(n), "revision": 2, "previous_id": first.id}),
                expected_revision=1,
            )
            return True
        except ConflictError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(advance, [1, 2])) == 1
    assert len(s.history("run")) == 2


def test_source_year_keeps_lexical_precision_without_invented_timestamp():
    from entity_extract import ExtractionClient
    from entity_extract.graphs.memory import MemoryGraph

    class YearProvider(Provider):
        async def complete_json(self, *args, **kwargs):
            response = await super().complete_json(*args, **kwargs)
            # The entire statement, including its stated year, is original evidence.
            response.content["assertions"][0]["evidence"][0].update(
                end=28, quote="Alice works at Acme in 2020."
            )
            response.content["assertions"][0]["validity"] = {
                "source_times": [{"value": "2020", "precision": "year"}]
            }
            return response

    c = ExtractionClient(
        {"strategy": "llm_joint"}, provider=YearProvider(), graph=MemoryGraph("time")
    )
    r = c.extract("Alice works at Acme in 2020.")
    assert r.assertions[0].validity.valid_time is None
    assert r.assertions[0].validity.source_times[0].precision == "year"
    assert c.write(r).receipts


def test_acceptance_authority_sees_actual_candidate_outputs():
    from entity_extract import ExtractionClient, ExtractionPolicy
    from entity_extract.errors import SecurityPolicyError

    seen = []

    def authorize(**kwargs):
        if kwargs["phase"] == "accept":
            seen.extend(kwargs["inputs"]["assertions"])
            return not kwargs["inputs"]["assertions"]
        return True

    with pytest.raises(SecurityPolicyError):
        ExtractionClient(
            {"strategy": "llm_joint"},
            provider=Provider(),
            policy=ExtractionPolicy(authorizer=authorize),
        ).extract("Alice works at Acme.")
    assert seen and seen[0].state == "candidate"
