"""Offline host-integration fixture. Vectors are synthetic, not a quality benchmark.

Run with the standalone package installed, or PYTHONPATH=packages/chunk-embed/src.
No credentials, environment loading, discovery or network calls are needed.
"""

import asyncio
import hashlib
import json

from chunk_embed import EmbeddingClient, EmbeddingInput, ExecutionContext, GovernancePolicy
from chunk_embed.audit import MemoryAuditSink


class FixtureProvider:
    async def aembed(self, texts, *, purpose, **kwargs):
        return {
            "model": "fixture",
            "data": [{"index": index, "embedding": [1.0, 0.5]} for index, _ in enumerate(texts)],
        }


async def main():
    phases = []

    def current_authorizer(**checkpoint):
        phases.append(checkpoint["phase"])
        return checkpoint["context"].tenant_id == "host-selected-tenant"

    sink = MemoryAuditSink()  # Inspection only; it does not advertise durability.
    client = EmbeddingClient(
        {"provider": "gateway", "base_url": "http://fixture.invalid/v1", "model": "fixture"},
        provider=FixtureProvider(),
    )
    host_policy = GovernancePolicy(
        remote_processing_consent=True,
        allowed_models=("fixture",),
        authorizer=current_authorizer,
        policy_revision="host-fixture-v1",
    )
    inputs = [
        EmbeddingInput("Original source.", input_id="input-1", source_version_id="fixture-v1")
    ]

    def operation():
        return client.operation(
            inputs,
            context=ExecutionContext(tenant_id="host-selected-tenant"),
            host_policy=host_policy,
            sink=sink,
        )

    produced = await operation().aexecute()
    artifact = json.dumps(produced.as_envelope()).encode()
    checksum = hashlib.sha256(artifact).hexdigest()
    # The real host binds this artifact to its exact input/producer identity and
    # accepts it transactionally. This fixture keeps the verified bytes in memory.
    consumer = operation()
    consumer.authorize()
    assert hashlib.sha256(artifact).hexdigest() == checksum
    stored = json.loads(artifact)
    assert len(stored["vectors"]) == len(inputs)
    assert stored["profile"]["model"] == client.config.model
    consumed = consumer.record_reuse(
        "fixture-accepted:" + checksum, producer_provenance=produced.provenance
    )
    print(
        json.dumps(
            {
                "mode": "offline-fixture",
                "producer_run_id": produced.provenance.context.run_id,
                "consumer_run_id": consumed.context.run_id,
                "dimensions": produced.dimensions,
                "durability": consumed.durability,
                "host_checks": phases,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
