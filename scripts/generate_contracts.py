"""Generate schemas from SDK contracts and FastAPI's service boundary."""

import inspect
import json
import tempfile
from pathlib import Path

from pydantic import BaseModel

from knowledge_docs import contracts, knowledge, semantic, structure
from knowledge_docs.intelligence import extraction
from knowledge_docs.ontology import mentions, models
from knowledge_docs.runtime import knowledge_management, mcp
from knowledge_docs.runtime.client import RuntimeSettings
from knowledge_docs.workbench.app import create_app


def main():
    output = Path("schemas")
    output.mkdir(exist_ok=True)
    for module in [
        contracts,
        semantic,
        models,
        extraction,
        structure,
        mentions,
        knowledge,
        knowledge_management,
        mcp,
    ]:
        for name, value in vars(module).items():
            if (
                inspect.isclass(value)
                and issubclass(value, BaseModel)
                and value.__module__ == module.__name__
            ):
                public_name = (
                    "KnowledgeSourceSpan" if module is knowledge and name == "SourceSpan" else name
                )
                (output / (public_name + ".json")).write_text(
                    json.dumps(value.model_json_schema(), indent=2) + "\n"
                )
    with tempfile.TemporaryDirectory() as directory:
        # Route/schema construction never starts lifespan or executes this placeholder.
        # Avoid constructing persistence just to describe HTTP contracts.
        from typing import cast

        from knowledge_docs.workbench.service import WorkbenchService

        app = create_app(
            RuntimeSettings(data_dir=Path(directory)), service=cast(WorkbenchService, object())
        )
        (output / "openapi.json").write_text(json.dumps(app.openapi(), indent=2) + "\n")
    from export_entity_extract_schemas import export as export_extraction

    export_extraction(output)
    print("Generated public JSON schemas and OpenAPI; no provider requests were made.")


if __name__ == "__main__":
    main()
