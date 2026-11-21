"""Offline reuse mechanics; the fixture provider does not measure model quality."""

import json
from types import SimpleNamespace

from chunk_embed.contracts import ContentBlock
from chunk_embed.documents import ChunkDocument
from entity_extract import ExtractionClient
from entity_extract.checkpoints import MemoryCheckpointStore


class FixtureProvider:
    capabilities = {"provider": "offline-fixture", "model": "literal-fixture-v1", "remote": False}

    async def complete_json(self, system, user, schema, *, context):
        block = json.loads(user)["blocks"][0]
        name = "Beta" if "Beta" in block["text"] else "Acme"

        def span(start, end):
            return dict(
                block_id=block["block_id"], start=start, end=end, quote=block["text"][start:end]
            )

        return SimpleNamespace(
            model="literal-fixture-v1",
            usage={},
            content={
                "entities": [
                    dict(
                        local_id="person",
                        label="Alice",
                        class_uri="urn:knowledge-docs:open:class:person",
                        evidence=[span(0, 5)],
                    ),
                    dict(
                        local_id="company",
                        label=name,
                        class_uri="urn:knowledge-docs:open:class:company",
                        evidence=[span(15, 19)],
                    ),
                ],
                "assertions": [
                    dict(
                        subject="person",
                        predicate_uri="urn:knowledge-docs:open:property:works-at",
                        object="company",
                        evidence=[span(0, 19)],
                    )
                ],
            },
        )


def document(generation, second):
    blocks = [
        ContentBlock(
            block_id=f"{generation}-{index}",
            text=text,
            raw_text=text,
            reading_order=index,
            section_path=["source", str(index)],
            evidence_refs=[f"{generation}-e{index}"],
        )
        for index, name in enumerate(("Acme", second))
        for text in [f"Alice works at {name}." + "." * 108]
    ]
    source = ChunkDocument.from_text("".join(block.text for block in blocks))
    return source.model_copy(
        update={
            "document_id": "example-document",
            "generation_id": generation,
            "source": source.source.model_copy(update={"document_id": "example-document"}),
            "blocks": blocks,
        }
    )


def main():
    client = ExtractionClient(
        {"strategy": "llm_joint", "window_chars": 128},
        provider=FixtureProvider(),
        checkpoint_store=MemoryCheckpointStore(),
    )
    previous = client.extract(document("v1", "Acme"))
    target = document("v2", "Beta")
    plan = client.plan_incremental(previous, target)
    outcome = client.extract_incremental(previous, target, plan=plan)
    print(
        json.dumps(
            {
                "plan_id": plan.id,
                "windows": [v.action for v in plan.windows],
                "changes": [v.action for v in outcome.changes],
                "state": outcome.result.state,
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
