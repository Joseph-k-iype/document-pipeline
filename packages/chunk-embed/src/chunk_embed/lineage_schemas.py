"""Immutable content-addressed schemas for SDK-specific OpenLineage facets."""

import hashlib
import json


def _schema(name, properties, required):
    value = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "properties": {
            "_producer": {"type": "string", "format": "uri"},
            "_schemaURL": {"type": "string", "format": "uri"},
            **properties,
        },
        "required": ["_producer", "_schemaURL", *required],
        "additionalProperties": False,
    }
    sha = hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return {"$id": f"urn:document-parser:openlineage:{name}:sha256:{sha}", **value}


CUSTOM_FACETS = {
    "metadata_summary": _schema(
        "metadata-summary-1.2",
        {
            "schemaVersion": {"const": "1.2"},
            "recordCounts": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    name: {"type": "integer", "minimum": 0}
                    for name in ("user_feedback", "interaction", "_run_issue", "store_key_map")
                },
                "required": ["user_feedback", "interaction", "_run_issue", "store_key_map"],
            },
        },
        ["schemaVersion", "recordCounts"],
    ),
    "execution": _schema(
        "execution",
        {
            "originalRunId": {"type": "string"},
            "ingestionId": {"type": "string"},
            "completeness": {"type": "string"},
            "durability": {"type": "string"},
        },
        ["originalRunId", "ingestionId", "completeness", "durability"],
    ),
    "artifact": _schema(
        "artifact",
        {
            "artifactId": {"type": "string"},
            "kind": {"type": "string"},
            "sourceVersionId": {"type": ["string", "null"]},
        },
        ["artifactId", "kind"],
    ),
    "stage": _schema(
        "stage",
        {
            "operationId": {"type": "string"},
            "definitionId": {"type": "string"},
            "configDigest": {"type": "string"},
        },
        ["operationId", "definitionId", "configDigest"],
    ),
}
