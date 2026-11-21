# ARCH-03 — Rich accepted runtime outcomes

Status: implemented and qualified on `codex/arch-03`; awaiting integration.
Requirement: [spec A3](spec.md#a3-rich-accepted-runtime-outcomes).

## Behavior

The configured SDK runtime extractor exposes `extract_result`, retaining the
complete `ExtractionResult`. Its existing `extract` method remains a compatibility
projection. The document extraction stage first persists the full SDK result in a
protected `extraction-results` artifact, then persists its candidate projection.
The existing host `extraction` ledger record accepts both artifact references and
ordered `metadata_ids` together. Candidate records, document metadata, and stage
outputs retain the same links. Legacy records without a rich artifact remain
readable.

`accept_extraction_output` uses the existing host `_save`/claim-fenced ledger
compare-and-swap. It always reloads the accepted winner, including its rich artifact
and metadata identities, rather than returning a losing producer's local result.
`load_accepted_extraction` checks both immutable artifacts, the exact compatibility
projection, and metadata links under live permission checks before and after the
reads. Tenant checks apply at acceptance. A stale acceptance fence cannot be
replaced with a competing accepted result. No approval or publication authority
has been added.

Compatibility candidates now preserve mention-to-entity links and every mention
support span through `CandidateMention`; legacy `Mention` remains the unchanged
provider-output schema. Absent extension fields are omitted from serialization.
All relationship spans continue to project to assertion grounding. SDK ontology
contexts and support verdicts populate their equivalent candidate fields; verdicts
retain `needs_review` status and do not approve claims.

SDK coverage currently records window identity/state but does not retain exact
window ranges. Its candidate manifest explicitly marks `source_ranges_known=false`
and has empty range lists, rather than reconstructing ranges or claiming source
coverage from summaries. Exact claim and mention support remains in the rich result
and candidate projection. Pending/cancelled windows remain unsuccessful coverage.

## Acceptance evidence

The approved public seams are runtime extraction, accepted artifact reload, and
SDK compatibility projection. Red checks observed missing mention entity links,
missing SDK result artifact references, absent concurrent acceptance interface,
and a legacy provider schema requesting host entity links. Green checks cover:

- Exact multi-span mention support and source-support verdict projection.
- Real runtime acceptance and complete SDK result/metadata artifact reload.
- Accepted stage reuse without provider calls.
- Current permission revoked while a rich artifact is being read.
- Real PostgreSQL concurrent producers returning one linked artifact pair.
- Original legacy mention serialization and provider output schema.
- Existing document-stage fencing, partial retry, and runtime integration tests.

Focused verification after merging ARCH-01 and current integration tip: **43
passed**, no expected failures. This includes the retained duplicate-submission
regression: distinct logical sources containing identical bytes now finish without
immutable source-record conflicts. The conflicting fields identified during
qualification were `source_id` and `logical_record_id`; no source payload was logged.

Ruff checks and formatting passed for all five changed Python files. Mypy passed
for the four changed implementation files. Broader verification passed **110 tests**, with six optional graph-backend tests
skipped because their qualification endpoints were not configured for this run:

```text
python3 /tmp/entity-arch-test.py packages/entity-extract/tests \
  tests/test_disclosure.py tests/test_runtime_partial_extraction.py \
  tests/test_document_stages.py -q
```

The focused runtime/legacy projection qualification command was:

```text
python3 /tmp/entity-arch-test.py \
  packages/entity-extract/tests/test_runtime_rich_outcome.py \
  tests/test_document_stages.py tests/test_runtime_partial_extraction.py \
  packages/entity-extract/tests/test_integration_contracts.py \
  tests/test_extraction_windows.py tests/test_extraction_qualifiers.py -q
```

## Integration notes

ARCH-02 should pass the host-owned accepted-window checkpoint store into
`configured_extractor` and keep `extract_result` as the runtime path. The rich
accepted artifact includes original producer evidence; reuse must not regenerate
verification/critique calls or fabricate another provider attempt. New checkpoint
acceptance must retain current host claim/admission checks.

The rich artifact is an immutable protected result; writing it alone is not a
ledger acceptance or durable graph materialization. Unreferenced losing artifacts
may remain until the host's existing artifact retention process reclaims them.
