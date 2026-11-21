# ADR 0001 — Authority, configuration and plugin boundaries

Accepted, 2026-11-20.

The core owns CIR/evidence/chunk contracts and per-client registries. It imports no enterprise or model client at initialization. The optional `DocumentRuntime` composes storage, ledger, authorization, host policy, parser executor, ontology/validator, model, graph and search adapters. FastAPI is a transport over those operations, not their owner.

FalkorDB owns assertions, curated decisions and graph revisions; PostgreSQL owns operational lineage and release pointers; Elasticsearch owns the reference text/vector projection; immutable object artifacts use MinIO locally. Vectors are not duplicated into PostgreSQL. pgvector is a reserved optional alternative, not an implemented equivalent adapter.

Provider/model/service configuration comes from `.env`; credentials remain server-side. OpenRouter is the shipped LLM/embedding adapter. Native character/UTF-8 admission replaces local tokenizers. Optional model-based routing and semantic restructuring require explicit source consent.

Graph operations persist intents before a bounded graph query and confirm graph-side markers before receipts. Release graphs and search indices become immutable; publication updates the operational pointer with compare-and-set. Live source authorization and tombstones override historical snapshots.
