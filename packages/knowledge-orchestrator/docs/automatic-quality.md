# Automatic source review in the live product journey

The recommended live profile performs source capture, layout parsing, chunking,
embedding, extraction, source review and export in one `create_product` call.
It does not read a corpus-specific correction file. The original processing
outputs remain immutable evidence; `load_product_extractions` returns the
corrected effective view.

```python
from knowledge_orchestrator.products import (
    KnowledgeProductConfig,
    create_product,
    load_product_extractions,
    verify_product,
)

config = KnowledgeProductConfig.from_env(".env")
create_product("documents", ".products/research", config=config, allow_remote=True)
verification = verify_product(".products/research", source_dir="documents")
for result in load_product_extractions(".products/research"):
    print(result.document.document_id, len(result.entities), len(result.assertions))
```

## Installation and explicit configuration

Install `knowledge-orchestrator[product]`. The product extra includes the parser's
`layout` extra and existing HTTP providers. For image OCR, install local Tesseract
English traineddata; for example, `brew install tesseract` on macOS. No OCR or
parser service starts, and OCR does not send images to a remote provider.
`ocr_tessdata_path` can point to an explicit traineddata directory.

`KnowledgeProductConfig.from_env` now selects:

- PyMuPDF layout parsing, with geometric math-script normalization and image OCR.
- Explicit local evaluation of the layout adapter (`require_qualified=False`) and
  preservation of partial-quality findings (`allow_partial=True`). These settings
  do not manufacture a production qualification receipt.
- Schema-enforced generation limits of 24 entities and 12 claims per extraction
  window, with a 24,000-token response ceiling. Missing material is recovered by
  the separate source-coverage pass.
- The bounded joint extraction profile, with source-catalog evidence and broader
  document budgets for layout output.
- `automatic_review={}`, enabling the default automatic review configuration.

A manually constructed `KnowledgeProductConfig` defaults to `parser={}` and
`automatic_review=None` for compatibility. Select `automatic_review={}` explicitly
to enable review; `None` disables it. The checked-in live JSON example shows the
complete recommended configuration. `parser` is a `ParserConfig` mapping;
`automatic_review` is an `entity_extract.source_review.ReviewConfig` mapping.

Remote review uses the explicitly configured completion provider/model and the
same environment credential contract as extraction. `allow_remote=True` is
required. Review adds provider requests and has its own finite budget per document.
The offline fixture example does not enable this live profile or require OCR.

## Root causes addressed

### PDF content and context

The plain-text PDF engine remains available. The layout profile retains source
paragraphs, region references and structured tables with cells and headers.
`preserve_math_scripts=True` groups geometric superscript/subscript spans into
explicit canonical text such as `2^(n+1)` and `q_(n+1)`, rather than flattening
exponents into digits. Original engine text remains in `raw_text`, original PDF
bytes remain captured, and evidence offsets refer to the canonical block text.
This is a documented transformation, not a claim that the PDF contains literal
caret characters.

`ocr_images=True` recovers text from embedded image content, including image-only
prompts. OCR adds `ocr_text_requires_review` findings; it is not an interpretation
or proof of a diagram. Findings survive in the product's source issues.

### Window and wire budgets

Windowing avoids splitting ordinary words that fit in a fresh window. Joint
extraction also measures the serialized provider request, including JSON escaping,
block IDs, quote catalogs, schemas and the configured response reservation.
Oversized windows are divided before provider calls. Output-array limits are
also applied to the provider schema, preventing uncontrolled generation from
reaching the response token ceiling before local candidate validation. Every source character and
original offset is preserved; impossible units or excessive window counts fail
before those requests are sent. The per-attempt runtime check still enforces the
actual request budget, including later ontology/context additions.

### Entity and relation semantics

Extraction instructions now distinguish author groups from people, applied
functor objects from functors, and publication titles from model names. They
require theorem hypotheses, example scope, attribution, input arguments and
model/dataset/threshold context. These instructions reduce errors but are not a
quality guarantee.

The automatic review supplies the missing enforcement stage. It evaluates small
batches of exact graph tuples against surrounding source blocks. It explicitly
checks endpoint/direction errors, scope loss, wrong kinds, ambiguity and source
conflicts. Deterministic checks supplement the reviewer: self-authorship is
excluded, coordinated people are retagged, partial-token surfaces are excluded,
isolated numeric claims need explicit context, and bare transition targets need
function arguments. Claims depending on excluded or retagged endpoints are
explicitly excluded rather than silently rewritten.

The default `claim_policy="source_reports"` is conservative: original normalized
relations remain in the immutable extraction as candidates, even when the model
says to retain them. The effective view exports complete, attributed source units
for their evidence instead. A model verdict cannot establish that a compact
mathematical relation preserves every hypothesis or that a diagram is an equality.
This policy also recovers the context when the coverage model selects nothing.
All paragraph units of at least 40 characters are included, as well as native
tables, numbered statements and units containing original claim evidence. This
deterministic passage coverage preserves unselected method details, OCR prompts
and appendix parameters. It may include literature passages; those remain source
reports rather than contributions attributed to the paper. Compact retrieval
relations and an exhaustive expert fact inventory remain separate deliverables.
Consumers that explicitly accept those limits can set
`automatic_review={"claim_policy": "reviewed_relations"}` to retain relations
accepted by review and deterministic checks. This option conveys no expert approval.
Consequently, the default reviewed GraphRAG projection links source-document
anchors to reported passages and retains grounded entity mentions. It is useful
for evidence retrieval. It does not present those passages as a normalized,
expert-validated graph of mathematical or causal relations.

