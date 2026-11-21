"""Transport-neutral MCP reads use the same principal and current runtime ACLs."""

import json
from types import SimpleNamespace

import pytest
from postgres_test_support import postgres_test_url

from knowledge_docs import DocumentClient
from knowledge_docs.errors import (
    ConflictError,
    InputValidationError,
    ResourceLimitError,
    SecurityPolicyError,
)
from knowledge_docs.knowledge import ContextBundle
from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
from knowledge_docs.runtime.security import Principal


def fixture(tmp_path):
    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime"))
    )
    owner = Principal(tenant_id="t", actor_id="owner", roles=["operator"])
    result = DocumentClient().process("😀Acme does not own Beta.".encode(), media_type="text/plain")
    doc = result.document
    ref = runtime.artifacts.put(result.model_dump_json().encode(), tenant_id="t", kind="result")
    runtime.ledger.put(
        "document",
        doc.document_id,
        dict(
            id=doc.document_id,
            name="private.txt",
            media_type="text/plain",
            status="complete",
            generation_id=doc.generation_id,
            result=ref.model_dump(),
            context={"secret": "never expose"},
            source={"internal": "never expose"},
        ),
        tenant="t",
        actor="owner",
    )
    runtime.authorization.set_acl(doc.document_id, tenant="t", readers=["owner"])
    return runtime, owner, doc


def adapter(runtime, principal, **kwargs):
    from knowledge_docs.runtime.mcp import ReadOnlyKnowledgeMCP

    return ReadOnlyKnowledgeMCP(runtime, principal, **kwargs)


@pytest.mark.asyncio
async def test_discovery_returns_only_current_authorized_public_document_fields(tmp_path):
    runtime, owner, doc = fixture(tmp_path)
    server = adapter(runtime, owner)
    descriptions = server.list_tools()
    assert {tool["name"] for tool in descriptions} == {
        "knowledge_discover",
        "knowledge_context",
        "knowledge_evidence",
    }
    assert all(tool["annotations"]["readOnlyHint"] for tool in descriptions)
    result = await server.call_tool("knowledge_discover", {"limit": 10})
    value = result["structuredContent"]
    assert value["documents"]["items"][0]["id"] == doc.document_id
    assert (
        "context" not in value["documents"]["items"][0]
        and "source" not in value["documents"]["items"][0]
    )
    assert json.loads(result["content"][0]["text"]) == value
    denied = await adapter(runtime, Principal(tenant_id="t", actor_id="other")).call_tool(
        "knowledge_discover", {}
    )
    assert denied["structuredContent"]["documents"]["items"] == []


@pytest.mark.asyncio
async def test_exact_unicode_evidence_is_bounded_and_rechecks_permissions(tmp_path):
    runtime, owner, doc = fixture(tmp_path)
    request = dict(
        document_id=doc.document_id,
        generation_id=doc.generation_id,
        block_id=doc.blocks[0].block_id,
        start=1,
        end=5,
    )
    result = await adapter(runtime, owner).call_tool("knowledge_evidence", request)
    value = result["structuredContent"]
    assert value["span"]["quote"] == "Acme"
    assert value["span"]["start"] == 1 and value["span"]["end"] == 5
    assert value["span"]["evidence_refs"] == doc.blocks[0].evidence_refs
    assert value["evidence"][0]["evidence_id"] == doc.blocks[0].evidence_refs[0]
    runtime.authorization.set_acl(doc.document_id, tenant="t", readers=[])
    with pytest.raises(SecurityPolicyError):
        await adapter(runtime, owner).call_tool("knowledge_evidence", request)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        dict(generation_id="stale"),
        dict(start=5, end=1),
        dict(end=999),
        dict(max_codepoints=2),
        dict(max_utf8_bytes=3),
        dict(tenant_id="spoof"),
    ],
)
async def test_invalid_or_stale_evidence_requests_cannot_disclose_partial_results(tmp_path, change):
    runtime, owner, doc = fixture(tmp_path)
    request = dict(
        document_id=doc.document_id,
        generation_id=doc.generation_id,
        block_id=doc.blocks[0].block_id,
        start=0,
        end=5,
        **{},
    )
    request.update(change)
    with pytest.raises((ConflictError, InputValidationError, ResourceLimitError)):
        await adapter(runtime, owner).call_tool("knowledge_evidence", request)


