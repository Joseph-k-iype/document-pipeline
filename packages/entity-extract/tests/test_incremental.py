"""Incremental planning/execution must preserve original evidence and host authority."""

import json

from chunk_embed.contracts import ContentBlock
from chunk_embed.documents import ChunkDocument
from chunk_embed.provenance import ExecutionContext
from entity_extract import ExtractionClient
from entity_extract.checkpoints import MemoryCheckpointStore
from test_client import Provider


class SectionProvider(Provider):
    async def complete_json(self, system, user, schema, *, context):
        payload = json.loads(user)
        response = await super().complete_json(system, user, schema, context=context)
        if payload["stage"] in {"extract", "entities", "relations", "repair", "reconcile"}:
            text = payload["blocks"][0]["text"]
            if "Beta" in text:
                response.content["entities"][1]["label"] = "Beta"
        return response


def sections(generation, second="Acme"):
    texts = ["Alice works at Acme." + "." * 108, f"Alice works at {second}." + "." * 108]
    document = ChunkDocument.from_text("".join(texts))
    return document.model_copy(
        update={
            "document_id": "logical-document",
            "generation_id": generation,
            "source": document.source.model_copy(update={"document_id": "logical-document"}),
            "blocks": [
                ContentBlock(
                    block_id=f"{generation}-{i}",
                    text=text,
                    raw_text=text,
                    reading_order=i,
                    section_path=["source", str(i)],
                    evidence_refs=[f"{generation}-e{i}"],
                )
                for i, text in enumerate(texts)
            ],
        }
    )


def test_public_plan_executes_only_changed_exact_sections_and_mints_new_ids():
    provider = SectionProvider()
    client = ExtractionClient(
        {"strategy": "llm_joint", "window_chars": 128},
        provider=provider,
        checkpoint_store=MemoryCheckpointStore(),
    )
    context = ExecutionContext(tenant_id="t")
    old = client.extract(sections("old"), context=context)
    provider.stages.clear()
    target = sections("new", "Beta")
    plan = client.plan_incremental(old, target, context=context)
    assert [decision.action for decision in plan.windows] == ["reuse", "extract"]
    outcome = client.extract_incremental(old, target, plan=plan, context=context)
    assert provider.stages == ["extract"]
    assert len(outcome.result.assertions) == 2
    assert {a.id for a in old.assertions}.isdisjoint(a.id for a in outcome.result.assertions)
    assert {e.id for e in old.entities}.isdisjoint(e.id for e in outcome.result.entities)
    assert {s.block_id for e in outcome.result.evidence for s in e.spans} == {"new-0", "new-1"}
    assert all(p.state == "proposed" for p in outcome.changes)
    assert {c.id for c in old.provenance.external_service_calls} <= {
        c.id for c in outcome.result.provenance.external_service_calls
    }


def test_global_preview_dependencies_and_opaque_extensions_fall_back():
    for config in (
        {"strategy": "agentic_deep", "window_chars": 128},
        {"strategy": "llm_staged", "window_chars": 128},
    ):
        client = ExtractionClient(
            config, provider=SectionProvider(), checkpoint_store=MemoryCheckpointStore()
        )
        old = client.extract(sections("old"))
        plan = client.plan_incremental(old, sections("new", "Beta"))
        expected = (
            ["extract", "extract"] if config["strategy"] == "agentic_deep" else ["reuse", "extract"]
        )
        assert [d.action for d in plan.windows] == expected


def test_current_policy_denial_and_changed_plan_are_not_reusable():
    import pytest
    from entity_extract import ExtractionPolicy
    from entity_extract.errors import ConflictError, SecurityPolicyError

    client = ExtractionClient(
        {"strategy": "llm_joint", "window_chars": 128},
        provider=SectionProvider(),
        checkpoint_store=MemoryCheckpointStore(),
    )
    old = client.extract(sections("old"))
    plan = client.plan_incremental(old, sections("new", "Beta"))
    with pytest.raises(ConflictError):
        client.extract_incremental(old, sections("new"), plan=plan)
    phases = []

    def deny_previous(**kwargs):
        phases.append(kwargs["phase"])
        return kwargs["phase"] != "incremental_previous_read"

    with pytest.raises(SecurityPolicyError):
        client.extract_incremental(
            old, sections("new"), policy=ExtractionPolicy(authorizer=deny_previous)
        )
    assert phases == ["incremental_previous_read"]


def test_ambiguous_structural_paths_and_legacy_pins_are_full_fallback():
    client = ExtractionClient(
        {"strategy": "llm_joint", "window_chars": 128},
        provider=SectionProvider(),
        checkpoint_store=MemoryCheckpointStore(),
    )
    old = client.extract(sections("old"))
    legacy = old.model_copy(update={"computation_fingerprint": None})
    assert "computation_fingerprint" not in legacy.model_dump()
    assert all(
        d.action == "extract" for d in client.plan_incremental(legacy, sections("new")).windows
    )
    target = sections("new")
    target = target.model_copy(
        update={
            "blocks": [b.model_copy(update={"section_path": ["duplicate"]}) for b in target.blocks]
        }
    )
    assert all(d.action == "extract" for d in client.plan_incremental(old, target).windows)


