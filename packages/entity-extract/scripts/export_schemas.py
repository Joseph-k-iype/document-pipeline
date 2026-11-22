"""Generate explicit public extraction schemas without optional engines or I/O."""

import argparse
import json
from pathlib import Path

from entity_extract.checkpoints import AcceptedWindow, AdmittedSource
from entity_extract.config import ExtractionConfig
from entity_extract.evaluation import ScoredObservation
from entity_extract.incremental import (
    ChangeProposal,
    IncrementalPlan,
    IncrementalResult,
    SectionMapping,
    SourceRange,
    WindowDecision,
)
from entity_extract.materialization import (
    BatchManifest,
    PlanAbandonment,
    PlanReconciliation,
    WritePlan,
)
from entity_extract.metadata import (
    METADATA_TYPES,
    LegacyRunIssue,
    LegacyStoreKeyMap,
    LegacyUserFeedback,
    MetadataBundle,
    RunIssue,
    StoreKeyMap,
    UserFeedback,
)
from entity_extract.models import ActionOutput, AssessmentOutput, ExtractionResult, ModelOutput
from entity_extract.ontology.models import OntologyBundle, ValidationReport
from entity_extract.ontology.product_schema import ProductSchema, ResolvedProductSchema
from entity_extract.projections import (
    CanonicalMapping,
    EntityNeighborhood,
    EvidenceMapping,
    EvidenceProjection,
    GraphRAGEntityRow,
    GraphRAGExport,
    GraphRAGRelationshipRow,
    GraphRAGTables,
    GraphRAGTextUnitRow,
    NeighborhoodLimits,
    ProjectionStatus,
)
from entity_extract.qualification import (
    AcceptanceThreshold,
    CaseEvaluation,
    CaseOutcome,
    ExperimentObservation,
    ExperimentPin,
    ExperimentReport,
    ExtractionVariant,
    LabeledCase,
    ProviderIdentity,
    QualificationDataset,
    Scorecard,
    ThresholdResult,
)
from entity_extract.semantic import ClaimContext, FieldSupport
from entity_extract.source_review import (
    ConflictJudgments,
    CoverageSelection,
    Decisions,
    Issues,
    ReviewConfig,
)
from entity_extract.structured.contracts import SemanticReport
from entity_extract.structured.evaluation import ReferenceCase

# Wire-type filenames retain their historical public spelling. Named contracts
# disambiguate old 1.0 payloads from canonical shared observation contracts.
PUBLIC_MODELS = (
    OntologyBundle,
    ValidationReport,
    ProductSchema,
    ResolvedProductSchema,
    ClaimContext,
    FieldSupport,
    SemanticReport,
    ReferenceCase,
    ConflictJudgments,
    ReviewConfig,
    Decisions,
    CoverageSelection,
    Issues,
    ExtractionConfig,
    BatchManifest,
    WritePlan,
    PlanAbandonment,
    PlanReconciliation,
    ExtractionResult,
    ModelOutput,
    MetadataBundle,
    ActionOutput,
    AssessmentOutput,
    UserFeedback,
    RunIssue,
    StoreKeyMap,
    LegacyUserFeedback,
    LegacyRunIssue,
    LegacyStoreKeyMap,
    AdmittedSource,
    AcceptedWindow,
    ScoredObservation,
    SourceRange,
    SectionMapping,
    WindowDecision,
    ChangeProposal,
    IncrementalPlan,
    IncrementalResult,
    LabeledCase,
    QualificationDataset,
    ProviderIdentity,
    ExtractionVariant,
    AcceptanceThreshold,
    ThresholdResult,
    ExperimentObservation,
    CaseEvaluation,
    CaseOutcome,
    Scorecard,
    ExperimentReport,
    ExperimentPin,
    EvidenceProjection,
    GraphRAGEntityRow,
    GraphRAGRelationshipRow,
    GraphRAGTextUnitRow,
    GraphRAGTables,
    CanonicalMapping,
    EvidenceMapping,
    GraphRAGExport,
    ProjectionStatus,
    NeighborhoodLimits,
    EntityNeighborhood,
)


def export(root):
    output = Path(root) / "entity_extract"
    output.mkdir(parents=True, exist_ok=True)
    models = {**METADATA_TYPES, **{model.__name__: model for model in PUBLIC_MODELS}}
    for name, model in models.items():
        schema = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            **model.model_json_schema(),
        }
        (output / (name + ".json")).write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default=str(Path(__file__).resolve().parents[1] / "schemas"))
    export(parser.parse_args().output)
