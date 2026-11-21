"""Run in a clean wheel environment with no PYTHONPATH; intentionally offline."""

import importlib.abc
import json
import socket
import sys
from pathlib import Path


class DenyOptional(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in {
            "knowledge_docs",
            "maplib",
            "pyoxigraph",
            "falkordb",
            "neo4j",
            "httpx",
            "sqlalchemy",
            "torch",
            "transformers",
            "tiktoken",
            "tokenizers",
            "langchain",
            "chonkie",
        }:
            raise AssertionError("Unexpected dependency: " + fullname)


def denied(*args, **kwargs):
    raise AssertionError("Unexpected network access")


sys.meta_path.insert(0, DenyOptional())
socket.socket.connect = socket.socket.connect_ex = socket.create_connection = denied
import entity_extract  # noqa: E402
from entity_extract import ExtractionClient, ExtractionPipeline  # noqa: E402
from entity_extract.providers import Completion  # noqa: E402

assert "site-packages" in str(Path(entity_extract.__file__))


class Provider:
    capabilities = {"provider": "offline", "model": "fixture", "remote": False}
    stages = []

    async def complete_json(self, system, user, schema, *, context):
        stage = json.loads(user)["stage"]
        self.stages.append(stage)
        output = (
            {"assessments": []}
            if stage == "verify"
            else {"actions": []}
            if stage == "critique"
            else {"entities": [], "assertions": []}
        )
        return Completion(output, "fixture", {})


provider = Provider()
result = ExtractionPipeline(extraction=ExtractionClient(provider=provider)).process(
    b"Offline evidence.", media_type="text/plain"
)
assert result.extraction.state == "complete"
assert provider.stages == ["entities", "relations", "verify", "critique"]
assert {"source_record", "document_section", "section_fingerprint", "semantic_run", "kg_run"} <= {
    r.record_type for r in result.extraction.metadata.records
}
assert (
    entity_extract.MetadataBundle.model_validate_json(result.extraction.metadata.model_dump_json())
    == result.extraction.metadata
)
print(
    json.dumps(
        {
            "wheel_import": "site-packages",
            "network": "denied",
            "optional_engines": "denied",
            "state": result.extraction.state,
            "stages": provider.stages,
        }
    )
)
