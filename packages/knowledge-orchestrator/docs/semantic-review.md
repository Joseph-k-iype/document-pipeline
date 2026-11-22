# Reviewing and correcting a knowledge product

An exact quotation proves that some text was copied. It does not prove that the
entity boundary, subject, relation, polarity, theorem scope, or reported quantity
is correct. `verify_product` checks source fidelity and reproducible mechanics;
semantic review adds explicit source-bound decisions and a separate candidate
knowledge view. Install `knowledge-orchestrator[product]` for these interfaces.

## Review workflow

1. Verify the original product against its original source directory.
2. Read the original PDFs, including table headers, surrounding paragraphs,
   theorem hypotheses, figures, appendices and limitations. Inspect a rendered
   page when text extraction loses layout or mathematical notation.
3. Decide **every original entity and assertion**. Retain well-supported local
   mentions and statements. Exclude malformed surfaces, wrong types, reversed
   relations, unsupported comparisons and statements that lose essential scope.
   Exclude dependent claims when an endpoint is excluded.
4. Check each page for missing important facts. Add complete source statements
   with exact spans and reasons. Preserve reported attribution and conditions;
   do not invent a corrected value when two parts of the source disagree.
5. Export amendments to a new destination, verify them, and consume the effective
   knowledge view. Keep the original capture and source-processing receipts.

`apply_product_review` applies **host-supplied decisions**. It makes no
model requests, reads no `.env`, and does not automatically adjudicate semantics.
An automated reviewer can suggest decisions, but a same-model support verdict
alone is a poor safeguard against the extraction model's errors.

```python
import json
from pathlib import Path

from knowledge_orchestrator.products import (
    ProductReview,
    apply_product_review,
    load_product_extractions,
    verify_product,
)

review = ProductReview.model_validate_json(Path("review.json").read_text())
manifest = apply_product_review(
    ".products/original",
    ".products/reviewed",
    review=review,
)
report = verify_product(".products/reviewed", source_dir="documents")
for extraction in load_product_extractions(".products/reviewed"):
    print(extraction.document.document_id, len(extraction.assertions))
print(json.dumps(report["review"], indent=2))
```

`load_product_extractions` verifies the bundle before loading it. On a reviewed
bundle it returns `knowledge_view.extraction`; on an ordinary bundle it returns
the original extraction. This avoids accidentally consuming the uncorrected
execution result after amendments have been applied.

## Review document

`ProductReview` is a Pydantic model. Use `ProductReview.model_json_schema()` to
obtain its complete wire schema. Unknown fields are rejected.

| Field | Contract |
| --- | --- |
| `id`, `reviewer` | Explicit review execution and actor identities. The reviewer must satisfy the audit SDK's opaque actor identifier contract. |
| `reviewed_at` | Timestamp with an explicit timezone. |
| `method` | `model_assisted_source_review`; this is not a human-verification or publication-approval assertion. |
| `model` | Identity of the model used to assist the review. The amendment producer itself is `host/source-review`. |
| `limitations` | Nonempty list stating reviewed scope and remaining uncertainty. |
| `documents` | Exactly one review per original document; duplicates, omissions and extras fail. |

Each document binds `document_id`, `original_result_id`, and `original_sha256`
(the hash of the original `extraction.json` bytes). This prevents stale decisions
from being applied to another extraction. `reviewed_pages` must list every
page represented by the original source blocks once. Unpaginated text documents
use an empty page list, with complete entity/assertion decisions still required.

`entities` and `claims` each contain one `{id, action, reason}` decision per
original item. `action` is `retain` or `exclude`. A reason is mandatory. Entity
exclusion does not silently remove claims: the host must exclude dependent
claims explicitly so the review records that decision.

`entity_additions` add or replace entity records using `label`, `kind`, exact
`evidence` spans and `reason`. Labels must appear verbatim in their evidence.
Retagging produces new content-bound identities; original identities are never
rewritten. Repeated labels in distinct mathematical scopes are not automatically
merged. Existing SDK identity semantics remain mention-based.

`additions` contain `subject`, optional `subject_kind` (default `source-topic`),
`predicate`, `literal`, optional `attribution`, exact `evidence`, and `reason`.
Predicates use `urn:knowledge-docs:open:property:<slug>`. Each evidence span has
`block_id`, `start`, `end`, `quote`, and the original block's `evidence_refs`.

Subject surfaces, literals and attribution must occur in the supplied original
spans. Include a separate title or author span when a statement on another page
needs that subject. Prefer a complete theorem or a table with its headers over
an isolated conclusion or number. Source-reported claims can use an explicit
source title as attribution and a `reports-*` predicate. They remain candidate
assertions and do not independently establish the source's scientific truth.

`source_issues` contain `{page, description}` observations. Use these for source
contradictions, missing aggregation details, text/visual differences, and image
content the parser cannot represent. They document uncertainty rather than
silently correcting the author's source or asserting an unsupported graph fact.

## Export and provenance

The exporter copies the verified original bundle and preserves the original
`extraction.json`, `graphrag.json`, evaluation, orchestration captures, lineage,
source bytes and acknowledgement receipts. It adds:

- `semantic-review.json`: the complete review, decisions, reasons and additions.
- `review-audit.json`: evaluation audit records for amended results.
- Per-document `reviewed-extraction.json`, `reviewed-graphrag.json`, and
  `reviewed-evaluation.json`.
- Per-document manifest `knowledge_view` paths and a root `semantic_review` path.

Amended result identities bind the original result, full review and new content.
Their provenance identifies the review run and points to the original run and
provenance manifest. New `KGRun` metadata names the original extraction as input
and the reviewed extraction as output. Original graph-node/edge metadata stays
in the original result. The review does not fabricate another remote extraction
or a new source acknowledgement.

`verify_product` reconstructs each amended result from the original and review,
checks exact source spans, GraphRAG round trips, evaluation snapshots, evaluation
scores and review lineage. Rehashing a substituted amended result or score is
insufficient to pass. Its original `documents` counts still describe the recorded
processing run; `review.documents` reports effective counts and amendment totals.

A reviewed bundle returns `semantic_quality='model_assisted_review_with_known_limits'`,
`recall='not_exhaustive'`, and `publication_approval='unassessed'`. These labels
record review work without inventing a gold-dataset precision/recall score.
Window processing coverage remains a processing metric, not semantic completeness.

## Failures and limits

Nonempty destinations, overlapping source/output trees, previously reviewed input
bundles, stale source bindings, incomplete decisions, missing pages, dangling
endpoints and ungrounded additions fail. Validation runs before copying the
product where possible. A failed export has no success manifest; preserve or
remove that partial destination before retrying. The source bundle is untouched.
Apply a revised review to the original bundle in another destination rather than
stacking amendments whose original semantics are unclear.

This filesystem helper inherits the product export's process-local and local-file
trust boundaries. It does not supply durable review queues, publication,
canonical entity resolution, a human annotation service, or formal verification
of mathematical proofs. Use representative expert-reviewed reference datasets
with `knowledge-eval` when precision/recall estimates are required.

## Automatic generation of reviews

The [automatic quality profile](automatic-quality.md) generates source-bound
decisions and coverage additions inside `create_product`. It performs provider
calls with explicit consent, records their responses, and applies the same
amendment contracts before acknowledgement. The explicit amendment API above
remains available for separately supplied reviews.
