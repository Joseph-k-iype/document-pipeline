"""Offline chunking example; remote discovery/embedding requires --remote.

Run from the repository root with PYTHONPATH=packages/chunk-embed/src, or install
the independent package first. No .env file is read or changed by this example.
"""

import argparse
import asyncio
import json

from chunk_embed import ChunkingClient, ExecutionContext

SOURCE = (
    "The archive retains invoices for seven years. "
    "Deletion requests require approval from the records owner. "
    "An active legal hold suspends deletion until the hold is released."
)


async def main(args):
    context = ExecutionContext(annotations={"example": "offline-first"})
    chunking = ChunkingClient({"strategy": "sentence", "target_chars": 140, "max_chars": 240})
    if args.remote:
        from chunk_embed import (
            ChunkEmbeddingPipeline,
            EmbeddingClient,
            EmbeddingConfig,
            GovernancePolicy,
        )

        if args.provider == "gateway" and (not args.base_url or not args.model):
            raise ValueError("--provider gateway requires --base-url and --model")
        policy = GovernancePolicy(
            remote_processing_consent=True,  # The explicit --remote flag authorizes this sample only.
            allowed_providers=(args.provider,),
        )
        config = EmbeddingConfig(
            provider=args.provider,
            base_url=args.base_url,
            model=args.model,
            api_key_env=args.api_key_env,
            dimensions=args.dimensions,
        )
        # Factory discovery is a consented HTTP request. It never sends a probe text.
        embeddings = await EmbeddingClient.afrom_config(config, policy=policy)
        result = await ChunkEmbeddingPipeline(chunking, embeddings).aprocess(
            SOURCE, context=context
        )
        chunked, embedded = result.chunking, result.embeddings
        summary = {
            "mode": "remote",
            "run_id": result.provenance.context.run_id,
            "chunk_count": len(chunked.chunk_set.chunks),
            "embedding_count": len(embedded.vectors),
            "requested_model": embedded.model,
            "reported_model": embedded.reported_model,
            "dimensions": embedded.dimensions,
            "revision_status": embedded.profile.revision_status,
            "durability": result.provenance.durability,
        }
    else:
        chunked = await chunking.achunk(SOURCE, context=context)
        summary = {
            "mode": "offline",
            "run_id": chunked.provenance.context.run_id,
            "chunk_count": len(chunked.chunk_set.chunks),
            "fingerprint": chunked.fingerprint,
            "durability": chunked.provenance.durability,
        }
    print(json.dumps(summary, indent=2, sort_keys=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--remote",
        action="store_true",
        help="send this sample to a real provider; may incur charges",
    )
    parser.add_argument("--provider", choices=("openrouter", "gateway"), default="openrouter")
    parser.add_argument(
        "--base-url", help="gateway API root, for example https://gateway.example/v1"
    )
    parser.add_argument(
        "--model", help="exact model ID; OpenRouter defaults to openai/text-embedding-3-small"
    )
    parser.add_argument(
        "--api-key-env", default="OPENROUTER_API_KEY", help="credential environment variable name"
    )
    parser.add_argument(
        "--dimensions", type=int, help="only set when the selected model supports this parameter"
    )
    asyncio.run(main(parser.parse_args()))
