"""Run the seven-SDK product API with explicit local fixtures or live providers."""

import argparse
import json
import sys
from pathlib import Path

from chunk_embed import ChunkingClient, EmbeddingClient, GovernancePolicy
from document_parser import ParserClient
from entity_extract import ExtractionClient
from knowledge_orchestrator.products import (
    KnowledgeProductConfig,
    ProductClients,
    create_product,
    verify_product,
)
from knowledge_product_fixtures import FixtureCompletion, FixtureEmbeddings

CORPUS = Path(__file__).parent / "fixtures" / "knowledge_product"


def run_product(
    output, *, mode="local", config=None, source_dir=None, allow_remote=False, env_file=None
):
    if mode == "local":
        if source_dir is not None:
            raise ValueError("Local mode uses only the checked-in fixture corpus")
        if config is not None or env_file is not None:
            raise ValueError("Provider configuration is only supported in live mode")
        clients = ProductClients(
            parser=ParserClient(),
            chunking=ChunkingClient(),
            embeddings=EmbeddingClient(
                {
                    "provider": "gateway",
                    "base_url": "http://localhost/fixture",
                    "model": "fixture-embedding-v1",
                    "dimensions": 8,
                    "max_attempts": 1,
                },
                provider=FixtureEmbeddings(),
                policy=GovernancePolicy(remote_processing_consent=True),
            ),
            extraction=ExtractionClient(
                {"strategy": "structured", "max_attempts": 1}, provider=FixtureCompletion()
            ),
        )
        return create_product(CORPUS, output, clients=clients)
    if not allow_remote or (config is None and env_file is None):
        raise ValueError("Live mode requires --config or --env-file and --allow-remote")
    if config is not None and env_file is not None:
        raise ValueError("Choose --config or --env-file")
    settings = (
        KnowledgeProductConfig.from_env(env_file)
        if env_file is not None
        else KnowledgeProductConfig.model_validate_json(Path(config).read_text())
    )
    return create_product(source_dir or CORPUS, output, config=settings, allow_remote=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("local", "live"), default="local")
    parser.add_argument("--config", type=Path)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--allow-remote", action="store_true")
    parser.add_argument("--source-dir", type=Path)
    parser.add_argument("--output", type=Path, default=Path(".products/example"))
    args = parser.parse_args(argv)
    try:
        manifest = run_product(**vars(args))
        checked = verify_product(
            args.output, source_dir=args.source_dir if args.mode == "live" else CORPUS
        )
    except Exception as error:
        print(
            json.dumps(
                {
                    "status": "failed",
                    "error_type": type(error).__name__,
                    "message": "Product creation or verification failed; inspect configuration and any saved run reports.",
                }
            ),
            file=sys.stderr,
        )
        return 1
    print(
        json.dumps(
            {
                "status": checked["status"],
                "mode": manifest["mode"],
                "documents": len(manifest["documents"]),
                "manifest": str(args.output.resolve() / "manifest.json"),
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
