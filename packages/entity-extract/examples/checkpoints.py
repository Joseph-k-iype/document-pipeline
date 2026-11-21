"""Offline mechanics: a fresh client resumes completed deep windows with no calls."""

import json

from chunk_embed.provenance import ExecutionContext
from entity_extract import ExtractionClient
from entity_extract.checkpoints import MemoryCheckpointStore
from entity_extract.providers import Completion


class FixtureCompletion:
    capabilities = {"provider": "offline-fixture", "model": "fixture", "remote": False}

    def __init__(self):
        self.calls = 0

    async def complete_json(self, system, user, schema, *, context):
        self.calls += 1
        stage = json.loads(user)["stage"]
        content = (
            {"actions": []}
            if stage == "critique"
            else {"assessments": []}
            if stage == "verify"
            else {"entities": [], "assertions": []}
        )
        return Completion(content, "fixture", {})


def run():
    store = MemoryCheckpointStore(tenant_id="example")
    producers = [FixtureCompletion(), FixtureCompletion()]
    results = [
        ExtractionClient(provider=provider, checkpoint_store=store).extract(
            "Nothing asserted.", context=ExecutionContext(tenant_id="example")
        )
        for provider in producers
    ]
    assert results[0].id == results[1].id
    assert producers[0].calls == 4 and producers[1].calls == 0
    assert results[0].provenance.context.run_id != results[1].provenance.context.run_id
    # Memory acceptance proves no durable audit or real extraction quality.
    return {"initial_calls": producers[0].calls, "resume_calls": producers[1].calls}


if __name__ == "__main__":
    print(json.dumps(run()))
