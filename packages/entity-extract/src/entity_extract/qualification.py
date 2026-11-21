"""Pinned, explicit experiments over SDK results; fixture checks are not qualification.

Models/providers and scorers are always supplied by the host. This module performs
no implicit judging, graph publication, training, or cost estimation.
"""

import asyncio
import inspect
import math
import time
from threading import RLock
from typing import Annotated, Literal

from chunk_embed.client import child_context
from chunk_embed.composition import compose_provenance
from chunk_embed.contracts import Contract
from chunk_embed.documents import ChunkDocument
from chunk_embed.provenance import ExecutionContext, ProvenanceBundle
from pydantic import Field, JsonValue, model_validator

from .config import ExtractionConfig
from .errors import SecurityPolicyError
from .identity import digest, identifier
from .metadata import MetadataBundle, MetricDefinition, MetricResult
from .models import ExtractionResult
from .ontology.models import OntologyBundle

Category = Literal["extraction", "retrieval_evidence", "answer_quality"]
CATEGORIES: tuple[Category, ...] = ("extraction", "retrieval_evidence", "answer_quality")


class LabeledCase(Contract):
    id: str = Field(min_length=1)
    source: ChunkDocument
    labels: dict[Category, JsonValue] = Field(default_factory=dict)
    slices: tuple[str, ...] = ()
    failure_denominators: dict[str, Annotated[int, Field(ge=1)]] = Field(default_factory=dict)
    ontology: OntologyBundle | None = None
    class_uris: tuple[str, ...] | None = None


