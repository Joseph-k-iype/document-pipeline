"""Offline parsing and chunking. Run as a script; no embedding request is implicit."""

import argparse
from pathlib import Path

from document_parser import DocumentPipeline, ParserClient
from document_parser.lineage import trace_lineage


def main():
    arguments = argparse.ArgumentParser(description=__doc__)
    arguments.add_argument("source", nargs="?", type=Path)
    arguments.add_argument("--config", type=Path)
    args = arguments.parse_args()
    parser = ParserClient.from_config(args.config) if args.config else ParserClient()
    source = (
        args.source
        or b"# Retention\n\nKeep invoices for seven years. Legal holds suspend deletion."
    )
    kwargs = {} if args.source else {"media_type": "text/markdown"}
    result = DocumentPipeline(parser).process(source, **kwargs)
    first = result.chunking.chunk_set.chunks[0]
    upstream = trace_lineage(result.provenance, first.chunk_id, max_depth=12)
    print(
        {
            "run_id": result.provenance.context.run_id,
            "ingestion_id": result.provenance.context.ingestion_id,
            "parser": result.parsing.document.parser_id,
            "sections": len(result.parsing.sections),
            "chunks": len(result.chunking.chunk_set.chunks),
            "lineage_nodes": len(upstream["node_ids"]),
            "durability": result.provenance.durability,
            "upstream_completeness": result.provenance.completeness,
        }
    )


if __name__ == "__main__":
    main()
