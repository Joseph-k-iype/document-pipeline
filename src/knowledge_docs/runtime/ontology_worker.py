"""Artifact-in/artifact-out RDF jobs in killable, network-denied processes.

macOS uses sandbox-exec; Linux requires bubblewrap with a private network
namespace. Missing isolation fails closed. CPU, file size and open-file limits
are inherited by native code and subprocesses. Linux also enforces address space;
process-group RSS is sampled by the supervisor on both platforms. This is a
bounded execution foundation, not full SHACL or parser qualification.
"""

import json
import math
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from pydantic import Field

from .. import errors
from ..errors import (
    CapabilityUnavailableError,
    DeadlineExceededError,
    DocumentSDKError,
    ResourceLimitError,
)
from ..identity import digest
from ..ontology.models import OntologyContract
from .artifacts import ArtifactRef, ArtifactStore


class WorkerLimits(OntologyContract):
    wall_seconds: float = Field(default=30, gt=0, le=3600)
    max_input_bytes: int = Field(default=8 * 1024 * 1024, gt=0)
    max_output_bytes: int = Field(default=32 * 1024 * 1024, gt=0)
    max_triples: int = Field(default=100000, gt=0)
    max_import_depth: int = Field(default=8, ge=0)
    address_space_bytes: int = Field(default=4 * 1024 * 1024 * 1024, ge=256 * 1024 * 1024)
    resident_memory_bytes: int = Field(default=512 * 1024 * 1024, ge=16 * 1024 * 1024)
    max_shape_bytes: int = Field(default=4 * 1024 * 1024, gt=0)
    max_fragment_bytes: int = Field(default=4 * 1024 * 1024, gt=0)
    max_fragments: int = Field(default=20000, gt=0)
    max_open_files: int = Field(default=256, ge=32)


def egress_sandbox_prefix() -> list[str]:
    if sys.platform == "darwin":
        executable = shutil.which("sandbox-exec")
        if executable:
            return [executable, "-p", "(version 1)(allow default)(deny network*)"]
    elif sys.platform.startswith("linux"):
        executable = shutil.which("bwrap")
        if executable:
            return [executable, "--die-with-parent", "--unshare-net", "--bind", "/", "/", "--"]
    raise CapabilityUnavailableError(
        "RDF execution requires an OS network-denied sandbox (sandbox-exec or bubblewrap)",
        stage="ontology",
    )


def _apply_limits(limits: WorkerLimits) -> None:
    import resource

    for name, value in (
        (resource.RLIMIT_CPU, max(1, math.ceil(limits.wall_seconds))),
        (resource.RLIMIT_FSIZE, limits.max_output_bytes),
        (resource.RLIMIT_NOFILE, limits.max_open_files),
    ):
        _, hard = resource.getrlimit(name)
        ceiling = value if hard == resource.RLIM_INFINITY else min(value, hard)
        resource.setrlimit(name, (ceiling, ceiling))
    # Darwin exposes RLIMIT_AS but cannot set a finite value. The supervisor
    # samples process-group RSS on both platforms; Linux additionally enforces AS.
    if sys.platform.startswith("linux"):
        _, hard = resource.getrlimit(resource.RLIMIT_AS)
        ceiling = (
            limits.address_space_bytes
            if hard == resource.RLIM_INFINITY
            else min(limits.address_space_bytes, hard)
        )
        resource.setrlimit(resource.RLIMIT_AS, (ceiling, ceiling))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


