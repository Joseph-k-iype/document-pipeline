# Entity extraction contract schemas

These Draft 2020-12 schemas are generated from explicit public SDK contracts by:

```sh
python scripts/export_entity_extract_schemas.py --output schemas
```

Use source package paths or an installed current SDK. Generation performs no
provider calls, schema initialization or graph connection. Nested definitions are
included with each contract. Pydantic runtime checks additionally enforce grounding,
content checksums, cross-field constraints and current authorization; JSON Schema
validation alone does not establish those properties.

Lowercase filenames follow serialized `record_type` names. `chunk_vector` is the
canonical spelling; `chunck_vector` is accepted only as input by `MetadataBundle`.
`_kg_delta` retains its exact serialized spelling. The shared canonical issue is
`_run_issue`; historical extraction issues retain `run_issue`.

Named `UserFeedback`, `RunIssue` and `StoreKeyMap` schemas describe the shared
canonical contracts. `LegacyUserFeedback`, `LegacyRunIssue` and `LegacyStoreKeyMap`
explicitly describe historical extraction 1.0 snapshots. In particular,
`user_feedback.json` and `store_key_map.json` now describe the canonical shared
contracts with those wire types; select the `Legacy*` schema for an old 1.0 payload.
`MetadataBundle` accepts both versions without changing immutable identities.
A schema filename is not a migration instruction or an approval decision.

Checkpoint, qualification, graph projection, incremental and graph materialization
schemas describe persisted or portable SDK data. Experiment fixtures establish
mechanics; they do not establish semantic qualification. GraphRAG table schemas
cover the declared structural interchange scope, not a complete retrieval index.
