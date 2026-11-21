"""Regression gates for knowledge adapter closure and private memory replay."""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_knowledge_runtime import request, runtime

from knowledge_docs import DocumentClient
from knowledge_docs.errors import ConflictError, SecurityPolicyError, ValidationFailure
from knowledge_docs.identity import digest
from knowledge_docs.intelligence.context import pack_context
from knowledge_docs.intelligence.extraction import AssertionGrounding, CandidateAssertionSet
from knowledge_docs.knowledge import CHECKS, ContextItem, VerificationAssessment
from knowledge_docs.runtime.security import Principal
from knowledge_docs.semantic import AssertionRecord


def context_runtime(tmp_path):
    service, graphs, actor = runtime(tmp_path)
    service.knowledge._pin_release = lambda *args, **kwargs: (
        {"id": "release", "graph": "graph", "graph_revision": 1, "index": "index"},
        object(),
    )

    async def empty_search(*args):
        return {"hits": [], "graph_assertions": [], "graph_complete": True}

    service.search = empty_search
    return service, graphs, actor


@pytest.mark.parametrize("replay_update", [False, True])
def test_private_memory_update_receipt_replay_requires_owner(tmp_path, replay_update):
    service, _, alice = runtime(tmp_path)
    original = request()
    saved = service.save_memory(original, alice)
    replay = original
    if replay_update:
        replay = request(content="Use USD", idempotency_key="update", expected_version=1)
        service.update_memory(saved.id, replay, alice)
    bob = Principal(tenant_id="t", actor_id="bob", roles=["viewer"])
    assert service.search_memory({}, bob)["items"] == []
    with pytest.raises(SecurityPolicyError):
        service.update_memory(saved.id, replay, bob)


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["append", "nested"])
async def test_context_adapter_cannot_mutate_authorized_item_set(tmp_path, mutation):
    service, _, actor = context_runtime(tmp_path)

    async def source_search(*args):
        return {
            "hits": [{"chunk_id": "source", "text": "Original source", "document_id": "doc"}],
            "graph_assertions": [],
        }

    service.authorization.set_acl("doc", tenant="t", readers=["alice"])
    service.search = source_search

    def injected(items, **budgets):
        if mutation == "append":
            items.append(
                ContextItem(
                    id="invented",
                    kind="assertion",
                    text="Invented claim",
                    version="release",
                    state="human_verified",
                )
            )
        else:
            items[0].metadata["invented"] = "unapproved metadata"
        return pack_context(items, **budgets)

    service.adapters = replace(service.adapters, context_assembler=injected)
    with pytest.raises(ValidationFailure, match="unapproved item"):
        await service.assemble_context({"query": "source", "include_wiki": False}, actor)


@pytest.mark.asyncio
async def test_partial_memory_search_marks_context_incomplete(tmp_path):
    service, _, actor = context_runtime(tmp_path)
    for number in range(21):
        service.save_memory(request(idempotency_key=str(number)), actor)
    result = await service.assemble_context(
        {"query": "Use EUR", "include_memory": True, "include_wiki": False}, actor
    )
    assert len(result.items) == 20
    assert not result.complete
    assert "memory_search_partial" in result.omissions


def assessment_runtime(tmp_path, *, generation="original", calls=1):
    service, _, actor = runtime(tmp_path)
    document = DocumentClient().parse(b"Acme may acquire Beta.", media_type="text/plain")
    block = document.blocks[0]
    assertion = AssertionRecord(
        id="assertion",
        subject_id="acme",
        predicate_uri="urn:acquire",
        object_id="beta",
        document_ids=[document.document_id],
        evidence_refs=block.evidence_refs,
    )
    candidate = CandidateAssertionSet(
        id="candidate",
        document_generation_id=document.generation_id,
        assertions=[assertion],
        entities=[],
        mentions=[],
        model="test",
        usage={},
        assertion_grounding=[
            AssertionGrounding(
                assertion_id=assertion.id,
                block_id=block.block_id,
                start=0,
                end=len(block.text),
                quote=block.text,
                evidence_refs=block.evidence_refs,
            )
        ],
    )
    candidate_ref = service.artifacts.put(
        candidate.model_dump_json().encode(), tenant_id="t", kind="candidate"
    )
    document_ref = service.artifacts.put(
        document.model_dump_json().encode(), tenant_id="t", kind="parse"
    )
    service._save(
        "candidates",
        candidate.id,
        {
            "artifact": candidate_ref.model_dump(),
            "document_id": document.document_id,
            "parse_generation_id": document.generation_id,
        },
        actor,
    )
    service._save(
        "artifact", document.generation_id, {"artifact": document_ref.model_dump()}, actor
    )
    service.authorization.set_acl(document.document_id, tenant="t", readers=[actor.actor_id])

    class Verifier:
        async def assess(self, assertion, **kwargs):
            return VerificationAssessment(
                id="assessment",
                assertion_id=assertion.id,
                document_generation_id=document.generation_id
                if generation == "original"
                else generation,
                candidate_digest=digest(assertion),
                status="supported",
                checks={key: "supported" for key in CHECKS},
                evidence=kwargs["evidence"],
                model="test",
                calls=calls,
            )

    service._provider_for = lambda *args, **kwargs: SimpleNamespace(
        capabilities={"model": "test"}, check=lambda: None
    )
    service.adapters = replace(service.adapters, verifier=Verifier())
    return service, actor


