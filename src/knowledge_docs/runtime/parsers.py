"""Composition of approved engines, configured only through explicit .env values."""

import hashlib
import json
from pathlib import Path

from ..configuration import read_env
from ..identity import identifier
from ..parsing import ParserRegistry

ENGINE_INFO = {
    "docling": (
        "Docling",
        "Structured layout, reading order, tables and OCR with a pinned local converter or Docling Serve.",
    ),
    "mineru": (
        "MinerU",
        "Layout and table extraction through a versioned bridge; OCR and evidence precision depend on its pinned profile.",
    ),
    "unstructured": (
        "Unstructured",
        "Element partitioning with explicitly selected fast, hi-res or OCR processing.",
    ),
    "marker": ("Marker", "Structured conversion through a configured canonical bridge."),
    "pymupdf": (
        "Native PDF layout",
        "Native text regions and heuristic vector-table detection; no OCR.",
    ),
    "pypdf": ("Lightweight PDF text", "Infrastructure-free native text; page-level evidence only."),
    "native_text": ("Native text / Markdown", "UTF-8 text, paragraph structure and heading paths."),
}


def parser_config(path=".env"):
    env = read_env(path)
    return {
        "bridges": [
            {
                "id": id,
                "endpoint": env[f"KDOCS_{id.upper()}_URL"],
                "version": env.get(f"KDOCS_{id.upper()}_VERSION", "configured"),
                "model_revision": env.get(f"KDOCS_{id.upper()}_MODEL_REVISION"),
                "qualification_manifest": env.get(f"KDOCS_{id.upper()}_QUALIFICATION_MANIFEST"),
                "qualification_sha256": env.get(f"KDOCS_{id.upper()}_QUALIFICATION_SHA256"),
                "ocr": env.get(
                    f"KDOCS_{id.upper()}_OCR_ENABLED", "true" if id == "docling" else "false"
                ).lower()
                == "true",
                "tables": env.get(
                    f"KDOCS_{id.upper()}_TABLES_ENABLED", "true" if id == "docling" else "false"
                ).lower()
                == "true",
                "regions": env.get(
                    f"KDOCS_{id.upper()}_REGIONS_ENABLED", "true" if id == "docling" else "false"
                ).lower()
                == "true",
                "wire_format": env.get(
                    f"KDOCS_{id.upper()}_WIRE_FORMAT",
                    "docling-serve-v1" if id == "docling" else "kdocs-cir-v1",
                ),
            }
            for id in ["docling", "mineru", "unstructured", "marker"]
            if env.get(f"KDOCS_{id.upper()}_URL")
        ],
        "native_layout": env.get("KDOCS_NATIVE_LAYOUT_ENABLED", "true").lower() == "true",
        "priority": env.get(
            "KDOCS_PARSER_PRIORITY", "docling,mineru,unstructured,marker,pymupdf,pypdf"
        ).split(","),
    }


def local_qualification(entry):
    path = entry.get("qualification_manifest")
    checksum = entry.get("qualification_sha256")
    if not path and not checksum:
        return {}
    if not path or not checksum:
        raise ValueError("Parser qualification requires both a manifest and its pinned digest")
    payload = Path(path).read_bytes()
    if hashlib.sha256(payload).hexdigest() != checksum:
        raise ValueError("Parser qualification manifest checksum differs")
    manifest = json.loads(payload)
    keys = (
        "id",
        "endpoint",
        "version",
        "model_revision",
        "wire_format",
        "ocr",
        "tables",
        "regions",
    )
    if manifest.get("bridge") != {key: entry.get(key) for key in keys}:
        raise ValueError("Parser qualification does not match the configured bridge deployment")
    fixtures = manifest.get("fixtures", [])
    if (
        manifest.get("qualification") != "passed_local_fixture_profile"
        or {item.get("id") for item in fixtures}
        != {"native", "scanned", "table", "rotated", "multilingual"}
        or any(item.get("state") != "passed" for item in fixtures)
        or manifest.get("audit") != {"tokenizer_attempts": [], "network_attempts": []}
    ):
        raise ValueError("Parser qualification lacks successful guarded local fixture evidence")
    return {"qualification": "local_fixture_passed", "qualification_manifest_sha256": checksum}


def configured_registry(config=None):
    config = config or parser_config()
    registry = ParserRegistry()
    registry.priority = config.get("priority", [])
    for entry in config.get("bridges", []):
        from ..adapters.parser_bridge import ParserBridge

        bridge = ParserBridge(
            entry["id"],
            entry["endpoint"],
            version=entry["version"],
            wire_format=entry["wire_format"],
            ocr=entry.get("ocr", False),
            tables=entry.get("tables", False),
            regions=entry.get("regions", False),
        )
        # The public deployment identity binds private endpoint/configuration
        # without exposing that endpoint or claiming a successful readiness probe.
        bridge.capabilities = bridge.capabilities.model_copy(
            update={
                "deployment_id": identifier("parser_deployment", entry),
                "model_revision": entry.get("model_revision"),
                **local_qualification(entry),
            }
        )
        registry.register(bridge)
    if config.get("native_layout"):
        try:
            from ..adapters.layout import PyMuPDFParser

            registry.register(PyMuPDFParser())
        except ImportError:
            pass
    return registry
