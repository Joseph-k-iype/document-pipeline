# Architecture code review

Reviewed code: `aaa2ba2...b8af96c`. The two axes were reviewed independently using the code-review skill.

## Standards

No documented-standard breaches found in the reviewed source changes against `aaa2ba2...b8af96c`. Checked the glossary, ADRs 0008–0013 (including both 0012 decisions), the SDK README and extension protocols. Required architecture seams, explicit compatibility projections and host-owned adapters are supported by these standards; they are not speculative abstractions.

One low-priority judgement call:

- **[P3] Possible Duplicated Code — accepted-window reconstruction.** `packages/entity-extract/src/entity_extract/client.py:1174–1205` reconstructs accepted mentions/assertions into `ModelOutput`, using `unique_mentions = {m.entity_id: m for m in saved_mentions}`, `EntityProposal(local_id=m.entity_id, ...)`, and `AssertionProposal(subject=v.subject_id, ..., evidence=saved_evidence.get(v.id, ()), qualifiers=v.qualifiers, validity=v.validity)`. The new `packages/entity-extract/src/entity_extract/incremental.py:367–416` (`_restored`) repeats the same conversion with `mentions = {m.entity_id: m for m in snapshot.accepted[1]}`, `EntityProposal(local_id=m.entity_id, ...)` and `AssertionProposal(subject=a.subject_id, ..., evidence=tuple(span_mapper(s) for s in evidence[a.id]), qualifiers=q, validity=validity)`. Both paths must preserve exactly the same accepted fields as contracts evolve; maintaining separate field lists invites inconsistent ordinary recovery versus incremental reuse. Move the common conversion into a shared accepted-window helper with explicit span/reference transformations, then call it from both paths. This is the Fowler baseline heuristic, not a repository rule violation or a demonstrated behavior defect.

Summary: **0 hard breaches; 1 optional maintenance finding (P3).** No edits made.

## Spec

Reviewed `git diff aaa2ba2c315fa6ddb5af4569c67c90dd398c21d9...b8af96c` against A1–A8 and preserved invariants. Two findings:

1. **[P1] Authorize edge-only metadata acceptance.** Spec: “Recheck permissions for attempts, reuse, acceptance, reads, and writes” (`spec.md:15–16`); A4 requires adapters to share “authorization semantics” (`spec.md:60–61`). `packages/entity-extract/src/entity_extract/storage.py:40–44` authorizes only records. An accepted `MetadataBundle` may contain edges and no records, so `put_bundle` reaches adjacency mutation at lines 98–100 without invoking the authorization callback. Public reproduction: seed `a` and `b`; configure `authorize=lambda action, record: action != 'write'`; submit an edge-only bundle linking them. Acceptance succeeds with zero authorization calls, and `lineage('a')` now includes `b`. PostgreSQL and ledger adapters inherit this preparation path. Require current authority for bundle/edge mutations before committing, including edge-only bundles.

2. **[P2] Retain metadata-only judge evidence when a later scorer fails.** A7: “Host-provided scorers/judges retain their own governed external-call evidence” (`spec.md:102–103`). `ScoredObservation` supports metadata independently of provenance. At `packages/entity-extract/src/entity_extract/evaluation.py:143–149`, validated, authorized scorer metadata is accumulated only in a local dictionary. If a subsequent scorer raises, lines 200–202 retain only audit-session provenance; the imported metadata disappears. `qualification.py:496–504` then records a failed case without that metadata. Public reproduction: first scorer returns `ScoredObservation(..., metadata=MetadataBundle(records=(completed_judge_call,)))`; second scorer raises. The failure has no metadata and its provenance has no judge calls. Preserve authorized observed evidence separately from incomplete metric results, without inventing a completed evaluation. The recent fix covers provenance-bearing observations but leaves this supported path open.

No additional actionable A1/A2/A3/A5/A6/A8 deviation or unasked scope was established. Conservative A6 fallbacks and fixture-only qualification claims match the approved scope. Prior Jena and repeated-cancellation corrections are present.

## Resolution

All three findings were fixed by the same review-fix implementer in `ee2b171`
and `2b92b67`, integrated at `0a85795`. The independent reviewers confirmed
the corrections against that integrated code. Final integration verification is
recorded separately in [verification.md](verification.md).

### Standards confirmation

The original optional P3 Duplicated Code finding is resolved. Ordinary checkpoint
recovery and incremental rebinding both use `checkpoints.restore_accepted_output`,
with explicit span/reference transformations for rebinding. Both duplicate
implementations were removed; callers retain source and canonical-identity
validation. The reviewer found no remaining confirmed Standards finding in this
correction. This was a focused source/diff confirmation, rather than a repeated
full-branch review or a new test run.

### Spec confirmation

Both original Spec findings are resolved. Every explicit typed lineage edge now
passes the current `write` callback before bundle mutation across memory,
PostgreSQL, and host ledger storage. Denial rejects edge-only and mixed bundles
atomically. Metadata-only scorer observations survive a later failure with their
original identities and schema version, separate from incomplete metrics. Both
evaluation and experiment layers recheck failure-read authority and tenant scope;
failed cases contain no fabricated completed evaluation or protected exception
messages. The reviewer independently ran the storage/experiment suites against
configured PostgreSQL and host ledger: **64 passed in 16.28 seconds**.

No remaining confirmed Spec issue was found in these corrections.

Original findings: Standards **0 hard breaches, 1 P3 maintenance finding**; Spec **2 findings (P1 and P2)**.

Outstanding findings: Standards **0 hard breaches, 0 maintenance findings**;
Spec **0 findings**.
