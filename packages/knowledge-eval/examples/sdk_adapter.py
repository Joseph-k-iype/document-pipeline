"""Evaluate a saved SDK extraction without rerunning extraction."""

import argparse
from pathlib import Path

from entity_extract.knowledge_evaluation import from_extraction
from entity_extract.models import ExtractionResult
from knowledge_eval import (
    EvaluationCase,
    EvaluationContext,
    EvaluationSuite,
    KnowledgeEvaluator,
    export_report,
)
from knowledge_eval.builtin import processing_coverage, reference_integrity, source_span_fidelity


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("extraction_json")
    parser.add_argument("--output")
    args = parser.parse_args()
    result = ExtractionResult.model_validate_json(
        Path(args.extraction_json).read_text(encoding="utf-8")
    )
    original = result.provenance.context
    context = EvaluationContext(
        tenant_id=original.tenant_id,
        workspace_id=original.workspace_id,
        corpus_id=original.corpus_id,
        parent_run_id=original.run_id,
    )
    report = KnowledgeEvaluator(
        EvaluationSuite(
            metrics=(reference_integrity(), source_span_fidelity(), processing_coverage())
        )
    ).evaluate(
        [EvaluationCase(id="saved-extraction", snapshot=from_extraction(result))], context=context
    )
    print(
        f"status={report.status} metrics={len(report.aggregates)} completeness={report.provenance.completeness}"
    )
    if args.output:
        export_report(report, args.output)


if __name__ == "__main__":
    main()