def test_qualified_multispan_reuse_retains_precision_and_remaps_all_refs():
    class Qualified(SectionProvider):
        async def complete_json(self, system, user, schema, *, context):
            response = await super().complete_json(system, user, schema, context=context)
            payload = json.loads(user)
            if (
                payload["stage"] in {"extract", "entities", "relations"}
                and response.content["assertions"]
            ):
                block = payload["blocks"][0]
                text = block["text"]
                response.content["assertions"][0].update(
                    evidence=[
                        dict(block_id=block["block_id"], start=0, end=19, quote=text[:19]),
                        dict(block_id=block["block_id"], start=21, end=25, quote=text[21:25]),
                    ],
                    qualifiers={"polarity": "negative", "modality": "asserted"},
                    validity={
                        "source_times": [
                            {
                                "value": "2024",
                                "precision": "year",
                                "evidence_refs": [block["block_id"].replace("-", "-e")],
                            }
                        ]
                    },
                )
            return response

    def doc(generation):
        d = sections(generation)
        return d.model_copy(
            update={
                "blocks": [
                    b.model_copy(
                        update={
                            "text": "Alice works at Acme. 2024"
                            + "." * (128 - len("Alice works at Acme. 2024")),
                            "raw_text": "Alice works at Acme. 2024"
                            + "." * (128 - len("Alice works at Acme. 2024")),
                        }
                    )
                    for b in d.blocks
                ]
            }
        )

    provider = Qualified()
    client = ExtractionClient(
        {"strategy": "llm_staged", "window_chars": 128},
        provider=provider,
        checkpoint_store=MemoryCheckpointStore(),
    )
    old = client.extract(doc("old"))
    provider.stages.clear()
    outcome = client.extract_incremental(old, doc("new"))
    assert not provider.stages
    assert outcome.result.provenance.context.run_id != old.provenance.context.run_id
    assert len(outcome.result.assessments) == 2
    assert {a.assertion_id for a in outcome.result.assessments} == {
        a.id for a in outcome.result.assertions
    }
    for a, e in zip(outcome.result.assertions, outcome.result.evidence, strict=True):
        assert a.qualifiers.polarity == "negative"
        assert a.validity.source_times[0].precision == "year"
        assert len(e.spans) == 2
        assert set(a.qualifiers.supporting_refs) == set(a.evidence_refs)
        assert all(ref.startswith("new-") for ref in a.evidence_refs)
    assert outcome.result.usage == {}


def test_verified_section_ranges_rebind_offsets_without_quote_search():
    from chunk_embed.provenance import DocumentSection, ProvenanceBundle, section_fingerprint

    def ranged(generation, prefix=False):
        section = "Alice works at Acme." + "." * 108
        text = (section if prefix else "") + section
        document = ChunkDocument.from_text(text).model_copy(
            update={"document_id": "logical-ranged", "generation_id": generation}
        )
        block = document.blocks[0].model_copy(update={"block_id": generation, "section_path": []})
        start = 128 if prefix else 0
        fp = section_fingerprint(
            document.source.source_version_id, [(generation, start, start + 128, section)]
        )
        record = DocumentSection(
            id="section-" + generation,
            document_id="logical-ranged",
            document_generation_id=generation,
            source_version_id=document.source.source_version_id,
            block_ids=(generation,),
            spans=fp.spans,
            path_refs=("stable-section",),
            fingerprint_id=fp.id,
        )
        provenance = ProvenanceBundle(context=ExecutionContext(tenant_id="t"), records=(fp, record))
        return document.model_copy(update={"blocks": [block], "provenance": provenance})

    provider = Provider()
    client = ExtractionClient(
        {"strategy": "llm_joint", "window_chars": 128},
        provider=provider,
        checkpoint_store=MemoryCheckpointStore(),
    )
    context = ExecutionContext(tenant_id="t")
    old = client.extract(ranged("old"), context=context)
    provider.stages.clear()
    outcome = client.extract_incremental(old, ranged("new", prefix=True), context=context)
    assert [d.action for d in outcome.plan.windows] == ["extract", "reuse"]
    assert provider.stages == ["extract"]
    assert {s.start for e in outcome.result.evidence for s in e.spans} == {0, 128}


def test_source_policy_and_model_drift_invalidate_reuse():
    client = ExtractionClient(
        {"strategy": "llm_joint", "window_chars": 128},
        provider=SectionProvider(),
        checkpoint_store=MemoryCheckpointStore(),
    )
    old = client.extract(sections("old"))
    target = sections("new")
    target = target.model_copy(
        update={"source": target.source.model_copy(update={"policy_refs": ["new-policy"]})}
    )
    assert all(d.action == "extract" for d in client.plan_incremental(old, target).windows)
    client.provider.capabilities = {**client.provider.capabilities, "model": "changed-model"}
    assert all(d.action == "extract" for d in client.plan_incremental(old, sections("new")).windows)


