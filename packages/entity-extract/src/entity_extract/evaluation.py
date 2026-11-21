"""Deterministic labeled-set evaluation; no model-generated gold or provider calls."""

from chunk_embed.audit import AuditSession
from chunk_embed.provenance import ExecutionContext

from .identity import identifier
from .lifecycle import LifecycleResult
from .metadata import EvalRun, MetadataBundle, MetricDefinition, MetricResult
from .storage import revision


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


class EvaluationClient:
    """Versioned host scorers. Call separately for extraction, retrieval and answers.

    Scorers return (value, denominator, failures), not unrestricted judgment text.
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
        try:
            results, definitions = [], []
            for definition, scorer in self.metrics:
                if definition.tenant_id not in (None, context.tenant_id):
                    raise SecurityPolicyError("Metric crosses tenant scope")
                value, denominator, failures = scorer(predicted, labeled)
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
            metadata = MetadataBundle(records=(*definitions, run))
            if self.authorize("accept_evaluation", target_ref) is not True:
                raise SecurityPolicyError("Evaluation acceptance denied")
            if self.store:
                for record in metadata.records:
                    self.store.put(record, expected_revision=revision(record) - 1)
            session.event(
                "evaluation.completed",
                subject_id=run.id,
                details={"category": category, "metrics": len(results)},
            )
            return LifecycleResult(metadata, session.finish(output_ids=[run.id]))
        except BaseException as exc:
            session.fail(exc)
            raise
