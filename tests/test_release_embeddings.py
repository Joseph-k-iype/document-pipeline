import pytest
from test_release_fingerprint import Graph, setup_release

from knowledge_docs.intelligence.openrouter import Embeddings


def test_index_projection_consumes_frozen_embeddings_without_provider_calls(tmp_path):
    runtime, actor, release, search = setup_release(tmp_path)
    release.update(
        corpus_id="default",
        embedding_model="emb",
        embedding_dimensions=2,
        validation_receipt={"conforms": True, "shacl": "not_configured"},
    )
    release["documents"][0]["context"]["allowed_models"] = ["fake", "emb"]

    class Model:
        capabilities = {"model": "fake", "embedding_model": "emb", "dimensions": 2}
        calls = 0

        async def embed_documents(self, texts, *, context):
            assert runtime._execution.release_phase == "release_embed"
            self.calls += 1
            return Embeddings(vectors=[[1.0, 0.0] for _ in texts], model="emb", dimensions=2)

    provider = Model()
    runtime.provider = provider
    runtime._execution.release_phase = "release_embed"
    runtime._embed_release(release, Graph(), actor)
    assert provider.calls == 1
    runtime._execution.release_phase = "release_project"
    runtime._project_release(release, Graph(), actor)
    assert provider.calls == 1 and search.rows[0]["vector"] == [1.0, 0.0]
    assert runtime._get("release", "r", actor)["payload"]["state"] == "projected"


def test_project_refuses_missing_embedding_receipts_without_calling_provider(tmp_path):
    runtime, actor, release, _ = setup_release(tmp_path)
    release.update(
        corpus_id="default",
        embedding_model="emb",
        embedding_dimensions=2,
        validation_receipt={"conforms": True},
    )
    runtime._execution.release_phase = "release_project"
    from knowledge_docs.errors import ValidationFailure

    with pytest.raises(ValidationFailure, match="embedding"):
        runtime._project_release(release, Graph(), actor)


def test_sdk_release_receipt_reuse_checks_current_chunk_authorization(tmp_path):
    import json
    from dataclasses import replace

    import httpx
    from chunk_embed import EmbeddingClient, EmbeddingConfig, GovernancePolicy
    from chunk_embed.providers import HTTPProvider

    from knowledge_docs.contracts import ProcessingResult
    from knowledge_docs.errors import SecurityPolicyError
    from knowledge_docs.runtime.artifacts import ArtifactRef

    runtime, actor, release, _ = setup_release(tmp_path)
    revoked = set()
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(
            200,
            json={
                "model": "fixture",
                "data": [
                    {"index": i, "embedding": [1.0, 0.0]}
                    for i, _ in enumerate(json.loads(request.content)["input"])
                ],
            },
        )

    config = EmbeddingConfig(
        provider="gateway", base_url="https://fixture/v1", model="fixture", dimensions=2
    )
    client = EmbeddingClient(
        config,
        provider=HTTPProvider(config, transport=httpx.MockTransport(respond)),
        policy=GovernancePolicy(
            remote_processing_consent=True,
            authorizer=lambda **kwargs: all(
                item.chunk_id not in revoked for item in kwargs["inputs"]
            ),
        ),
    )
    runtime.adapters = replace(runtime.adapters, embeddings=client)
    release.update(
        corpus_id="default",
        embedding_model="fixture",
        embedding_dimensions=2,
        embedding_profile=runtime.embedding_provider.capabilities["embedding_profile"],
    )
    release["documents"][0]["context"]["allowed_models"] = ["fake", "fixture"]
    runtime._execution.release_phase = "release_embed"
    runtime._embed_release(release, Graph(), actor)
    assert len(calls) == 1

    assert runtime.ledger.list("release_embedding_batch", tenant=actor.tenant_id)
    result = ProcessingResult.model_validate_json(
        runtime.artifacts.get(ArtifactRef.model_validate(release["documents"][0]["result"]))
    )
    revoked.update(chunk.chunk_id for chunk in result.chunks.chunks)
    with pytest.raises(SecurityPolicyError):
        runtime._embed_release(release, Graph(), actor)
    assert len(calls) == 1


def test_release_cas_loser_audits_the_actual_winner_consumed_under_current_policy(
    tmp_path, monkeypatch
):
    import copy
    import json
    from dataclasses import replace

    import httpx
    from chunk_embed import EmbeddingClient, EmbeddingConfig
    from chunk_embed.providers import HTTPProvider

    from knowledge_docs.runtime.accepted_outputs import AcceptedOutputStore
    from knowledge_docs.runtime.artifacts import ArtifactRef

    runtime, actor, release, _ = setup_release(tmp_path)
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(
            200,
            json={
                "model": "fixture",
                "data": [
                    {"index": i, "embedding": [1.0, 0.0] if len(calls) == 1 else [0.0, 1.0]}
                    for i, _ in enumerate(json.loads(request.content)["input"])
                ],
            },
        )

    config = EmbeddingConfig(
        provider="gateway", base_url="https://fixture/v1", model="fixture", dimensions=2
    )
    client = EmbeddingClient(
        config, provider=HTTPProvider(config, transport=httpx.MockTransport(respond))
    )
    runtime.adapters = replace(runtime.adapters, embeddings=client)
    release.update(
        corpus_id="default",
        embedding_model="fixture",
        embedding_dimensions=2,
        embedding_profile=runtime.embedding_provider.capabilities["embedding_profile"],
    )
    release["documents"][0]["context"]["allowed_models"] = ["fake", "fixture"]
    runtime._execution.release_phase = "release_embed"
    current_policy = ["host-A"]
    original_context = runtime.context

    def context(*args, **kwargs):
        return original_context(*args, **kwargs).model_copy(
            update={"source_policy_ref": current_policy[0]}
        )

    monkeypatch.setattr(runtime, "context", context)
    original_accept = AcceptedOutputStore.accept
    raced = False

    def accept(store, *args, **kwargs):
        nonlocal raced
        if store.kind == "release_embedding_batch" and not raced:
            # Both outer lookups missed. A second authorized caller has a
            # different inner policy identity and wins the outer CAS first.
            raced = True
            current_policy[0] = "host-B"
            try:
                runtime._embed_release(copy.deepcopy(release), Graph(), actor)
            finally:
                current_policy[0] = "host-A"
        return original_accept(store, *args, **kwargs)

    monkeypatch.setattr(AcceptedOutputStore, "accept", accept)
    runtime._embed_release(release, Graph(), actor)
    assert len(calls) == 2
    winner = runtime.ledger.list("release_embedding_batch", tenant=actor.tenant_id)[0]["payload"]
    batch = release["embedding_batches"][0]["batches"][0]
    vectors = Embeddings.model_validate_json(
        runtime.artifacts.get(ArtifactRef.model_validate(batch["artifact"]))
    )
    assert all(vector == [0.0, 1.0] for vector in vectors.vectors)
    manifests = runtime.ledger.list("provenance_manifest", tenant=actor.tenant_id)
    assert any(
        row["payload"]["context"]["policy_ref"] == "host-A"
        and any(
            e["event_type"] == "cache.reused" and e["subject_id"] == winner["acceptance_id"]
            for e in row["payload"]["events"]
        )
        for row in manifests
    )