class OntologyExecutor:
    def __init__(
        self, artifacts: ArtifactStore, *, tenant_id: str, limits: WorkerLimits | None = None
    ):
        self.artifacts, self.tenant_id = artifacts, tenant_id
        self.limits = limits or WorkerLimits()

    def run_isolated(self, command: list[str], *, cwd: Path, wall_seconds: float | None = None):
        """Launch a local command with the same OS/resource envelope as RDF jobs."""
        timeout = wall_seconds if wall_seconds is not None else self.limits.wall_seconds
        if timeout <= 0 or timeout > self.limits.wall_seconds:
            raise ValueError("Isolated deadline must fit the configured worker deadline")
        launch = cwd / "launch.json"
        launch.write_text(json.dumps({"limits": self.limits.model_dump(), "command": command}))
        env = {
            "PATH": os.defpath,
            "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
            "PYTHONUTF8": "1",
            "TMPDIR": str(cwd),
            "POLARS_MAX_THREADS": "2",
            "RAYON_NUM_THREADS": "2",
            "OPENBLAS_NUM_THREADS": "1",
        }
        prefix = egress_sandbox_prefix()
        stdout_path, stderr_path = cwd / "stdout", cwd / "stderr"
        with stdout_path.open("wb") as stdout, stderr_path.open("wb") as stderr:
            process = subprocess.Popen(
                prefix + [sys.executable, "-m", __name__, "--launch", str(launch)],
                cwd=cwd,
                env=env,
                stdout=stdout,
                stderr=stderr,
                start_new_session=True,
            )
            try:
                deadline = time.monotonic() + timeout
                while process.poll() is None:
                    if time.monotonic() >= deadline:
                        raise DeadlineExceededError(
                            "RDF worker exceeded its wall deadline", stage="ontology"
                        )
                    snapshot = subprocess.run(
                        ["/bin/ps", "-axo", "pgid=,rss="],
                        capture_output=True,
                        text=True,
                        timeout=1,
                    )
                    if snapshot.returncode != 0:
                        raise CapabilityUnavailableError(
                            "RDF worker memory supervision unavailable", stage="ontology"
                        )
                    rss = sum(
                        int(parts[1]) * 1024
                        for line in snapshot.stdout.splitlines()
                        if len(parts := line.split()) == 2 and int(parts[0]) == process.pid
                    )
                    if rss > self.limits.resident_memory_bytes:
                        raise ResourceLimitError(
                            "RDF worker exceeded its resident memory budget", stage="ontology"
                        )
                    time.sleep(min(0.02, max(0, deadline - time.monotonic())))
            finally:
                # Native stages may spawn descendants. A completed leader must not
                # leave an escaped stage consuming resources in this process group.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
        if any(
            path.stat().st_size > self.limits.max_output_bytes
            for path in (stdout_path, stderr_path)
        ):
            raise ResourceLimitError("RDF worker output exceeded its byte limit", stage="ontology")
        return subprocess.CompletedProcess(
            command,
            process.returncode,
            stdout_path.read_text(errors="replace"),
            stderr_path.read_text(errors="replace"),
        )

    def _execute(self, operation: str, refs, **options) -> ArtifactRef:
        with tempfile.TemporaryDirectory(prefix="kdocs-rdf-") as temporary:
            directory = Path(temporary)
            total = 0
            staged: dict[str, dict[str, Any]] = {}
            for key, ref in refs.items():
                if total + ref.size > self.limits.max_input_bytes:
                    raise ResourceLimitError(
                        "Combined RDF staging exceeds byte budget", stage="ontology"
                    )
                payload = self.artifacts.get(ref)
                total += len(payload)
                if total > self.limits.max_input_bytes:
                    raise ResourceLimitError(
                        "Combined RDF staging exceeds byte budget", stage="ontology"
                    )
                path = directory / f"input-{len(staged)}"
                path.write_bytes(payload)
                staged[key] = {"path": str(path), "sha256": ref.sha256, "size": ref.size}
            request = directory / "request.json"
            request.write_text(
                json.dumps(
                    {
                        "operation": operation,
                        "artifacts": staged,
                        "options": options,
                        "limits": self.limits.model_dump(),
                    }
                )
            )
            result = self.run_isolated(
                [sys.executable, "-m", __name__, "--work", str(request)],
                cwd=directory,
            )
            response = directory / "response.json"
            if not response.exists():
                if result.returncode < 0:
                    raise ResourceLimitError(
                        "RDF worker was killed by a resource limit", stage="ontology"
                    )
                raise CapabilityUnavailableError(
                    "RDF worker could not initialize its isolated stage", stage="ontology"
                )
            if response.stat().st_size > self.limits.max_output_bytes:
                raise ResourceLimitError("RDF result exceeds output byte budget", stage="ontology")
            if result.returncode != 0:
                raise ResourceLimitError(
                    "RDF worker did not complete its bounded stage", stage="ontology"
                )
            value = json.loads(response.read_bytes())
            if "error" in value:
                error = value["error"]
                kind = getattr(errors, error["type"], DocumentSDKError)
                raise kind(error["message"], stage="ontology")
            return self.artifacts.put(
                json.dumps(value["result"], ensure_ascii=False).encode(),
                tenant_id=self.tenant_id,
                kind="ontology-results",
                content_type="application/json",
            )

    def import_bundle(
        self,
        content: ArtifactRef,
        syntax: str = "turtle",
        name: str = "Ontology",
        dependencies: dict[str, ArtifactRef] | None = None,
    ) -> ArtifactRef:
        deps = dependencies or {}
        # URLs identify explicitly registered content-addressed references only.
        refs = {"source": content, **{f"dependency:{uri}": ref for uri, ref in deps.items()}}
        return self._execute("import", refs, syntax=syntax, name=name)

    def validate(
        self,
        data,
        shapes: ArtifactRef,
        syntax: str = "turtle",
        *,
        validator_executable: str | None = None,
    ) -> ArtifactRef:
        """Stage fragments incrementally; each fragment is an independently scoped RDF document.

        The default SHACL subset still indexes data in worker memory. Disk staging
        bounds the reference process; this does not certify streaming full SHACL.
        """
        if shapes.size > self.limits.max_shape_bytes:
            raise ResourceLimitError(
                "Validation shapes exceed the explicit shape byte budget", stage="ontology"
            )
        refs = {"shapes": shapes}
        total = shapes.size
        for index, fragment in enumerate([data] if isinstance(data, ArtifactRef) else data):
            if not isinstance(fragment, ArtifactRef):
                raise errors.InputValidationError(
                    "RDF validation fragments must be immutable artifact references",
                    stage="ontology",
                )
            total += fragment.size
            if (
                index >= self.limits.max_fragments
                or fragment.size > self.limits.max_fragment_bytes
                or total > self.limits.max_input_bytes
            ):
                raise ResourceLimitError(
                    "Validation fragments exceed their explicit count or byte budget",
                    stage="ontology",
                )
            refs[f"data:{index:09}"] = fragment
        return self._execute(
            "validate", refs, syntax=syntax, validator_executable=validator_executable
        )


