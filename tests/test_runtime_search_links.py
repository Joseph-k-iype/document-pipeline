"""Public search expands only passage links and rechecks all supporting sources."""

from copy import deepcopy

import pytest
from postgres_test_support import postgres_test_url

from knowledge_docs.errors import ConflictError, SecurityPolicyError, ValidationFailure
from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
from knowledge_docs.runtime.extensions import RuntimeAdapters
from knowledge_docs.runtime.security import Principal


class Search:
    def __init__(self):
        self.calls = []
        self.hits = [
            {
                "chunk_id": "left-quote",
                "document_id": "main",
                "tenant_id": "tenant",
                "text": "Exact passage for the first fact.",
                "graph_name": "frozen-graph",
                "graph_revision": 7,
                "release_id": "published-release",
                "corpus_id": "default",
                "assertion_ids": ["linked-a"],
                "entity_ids": ["entity-a", "entity-x"],
            }
        ]

    def search(self, query, **options):
        self.calls.append({"query": query, **options})
        return {"hits": deepcopy(self.hits), "total": len(self.hits), "ranking": "bm25"}


class Graph:
    def __init__(self):
        self.revision = 7
        self.lookups = []
        self.facts = {
            "linked-a": self.fact("linked-a", "entity-a", "entity-x", ["main"]),
            # Same document/page as the returned passage, but another quote.
            "other-quote-b": self.fact("other-quote-b", "entity-b", None, ["main"]),
            "supported-c": self.fact("supported-c", "entity-c", "entity-d", ["main", "support"]),
        }

    @staticmethod
    def fact(id, subject, object, documents):
        return {
            "id": id,
            "subject_id": subject,
            "object_id": object,
            "literal": None if object else "literal value",
            "predicate_uri": "urn:relation",
            "state": "human_verified",
            "document_ids": documents,
            "evidence_refs": ["shared-page-region"],
        }

    def head(self):
        return {"revision": self.revision, "state": "sealed"}

    def assertions_by_ids(self, ids):
        self.lookups.append(list(ids))
        return [deepcopy(self.facts[id]) for id in ids if id in self.facts]

    def assertions(self, **options):
        raise AssertionError("Search must never expand graph context by document co-occurrence")

    def assertions_page(self, **options):
        raise AssertionError("Search must never scan unrelated graph assertions")


def setup_runtime(tmp_path, *, exact=True):
    search, graph = Search(), Graph()
    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime")),
        adapters=RuntimeAdapters(
            search_factory=lambda index, dimensions: search,
            graph_factory=lambda name: graph,
        ),
    )
    operator = Principal(tenant_id="tenant", actor_id="operator", roles=["operator"])
    viewer = Principal(tenant_id="tenant", actor_id="reader", roles=["viewer"])
    for document in ["main", "support"]:
        runtime.authorization.set_acl(document, tenant="tenant", readers=["reader"])
    release = {
        "id": "published-release",
        "state": "published",
        "graph": "frozen-graph",
        "graph_revision": 7,
        "index": "frozen-index",
        "corpus_id": "default",
        "embedding_model": None,
        "embedding_dimensions": None,
        "authorization_epoch": runtime.authorization.epoch("tenant"),
    }
    if exact:
        release["graph_link_profile"] = "exact-original-block-overlap-v1"
    runtime._save("release", release["id"], release, operator)
    runtime._save("publication", release["id"], {"release_id": release["id"]}, operator)
    runtime._save("active_release", "default", {"release_id": release["id"]}, operator)
    return runtime, viewer, search, graph


async def search_runtime(runtime, viewer):
    return await runtime.search({"query": "first fact", "mode": "lexical"}, viewer)


@pytest.mark.asyncio
async def test_returned_chunk_links_are_the_only_graph_context_even_with_shared_source_evidence(
    tmp_path,
):
    runtime, viewer, search, graph = setup_runtime(tmp_path)
    result = await search_runtime(runtime, viewer)
    assert [fact["id"] for fact in result["graph_assertions"]] == ["linked-a"]
    assert graph.lookups == [["linked-a"]]
    assert result["hits"][0]["assertion_ids"] == ["linked-a"]
    assert result["hits"][0]["entity_ids"] == ["entity-a", "entity-x"]
    assert result["graph_complete"] is True
    assert search.calls[0]["filters"]["bool"]["filter"][0] == {"term": {"tenant_id": "tenant"}}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field,corrupt",
    [
        ("graph_name", "mutable-draft"),
        ("graph_name", None),
        ("graph_revision", 8),
        ("release_id", "different-release"),
        ("corpus_id", "different-product"),
    ],
)
async def test_hit_graph_and_product_identities_must_match_the_pinned_release(
    tmp_path, field, corrupt
):
    runtime, viewer, search, graph = setup_runtime(tmp_path)
    search.hits[0][field] = corrupt
    with pytest.raises(ValidationFailure, match="pinned release"):
        await search_runtime(runtime, viewer)
    assert graph.lookups == []


