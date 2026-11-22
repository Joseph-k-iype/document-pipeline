"""A bounded full-engine adapter; no constraint semantics are implemented here."""

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
from typing import Any

from ..errors import (
    CapabilityUnavailableError,
    DeadlineExceededError,
    ResourceLimitError,
    ValidationFailure,
)
from .models import ValidationReport

PROFILE = "pyshacl-core-v1"
ENGINE_OPTIONS: dict[str, Any] = {
    "inference": "none",
    "meta_shacl": True,
    "advanced": False,
    "js": False,
    "do_owl_imports": False,
    "allow_warnings": False,
    "allow_infos": False,
}
POLICY = {**ENGINE_OPTIONS, "rdf_term_policy": "rdf11-strings-preserve-lexemes-v1"}


def validate_core(
    data,
    shapes,
    *,
    syntax="turtle",
    ontology=None,
    timeout_seconds=30,
    max_bytes=8 * 1024 * 1024,
    max_triples=100_000,
):
    """Validate local text in a killable, graph-only Python worker.

    Python network/process guards are an SDK boundary, not an OS sandbox.
    Invalid input/engine errors raise; only a completed engine report has conforms.
    """
    if importlib.util.find_spec("pyshacl") is None:
        raise CapabilityUnavailableError("Install entity-extract[shacl] for full SHACL Core")
    if min(timeout_seconds, max_bytes, max_triples) <= 0:
        raise ValueError("SHACL execution limits must be positive")
    values = [data, shapes, ontology or ""]
    if not all(isinstance(v, str) for v in values):
        raise ValidationFailure("SHACL input must be local RDF text")
    if sum(len(v.encode()) for v in values) > max_bytes:
        raise ResourceLimitError("SHACL combined input byte budget exceeded")
    request = {
        "data": data,
        "shapes": shapes,
        "ontology": ontology,
        "syntax": syntax,
        "max_triples": max_triples,
        "max_bytes": max_bytes,
    }
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(os.path.abspath(p) for p in sys.path if p)}
    with tempfile.TemporaryDirectory(prefix="sdk-shacl-") as directory:
        with tempfile.TemporaryFile() as stdin, tempfile.TemporaryFile() as stdout:
            stdin.write(json.dumps(request).encode())
            stdin.seek(0)
            process = subprocess.Popen(
                [sys.executable, "-m", "entity_extract.ontology.worker"],
                stdin=stdin,
                stdout=stdout,
                stderr=subprocess.DEVNULL,
                cwd=directory,
                env=env,
            )
            try:
                deadline = time.monotonic() + timeout_seconds
                while process.poll() is None:
                    if time.monotonic() >= deadline:
                        raise DeadlineExceededError("SHACL validator exceeded its deadline")
                    if os.fstat(stdout.fileno()).st_size > max_bytes * 4:
                        raise ResourceLimitError("SHACL report exceeded its byte budget")
                    time.sleep(0.01)
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait()
            if os.fstat(stdout.fileno()).st_size > max_bytes * 4:
                raise ResourceLimitError("SHACL report exceeded its byte budget")
            stdout.seek(0)
            try:
                response = json.load(stdout)
            except (ValueError, UnicodeError) as exc:
                raise ValidationFailure("SHACL worker failed to produce a complete report") from exc
            if process.returncode or "error" in response:
                raise ValidationFailure(response.get("error", "SHACL worker failed"))
    report = ValidationReport.model_validate(response)
    if report.profile != PROFILE or report.engine != "pyshacl" or not report.report_graph:
        raise ValidationFailure("SHACL worker returned an incomplete engine report")
    return report.model_copy(
        update={
            "data_sha256": hashlib.sha256(data.encode()).hexdigest(),
            "shapes_sha256": hashlib.sha256(shapes.encode()).hexdigest(),
        }
    )
