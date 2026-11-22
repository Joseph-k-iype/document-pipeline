"""Explicit local artifacts. The export receipt is outside the hashed report."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path

from .base import canonical, new_id
from .provenance import ArtifactRecord
from .report import EvaluationReport


def export_report(
    report: EvaluationReport, path, *, format="json", overwrite=False, authorize=None
):
    if authorize is not None and authorize("export_evaluation", report) is not True:
        raise PermissionError("Report export denied")
    if format not in {"json", "jsonl"}:
        raise ValueError("Report format must be json or jsonl")
    report = EvaluationReport.model_validate(report.model_dump())
    if format == "json":
        payload = canonical(report)
    else:
        header = {
            "type": "report",
            "schema_version": report.schema_version,
            "report": report.model_dump(mode="json", exclude={"provenance"}),
        }
        manifest = {"type": "provenance", "provenance": report.provenance.model_dump(mode="json")}
        payload = canonical(header) + b"\n" + canonical(manifest) + b"\n"
    path = Path(path)
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temp_name = stream.name
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if overwrite:
            os.replace(temp_name, path)
            temp_name = None
        else:
            os.link(temp_name, path)
    finally:
        if temp_name is not None:
            Path(temp_name).unlink(missing_ok=True)
    return ArtifactRecord(
        context=report.provenance.execution.context,
        logical_id=report.id,
        revision=report.schema_version,
        artifact_kind="evaluation_report",
        content_sha256=hashlib.sha256(payload).hexdigest(),
        size_bytes=len(payload),
        media_type="application/json" if format == "json" else "application/x-ndjson",
        artifact_schema="knowledge-eval:report:1.0",
        storage_ref="local-file:" + new_id(),
        destination_ref="local-file",
        receipt_ref=new_id(),
        outcome="persisted",
    )


def load_report(path):
    content = Path(path).read_text(encoding="utf-8")
    try:
        value = json.loads(content)
    except json.JSONDecodeError:
        rows = [json.loads(line) for line in content.splitlines() if line.strip()]
        if len(rows) != 2 or rows[0].get("type") != "report" or rows[1].get("type") != "provenance":
            raise ValueError("Invalid versioned evaluation JSONL") from None
        value = {**rows[0]["report"], "provenance": rows[1]["provenance"]}
    return EvaluationReport.model_validate(value)
