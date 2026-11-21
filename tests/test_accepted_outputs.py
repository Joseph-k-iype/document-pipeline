from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import pytest
from postgres_test_support import postgres_test_url

from knowledge_docs.errors import ValidationFailure
from knowledge_docs.runtime.artifacts import LocalArtifactStore
from knowledge_docs.runtime.ledger import Ledger
from knowledge_docs.runtime.security import Principal


def test_competing_outputs_return_first_accepted_winner(tmp_path):
    from knowledge_docs.runtime.accepted_outputs import AcceptedOutputStore

    ledger = Ledger(postgres_test_url(f"{tmp_path}/ops.db"))
    artifacts = LocalArtifactStore(tmp_path / "artifacts")
    actor = Principal(tenant_id="t", actor_id="a")
    store = AcceptedOutputStore(ledger, artifacts, actor)
    barrier = Barrier(2)

    def accept(value):
        artifact = artifacts.put(value, tenant_id="t", kind="outputs")
        barrier.wait()
        return store.accept(
            "same-key", artifact, input_digest="same-input", producer={"model": "m"}
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = list(executor.map(accept, [b"one", b"two"]))
    assert first == second == store.get("same-key")
    assert artifacts.get(first.artifact) in [b"one", b"two"]
    with pytest.raises(ValidationFailure):
        store.accept("same-key", first.artifact, input_digest="changed", producer={"model": "m"})


@pytest.mark.parametrize(
    "vectors,model,dimensions",
    [
        ([[0.0, 0.0]], "m", 2),
        ([[float("nan"), 1.0]], "m", 2),
        ([[1.0]], "m", 1),
        ([[1.0, 0.0]], "other", 2),
        ([[1.0, 0.0], [1.0, 0.0]], "m", 2),
    ],
)
def test_injected_provider_vectors_are_validated(vectors, model, dimensions):
    from knowledge_docs.runtime.accepted_outputs import validate_embeddings

    with pytest.raises(ValidationFailure):
        validate_embeddings(
            SimpleNamespace(vectors=vectors, model=model, dimensions=dimensions),
            count=1,
            model="m",
            dimensions=2,
        )
