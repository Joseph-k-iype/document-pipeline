"""Host Jena adapter supplying protected artifacts and isolated RDF execution."""

from entity_extract.ontology.validators import JenaValidator as SDKJenaValidator


def _artifact_store(root, *, max_bytes):
    from ..runtime.artifacts import LocalArtifactStore

    return LocalArtifactStore(root, max_bytes=max_bytes)


def _executor(artifacts, *, tenant_id, timeout_seconds, max_bytes):
    from ..runtime.ontology_worker import OntologyExecutor, WorkerLimits

    return OntologyExecutor(
        artifacts,
        tenant_id=tenant_id,
        limits=WorkerLimits(
            wall_seconds=timeout_seconds,
            max_input_bytes=max_bytes,
            max_output_bytes=max_bytes,
            max_triples=2_000_000,
            resident_memory_bytes=1024 * 1024 * 1024,
        ),
    )


class JenaValidator(SDKJenaValidator):
    """Preserve the runtime validator's resource limits and OS egress denial."""

    def __init__(
        self, executable: str, *, timeout_seconds: float = 120, max_bytes: int = 64 * 1024 * 1024
    ):
        super().__init__(
            executable,
            timeout_seconds=timeout_seconds,
            max_bytes=max_bytes,
            artifact_store_factory=_artifact_store,
            executor_factory=_executor,
        )
