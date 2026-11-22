"""Independent knowledge evaluation. No models, databases or network on import."""

from .comparison import ComparisonResult, compare
from .contracts import (
    Claim,
    Entity,
    EvaluationCase,
    EvidenceSpan,
    KnowledgeSnapshot,
    MetricDefinition,
    MetricObservation,
    OntologyConstraints,
    ProcessingCoverage,
    ReferenceKnowledge,
    SourceBlock,
    Threshold,
)
from .evaluator import EvaluationCancelled, EvaluationDenied, KnowledgeEvaluator
from .export import export_report, load_report
from .metrics import EvaluationSuite, FunctionMetric, Metric
from .provenance import EvaluationContext, EvaluationProvenance
from .report import EvaluationReport

__version__ = "0.1.0"
__all__ = [
    "Claim",
    "Entity",
    "EvaluationCase",
    "EvidenceSpan",
    "KnowledgeSnapshot",
    "MetricDefinition",
    "MetricObservation",
    "OntologyConstraints",
    "ProcessingCoverage",
    "ReferenceKnowledge",
    "SourceBlock",
    "Threshold",
    "EvaluationCancelled",
    "EvaluationDenied",
    "KnowledgeEvaluator",
    "EvaluationSuite",
    "FunctionMetric",
    "Metric",
    "EvaluationContext",
    "EvaluationProvenance",
    "EvaluationReport",
    "ComparisonResult",
    "compare",
    "export_report",
    "load_report",
]
