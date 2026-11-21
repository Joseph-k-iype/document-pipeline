import pytest
from postgres_test_support import postgres_test_url
from test_disclosure import Executor, runtime_fixture

from knowledge_docs.contracts import ChunkOptions, ProcessingContext
from knowledge_docs.errors import SecurityPolicyError
from knowledge_docs.intelligence.openrouter import Embeddings
from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
from knowledge_docs.runtime.extensions import RuntimeAdapters
from knowledge_docs.runtime.security import Principal


class Policy:
    permitted = True

    def require_authoring(self, principal, corpus):
        pass

    def processing_context(self, principal, *, document_ids, corpus_id, allow_external_requested):
        return ProcessingContext(
            tenant_id=principal.tenant_id,
            actor_id=principal.actor_id,
            workspace_id="w",
            corpus_id=corpus_id,
            source_policy_ref="v1" if self.permitted else "v2",
            allow_external_processing=allow_external_requested and self.permitted,
            allowed_models=["fake", "emb"] if self.permitted else [],
        )


@pytest.mark.parametrize("artifact_kind", ["extraction-windows", "candidates"])
def test_artifact_ack_revocation_blocks_window_acceptance_and_activation(tmp_path, artifact_kind):
    policy = Policy()
    runtime, model, actor, job = runtime_fixture(tmp_path, policy=policy)
    put = runtime.artifacts.put

    def revoke(*args, **kwargs):
        ref = put(*args, **kwargs)
        if kwargs.get("kind") == artifact_kind:
            policy.permitted = False
        return ref

    runtime.artifacts.put = revoke
    runtime.run_pending()
    assert runtime._get("job", job["id"], actor)["payload"]["state"] == "failed"
    if artifact_kind == "extraction-windows":
        assert runtime.ledger.list("extraction_window", tenant="t") == []
    assert runtime.ledger.list("extraction", tenant="t") == []
    assert runtime.ledger.list("candidates", tenant="t") == []


@pytest.mark.asyncio
async def test_semantic_preview_cache_and_activation_require_current_model_policy(tmp_path):
    class Model:
        capabilities = {"model": "fake", "embedding_model": "emb", "dimensions": 2}

        async def embed_documents(self, texts, *, context):
            return Embeddings(vectors=[[1.0, 0.0] for text in texts], model="emb", dimensions=2)

    policy = Policy()
    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime")),
        adapters=RuntimeAdapters(model=Model(), executor=Executor(), host_policy=policy),
    )
    actor = Principal(tenant_id="t", actor_id="op", roles=["operator"])
    job = runtime.submit_files(
        [("a.txt", "text/plain", b"First sentence. Second sentence.")], actor
    )[0]
    runtime.run_pending()
    preview = await runtime.preview_chunks(
        job["document_id"], ChunkOptions(strategy="semantic"), actor, allow_external_processing=True
    )
    policy.permitted = False
    with pytest.raises(SecurityPolicyError):
        await runtime.preview_chunks(
            job["document_id"],
            ChunkOptions(strategy="semantic"),
            actor,
            allow_external_processing=True,
        )
    with pytest.raises(SecurityPolicyError):
        runtime.activate_chunks(job["document_id"], preview["id"], actor)


@pytest.mark.parametrize("cache_kind", ["generic", "extraction"])
def test_accepted_cache_rechecks_policy_after_artifact_read(tmp_path, cache_kind):
    from knowledge_docs.runtime.accepted_outputs import AcceptedOutputStore
    from knowledge_docs.runtime.extraction_cache import AcceptedExtractionOutputs

    policy = Policy()
    runtime, model, actor, job = runtime_fixture(tmp_path, policy=policy)
    runtime.run_pending()

    def admission():
        if not policy.permitted:
            raise SecurityPolicyError("Current policy denied cached output")

    if cache_kind == "generic":
        cache = AcceptedOutputStore(runtime.ledger, runtime.artifacts, actor, admission=admission)
        artifact = runtime.artifacts.put(b"cached", tenant_id=actor.tenant_id, kind="fixture")
        cache.accept("key", artifact, input_digest="input", producer={"model": "fake"})
        key = "key"
    else:
        cache = AcceptedExtractionOutputs(
            runtime.ledger, runtime.artifacts, actor, admission=admission
        )
        key = runtime.ledger.list("extraction_window", tenant=actor.tenant_id)[0]["id"]
    get = runtime.artifacts.get

    def revoke(ref):
        value = get(ref)
        policy.permitted = False
        return value

    runtime.artifacts.get = revoke
    with pytest.raises(SecurityPolicyError):
        cache.get(key)