def test_versioned_opaque_planner_still_requires_full_recomputation():
    class Planner:
        revision = "v1"

        async def plan(self, document, *, windows, context):
            return {"actions": []}

    client = ExtractionClient(
        {"strategy": "llm_joint", "window_chars": 128},
        provider=SectionProvider(),
        checkpoint_store=MemoryCheckpointStore(),
        planner=Planner(),
    )
    old = client.extract(sections("old"))
    assert all(d.action == "extract" for d in client.plan_incremental(old, sections("new")).windows)


def test_strict_omitted_findings_are_reextracted_instead_of_disappearing():
    from entity_extract.ontology import OntologyManager

    ontology = OntologyManager().import_bundle(
        "@prefix owl: <http://www.w3.org/2002/07/owl#> . <urn:test:Person> a owl:Class .",
        syntax="turtle",
    )
    provider = SectionProvider()
    client = ExtractionClient(
        {"strategy": "llm_joint", "ontology_mode": "strict", "window_chars": 128},
        provider=provider,
        checkpoint_store=MemoryCheckpointStore(),
    )
    old = client.extract(sections("old"), ontology=ontology)
    assert old.out_of_vocabulary
    provider.stages.clear()
    outcome = client.extract_incremental(old, sections("new"), ontology=ontology)
    assert all(d.action == "extract" for d in outcome.plan.windows)
    assert provider.stages == ["extract", "extract"]
    assert len(outcome.result.out_of_vocabulary) == len(old.out_of_vocabulary)
    for omitted in outcome.result.out_of_vocabulary:
        assert all(span["block_id"].startswith("new-") for span in omitted["proposal"]["evidence"])


def test_removed_evidence_proposes_removal_without_auto_approval_or_graph_write():
    provider = SectionProvider()
    client = ExtractionClient(
        {"strategy": "llm_joint", "window_chars": 128},
        provider=provider,
        checkpoint_store=MemoryCheckpointStore(),
    )
    old = client.extract(sections("old"))
    outcome = client.extract_incremental(old, sections("new", "Beta"))
    assert [p.action for p in outcome.changes] == ["supersede", "remove"]
    assert all(p.state == "proposed" for p in outcome.changes)
    assert all(a.state == "candidate" for a in outcome.result.assertions)
    assert not any(
        r.record_type in {"approval", "_kg_delta", "store_key_map"}
        for r in outcome.result.metadata.records
    )


def test_changed_or_removed_distant_support_invalidates_its_consumer_window():
    class Inspecting(SectionProvider):
        async def complete_json(self, system, user, schema, *, context):
            from types import SimpleNamespace

            payload = json.loads(user)
            if payload["stage"] == "critique":
                self.stages.append("critique")
                own = int(payload["blocks"][0]["block_id"].rsplit("-", 1)[1])
                return SimpleNamespace(
                    model="test-model",
                    usage={},
                    content={"actions": [{"action": "inspect_neighbor", "window_index": 1 - own}]},
                )
            response = await super().complete_json(system, user, schema, context=context)
            if payload["stage"] == "repair":
                extra = payload["blocks"][1]
                response.content["assertions"][0]["evidence"].append(
                    dict(block_id=extra["block_id"], start=15, end=19, quote=extra["text"][15:19])
                )
            return response

    provider = Inspecting()
    client = ExtractionClient(
        {"strategy": "agentic_deep", "window_chars": 128},
        provider=provider,
        checkpoint_store=MemoryCheckpointStore(),
    )
    old = client.extract(sections("old"))
    assert any({s.block_id for s in claim.spans} == {"old-0", "old-1"} for claim in old.evidence)
    changed = client.plan_incremental(old, sections("new", "Beta"))
    assert changed.windows[0].action == "extract"
    removed = sections("removed")
    removed = removed.model_copy(update={"blocks": removed.blocks[:1]})
    plan = client.plan_incremental(old, removed)
    assert len(plan.windows) == 1 and plan.windows[0].action == "extract"


def test_unicode_offsets_are_codepoints_when_rebinding_generation():
    class UnicodeProvider(SectionProvider):
        async def complete_json(self, system, user, schema, *, context):
            payload = json.loads(user)
            for block in payload["blocks"]:
                block["text"] = block["text"][2:]
                block["start"] += 2
            return await super().complete_json(system, json.dumps(payload), schema, context=context)

    def document(generation):
        source = sections(generation)
        return source.model_copy(
            update={
                "blocks": [
                    b.model_copy(
                        update={"text": "λ🙂" + b.text[:-2], "raw_text": "λ🙂" + b.text[:-2]}
                    )
                    for b in source.blocks
                ]
            }
        )

    provider = UnicodeProvider()
    client = ExtractionClient(
        {"strategy": "llm_joint", "window_chars": 128},
        provider=provider,
        checkpoint_store=MemoryCheckpointStore(),
    )
    previous = client.extract(document("old"))
    provider.stages.clear()
    outcome = client.extract_incremental(previous, document("new"))
    assert not provider.stages
    assert all(
        e.spans[0].start == 2 and e.spans[0].quote.startswith("Alice")
        for e in outcome.result.evidence
    )
