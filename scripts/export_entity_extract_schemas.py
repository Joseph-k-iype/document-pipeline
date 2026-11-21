"""Generate versioned extraction and metadata schemas without optional engines."""

import argparse
import json
from pathlib import Path

from entity_extract.config import ExtractionConfig
from entity_extract.metadata import METADATA_TYPES, MetadataBundle
from entity_extract.models import ActionOutput, AssessmentOutput, ExtractionResult, ModelOutput
from entity_extract.writing import BatchManifest


def export(root):
    output = Path(root) / "entity_extract"
    output.mkdir(parents=True, exist_ok=True)
    models = {
        **METADATA_TYPES,
        **{
            m.__name__: m
            for m in (
                ExtractionConfig,
                BatchManifest,
                ExtractionResult,
                ModelOutput,
                MetadataBundle,
                ActionOutput,
                AssessmentOutput,
            )
        },
    }
    for name, model in models.items():
        schema = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            **model.model_json_schema(),
        }
        (output / (name + ".json")).write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="schemas")
    export(parser.parse_args().output)
