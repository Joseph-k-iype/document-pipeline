"""Per-metric execution context and host-controlled capabilities."""

from __future__ import annotations

from .base import digest


class MetricContext:
    def __init__(
        self,
        *,
        execution,
        case,
        node_refs,
        records,
        edges,
        artifacts,
        authorize,
        source_resolver,
        suite,
        budget,
    ):
        self.execution = execution
        self.case = case
        self.node_refs = node_refs
        self.records, self.edges, self.artifacts = records, edges, artifacts
        self.authorize = authorize
        self.source_resolver = source_resolver
        self.suite, self.budget = suite, budget
        self.judge_call_refs: list[str] = []
        self.consumed_refs: list[str] = []
        self.metric_execution_ref: str = ""
        self.completed_observations: list = []

    def checkpoint(self, observation):
        """Retain a validated item finding if later work in this metric fails."""
        from .contracts import MetricObservation

        observation = MetricObservation.model_validate(
            observation.model_dump() if isinstance(observation, MetricObservation) else observation
        )
        self.completed_observations.append(observation)
        return observation

    @property
    def context(self):
        return self.execution

    def require_authority(self, action, target):
        if self.authorize is None or self.authorize(action, target) is not True:
            raise PermissionError("Evaluation capability requires current host authority")

    async def source(self, source_id):
        import inspect

        source = next((s for s in self.case.snapshot.sources if s.id == source_id), None)
        if source is None:
            return None
        self.consumed_refs.append(self.node_refs[source.id])
        if source.text is not None:
            text = source.text
        elif self.source_resolver is not None:
            self.require_authority("resolve_evaluation_source", source)
            text = self.source_resolver(source)
            if inspect.isawaitable(text):
                text = await text
        else:
            return None
        if text is not None and not isinstance(text, str):
            raise ValueError("Source resolver must return text or None")
        if text is not None and source.content_sha256 is not None:
            import hashlib

            if hashlib.sha256(text.encode("utf-8")).hexdigest() != source.content_sha256:
                raise ValueError("Resolved source content differs from its declared hash")
        return text

    def artifact(self, kind, content):
        from .base import canonical
        from .provenance import ArtifactRecord

        record = ArtifactRecord(
            context=self.execution,
            artifact_kind=kind,
            content_sha256=digest(content),
            size_bytes=len(canonical(content)),
        )
        self.records.append(record)
        self.artifacts[record.id] = content
        return record.id
