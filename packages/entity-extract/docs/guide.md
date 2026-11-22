# Extraction SDK guide

`ExtractionClient` accepts a string, a `chunk_embed.documents.ChunkDocument`, or
parser/chunk/pipeline results that retain original source blocks. Strings become
an evidence-bearing source document automatically. A chunk result must retain
`source_document`: summaries, generated text and embedding inputs cannot replace
original claim evidence. Use `ExtractionPipeline` when you want one composed
parser/chunker/embedder/extractor execution; graph writing remains an explicit
next operation.

## Deterministic offline start

This fixture uses only local Python. It demonstrates source validation and graph
mechanics, and makes no model-quality claim. Run it after the local installation
in the [README](../README.md).

```python
import json
from entity_extract import ExtractionClient, ExtractionConfig
from entity_extract.graphs.memory import MemoryGraph
from entity_extract.providers import Completion


class FixtureProvider:
    capabilities = {"provider": "fixture", "model": "fixture-v1", "remote": False}

    async def complete_json(self, system, user, schema, *, context):
        payload = json.loads(user)
        block = payload["blocks"][0]
        text, offset = block["text"], block["start"]
        assert text == "Zoë paid €5."

        def span(start, end):
            return {
                "block_id": block["block_id"],
                "start": offset + start,
                "end": offset + end,
                "quote": text[start:end],
            }

        return Completion(
            content={
                "entities": [
                    {
                        "local_id": "zoe",
                        "label": "Zoë",
                        "class_uri": "urn:knowledge-docs:open:class:person",
                        "evidence": [span(0, 3)],
                    }
                ],
                "assertions": [
                    {
                        "subject": "zoe",
                        "predicate_uri": "urn:knowledge-docs:open:property:paid",
                        "literal": "€5",
                        "evidence": [span(0, len(text))],
                    }
                ],
            },
            model="fixture-v1",
            usage={},
        )


client = ExtractionClient(
    ExtractionConfig(strategy="llm_joint"),
    provider=FixtureProvider(),
    graph=MemoryGraph("offline-example"),
)
result = client.extract("Zoë paid €5.")
assert result.state == "complete"
assert result.assertions[0].state == "candidate"
assert result.evidence[0].spans[0].quote == "Zoë paid €5."
written = client.write(result)
assert written.receipts
# A typed extraction can be retained in an authorized host artifact store:
serialized = result.model_dump_json()
assert type(result).model_validate_json(serialized).id == result.id
```

For all three strategies, the more complete
[pipeline fixture](../examples/pipeline.py) implements extraction, entity,
relationship, verification and critique responses. It also retains parser,
chunking and embedding lineage through a metadata store. Replacing a fixture
provider with a model provider changes quality and costs; the fixture's perfect
support answers are programmed responses.

## Evidence and meaning

`EvidenceSpan(block_id, start, end, quote, evidence_refs=())` uses half-open
Unicode codepoint offsets into the **whole original block**, including for windows
that start partway through a block. The fixture adds `block["start"]` for this
reason. A quote must have exactly `end - start` Python characters and must equal
`block.text[start:end]`. Byte offsets and UTF-16 string indices are incompatible
for some Unicode content. The core validator performs no normalization or
nearest-quote repair; an optional provider adapter is described below.

Validation requires evidence to lie inside source ranges admitted to that window.
Native evidence references must exist on the source block; invented references
are rejected. Entity surface labels must occur in cited evidence, relationship
endpoints must resolve to local mentions, and literals must be copied from cited
text. Assertions can cite multiple original spans. Canonical mention, entity and
assertion IDs are derived from the target generation, meaning and support;
matching labels across documents do not establish shared real-world identity.

Qualifiers preserve polarity, modality, attribution, conditions and quantities.
Their copied text and supporting references must be grounded. `validity.source_times`
retains exact source wording, precision and role; a year does not become a made-up
instant. Explicit valid/recorded time intervals require timezone-aware endpoints
and exact timestamp wording in support. Unknown qualifications remain unknown.

These checks establish structural grounding and copied content. They cannot
prove entailment, resolve every ambiguous pronoun or measure facts that were
missed. A relationship with a valid quotation can still be semantically wrong.
`assessments` therefore record `supported`, `contradicted`, `insufficient` or
`unassessed` separately. Approval and publication are separate host decisions.

## Optional quote grounding

For models that cannot reliably count offsets, explicitly wrap the provider with
`QuoteGroundingProvider`. Direct `ExtractionClient` behavior remains strict.
The wrapper changes extraction-stage wire schemas to request `block_id` and a
short verbatim `quote` (maximum 500 characters), removing model-generated
`start`, `end` and `evidence_refs`. Verification and critique pass through.