def _stage_validation_dataset(manager, artifacts, syntax, directory):
    """Disk-backed RDF staging, preserving graph names and fragment blank-node scope."""
    import time

    from ..ontology.manager import _backend

    ox, _ = _backend()
    start = time.monotonic()
    shapes = manager._parse(Path(artifacts["shapes"]["path"]).read_text(), syntax, start)
    # JSON-LD and XML need the same security preflight as the manager. Their
    # document-sized fallback stays bounded in the isolated worker.
    aliases = {"ttl": "turtle", "nt": "ntriples", "nq": "nquads", "n3": "turtle"}
    normalized = aliases.get(syntax.lower(), syntax.lower())
    formats = {
        "turtle": ox.RdfFormat.TURTLE,
        "ntriples": ox.RdfFormat.N_TRIPLES,
        "nquads": ox.RdfFormat.N_QUADS,
        "trig": ox.RdfFormat.TRIG,
    }
    store = ox.Store(str(directory / "dataset"))
    count = len(shapes)
    with (directory / "data.nq").open("w") as output:
        for key, value in sorted(artifacts.items()):
            if not key.startswith("data:"):
                continue
            if normalized in formats:
                quads = ox.parse(
                    path=value["path"], format=formats[normalized], rename_blank_nodes=False
                )
            else:
                quads = manager._parse(Path(value["path"]).read_text(), syntax, start)
            blank_nodes: dict[str, Any] = {}

            def isolate(term, blank_nodes=blank_nodes, key=key):
                if isinstance(term, ox.BlankNode):
                    if term.value not in blank_nodes:
                        blank_nodes[term.value] = ox.BlankNode(
                            "b" + digest(key)[:16] + f"_{len(blank_nodes)}"
                        )
                    return blank_nodes[term.value]
                return term

            try:
                for quad in quads:
                    count += 1
                    if count > manager.max_triples:
                        raise ResourceLimitError(
                            "Validation triple budget exceeded", stage="ontology"
                        )
                    manager._deadline(start)
                    scoped = ox.Quad(
                        isolate(quad.subject),
                        quad.predicate,
                        isolate(quad.object),
                        isolate(quad.graph_name),
                    )
                    store.add(
                        ox.Quad(
                            scoped.subject,
                            scoped.predicate,
                            scoped.object,
                            ox.NamedNode("urn:kdocs:validation:data"),
                        )
                    )
                    output.write(str(scoped) + " .\n")
            except (SyntaxError, ValueError, OSError) as exc:
                raise errors.InputValidationError(
                    "Invalid staged RDF syntax", stage="ontology"
                ) from exc
    manager._load_model("\n".join(str(q) + " ." for q in shapes), start)
    return store, shapes, start, count


