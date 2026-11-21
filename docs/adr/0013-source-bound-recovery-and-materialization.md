# Source-bound recovery and separate materialization acceptance

Extraction accepts completed source windows together with their assessments,
admitted evidence, context dependencies and original producer records. Reuse
revalidates exact source/configuration/context identities and current permissions;
a cached model response alone cannot establish accepted grounding. Immutable first
acceptance selects one winner, including concurrent producers, while each consumer
retains its own execution. The host ledger preserves its transaction and claim
fencing authority; checkpoint durability cannot upgrade independent audit evidence.

Graph materialization binds exact candidate and mutation digests to an ordered plan
and baseline revision before graph mutation. Host-owned namespace reservations
prevent interleaved plans from invalidating pinned batch revisions. Graph markers
remain authoritative for applied mutations; metadata/plan transactions are separate
from graph transactions. Recovery therefore reconciles receipts under fresh
permissions rather than claiming a distributed atomic commit. Abandonment records
release of a plan under host authority, not reversal of graph mutations.

Incremental reuse keeps a separate computation pin rather than changing existing
source-generation or cache identities. Verified structural mappings must preserve
all consumed and context ranges; accepted output is validated and rebound through
ordinary target-source extraction, creating fresh target identities and consumer
lineage. Missing dependencies or opaque extensions force recomputation. Proposed
supersession/removal remains reviewable; reprocessing does not delete graph claims.
See the [incremental contract](../../packages/entity-extract/docs/incremental.md).

Derived projections preserve source claims and evidence mappings while naming their
retrieval scope explicitly. They do not become evidence for their own claims,
publication approvals or a substitute graph authority. This separation lets hosts
reuse accepted computation and serving data without weakening original-source,
review or materialization boundaries.