@pytest.mark.asyncio
@pytest.mark.parametrize("generation,calls", [("other-generation", 1), ("original", 2)])
async def test_injected_verifier_cannot_change_generation_or_exceed_call_budget(
    tmp_path, generation, calls
):
    service, actor = assessment_runtime(tmp_path, generation=generation, calls=calls)
    with pytest.raises(ValidationFailure):
        await service.knowledge.assess({"candidate_id": "candidate", "max_calls": 1}, actor)
    assert service.ledger.get("knowledge_assessment", "assessment", tenant="t") is None


@pytest.mark.asyncio
async def test_admitted_verifier_assessment_retains_generation_and_remains_reusable(tmp_path):
    service, actor = assessment_runtime(tmp_path)
    first = await service.knowledge.assess({"candidate_id": "candidate", "max_calls": 1}, actor)
    assert first["complete"] and first["items"][0].status == "supported"
    assert service.ledger.get("knowledge_assessment", "assessment", tenant="t") is not None
    replay = await service.knowledge.assess({"candidate_id": "candidate", "max_calls": 1}, actor)
    assert replay == first


def test_knowledge_graph_write_passes_active_claim_to_graph_writer(tmp_path):
    service, graphs, actor = runtime(tmp_path)
    service.ledger.enqueue("job", "t", "documents", {})
    claim = service.ledger.claim("worker", lease_seconds=60)[0]
    service._execution.claim = claim
    # This adapter intentionally lacks a sink execution guard. Claimed writes
    # must fail closed before producing a graph effect or accepted intent.
    with pytest.raises(ConflictError, match="execution guard"):
        service.knowledge._put({"id": "record"}, "memory", actor)
    assert all(not graph.values for graph in graphs.values())


def test_dependency_admission_checks_execution_even_without_documents(tmp_path):
    service, _, actor = runtime(tmp_path)

    def revoked():
        raise ConflictError("Execution was revoked")

    service._execution.operation_check = revoked
    with pytest.raises(ConflictError, match="revoked"):
        service.knowledge._dependencies([], actor)


def test_source_revocation_during_semantic_record_read_denies_disclosure(tmp_path):
    service, graphs, actor = runtime(tmp_path)
    service.authorization.set_acl("source", tenant="t", readers=["alice"])
    ref = service.knowledge._put({"id": "record", "document_ids": ["source"]}, "wiki", actor)
    graph = graphs[ref["graph"]]
    original = graph.records_by_ids

    def revoked(ids):
        result = original(ids)
        service.authorization.set_acl("source", tenant="t", readers=[])
        return result

    graph.records_by_ids = revoked
    with pytest.raises(SecurityPolicyError):
        service.knowledge._read(ref, actor)


def test_delete_during_memory_graph_read_invalidates_the_result(tmp_path):
    service, graphs, actor = runtime(tmp_path)
    saved = service.save_memory(request(), actor)
    graph = next(iter(graphs.values()))
    original = graph.records_by_ids
    fired = False

    def deleted(ids):
        nonlocal fired
        result = original(ids)
        if not fired:
            fired = True
            service.delete_memory(saved.id, actor)
        return result

    graph.records_by_ids = deleted
    with pytest.raises(ConflictError, match="Authorization changed"):
        service.search_memory({}, actor)


def test_memory_selector_cannot_invent_an_authorized_record_version(tmp_path):
    service, _, actor = runtime(tmp_path)
    service.save_memory(request(), actor)
    service.adapters = replace(service.adapters, memory=lambda **_: {"record_ids": ["invented"]})
    with pytest.raises(ValidationFailure, match="unauthorized version"):
        service.search_memory({}, actor)


def test_wiki_compiler_cannot_change_approved_assertion_closure(tmp_path):
    service, _, actor = runtime(tmp_path)
    service.authorization.set_acl("source", tenant="t", readers=["alice"])
    from knowledge_docs.semantic import AssertionRecord

    fact = AssertionRecord(
        id="a",
        subject_id="entity",
        predicate_uri="urn:claim",
        literal="original",
        document_ids=["source"],
        evidence_refs=["ev"],
        state="human_verified",
    )
    graph = SimpleNamespace(
        assertions_page=lambda **_: {"items": [fact.model_dump()], "complete": True}
    )
    service.knowledge._pin_release = lambda *_, **__: ({}, graph)
    service.knowledge._spans = lambda *_, **__: {"a": []}
    service.adapters = replace(
        service.adapters,
        wiki_compiler=lambda **_: {"assertion_ids": ["invented"], "revision": "host-v1"},
    )
    with pytest.raises(ValidationFailure, match="approved assertion closure"):
        service.compile_wiki({"page_type": "source", "subject_id": "source"}, actor)