def _stream_validate(manager, artifacts, syntax, directory):
    from ..ontology.manager import _backend
    from ..ontology.validation import validate_subset

    _, Model = _backend()
    store, shapes, start, count = _stage_validation_dataset(manager, artifacts, syntax, directory)
    report = validate_subset(store, shapes, manager._deadline, start)
    if report.conforms:
        from maplib import MaplibException

        try:
            model = Model()
            if count > len(shapes):
                model.read(
                    str(directory / "data.nq"),
                    format="nquads",
                    parallel=False,
                    checked=True,
                    strict=True,
                )
        except MaplibException as exc:
            raise errors.InputValidationError(
                "Maplib rejected staged RDF", stage="ontology"
            ) from exc
    return report


def _stream_jena_validate(manager, artifacts, syntax, directory, executable, limits):
    from ..ontology.manager import SH, _backend
    from ..ontology.models import ValidationReport
    from ..ontology.validators import JenaValidator

    ox, _ = _backend()
    store, shapes, start, _ = _stage_validation_dataset(manager, artifacts, syntax, directory)
    disabled = {
        SH + local
        for local in (
            "sparql",
            "js",
            "rule",
            "entailment",
            "target",
            "expression",
            "values",
            "condition",
        )
    }
    if any(quad.predicate.value in disabled for quad in shapes):
        return ValidationReport(
            conforms=False,
            profile=JenaValidator.profile,
            unsupported=["Only SHACL Core constraints are enabled"],
        )
    shape_graph = ox.NamedNode("urn:kdocs:validation:shapes")
    for quad in shapes:
        store.add(ox.Quad(quad.subject, quad.predicate, quad.object, shape_graph))
    data_path, shapes_path = directory / "data.nt", directory / "shapes.nt"
    store.dump(
        output=str(data_path),
        format=ox.RdfFormat.N_TRIPLES,
        from_graph=ox.NamedNode("urn:kdocs:validation:data"),
    )
    store.dump(output=str(shapes_path), format=ox.RdfFormat.N_TRIPLES, from_graph=shape_graph)
    manager._deadline(start)
    return JenaValidator(
        executable, timeout_seconds=limits.wall_seconds, max_bytes=limits.max_input_bytes
    )._validate_files(data_path, shapes_path, directory)


def _work(request_path):
    from ..ontology.manager import OntologyManager

    request = json.loads(request_path.read_bytes())
    limits = WorkerLimits.model_validate(request["limits"])
    manager = OntologyManager(
        max_input_bytes=limits.max_input_bytes,
        max_triples=limits.max_triples,
        max_seconds=limits.wall_seconds,
        max_import_depth=limits.max_import_depth,
    )
    response = request_path.parent / "response.json"
    try:
        artifacts = request["artifacts"]
        for value in artifacts.values():
            payload = Path(value["path"]).read_bytes()
            if len(payload) != value["size"] or digest(payload) != value["sha256"]:
                raise errors.EvidenceIntegrityError("Staged RDF artifact checksum mismatch")
        if request["operation"] == "import":
            result = manager.import_bundle(
                Path(artifacts["source"]["path"]).read_bytes().decode("utf-8"),
                dependencies={
                    key.removeprefix("dependency:"): Path(value["path"])
                    .read_bytes()
                    .decode("utf-8")
                    for key, value in artifacts.items()
                    if key.startswith("dependency:")
                },
                **request["options"],
            )
        elif request["operation"] == "validate":
            executable = request["options"].get("validator_executable")
            if executable:
                result = _stream_jena_validate(
                    manager,
                    artifacts,
                    request["options"]["syntax"],
                    request_path.parent,
                    executable,
                    limits,
                )
            else:
                result = _stream_validate(
                    manager, artifacts, request["options"]["syntax"], request_path.parent
                )
        else:
            raise errors.InputValidationError("Unknown RDF worker operation")
        encoded = json.dumps(
            {"result": result.model_dump(mode="json")}, ensure_ascii=False
        ).encode()
        if len(encoded) > limits.max_output_bytes:
            raise ResourceLimitError("RDF worker result exceeds byte budget")
        response.write_bytes(encoded)
    except DocumentSDKError as exc:
        response.write_text(
            json.dumps({"error": {"type": type(exc).__name__, "message": str(exc)}})
        )


if __name__ == "__main__":
    mode, path = sys.argv[1:]
    if mode == "--launch":
        launch = json.loads(Path(path).read_bytes())
        _apply_limits(WorkerLimits.model_validate(launch["limits"]))
        os.execv(launch["command"][0], launch["command"])
    elif mode == "--work":
        _work(Path(path))
    else:
        raise SystemExit(2)
