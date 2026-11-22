"""Qualify one explicitly configured parser profile against a hash-pinned fixture manifest.

Example: PYTHONPATH=packages/chunk-embed/src:packages/document-parser/src python
 deployment/parser_sdk/qualify_document_parser.py --config profile.json
 --manifest deployment/parser_sdk/goldens/manifest.json --output results.json

This command is explicit local execution. It never provisions assets or enables
an adapter. A manifest is eligible for activation only if every selected case and
all enforcement checks pass. Narrow fixture evidence is not corpus qualification.
"""

import argparse
import importlib.abc
import inspect
import json
import platform
import sys
import time
from pathlib import Path

from chunk_embed.identity import digest
from document_parser import ParserClient, ParserConfig
from document_parser.qualification import (
    ADAPTER_REVISION,
    asset_digests,
    configuration_digest,
    sdk_digest,
)
from document_parser.sources import capture
from document_parser.workers import EgressProbe, invoke


class TokenizerImportGuard(importlib.abc.MetaPathFinder):
    forbidden = {
        "tokenizers",
        "tiktoken",
        "sentencepiece",
        "transformers",
        "spacy",
        "nltk",
        "tokenmonster",
    }
    attempts = []

    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in self.forbidden:
            self.attempts.append(fullname)
            raise RuntimeError("Tokenizer module requested during qualification")
        return None


def qualify(config_path, manifest_path, output):
    configuration = ParserConfig.from_config(config_path).model_copy(
        update={"require_qualified": False}
    )
    if not configuration.engine:
        raise ValueError("Qualification requires explicit engine selection")
    # Bridged engines need their worker deployment's separate native-isolation evidence.
    bridged = any(p.endpoint for p in configuration.profiles)
    egress = False
    if not bridged:
        payload, descriptor = capture(b"control", configuration, media_type="text/plain")
        try:
            egress = (
                invoke(EgressProbe(), payload, descriptor, configuration, 10).reason
                == "native_egress_denied"
            )
        except Exception:
            egress = False
    guard = TokenizerImportGuard()
    sys.meta_path.insert(0, guard)
    client = ParserClient(configuration)
    plugin = client.registry.get(configuration.engine)
    if not bridged:
        # The supervisor stays outside Seatbelt to observe worker memory/processes.
        # The evaluated native engine and its descendants inherit the probe policy.
        plugin.requires_offline_sandbox = True
    source = json.loads(manifest_path.read_text())
    records = []
    converter_versions = set()
    for fixture in source["fixtures"]:
        if not fixture.get("expected_text") and not fixture.get("expected_cells"):
            raise ValueError("Qualification fixtures need explicit fidelity expectations")
        path = manifest_path.parent / fixture["path"]
        payload = path.read_bytes()
        if digest(payload) != fixture["sha256"]:
            raise ValueError("Qualification fixture checksum mismatch")
        started = time.monotonic()
        record = {"fixture_id": fixture["id"], "source_sha256": digest(payload), "passed": False}
        try:
            result = client.parse(path)
            if result.document.extensions.get("conversion"):
                converter_versions.add(
                    result.document.extensions["conversion"]["converter_version"]
                )
            body = " ".join("\n".join(b.text for b in result.document.blocks).split())
            cells = [c.text for table in result.document.tables for c in table.cells]
            missing_text = [
                fragment
                for fragment in fixture.get("expected_text", [])
                if " ".join(fragment.split()) not in body
            ]
            missing_cells = [
                cell for cell in fixture.get("expected_cells", []) if cell not in cells
            ]
            order = fixture.get("expected_order", [])
            positions = [body.find(" ".join(fragment.split())) for fragment in order]
            order_ok = all(p >= 0 for p in positions) and positions == sorted(positions)
            table_shapes = [
                (
                    max(c.row + c.row_span for c in t.cells),
                    max(c.column + c.column_span for c in t.cells),
                )
                for t in result.document.tables
                if t.cells
            ]
            structure_ok = not fixture.get("expected_table_shapes") or table_shapes == [
                tuple(s) for s in fixture["expected_table_shapes"]
            ]
            record.update(
                passed=not missing_text and not missing_cells and order_ok and structure_ok,
                missing_text=missing_text,
                missing_cells=missing_cells,
                quality=result.document.quality.status,
                artifact_sha256=result.artifact.content_sha256,
                evidence_precisions=sorted({e.precision for e in result.document.evidence}),
                block_count=len(result.document.blocks),
                table_count=len(result.document.tables),
                measurements={
                    "text_fidelity": not missing_text,
                    "numeric_cell_fidelity": not missing_cells,
                    "reading_order": order_ok if order else None,
                    "table_structure": structure_ok
                    if fixture.get("expected_table_shapes")
                    else None,
                    "evidence_coverage": all(b.evidence_refs for b in result.document.blocks),
                },
            )
        except Exception as error:
            record.update(
                error_code=getattr(error, "code", "qualification_error"),
                exception_type=type(error).__name__,
            )
        record["duration_seconds"] = time.monotonic() - started
        records.append(record)
    passed = (
        bool(records)
        and all(record["passed"] for record in records)
        and (configuration.engine != "liteparse_office_rendered" or len(converter_versions) == 1)
    )
    result = {
        "engine_id": plugin.capabilities.engine_id,
        "engine_version": plugin.capabilities.version,
        "adapter_revision": ADAPTER_REVISION,
        "adapter_sha256": digest(Path(inspect.getfile(type(plugin))).read_bytes()),
        "platform": platform.system(),
        "machine": platform.machine(),
        "config_digest": configuration_digest(configuration),
        "sdk_sha256": sdk_digest(),
        "asset_digests": asset_digests(plugin, configuration),
        "converter_version": next(iter(converter_versions))
        if len(converter_versions) == 1
        else None,
        "fixtures": records,
        "checks": {
            "sdk_normalization": passed,
            "source_fidelity": passed,
            "native_egress_denied": egress,
            "tokenizer_guard": not guard.attempts,
        },
        "qualification": "local_fixture_passed"
        if passed and egress and not guard.attempts
        else "disabled",
        "limitations": [
            "Synthetic fixture evidence only; no production SLO or representative-corpus claim.",
            "Parent import guard and per-adapter worker guard do not instrument arbitrary native tokenization.",
        ],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(
        json.dumps(
            {
                "qualification": result["qualification"],
                "passed_cases": sum(r["passed"] for r in records),
                "cases": len(records),
                "manifest_sha256": digest(output.read_bytes()),
                "output": str(output),
            }
        )
    )
    return 0 if result["qualification"] == "local_fixture_passed" else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    raise SystemExit(qualify(args.config, args.manifest, args.output))
