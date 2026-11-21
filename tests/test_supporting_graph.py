from postgres_test_support import postgres_test_url

from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
from knowledge_docs.runtime.extensions import RuntimeAdapters
from knowledge_docs.runtime.security import Principal


def test_authorized_relevant_assertion_after_global_prefix(tmp_path):
    class Graph:
        def assertions(self, *, limit=1000, **kwargs):
            return [
                dict(
                    id=f"a{i:04}",
                    subject_id="e",
                    literal="v",
                    predicate_uri="urn:value",
                    document_ids=["hidden"],
                    evidence_refs=["ev"],
                    state="policy_approved",
                )
                for i in range(150)
            ][:limit] + (
                [
                    dict(
                        id="z",
                        subject_id="e",
                        literal="v",
                        predicate_uri="urn:value",
                        document_ids=["allowed"],
                        evidence_refs=["ev"],
                        state="policy_approved",
                    )
                ]
                if limit > 150
                else []
            )

        def entities_by_ids(self, ids):
            return [dict(id="e", label="Visible", kind="C")]

        def head(self):
            return {"revision": 1, "state": "sealed"}

    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime")),
        adapters=RuntimeAdapters(graph_factory=lambda name: Graph()),
    )
    actor = Principal(tenant_id="t", actor_id="operator", roles=["operator"])
    runtime.authorization.set_acl("allowed", tenant="t", readers=["operator"])
    runtime.authorization.set_acl("hidden", tenant="t", readers=[])
    result = runtime.graph_view(actor, graph=Graph(), limit=1)
    assert [a["id"] for a in result["assertions"]] == ["z"]
    assert result["complete"] is True


def test_http_graph_is_scoped_to_uploaded_document_and_preserves_literal_assertions(tmp_path):
    from fastapi.testclient import TestClient

    from knowledge_docs.workbench.app import create_app

    class Graph:
        values = []

        def initialize(self):
            return self.head()

        def head(self):
            return {"revision": 3, "state": "draft"}

        def assertions(self, *, states, limit, **kwargs):
            return [item for item in self.values if item["state"] in states][:limit]

        def entities_by_ids(self, ids):
            return [{"id": id, "label": id, "kind": "urn:Company"} for id in ids]

    graph = Graph()
    settings = RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime"))
    runtime = DocumentRuntime(settings, adapters=RuntimeAdapters(graph_factory=lambda name: graph))
    actor = Principal(tenant_id="t", actor_id="operator", roles=["operator"])

    class Identity:
        async def authenticate(self, request):
            return actor

    api = TestClient(
        create_app(settings, identity_provider=Identity(), service=runtime),
        base_url="http://localhost",
        client=("127.0.0.1", 12345),
    )
    jobs = runtime.submit_files(
        [
            ("alpha.txt", "text/plain", b"Acme supplies sensors."),
            ("beta.txt", "text/plain", b"Beta supplies valves."),
        ],
        actor,
    )
    for _ in range(20):
        runtime.run_pending()
        if all(
            runtime._get("job", job["id"], actor)["payload"]["state"] == "complete" for job in jobs
        ):
            break
    documents = {
        runtime._get("document", job["document_id"], actor)["payload"]["name"]: job["document_id"]
        for job in jobs
    }

    def assertion(id, document, state, value):
        return dict(
            id=id,
            subject_id=id + "-company",
            predicate_uri="urn:supplies",
            literal=value,
            object_id=None,
            document_ids=[document],
            evidence_refs=[id + "-evidence"],
            state=state,
        )

    graph.values = [
        assertion("alpha", documents["alpha.txt"], "human_verified", "sensors"),
        assertion("beta", documents["beta.txt"], "candidate", "valves"),
    ]
    alpha = api.get("/api/graph", params={"document_id": documents["alpha.txt"], "review": True})
    assert alpha.status_code == 200, alpha.text
    alpha = alpha.json()
    assert [item["id"] for item in alpha["assertions"]] == ["alpha"]
    assert len(alpha["edges"]) == 1
    assert any(node["kind"] == "literal" and node["label"] == "sensors" for node in alpha["nodes"])
    assert alpha["document_context"]["id"] == documents["alpha.txt"]
    beta = api.get("/api/graph", params={"document_id": documents["beta.txt"]}).json()
    assert beta["assertions"] == []
    reviewed = api.get(
        "/api/graph", params={"document_id": documents["beta.txt"], "review": True}
    ).json()
    assert [item["id"] for item in reviewed["assertions"]] == ["beta"]
    runtime.authorization.set_acl(documents["beta.txt"], tenant="t", readers=[])
    denied = api.get("/api/graph", params={"document_id": documents["beta.txt"], "review": True})
    assert denied.status_code == 403


