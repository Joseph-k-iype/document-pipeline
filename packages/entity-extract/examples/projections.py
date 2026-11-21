"""Offline portable projection example; fixture output establishes mechanics only."""

import argparse
import json
from pathlib import Path

from entity_extract import ExtractionClient, ExtractionPipeline
from entity_extract.projections import GraphRAGExport, ProjectionClient
from pipeline import FixtureCompletion


def run(output=None):
    result = (
        ExtractionPipeline(
            extraction=ExtractionClient({"strategy": "llm_joint"}, provider=FixtureCompletion())
        )
        .process(b"Alice works at Acme.", media_type="text/plain")
        .extraction
    )
    # Demonstration authority only; use the host's live permission checks in deployment.
    client = ProjectionClient(authorize=lambda **kwargs: True)
    projection = client.project(result)
    candidate = client.to_candidate_set(projection)
    exported = client.export_graphrag(projection)
    imported = client.import_graphrag(
        GraphRAGExport.model_validate_json(exported.model_dump_json()), source=result.document
    )
    assert imported.model_dump(mode="json") == result.model_dump(mode="json")
    neighborhood = client.neighborhood(projection, root_ids=(result.entities[0].id,))
    if output:
        destination = Path(output)
        destination.mkdir(parents=True, exist_ok=True)
        for name, rows in exported.tables.model_dump(mode="json").items():
            (destination / f"{name}.json").write_text(
                json.dumps(rows, ensure_ascii=False, indent=2) + "\n"
            )
        for name, model in (
            ("graphrag_export", exported),
            ("host_candidate", candidate),
            ("neighborhood", neighborhood),
        ):
            (destination / f"{name}.json").write_text(model.model_dump_json(indent=2) + "\n")
    return {
        "entities": len(exported.tables.entities),
        "structural_relationships": len(exported.tables.relationships),
        "source_excerpts": len(exported.tables.text_units),
        "round_trip": "exact_serialized_result",
        "scope": exported.supported_scope,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output")
    print(json.dumps(run(parser.parse_args().output)))
