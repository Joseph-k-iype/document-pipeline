"""Deterministic labeled-set evaluation; no model-generated gold or provider calls."""

from typing import Any, Literal

from chunk_embed.audit import AuditSession
from chunk_embed.contracts import Contract
from chunk_embed.provenance import ExecutionContext, ProvenanceBundle, ProvenanceEdge
from pydantic import Field

from .errors import ConflictError
from .identity import identifier
from .lifecycle import LifecycleResult
from .metadata import EvalRun, MetadataBundle, MetricDefinition, MetricResult


def evaluate_sets(
    predicted,
    gold,
    *,
    target_ref,
    target_digest,
    dataset_ref,
    dataset_revision,
    label_revision,
    tenant_id,
    failures=0,
    context=None,
):
    context = context or ExecutionContext(tenant_id=tenant_id)
    if context.tenant_id != tenant_id:
        from .errors import SecurityPolicyError

        raise SecurityPolicyError("Evaluation crosses tenant scope")
    session = AuditSession(context)
    predicted, gold = set(predicted), set(gold)
    tp = len(predicted & gold)
    precision = tp / len(predicted) if predicted else 0.0
    recall = tp / len(gold) if gold else 0.0
    values = {
        "precision": precision,
        "recall": recall,
        "f1": 2 * precision * recall / (precision + recall) if precision + recall else 0.0,
    }
    definitions = [
        MetricDefinition(
            id=identifier("metric", name, "exact-set-v1"),
            created_at=None,
            name=name,
            meaning="Exact set " + name,
            scorer_revision="exact-set-v1",
            aggregation="micro",
            tenant_id=tenant_id,
        )
        for name in values
    ]
    run = EvalRun(
        target_ref=target_ref,
        target_digest=target_digest,
        dataset_ref=dataset_ref,
        dataset_revision=dataset_revision,
        label_revision=label_revision,
        scorer_revision="exact-set-v1",
        tenant_id=tenant_id,
        run_id=context.run_id if context else None,
        results=tuple(
            MetricResult(
                metric_id=m.id,
                value=values[m.name],
                denominator=len(predicted)
                if m.name == "precision"
                else len(gold)
                if m.name == "recall"
                else len(predicted) + len(gold),
                failures=failures,
            )
            for m in definitions
        ),
        state="partial" if failures else "complete",
    )
    session.event("evaluation.completed", subject_id=run.id, details={"metrics": len(definitions)})
    return LifecycleResult(
        MetadataBundle(records=(*definitions, run)), session.finish(output_ids=[run.id])
    )


class ScoredObservation(Contract):
    """A host-observed score with optional actual governed judge evidence."""

    value: float
    denominator: int = Field(ge=0)
    failures: int = Field(default=0, ge=0)
    provenance: ProvenanceBundle | None = None
    metadata: MetadataBundle | None = None