@pytest.mark.asyncio
async def test_context_delegates_typed_request_and_the_bound_principal(tmp_path):
    runtime, owner, _ = fixture(tmp_path)
    received = []

    async def assemble(request, principal):
        received.append((request, principal))
        return ContextBundle(
            id="context",
            release_id="release",
            graph_name="g",
            graph_revision=1,
            index="i",
            task="retrieval",
            items=[],
            retrieval_mode="lexical",
            used_codepoints=2,
            used_utf8_bytes=2,
            authorization_epoch=runtime.authorization.epoch("t"),
        )

    runtime.assemble_context = assemble
    result = await adapter(runtime, owner).call_tool(
        "knowledge_context", {"query": "Acme", "max_hops": 0}
    )
    assert result["structuredContent"]["id"] == "context"
    assert received[0][0].max_hops == 0 and received[0][1] == owner
    assert not received[0][0].include_memory
    with pytest.raises(InputValidationError):
        await adapter(runtime, owner).call_tool(
            "knowledge_context", {"query": "Acme", "max_hops": 3}
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name",
    ["save_memory", "knowledge_save_memory", "assess_assertions", "write_graph", "delete_memory"],
)
async def test_mutation_tools_are_rejected_before_any_runtime_operation(tmp_path, name):
    runtime, owner, _ = fixture(tmp_path)
    with pytest.raises(SecurityPolicyError):
        await adapter(runtime, owner).call_tool(name, {"content": "write"})


@pytest.mark.asyncio
async def test_epoch_change_during_runtime_read_prevents_result_disclosure(tmp_path):
    runtime, owner, doc = fixture(tmp_path)
    original = runtime.document

    def revoke(id, principal):
        result = original(id, principal)
        runtime.authorization.set_acl(id, tenant="t", readers=[])
        return result

    runtime.document = revoke
    with pytest.raises((SecurityPolicyError, ConflictError)):
        await adapter(runtime, owner).call_tool(
            "knowledge_evidence",
            dict(
                document_id=doc.document_id,
                generation_id=doc.generation_id,
                block_id=doc.blocks[0].block_id,
                start=0,
                end=1,
            ),
        )


@pytest.mark.asyncio
async def test_cross_tenant_and_byte_budget_checks_use_original_source(tmp_path):
    runtime, owner, doc = fixture(tmp_path)
    request = dict(
        document_id=doc.document_id,
        generation_id=doc.generation_id,
        block_id=doc.blocks[0].block_id,
        start=0,
        end=5,
    )
    with pytest.raises(SecurityPolicyError):
        await adapter(
            runtime, Principal(tenant_id="other", actor_id="owner", roles=["operator"])
        ).call_tool("knowledge_evidence", request)
    with pytest.raises(ResourceLimitError):
        await adapter(runtime, owner).call_tool(
            "knowledge_evidence", {**request, "max_utf8_bytes": 4}
        )


@pytest.mark.asyncio
async def test_response_budget_counts_text_and_structured_transport_payloads(tmp_path):
    from knowledge_docs.knowledge import ContextItem

    runtime, owner, _ = fixture(tmp_path)

    async def assemble(request, principal):
        return ContextBundle(
            id="context",
            release_id="r",
            graph_name="g",
            graph_revision=1,
            index="i",
            task="retrieval",
            items=[
                ContextItem(
                    id="definition",
                    kind="definition",
                    text="x" * 900,
                    version="v",
                    state="uploaded_definition",
                )
            ],
            retrieval_mode="lexical",
            used_codepoints=900,
            used_utf8_bytes=900,
            authorization_epoch=runtime.authorization.epoch("t"),
        )

    runtime.assemble_context = assemble
    with pytest.raises(ResourceLimitError):
        await adapter(runtime, owner, max_response_bytes=1500).call_tool(
            "knowledge_context", {"query": "test"}
        )


@pytest.mark.asyncio
async def test_host_identity_refresh_cannot_rebind_authenticated_tenant(tmp_path):
    runtime, owner, _ = fixture(tmp_path)
    runtime.host_policy = SimpleNamespace(
        resolve_principal=lambda principal: Principal(
            tenant_id="other", actor_id=principal.actor_id, roles=principal.roles
        )
    )
    with pytest.raises(SecurityPolicyError):
        await adapter(runtime, owner).call_tool("knowledge_discover", {})


def test_tool_catalog_does_not_load_the_optional_mcp_distribution(tmp_path):
    import sys

    runtime, owner, _ = fixture(tmp_path)
    before = {name for name in sys.modules if name == "mcp" or name.startswith("mcp.")}
    assert len(adapter(runtime, owner).list_tools()) == 3
    after = {name for name in sys.modules if name == "mcp" or name.startswith("mcp.")}
    assert after == before