```python
from entity_extract import QuoteGroundingProvider

quote_client = ExtractionClient(
    {"strategy": "llm_joint"},
    provider=QuoteGroundingProvider(FixtureProvider()),
)
quoted_result = quote_client.extract("Zoë paid €5.")
assert quoted_result.evidence[0].spans[0].quote == "Zoë paid €5."
```

The adapter searches only admitted original blocks, applying per-codepoint NFKC
normalization and ignoring whitespace for matching. A supplied block ID is
preferred only when it identifies one match; otherwise the match must be unique
across admitted blocks. Missing or ambiguous support raises `ValidationFailure`.
It restores the **exact original** quote, block and absolute codepoint offsets,
then ordinary extraction validation still runs. Entity labels can likewise be
restored from a unique match within their admitted supporting quotations.
Paraphrases, omitted words and ellipses do not become evidence automatically.

Provider/model/remote capabilities and actual request metadata delegate to the
underlying provider, with the alignment revision added to capabilities. There
are no hidden requests or retries. With payload capture configured, raw HTTP
responses retain the original model output; the normalized completion contains
aligned evidence. A content-free `grounding.alignment` payload records the
revision (`unique-source-quote-v1`) and aligned-span count. Keep both capture layers
when diagnosing whether a failure came from the model response, quote ambiguity
or subsequent source validation. This alignment establishes location, not semantic
support or approval. The optional
[knowledge product composition](../../knowledge-orchestrator/docs/products.md)
selects the wrapper by default via its own `quote_grounding` setting.

## Strategies and bounded execution

`llm_joint` makes one joint entity-and-relationship completion per window. It
validates the result but does not run an independent semantic verification stage.
Use it for a predictable single-pass baseline.

`llm_staged` runs entities → relationships → verification. Relationships receive
the mention seed; a relation-only response may retain those seed mentions. The
verifier must return exactly one assessment per accepted assertion and cannot
invent assertion IDs. A custom verifier can replace the provider verification
stage without changing those identity checks.

`agentic_deep`, the default, adds critique to staged extraction. The critic sees
bounded source-window previews and can request only `inspect_neighbor`,
`retrieve_terms`, `repair` or `reconcile`. A context reader may select original
ranges but cannot inject invented evidence. Repairs/reconciliation consume
additional completion and re-verification work. There is no arbitrary shell,
network-tool or unrestricted agent interface.

Independent windows execute concurrently up to `concurrency`; merge order follows
source order. Each window owns its context, assessments and audit session. The
shared governor reserves worst-case transport capacity for mandatory stages
before optional work: joint needs one stage, staged three, deep four, multiplied
by `max_attempts` per window. The call ceiling counts provider attempts, including
failed transport attempts. An insufficient mandatory budget fails admission
before model calls. Semantic repair and transport retries are separate budgets.

Document/window and request sizing use both codepoints and UTF-8 bytes, with an
explicit response reserve; no implicit tokenizer estimates are used. A 60-second
request timeout remains bounded by the shared 300-second default deadline.
`max_tool_actions` bounds extension/tool work too. Reserved calls do not imply
actual usage; output `usage` sums numeric provider-reported facts only. Missing
measurements are not evidence of free execution.

With `allow_partial=False`, a failed window raises. With extraction opt-in enabled,
eligible ordinary failures can return accepted windows plus failed coverage and
`state="partial"`. Security denial, conflicts, resource limits and required audit
failures still raise. Cancellation remains cancellation. A partial result needs
another explicit `write(..., allow_partial=True)` opt-in for graph materialization.

## Recovery, lifecycle and downstream use

A checkpoint is an accepted completed window, including repaired candidates,
assessments, exact source dependencies and original producer evidence. It skips
provider work only after current permissions, source spans and identity pins are
checked. Configuration, prompts/schema content, model, ontology, selected context
and scopes participate in identity. Custom extensions require a behavior-covering
`revision` before reuse is enabled. See [storage](storage.md) and
[incremental extraction](incremental.md) for durable adapters and conservative
reuse when sources change.

`result.provenance` records execution and actual service attempts;
`result.metadata` records processing, context and candidate snapshots. Each later
write, lifecycle observation, projection or evaluation retains its own execution.
`MetadataBundle.authorized_dump(context=..., authorize=...)` authorizes records
and protected lineage references before serialization. Metadata persistence,
audit persistence and actual graph commits have independent receipts.