### Missing information and source disagreements

A separate pass inspects every represented page for missed definitions, methods,
parameters, datasets, evaluations, results and limitations. The model selects
source-unit IDs; it cannot invent the text, numbers, offsets or predicates of
added claims. Native tables and numbered definitions/theorems/assumptions are
coverage requirements even if the model does not select them. Numbered statements
include bounded adjacent equation/continuation blocks.

Added statements use an explicit source-document anchor and source attribution.
They quote complete admitted units, preserving conditions and table headers,
rather than inventing underspecified mathematical triples. Named entities recovered
by the coverage pass still require exact original source surfaces and evidence,
and receive a separate small-batch type assessment before being accepted.

A whole-document consistency pass compares prose, definitions and tables across
pages. Each native table also receives a focused comparison against the complete
document. Proposed disagreements receive a separate compatibility assessment.
These model comments remain candidates in recorded provider responses: the product
does not promote their arithmetic, citations or interpretations to source issues.
Only reproducible numeric observations and parser findings enter the product's
`source_issues`. Claims tied to flagged
evidence are removed from the unqualified graph view; the original passages remain
available as attributed source reports. Conflicting settings or index ranges are
not silently resolved by choosing one value.

Consistency classification uses explicit `compatible`, `incompatible` and
`unresolved` judgments, separately from graph retain/exclude decisions. Reports
that explicitly say there is no inconsistency cannot become conflict issues.
Independent deterministic checks compare numeric parameter-table cells with prose
mentions of the same multiword parameter and compare a stated highest threshold
with accuracy-table headers. Decimal arithmetic treats `8.00E-06` and `0.000008`
as equal. Different values are reported as source observations with unresolved
experimental scope, rather than asserting a contradiction between unrelated runs.
These checks supplement the model; they are not a general theorem prover or a
complete detector of source disagreements.

The export records `issue_policy="source-observations-v1"`. Older automatic
recordings retain their explicit historical policy when verified. To rebuild a
verified recording under the current export policy without repeating provider
calls or source acknowledgements:

```python
from knowledge_orchestrator.products import replay_product_review

replay_product_review(".products/previous", ".products/replayed")
```

The destination must be separate and empty. Replay checks the original bundle,
consumes its recorded provider responses, reconstructs the effective view,
recomputes evaluations and GraphRAG, and verifies the new export. It preserves
original bytes, model responses and processing receipts. It cannot rerun a missing
provider response or execute an unsupported review protocol.

## Bounded review and execution evidence

Import `SourceReviewClient` explicitly from `entity_extract.source_review` when
using it outside the product composition. `review(result)` and `await areview(result)`
return a `SourceReviewResult` containing source-bound amendment proposals and
normalized provider-attempt records. It has no orchestrator dependency.

`ReviewConfig` defaults:

| Setting | Default | Meaning |
| --- | ---: | --- |
| `claim_policy` | `source_reports` | Export attributed source statements; keep normalized relations as immutable candidates. |
| `batch_size` | 8 | Original entities or claims per assessment request; 1–16. |
| `concurrency` | 3 | Concurrent review provider requests; 1–8. |
| `max_calls` | 512 | Actual attempts per document, including retries. |
| `deadline_seconds` | 2400 | Total review deadline per document. |
| `timeout_seconds` | 180 | Per-attempt timeout. |
| `max_attempts` | 2 | Bounded retries for invalid responses, timeouts or retryable provider errors. |
| `max_request_chars` | 600000 | Serialized normalized source-review request limit. |

Every original entity and claim must receive exactly one decision. Unknown IDs,
duplicates, missing decisions, unknown source selections, provider errors and
budget failures cannot produce a completed review. A nonempty output is not
silently treated as success.

The product records `automatic-review.json` with review configuration, protocol,
source-bound requests, response hashes, normalized responses, actual attempts,
model identity and reported usage. Review progress also reaches the product's
`on_event` callback. Only complete sources or readable, page-complete sources carrying the explicitly
reviewable OCR warning can reach this phase. Missing pages and parser errors
still fail the product gate. The review is applied and structurally evaluated before any
source acknowledgement or final success manifest. Failed review attempts retain
diagnostics and leave source events unacknowledged.

`verify_product` replays the automatic transformation from recorded responses
without provider calls, checks that every recorded request/response is consumed,
and compares the resulting decisions with `semantic-review.json`. It then
reconstructs amended content, round-trips GraphRAG and recomputes structural
metrics. Rehashing a substituted trace or amended result does not bypass these
bindings. Use a verifier supporting the recorded review protocol revision.

## Meaning of the result

This profile automatically performs source review and corrections; it does not
establish exhaustive semantic recall, scientific truth, experiment reproduction,
formal proof correctness or publication approval. The extraction and review model
can share mistakes. Source-selected statements, deterministic checks, explicit
source issues and held-out source checks provide separate evidence, while expert
annotation remains necessary for defensible population precision/recall estimates.

The immutable raw `extraction.json` records what extraction produced. Consume
`knowledge_view` or `load_product_extractions` for the automatically corrected
view. See [semantic amendments](semantic-review.md) for the underlying review
schema and preserved execution lineage.
