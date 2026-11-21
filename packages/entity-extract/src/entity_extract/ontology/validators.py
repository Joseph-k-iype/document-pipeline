"""Replaceable validators. Full SHACL Core is an explicitly configured adapter."""

import os
import subprocess
import tempfile
import time
from pathlib import Path

from ..errors import CapabilityUnavailableError, DeadlineExceededError, ValidationFailure
from .manager import SH
from .models import ValidationReport, ValidationViolation


class JenaValidator:
    """Pinned Jena CLI in a network-denied resource-bounded worker.

    Immutable fragments retain named-graph source artifacts; validation uses a
    disk-backed union. No source-wide Python string or Maplib instance is built
    by the fragment path. Shapes receive a separately bounded security preflight.
    The host supplies protected artifact storage and a sandboxed executor through
    factories; this independent package does not own a runtime process launcher.
    """

    profile = "jena-shacl-core-v1"

    def __init__(
        self,
        executable: str,
        *,
        timeout_seconds: float = 120,
        max_bytes: int = 64 * 1024 * 1024,
        artifact_store_factory=None,
        executor_factory=None,
    ):
        path = Path(executable)
        if not path.is_absolute() or not path.is_file():
            raise CapabilityUnavailableError(
                "Configure an absolute installed Jena shacl executable"
            )
        self.executable = str(path)
        self.timeout_seconds, self.max_bytes = timeout_seconds, max_bytes
        self.artifact_store_factory = artifact_store_factory
        self.executor_factory = executor_factory

    def validate(self, data: str, shapes: str, syntax="turtle"):
        if self.artifact_store_factory is None:
            raise CapabilityUnavailableError("Configure a protected artifact store factory")

        if len(data.encode()) + len(shapes.encode()) > self.max_bytes:
            raise ValidationFailure("Release validation exceeds its explicit RDF byte budget")
        with tempfile.TemporaryDirectory(prefix="kdocs-jena-artifacts-") as temporary:
            store = self.artifact_store_factory(
                temporary, max_bytes=max(self.max_bytes, 32 * 1024 * 1024)
            )

            def put(text):
                return store.put(text.encode(), tenant_id="validation", kind="rdf")

            return self.validate_fragments(
                [put(data)], put(shapes), syntax=syntax, artifacts=store, tenant_id="validation"
            )

    def validate_fragments(self, refs, shapes, *, syntax="nquads", artifacts, tenant_id):
        if self.executor_factory is None:
            raise CapabilityUnavailableError("Configure a network-denied bounded RDF executor")
        executor = self.executor_factory(
            artifacts,
            tenant_id=tenant_id,
            timeout_seconds=self.timeout_seconds,
            max_bytes=self.max_bytes,
        )
        result = executor.validate(
            refs, shapes, syntax=syntax, validator_executable=self.executable
        )
        return ValidationReport.model_validate_json(artifacts.get(result))

    def _validate_files(self, data_path, shapes_path, directory):
        """Private worker entry: inputs are local, normalized, disk-backed unions."""
        import pyoxigraph as ox

        output = directory / "report.ttl"
        with output.open("wb") as report:
            process = subprocess.Popen(
                [
                    self.executable,
                    "validate",
                    "--shapes",
                    str(shapes_path),
                    "--data",
                    str(data_path),
                ],
                stdout=report,
                stderr=subprocess.DEVNULL,
                start_new_session=False,
                env={
                    **os.environ,
                    "JVM_ARGS": "-Xmx512m -XX:MaxMetaspaceSize=128m -XX:ReservedCodeCacheSize=64m",
                },
            )
            try:
                deadline = time.monotonic() + self.timeout_seconds
                while process.poll() is None:
                    if time.monotonic() >= deadline:
                        raise DeadlineExceededError("SHACL validator exceeded its deadline")
                    if output.stat().st_size > self.max_bytes:
                        raise ValidationFailure("SHACL report exceeded its explicit byte budget")
                    time.sleep(0.05)
                if process.returncode not in [0, 1] or output.stat().st_size > self.max_bytes:
                    raise ValidationFailure(
                        "Configured SHACL validator failed to produce a bounded report"
                    )
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=5)
        report_store = ox.Store()
        report_store.load(path=str(output), format=ox.RdfFormat.TURTLE)
        conforms = list(
            report_store.quads_for_pattern(None, ox.NamedNode(SH + "conforms"), None, None)
        )
        if len(conforms) != 1:
            raise ValidationFailure("SHACL validator report lacks a unique conforms result")
        violations = []
        for quad in report_store.quads_for_pattern(None, ox.NamedNode(SH + "result"), None, None):
            node = quad.object

            def term(name, node=node):
                values = list(
                    report_store.quads_for_pattern(node, ox.NamedNode(SH + name), None, None)
                )
                return str(values[0].object) if values else None

            violations.append(
                ValidationViolation(
                    focus_node=term("focusNode") or "",
                    path=term("resultPath"),
                    value=term("value"),
                    source_shape=term("sourceShape") or "",
                    constraint=term("sourceConstraintComponent") or "",
                    message=term("resultMessage") or "SHACL constraint failed",
                )
            )
        return ValidationReport(
            conforms=isinstance(conforms[0].object, ox.Literal)
            and conforms[0].object.value in ["true", "1"],
            violations=violations,
            profile=self.profile,
        )