`LifecycleClient` in `entity_extract.lifecycle` records authorized observations,
issues, review/approval or supersession snapshots. It requires an explicit host
callback for `record_<record_type>` and protected `record_reference` checks.
Approval revisions bind the same exact target/digest; descriptive entitlement
definitions do not grant access. Shared `UserFeedback`, `RunIssue` and
`StoreKeyMap` are aliases of `chunk_embed.provenance` contracts. Explicit
`Legacy*` types read historical extraction shapes; `legacy_projection` rejects
losses it cannot represent truthfully and never migrates stored originals.

For evaluation, install `[eval]` and adapt a saved result with
`entity_extract.knowledge_evaluation.from_extraction(result)`. It preserves
IDs, evidence, qualifiers, coverage and producer artifacts for independent
[knowledge-eval](../../knowledge-eval/docs/guide.md) scoring. Legacy
`entity_extract.evaluation.evaluate_sets` and `EvaluationClient` remain available
for explicit versioned set/custom scorers. `qualification.ExperimentRunner`
compares pinned datasets, extraction variants, category scorers and thresholds;
[qualification.py](../examples/qualification.py) demonstrates mechanics and remains
`qualified=false` for its fixture-only evidence. Legacy `EvaluationClient`
receives explicit `(MetricDefinition, scorer)` pairs, where synchronous scorers
return `(value, denominator, failures)` or `ScoredObservation` with actual
producer evidence. It requires current host `evaluate` authority and separate
`import_scorer_evidence` permission before accepting scorer history. Categories
are `extraction`, `retrieval_evidence` and `answer_quality`; call them separately.
`ExperimentRunner` accepts explicitly pinned clients/variants, an optional
versioned downstream observer and independent category evaluators. Its dataset,
source, label, variant and metric pins cannot silently change their content for
the same revision. A memory experiment catalog is process-local. Unknown usage,
unreviewed scope or missing required evaluation remains a qualification gap;
fixture outcomes cannot certify a live model.

For graph persistence read [materialization](materialization.md). For a checked
GraphRAG table roundtrip or bounded evidence neighborhood read
[projections](projections.md). These operations retain candidates and source
support; they neither approve claims nor create a complete GraphRAG index.


## Catalog evidence and explicit proposal filtering

For PDF-heavy live composition, `QuoteGroundingProvider(provider, quote_catalog=True, invalid_candidates="omit")` supplies deterministic source excerpt IDs instead of asking a model to count offsets or copy long quotes. It restores the exact original span for each selected ID. The default adapter mode remains quote alignment with `invalid_candidates="raise"`.

The explicit omit policy drops absent/ambiguous entity surfaces, unsupported literals or qualifiers, and claims depending on rejected entities. The protected `grounding.alignment` capture records rejected entity IDs and assertion indices alongside alignment counts and policy. Raw provider HTTP remains captured; the normalized response contains the retained, aligned output. Final strict SDK validation still runs. Source-window processing completeness does not establish extraction recall. See the [product composition guide](../../knowledge-orchestrator/docs/products.md).

## Window boundaries and semantic review

Source windows prefer word boundaries when a word fits within a fresh
window. This prevents a window from presenting a suffix such as `eisli` as a new
entity when the source word is `Kleisli`. Original offsets and every character
are preserved; a token exceeding the entire configured character/byte budget
still requires a hard cut. Bounded processing does not establish semantic recall.
Exact quotations also do not prove correct relation subjects, types, theorem
hypotheses or numerical context. The optional orchestrator product composition
provides [source-bound semantic amendments](../../knowledge-orchestrator/docs/semantic-review.md)
without changing strict extraction or marking candidates as human verified.

## Automatic source review

The default `ReviewConfig.claim_policy` is `source_reports`: all original compact
relations remain candidates, while the amendment proposal exports complete
attributed passages for their evidence, native tables, numbered statements and
paragraph units of at least 40 characters. This preserves context even when a
model misses a parameter or accepts an underspecified theorem relation. Set
`claim_policy="reviewed_relations"` only when the host accepts model-reviewed
relations with the documented semantic limits. Both policies preserve the original
extraction and make no publication decision.

`entity_extract.source_review.SourceReviewClient` adds bounded assessment of
entity kinds and exact claim tuples, per-page omission checks, deterministic
semantic guards and whole-document source consistency checks. New statements
select original source units rather than model-written values. Its result is a
review proposal with provider-attempt evidence, not human approval. It has no
orchestrator dependency. The [automatic quality guide](../../knowledge-orchestrator/docs/automatic-quality.md)
describes its configuration and optional end-to-end product composition.

Joint window planning now also measures provider serialization overhead and
subdivides oversized requests before any model calls; byte/codepoint fences
still apply at every actual attempt. Layout documents with many short blocks
therefore cannot unexpectedly exhaust a request budget late in extraction.
