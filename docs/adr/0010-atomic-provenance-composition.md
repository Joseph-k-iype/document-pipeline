# Atomic provenance composition

Accepted, 2026-11-21. Parsing, chunking, embedding, semantic processing and materialization share provenance composition in `chunk-embed`, exposed through `AuditSession.import_provenance`. An import validates its entire batch before replacing consumer evidence; conflicting immutable record/event identities or tenant scope reject all incoming history, including input and producer histories supplied together for host reuse.

Completeness is conservative: partial dominates unknown, which dominates complete; missing-source IDs imply partial and remain until explicit reconciliation. Importing complete evidence does not upgrade an unknown consumer or repair a partial branch. This deliberately favors visible uncertainty over inferring completeness from whichever stage ran last.

Original producer identities and the consumer's context, status, outputs and durability remain distinct. Import is non-persisting and grants no authority; source-byte verification, live authorization and durable historical-event checks keep their existing owners. Schema and legacy document/chunk identities remain unchanged, and processing-run lifecycle redesign is deferred.