def test_graph_changeset_records_authenticated_actor_without_manual_or_spoofed_identity(tmp_path):
    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime"))
    )
    actor = Principal(tenant_id="t", actor_id="trusted-curator", roles=["curator"])
    request = {
        "title": "Verify",
        "target_type": "graph",
        "base_version": "1",
        "rationale": "Evidence reviewed",
        "operations": [
            {
                "type": "assertion_decision",
                "id": "a",
                "state": "human_verified",
                "rationale": "Supported",
            }
        ],
    }
    for supplied in [{}, {"actor_id": "spoofed"}]:
        change = runtime.create_changeset(
            {**request, "operations": [{**request["operations"][0], **supplied}]}, actor
        )
        assert change["operations"][0]["actor_id"] == "trusted-curator"
        runtime.preview_changeset(change["id"], actor)
        assert runtime.validate_changeset(change["id"], actor)["validation"]["conforms"] is True


def test_entity_only_extraction_is_reviewer_visible_without_inventing_relationships(tmp_path):
    from knowledge_docs.intelligence.extraction import CandidateAssertionSet
    from knowledge_docs.semantic import EntityRecord

    class Graph:
        def initialize(self):
            return self.head()

        def head(self):
            return {"revision": 1, "state": "draft"}

        def assertions(self, **kwargs):
            return []

        def entities_by_ids(self, ids):
            return []

    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime")),
        adapters=RuntimeAdapters(graph_factory=lambda name: Graph()),
    )
    actor = Principal(tenant_id="t", actor_id="operator", roles=["operator"])
    runtime.authorization.set_acl("entity-only", tenant="t", readers=["operator"])
    candidate = CandidateAssertionSet(
        id="candidate-1",
        document_generation_id="generation-1",
        ontology_version_id="v1",
        entities=[EntityRecord(id="acme", label="Acme", kind="urn:Company")],
        mentions=[],
        assertions=[],
        model="accepted-fixture",
        usage={},
    )
    artifact = runtime.artifacts.put(
        candidate.model_dump_json().encode(), tenant_id="t", kind="candidates"
    )
    runtime._save(
        "candidates",
        candidate.id,
        {"document_id": "entity-only", "artifact": artifact.model_dump()},
        actor,
    )
    runtime._save(
        "document",
        "entity-only",
        {
            "name": "Entity only.txt",
            "ontology_version_id": "v1",
            "extraction_state": "candidate",
            "candidate_id": candidate.id,
        },
        actor,
    )
    approved = runtime.graph_view(actor, document_id="entity-only")
    assert approved["nodes"] == []
    reviewed = runtime.graph_view(actor, document_id="entity-only", review=True)
    assert reviewed["nodes"] == [
        {
            "id": "acme",
            "label": "Acme",
            "kind": "urn:Company",
            "state": "candidate_mention",
            "node_type": "mention",
        }
    ]
    assert reviewed["edges"] == reviewed["assertions"] == []
    # A pinned graph never receives entities from the current draft extraction.
    pinned = runtime.graph_view(actor, graph=Graph(), document_id="entity-only", review=True)
    assert pinned["nodes"] == []


def test_viewers_cannot_request_candidates_and_use_the_published_graph(tmp_path):
    import pytest

    from knowledge_docs.errors import SecurityPolicyError

    class Graph:
        def __init__(self, name):
            self.name = name

        def head(self):
            return {"revision": 5, "state": "sealed"}

        def assertions(self, *, states, **kwargs):
            assert states == ["policy_approved", "human_verified"]
            return []

        def entities_by_ids(self, ids):
            return []

    used = []

    def graph_factory(name):
        used.append(name)
        return Graph(name)

    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime")),
        adapters=RuntimeAdapters(graph_factory=graph_factory),
    )
    operator = Principal(tenant_id="t", actor_id="operator", roles=["operator"])
    viewer = Principal(tenant_id="t", actor_id="reader", roles=["viewer"])
    runtime._save(
        "release",
        "published",
        {"id": "published", "graph": "sealed-graph", "corpus_id": "default"},
        operator,
    )
    runtime._save("active_release", "default", {"release_id": "published"}, operator)
    with pytest.raises(SecurityPolicyError):
        runtime.graph_view(viewer, review=True)
    assert used == []
    visible = runtime.graph_view(viewer)
    assert used == ["sealed-graph"]
    assert visible["graph_scope"] == "published"
    assert visible["release_id"] == "published"
    assert runtime.status(viewer)["capabilities"]["graph_review"] is False
    runtime.authorization.set_acl("draft-document", tenant="t", readers=["reader"])
    runtime._save(
        "document",
        "draft-document",
        {
            "name": "New source.txt",
            "ontology_version_id": None,
            "extraction_state": "not_requested",
        },
        operator,
    )
    selected = runtime.graph_view(viewer, document_id="draft-document")
    assert selected["empty_reason"] == "no_assertions_in_release"