class EvaluationClient:
    """Versioned host scorers. Call separately for extraction, retrieval and answers.

    Scorers return (value, denominator, failures) or a typed ScoredObservation.
    External/model judges belong in a governed host scorer that records its calls.
    """

    def __init__(self, metrics, *, store=None, authorize=None, sink=None):
        self.metrics, self.store, self.authorize, self.sink = tuple(metrics), store, authorize, sink

    def evaluate(
        self,
        predicted,
        labeled,
        *,
        target_ref,
        target_digest,
        dataset_ref,
        dataset_revision,
        label_revision,
        context,
        category="extraction",
        judge_ref=None,
    ):
        from .errors import SecurityPolicyError

        if category not in {"extraction", "retrieval_evidence", "answer_quality"}:
            raise ValueError("Unknown evaluation category")
        if self.authorize is None or self.authorize("evaluate", target_ref) is not True:
            raise SecurityPolicyError("Evaluation requires current host authority")
        session = AuditSession(context, sink=self.sink)
        observed_records: dict[str, Any] = {}
        observed_edges: dict[ProvenanceEdge, None] = {}
        observed_schema_version: Literal["1.0", "1.1", "1.2"] = "1.0"
        try:
            results: list[MetricResult] = []
            definitions: list[MetricDefinition] = []
            for definition, scorer in self.metrics:
                if definition.tenant_id not in (None, context.tenant_id):
                    raise SecurityPolicyError("Metric crosses tenant scope")
                observed = scorer(predicted, labeled)
                if isinstance(observed, ScoredObservation):
                    observed = ScoredObservation.model_validate(observed.model_dump())
                    if (
                        observed.provenance is not None or observed.metadata is not None
                    ) and self.authorize("import_scorer_evidence", observed) is not True:
                        raise SecurityPolicyError("Scorer evidence access denied")
                    if observed.provenance is not None:
                        session.import_provenance(observed.provenance)
                    if observed.metadata is not None:
                        for record in observed.metadata.records:
                            if record.tenant_id not in (None, context.tenant_id):
                                raise SecurityPolicyError("Scorer metadata crosses tenant scope")
                            if (
                                record.id in observed_records
                                and observed_records[record.id] != record
                            ):
                                raise ConflictError("Immutable scorer metadata conflicts")
                        # Accept an observation's complete metadata batch only
                        # after every record passes scope and immutable-ID checks.
                        observed_records.update((r.id, r) for r in observed.metadata.records)
                        observed_edges.update((edge, None) for edge in observed.metadata.edges)
                        observed_schema_version = max(
                            observed_schema_version, observed.metadata.schema_version
                        )
                    value, denominator, failures = (
                        observed.value,
                        observed.denominator,
                        observed.failures,
                    )
                else:
                    value, denominator, failures = observed
                results.append(
                    MetricResult(
                        metric_id=definition.id,
                        value=value,
                        denominator=denominator,
                        failures=failures,
                    )
                )
                definitions.append(definition)
            run = EvalRun(
                target_ref=target_ref,
                target_digest=target_digest,
                dataset_ref=dataset_ref,
                dataset_revision=dataset_revision,
                label_revision=label_revision,
                scorer_revision=identifier(
                    "scorers", [(d.id, d.scorer_revision) for d in definitions]
                ),
                judge_ref=judge_ref,
                results=tuple(results),
                tenant_id=context.tenant_id,
                run_id=context.run_id,
                operation_id=context.operation_id,
                state="partial" if any(r.failures for r in results) else "complete",
                annotations={"evaluation_category": category},
            )
            imported = dict(observed_records)
            for definition in definitions:
                if definition.id in imported and imported[definition.id] != definition:
                    raise ConflictError("Immutable metric metadata conflicts")
                imported[definition.id] = definition
            if run.id in imported:
                raise ConflictError("Evaluation identity conflicts with scorer metadata")
            metadata = MetadataBundle(
                schema_version=observed_schema_version,
                records=(*imported.values(), run),
                edges=tuple(observed_edges),
            )
            if self.authorize("accept_evaluation", target_ref) is not True:
                raise SecurityPolicyError("Evaluation acceptance denied")
            if self.store:
                self.store.put_bundle(metadata)
            session.event(
                "evaluation.completed",
                subject_id=run.id,
                details={"category": category, "metrics": len(results)},
            )
            return LifecycleResult(metadata, session.finish(output_ids=[run.id]))
        except BaseException as exc:
            session.fail(exc)
            failure_metadata = (
                MetadataBundle(
                    schema_version=observed_schema_version,
                    records=tuple(observed_records.values()),
                    edges=tuple(observed_edges),
                )
                if observed_records or observed_edges
                else None
            )
            if (
                failure_metadata is not None
                and self.authorize("read_evaluation_failure", failure_metadata) is not True
            ):
                raise SecurityPolicyError("Scorer failure evidence access denied") from None
            try:
                # Replace arbitrary scorer exception attributes with only the
                # already validated, authorized observations; never synthesize a run.
                setattr(exc, "metadata", failure_metadata)  # noqa: B010
            except (AttributeError, TypeError):
                pass
            raise
