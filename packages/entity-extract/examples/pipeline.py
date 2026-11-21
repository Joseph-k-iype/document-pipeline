"""Offline lineage example with explicit deterministic fixture providers.

No real model quality or remote-provider/storage result is claimed by this fixture.
Replace providers and MemoryGraph for deployment; source mappings remain identical.
"""

import json
from pathlib import Path

from chunk_embed import EmbeddingClient, GovernancePolicy
from chunk_embed.provenance import ExecutionContext
from document_parser import DocumentPipeline
from entity_extract import ExtractionClient, ExtractionPipeline
from entity_extract.graphs.memory import MemoryGraph
from entity_extract.providers import Completion
from entity_extract.storage import MemoryMetadataStore


class FixtureEmbeddings:
    async def aembed(self, texts, **kwargs):
        return {
            "model": "fixture",
            "data": [{"index": n, "embedding": [1.0, 1.0]} for n in range(len(texts))],
        }


class FixtureCompletion:
    capabilities = {"provider": "offline-fixture", "model": "fixture", "remote": False}

    async def complete_json(self, system, user, schema, *, context):
        p = json.loads(user)
        if p["stage"] == "verify":
            content = {
                "assessments": [
                    {"assertion_id": a["id"], "verdict": "supported"} for a in p["assertions"]
                ]
            }
        elif p["stage"] == "critique":
            content = {"actions": []}
        else:
            b = p["blocks"][0]

            def span(start, end):
                return {
                    "block_id": b["block_id"],
                    "start": start,
                    "end": end,
                    "quote": b["text"][start:end],
                }

            content = {
                "entities": [
                    {
                        "local_id": "a",
                        "label": "Alice",
                        "class_uri": "urn:knowledge-docs:open:class:person",
                        "evidence": [span(0, 5)],
                    },
                    {
                        "local_id": "b",
                        "label": "Acme",
                        "class_uri": "urn:knowledge-docs:open:class:organization",
                        "evidence": [span(15, 19)],
                    },
                ],
                "assertions": []
                if p["stage"] == "entities"
                else [
                    {
                        "subject": "a",
                        "predicate_uri": "urn:knowledge-docs:open:property:works-at",
                        "object": "b",
                        "evidence": [span(0, 19)],
                    }
                ],
            }
        return Completion(content, "fixture", {})


def run(output=None):
    store = MemoryMetadataStore(tenant_id="example")
    embeddings = EmbeddingClient(
        {
            "provider": "gateway",
            "base_url": "http://localhost/fixture",
            "model": "fixture",
            "dimensions": 2,
        },
        provider=FixtureEmbeddings(),
        policy=GovernancePolicy(remote_processing_consent=True),
    )
    client = ExtractionClient(
        provider=FixtureCompletion(), graph=MemoryGraph("example"), metadata_store=store
    )
    pipeline = ExtractionPipeline(
        extraction=client, document_pipeline=DocumentPipeline(embeddings=embeddings)
    )
    result = pipeline.process(
        b"Alice works at Acme.",
        media_type="text/plain",
        context=ExecutionContext(tenant_id="example"),
    )
    written = client.write(result.extraction)
    artifact = {
        "extraction": result.extraction.model_dump(mode="json"),
        "vectors": result.document_pipeline.embeddings.as_envelope(),
        "write_metadata": written.metadata.model_dump(mode="json"),
        "receipts": list(written.receipts),
        "batch_manifest": written.manifest.model_dump(mode="json"),
        "lineage": {"record_ids": [r.id for r in store.lineage(result.extraction.id)["records"]]},
    }
    if output:
        Path(output).write_text(json.dumps(artifact, indent=2) + "\n")
    return artifact


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--output")
    artifact = run(parser.parse_args().output)
    print(
        json.dumps(
            {
                "assertions": len(artifact["extraction"]["assertions"]),
                "receipts": artifact["receipts"],
                "lineage_records": len(artifact["lineage"]["record_ids"]),
            }
        )
    )