@pytest.mark.asyncio
async def test_graph_revision_requires_native_integer_identity_at_the_search_boundary(tmp_path):
    runtime, viewer, search, _ = setup_runtime(tmp_path)
    search.hits[0]["graph_revision"] = 7.0
    with pytest.raises(ValidationFailure):
        await search_runtime(runtime, viewer)


@pytest.mark.asyncio
@pytest.mark.parametrize("deleted", [False, True])
async def test_live_denial_of_any_supporting_source_removes_derived_assertion_and_endpoints(
    tmp_path, deleted
):
    runtime, viewer, search, _ = setup_runtime(tmp_path)
    search.hits[0]["assertion_ids"].append("supported-c")
    search.hits[0]["entity_ids"].extend(["entity-c", "entity-d"])
    initial = await search_runtime(runtime, viewer)
    assert [fact["id"] for fact in initial["graph_assertions"]] == ["linked-a", "supported-c"]
    runtime.authorization.set_acl("support", tenant="tenant", readers=[], deleted=deleted)
    result = await search_runtime(runtime, viewer)
    assert [fact["id"] for fact in result["graph_assertions"]] == ["linked-a"]
    assert result["hits"][0]["assertion_ids"] == ["linked-a"]
    assert result["hits"][0]["entity_ids"] == ["entity-a", "entity-x"]


@pytest.mark.asyncio
async def test_live_denial_of_returned_source_fails_search_even_if_adapter_returns_a_stale_hit(
    tmp_path,
):
    runtime, viewer, _, _ = setup_runtime(tmp_path)
    runtime.authorization.set_acl("main", tenant="tenant", readers=[])
    with pytest.raises(SecurityPolicyError, match="access denied"):
        await search_runtime(runtime, viewer)


@pytest.mark.asyncio
async def test_legacy_unmapped_hit_warns_without_document_level_graph_expansion(tmp_path):
    runtime, viewer, search, graph = setup_runtime(tmp_path, exact=False)
    for key in [
        "graph_name",
        "graph_revision",
        "release_id",
        "corpus_id",
        "assertion_ids",
        "entity_ids",
    ]:
        search.hits[0].pop(key)
    result = await search_runtime(runtime, viewer)
    assert result["graph_assertions"] == []
    assert graph.lookups == []
    assert result["warnings"] == [
        "This legacy release has no exact chunk-to-graph mappings; rebuild it to link facts."
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "corruption", ["missing", "unapproved", "foreign-source", "endpoint", "duplicate"]
)
async def test_invalid_pinned_graph_reference_fails_closed(tmp_path, corruption):
    runtime, viewer, search, graph = setup_runtime(tmp_path)
    if corruption == "missing":
        del graph.facts["linked-a"]
    elif corruption == "unapproved":
        graph.facts["linked-a"]["state"] = "candidate"
    elif corruption == "foreign-source":
        graph.facts["linked-a"]["document_ids"] = ["support"]
    elif corruption == "endpoint":
        search.hits[0]["entity_ids"] = ["entity-a"]
    else:
        search.hits[0]["assertion_ids"] *= 2
    with pytest.raises(ValidationFailure):
        await search_runtime(runtime, viewer)


@pytest.mark.asyncio
async def test_search_rejects_changed_graph_head_before_following_any_chunk_links(tmp_path):
    runtime, viewer, _, graph = setup_runtime(tmp_path)
    graph.revision = 8
    with pytest.raises(ConflictError, match="pinned revision"):
        await search_runtime(runtime, viewer)
    assert graph.lookups == []


@pytest.mark.asyncio
async def test_exact_chunk_with_no_grounded_relationships_returns_empty_graph_context(tmp_path):
    runtime, viewer, search, graph = setup_runtime(tmp_path)
    search.hits[0]["assertion_ids"] = []
    search.hits[0]["entity_ids"] = []
    result = await search_runtime(runtime, viewer)
    assert result["graph_assertions"] == []
    assert result["hits"][0]["assertion_ids"] == []
    assert result["hits"][0]["entity_ids"] == []
    assert result["warnings"] == []
    assert graph.lookups == []