class QualificationDataset(Contract):
    schema_version: Literal["1.0"] = "1.0"
    id: str = Field(min_length=1)
    revision: str = Field(min_length=1)
    label_revision: str = Field(min_length=1)
    purpose: Literal["fixture", "qualification"] = "fixture"
    label_status: Literal["reviewable", "adjudicated"] = "reviewable"
    review_refs: tuple[str, ...] = ()
    representative_scope_ref: str | None = None
    cases: tuple[LabeledCase, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def identities(self):
        if len({case.id for case in self.cases}) != len(self.cases):
            raise ValueError("Dataset case identities must be unique")
        if self.label_status == "adjudicated" and not self.review_refs:
            raise ValueError("Adjudicated labels require host review references")
        if self.purpose == "qualification" and not self.representative_scope_ref:
            raise ValueError("Qualification requires a reviewed representative scope")
        return self

    @property
    def fingerprint(self):
        return digest(self)


class ProviderIdentity(Contract):
    provider: str
    model: str
    model_revision: str | None = None
    revision_status: Literal["pinned", "reported", "unavailable"] = "unavailable"
    remote: bool | None = None


class ExtractionVariant(Contract):
    id: str = Field(min_length=1)
    revision: str = Field(min_length=1)
    config: ExtractionConfig
    provider: ProviderIdentity
    purpose: Literal["fixture", "model"] = "fixture"

    @classmethod
    def from_client(cls, id, revision, client, *, purpose="fixture"):
        capabilities = client.provider.capabilities
        return cls(
            id=id,
            revision=revision,
            config=client.config,
            provider=ProviderIdentity(
                provider=capabilities.get("provider", type(client.provider).__name__),
                model=client.config.model or capabilities["model"],
                model_revision=capabilities.get("model_revision"),
                revision_status="pinned"
                if capabilities.get("revision_status") == "pinned"
                and capabilities.get("model_revision")
                else "reported"
                if capabilities.get("model_revision")
                else "unavailable",
                remote=capabilities.get("remote"),
            ),
            purpose=purpose,
        )

    @property
    def fingerprint(self):
        return digest(self)


class AcceptanceThreshold(Contract):
    category: Category
    metric_id: str
    value: float
    direction: Literal["higher", "lower"]
    slice: str | None = None


class ThresholdResult(Contract):
    variant_id: str
    threshold: AcceptanceThreshold
    measured: float | None = None
    met: bool | None = None
    reason: Literal["passed", "below_threshold", "above_threshold", "failed_cases", "unassessed"]


class ExperimentObservation(Contract):
    retrieval_evidence: JsonValue | None = None
    answer_quality: JsonValue | None = None
    provenance: ProvenanceBundle | None = None
    metadata: MetadataBundle | None = None


class CaseEvaluation(Contract):
    category: Category
    state: Literal["assessed", "failed", "unassessed"]
    metrics: tuple[MetricResult, ...] = ()
    metadata: MetadataBundle | None = None
    provenance: ProvenanceBundle | None = None
    error_code: str | None = None


class CaseOutcome(Contract):
    case_id: str
    variant_id: str
    source_digest: str
    label_digest: str
    duration_seconds: float = Field(ge=0)
    result: ExtractionResult | None = None
    result_digest: str | None = None
    downstream: ExperimentObservation | None = None
    evaluations: tuple[CaseEvaluation, ...] = ()
    state: Literal["complete", "partial", "failed"] = "complete"
    error_code: str | None = None


class Scorecard(Contract):
    variant_id: str
    category: Category
    slice: str | None = None
    state: Literal["assessed", "partial", "unassessed"]
    cases: int = Field(ge=0)
    labeled_cases: int = Field(ge=0)
    assessed_cases: int = Field(ge=0)
    failed_cases: int = Field(ge=0)
    metrics: tuple[MetricResult, ...] = ()


class ExperimentReport(Contract):
    schema_version: Literal["1.0"] = "1.0"
    id: str
    comparison_id: str
    dataset_digest: str
    dataset_id: str
    dataset_revision: str
    label_revision: str
    label_status: Literal["reviewable", "adjudicated"]
    review_refs: tuple[str, ...]
    representative_scope_ref: str | None = None
    catalog_durable: bool = False
    metric_definitions: tuple[MetricDefinition, ...] = ()
    judge_refs: dict[Category, str] = Field(default_factory=dict)
    observer_revision: str | None = None
    usage_totals: dict[str, int | float] = Field(default_factory=dict)
    usage_complete: bool = False
    usage_scope: Literal["extraction_only"] = "extraction_only"
    variants: tuple[ExtractionVariant, ...]
    outcomes: tuple[CaseOutcome, ...]
    scorecards: tuple[Scorecard, ...]
    duration_seconds: float = Field(ge=0)
    context: ExecutionContext
    scope: Literal["fixture_mechanics", "declared_representative_scope"]
    qualified: bool = False
    threshold_results: tuple[ThresholdResult, ...] = ()
    qualification_gaps: tuple[str, ...] = ()


class ExperimentPin(Contract):
    scope: str | None
    kind: Literal["dataset", "sources", "labels", "variant", "metric"]
    id: str
    revision: str
    sha256: str = Field(pattern="^[0-9a-f]{64}$")


class MemoryExperimentCatalog:
    """Atomic immutable pin registry; process-local, explicitly nondurable.

    Hosts can supply a durable adapter with the same pin_many contract. The host
    must reject a changed digest for a previously pinned scoped identity.
    """

    durable = False

    def __init__(self):
        self._pins: dict[tuple[str | None, str, str, str], str] = {}
        self._lock = RLock()

    def pin_many(self, pins):
        with self._lock:
            proposed: dict[tuple[str | None, str, str, str], str] = {}
            for original in pins:
                pin = ExperimentPin.model_validate(original.model_dump())
                key = (pin.scope, pin.kind, pin.id, pin.revision)
                if (
                    self._pins.get(key, pin.sha256) != pin.sha256
                    or proposed.get(key, pin.sha256) != pin.sha256
                ):
                    raise ValueError("Immutable experiment pin changed; create a new revision")
                proposed[key] = pin.sha256
            self._pins.update(proposed)


class ExperimentRunner:
    """Run ordered cases for explicitly pinned clients and category scorers."""

    def __init__(
        self,
        clients,
        *,
        evaluators=None,
        authorize=None,
        observer=None,
        observer_revision=None,
        judge_refs=None,
        catalog=None,
    ):
        self.clients = dict(clients)
        self.evaluators = dict(evaluators or {})
        if not set(self.evaluators).issubset(CATEGORIES):
            raise ValueError("Unknown evaluation category")
        self.authorize = authorize
        if observer is not None and not observer_revision:
            raise ValueError("Downstream observers require an explicit pinned revision")
        self.observer, self.judge_refs = observer, dict(judge_refs or {})
        self.observer_revision = observer_revision
        self.catalog = catalog if catalog is not None else MemoryExperimentCatalog()

    def _check(self, action, target):
        if self.authorize is None or self.authorize(action, target) is not True:
            raise SecurityPolicyError("Experiment requires current host authority")

    def _variant(self, variant):
        actual = ExtractionVariant.from_client(
            variant.id, variant.revision, self.clients[variant.id], purpose=variant.purpose
        )
        if actual != variant:
            raise ValueError("Extraction variant differs from the configured client")

    def run(self, dataset, variants, *, context=None, thresholds=()):
        return asyncio.run(self.arun(dataset, variants, context=context, thresholds=thresholds))

    async def arun(self, dataset, variants, *, context=None, thresholds=()):
        started = time.monotonic()
        dataset = QualificationDataset.model_validate_json(dataset.model_dump_json())
        variants = tuple(
            ExtractionVariant.model_validate_json(v.model_dump_json()) for v in variants
        )
        context = context or ExecutionContext()
        if not variants or len({v.id for v in variants}) != len(variants):
            raise ValueError("Experiments require unique, nonempty extraction variants")
        self._check("experiment", dataset)
        thresholds = tuple(AcceptanceThreshold.model_validate(t.model_dump()) for t in thresholds)
        for threshold in thresholds:
            threshold_definitions = [
                d
                for d, _ in getattr(self.evaluators.get(threshold.category), "metrics", ())
                if d.id == threshold.metric_id
            ]
            if (
                not threshold_definitions
                or threshold_definitions[0].direction != threshold.direction
            ):
                raise ValueError("Threshold must identify a metric with the same direction")
        for variant in variants:
            self._variant(variant)
        definitions: dict[str, MetricDefinition] = {}
        for evaluator in self.evaluators.values():
            if len({d.id for d, _ in evaluator.metrics}) != len(evaluator.metrics):
                raise ValueError("Metric definitions must be unique per category")
            for definition, _ in evaluator.metrics:
                if definition.id in definitions and definitions[definition.id] != definition:
                    raise ValueError("Metric definition ID conflicts across categories")
                if definition.tenant_id not in (None, context.tenant_id):
                    raise SecurityPolicyError("Experiment metric crosses tenant scope")
                definitions[definition.id] = definition
        pins = [
            ExperimentPin(
                scope=context.tenant_id,
                kind="dataset",
                id=dataset.id,
                revision=identifier("dataset-revisions", dataset.revision, dataset.label_revision),
                sha256=dataset.fingerprint,
            ),
            ExperimentPin(
                scope=context.tenant_id,
                kind="sources",
                id=dataset.id,
                revision=dataset.revision,
                sha256=digest(
                    [
                        (c.id, c.source, c.ontology, c.class_uris, c.slices, c.failure_denominators)
                        for c in dataset.cases
                    ]
                ),
            ),
            ExperimentPin(
                scope=context.tenant_id,
                kind="labels",
                id=dataset.id,
                revision=dataset.label_revision,
                sha256=digest(
                    [
                        [(c.id, c.labels) for c in dataset.cases],
                        dataset.label_status,
                        dataset.review_refs,
                    ]
                ),
            ),
            *(
                ExperimentPin(
                    scope=context.tenant_id,
                    kind="variant",
                    id=v.id,
                    revision=v.revision,
                    sha256=v.fingerprint,
                )
                for v in variants
            ),
            *(
                ExperimentPin(
                    scope=context.tenant_id,
                    kind="metric",
                    id=d.id,
                    revision=d.scorer_revision,
                    sha256=digest(d),
                )
                for evaluator in self.evaluators.values()
                for d, _ in evaluator.metrics
            ),
        ]
        await asyncio.to_thread(self.catalog.pin_many, pins)
        outcomes = []
        for variant in variants:
            for case in dataset.cases:
                self._variant(variant)
                self._check("read_case", case)
                before = time.monotonic()
                try:
                    result = await self.clients[variant.id].aextract(
                        case.source,
                        ontology=case.ontology,
                        class_uris=case.class_uris,
                        context=child_context(context),
                    )
                except SecurityPolicyError:
                    raise
                except Exception:
                    outcomes.append(
                        CaseOutcome(
                            case_id=case.id,
                            variant_id=variant.id,
                            source_digest=digest(case.source),
                            label_digest=digest(case.labels),
                            duration_seconds=time.monotonic() - before,
                            state="failed",
                            error_code="extraction_failed",
                            evaluations=tuple(
                                CaseEvaluation(
                                    category=category,
                                    state="failed"
                                    if category in self.evaluators and category in case.labels
                                    else "unassessed",
                                    error_code="extraction_failed",
                                )
                                for category in CATEGORIES
                            ),
                        )
                    )
                    continue
                self._variant(variant)
                resolved = ExtractionConfig.model_validate(
                    {key: result.resolved_config[key] for key in ExtractionConfig.model_fields}
                )
                if resolved != variant.config or result.model not in {
                    variant.provider.model,
                    *variant.config.response_model_aliases,
                }:
                    raise ValueError("SDK result differs from the pinned extraction variant")
                downstream = None
                downstream_error = None
                if self.observer:
                    self._check("observe_case", case)
                    try:
                        if inspect.iscoroutinefunction(self.observer):
                            observed = await self.observer(case, result)
                        else:
                            observed = await asyncio.to_thread(self.observer, case, result)
                        downstream = ExperimentObservation.model_validate(observed)
                    except SecurityPolicyError:
                        raise
                    except Exception:
                        downstream_error = "observation_failed"
                evaluations = []
                for category in CATEGORIES:
                    evaluator = self.evaluators.get(category)
                    predicted = (
                        result
                        if category == "extraction"
                        else (getattr(downstream, category) if downstream else None)
                    )
                    if (
                        evaluator is not None
                        and category in case.labels
                        and category != "extraction"
                        and downstream_error
                    ):
                        evaluations.append(
                            CaseEvaluation(
                                category=category, state="failed", error_code=downstream_error
                            )
                        )
                        continue
                    if evaluator is None or category not in case.labels or predicted is None:
                        evaluations.append(CaseEvaluation(category=category, state="unassessed"))
                        continue
                    self._check("evaluate_case", case)
                    evaluation_context = child_context(context)
                    try:
                        evaluation = await asyncio.to_thread(
                            evaluator.evaluate,
                            predicted,
                            case.labels[category],
                            target_ref=result.id
                            if category == "extraction"
                            else identifier(
                                "experiment-observation", result.id, category, digest(predicted)
                            ),
                            target_digest=digest(predicted),
                            dataset_ref=dataset.id,
                            dataset_revision=dataset.revision,
                            label_revision=dataset.label_revision,
                            category=category,
                            judge_ref=self.judge_refs.get(category),
                            context=evaluation_context,
                        )
                    except SecurityPolicyError:
                        raise
                    except Exception as exc:
                        provenance = getattr(exc, "provenance", None)
                        if isinstance(provenance, ProvenanceBundle):
                            if (
                                provenance.context != evaluation_context
                                or provenance.status not in {"failed", "cancelled"}
                            ):
                                raise SecurityPolicyError(
                                    "Invalid evaluation failure scope"
                                ) from None
                            # Revalidate immutable copies, identity conflicts and every
                            # imported producer's tenant before current host access.
                            provenance = compose_provenance(provenance)
                            self._check("read_evaluation_failure", provenance)
                        else:
                            provenance = None
                        metadata = getattr(exc, "metadata", None)
                        if isinstance(metadata, MetadataBundle):
                            metadata = MetadataBundle.model_validate(metadata.model_dump())
                            if provenance is None or any(
                                record.tenant_id not in (None, evaluation_context.tenant_id)
                                for record in metadata.records
                            ):
                                raise SecurityPolicyError(
                                    "Invalid evaluation metadata scope"
                                ) from None
                            self._check("read_evaluation_failure", metadata)
                        else:
                            metadata = None
                        evaluations.append(
                            CaseEvaluation(
                                category=category,
                                state="failed",
                                error_code="evaluation_failed",
                                provenance=provenance,
                                metadata=metadata,
                            )
                        )
                        continue
                    evaluations.append(
                        CaseEvaluation(
                            category=category,
                            state="assessed",
                            metrics=evaluation.records[-1].results,
                            metadata=evaluation.metadata,
                            provenance=evaluation.provenance,
                        )
                    )
                self._check("accept_case", case)
                incomplete = result.state != "complete" or any(
                    e.state == "failed" or any(m.failures for m in e.metrics) for e in evaluations
                )
                outcomes.append(
                    CaseOutcome(
                        state="partial" if incomplete else "complete",
                        error_code="case_incomplete" if incomplete else None,
                        case_id=case.id,
                        variant_id=variant.id,
                        source_digest=digest(case.source),
                        label_digest=digest(case.labels),
                        duration_seconds=time.monotonic() - before,
                        result=result,
                        result_digest=digest(result),
                        downstream=downstream,
                        evaluations=tuple(evaluations),
                    )
                )
        scorecards = []
        for variant in variants:
            for slice_name in (None, *sorted({s for case in dataset.cases for s in case.slices})):
                cases = [c for c in dataset.cases if slice_name is None or slice_name in c.slices]
                case_ids = {case.id for case in cases}
                rows = [o for o in outcomes if o.variant_id == variant.id and o.case_id in case_ids]
                for category in CATEGORIES:
                    evaluated = [
                        e
                        for row in rows
                        for e in row.evaluations
                        if e.category == category and e.state == "assessed"
                    ]
                    failed = [
                        row
                        for row in rows
                        if any(
                            e.category == category and e.state == "failed" for e in row.evaluations
                        )
                    ]
                    category_failures = sum(
                        any(
                            e.category == category
                            and (
                                e.state == "failed"
                                or (
                                    e.state == "assessed"
                                    and (
                                        (row.result is not None and row.result.state != "complete")
                                        or any(m.failures for m in e.metrics)
                                    )
                                )
                            )
                            for e in row.evaluations
                        )
                        for row in rows
                    )
                    partial_sources = sum(
                        row.result is not None
                        and row.result.state != "complete"
                        and any(
                            e.category == category
                            and e.state == "assessed"
                            and not any(m.failures for m in e.metrics)
                            for e in row.evaluations
                        )
                        for row in rows
                    )
                    metrics = []
                    for definition, _ in getattr(self.evaluators.get(category), "metrics", ()):
                        values = [
                            m for e in evaluated for m in e.metrics if m.metric_id == definition.id
                        ]
                        failed_denominator = sum(
                            next(
                                case for case in cases if case.id == row.case_id
                            ).failure_denominators.get(definition.id, 1)
                            for row in failed
                        )
                        denominator = sum(v.denominator for v in values) + failed_denominator
                        if values or failed:
                            metrics.append(
                                MetricResult(
                                    metric_id=definition.id,
                                    value=(
                                        sum(v.value * v.denominator for v in values) / denominator
                                        if denominator
                                        else 0.0
                                    )
                                    if definition.aggregation == "micro"
                                    else sum(v.value for v in values)
                                    if definition.aggregation in {"sum", "count"}
                                    else sum(v.value for v in values) / (len(values) + len(failed)),
                                    denominator=denominator,
                                    failures=sum(v.failures for v in values)
                                    + len(failed)
                                    + partial_sources,
                                )
                            )
                    scorecards.append(
                        Scorecard(
                            variant_id=variant.id,
                            category=category,
                            slice=slice_name,
                            state="partial"
                            if category_failures
                            else "assessed"
                            if evaluated
                            else "unassessed",
                            cases=len(cases),
                            labeled_cases=sum(category in c.labels for c in cases),
                            assessed_cases=len(evaluated),
                            failed_cases=category_failures,
                            metrics=tuple(metrics),
                        )
                    )
        threshold_results = []
        for variant in variants:
            for threshold in thresholds:
                card = next(
                    (
                        c
                        for c in scorecards
                        if c.variant_id == variant.id
                        and c.category == threshold.category
                        and c.slice == threshold.slice
                    ),
                    None,
                )
                measured = (
                    next((m for m in card.metrics if m.metric_id == threshold.metric_id), None)
                    if card
                    else None
                )
                if measured is None or measured.denominator == 0:
                    threshold_results.append(
                        ThresholdResult(
                            variant_id=variant.id, threshold=threshold, reason="unassessed"
                        )
                    )
                    continue
                met = (
                    measured.value >= threshold.value
                    if threshold.direction == "higher"
                    else measured.value <= threshold.value
                )
                failure_count = (card.failed_cases if card else 0) or measured.failures
                threshold_results.append(
                    ThresholdResult(
                        variant_id=variant.id,
                        threshold=threshold,
                        measured=measured.value,
                        met=bool(met and not failure_count),
                        reason="failed_cases"
                        if failure_count
                        else "passed"
                        if met
                        else "below_threshold"
                        if threshold.direction == "higher"
                        else "above_threshold",
                    )
                )
        gaps = []
        if dataset.purpose != "qualification":
            gaps.append("fixture_dataset")
        if dataset.label_status != "adjudicated":
            gaps.append("labels_not_adjudicated")
        if any(v.purpose == "fixture" for v in variants):
            gaps.append("fixture_variants")
        if any(
            not v.provider.model_revision or v.provider.model_revision == "unavailable"
            for v in variants
        ):
            gaps.append("model_revision_unavailable")
        if any(v.provider.revision_status != "pinned" for v in variants):
            gaps.append("model_revision_not_pinned")
        if not thresholds:
            gaps.append("thresholds_missing")
        if any(t.met is not True for t in threshold_results):
            gaps.append("thresholds_unmet")
        if any(
            o.state != "complete" or any(m.failures for e in o.evaluations for m in e.metrics)
            for o in outcomes
        ):
            gaps.append("case_failures")
        usage_totals: dict[str, int | float] = {}
        usage_complete = bool(outcomes)
        usage_keys = {key for o in outcomes if o.result for key in o.result.usage}
        for outcome in outcomes:
            usage = outcome.result.usage if outcome.result else {}
            if not usage or set(usage) != usage_keys or outcome.state != "complete":
                usage_complete = False
            for key, value in usage.items():
                if (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(value)
                    or value < 0
                ):
                    raise ValueError("Experiment usage must be finite and nonnegative")
                usage_totals[key] = usage_totals.get(key, 0) + value
        self._check("accept_experiment", dataset)
        return ExperimentReport(
            id=identifier("experiment", context.run_id),
            comparison_id=identifier(
                "experiment-comparison",
                dataset,
                variants,
                thresholds,
                self.observer_revision,
                [
                    (category, [d for d, _ in evaluator.metrics], self.judge_refs.get(category))
                    for category, evaluator in sorted(self.evaluators.items())
                ],
            ),
            dataset_digest=dataset.fingerprint,
            dataset_id=dataset.id,
            dataset_revision=dataset.revision,
            label_revision=dataset.label_revision,
            label_status=dataset.label_status,
            review_refs=dataset.review_refs,
            representative_scope_ref=dataset.representative_scope_ref,
            catalog_durable=bool(getattr(self.catalog, "durable", False)),
            metric_definitions=tuple(definitions.values()),
            judge_refs=self.judge_refs,
            observer_revision=self.observer_revision,
            usage_totals=usage_totals,
            usage_complete=usage_complete,
            variants=variants,
            outcomes=tuple(outcomes),
            scorecards=tuple(scorecards),
            duration_seconds=time.monotonic() - started,
            context=context,
            scope="fixture_mechanics"
            if dataset.purpose == "fixture" or any(v.purpose == "fixture" for v in variants)
            else "declared_representative_scope",
            qualified=not gaps,
            qualification_gaps=tuple(gaps),
            threshold_results=tuple(threshold_results),
        )
