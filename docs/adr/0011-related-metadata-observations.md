# ADR 0011: Immutable related metadata observations

Status: accepted, 2026-11-21.

## Context

Hosts need to associate user feedback, individual turns and physical storage
locations with SDK outputs. Processing failures also need queryable occurrence
and recovery evidence. Embedding these observations in document or chunk payloads
would change existing identities and conflate source evidence with host actions.

## Decision

`chunk-embed` owns `LineageReference`, `UserFeedback`, `Interaction`, `RunIssue`
and `StoreKeyMap`; `document-parser` exports identical aliases. Their wire record
names are `user_feedback`, `interaction`, `_run_issue` and `store_key_map`.
These immutable records use schema 1.2. Envelopes containing them promote to 1.2;
existing records retain their own versions, including `DocumentSection` at 1.1.
Document and chunk identities and legacy serialization are unchanged.

`AuditSession.record_related` validates the whole batch before replacing its
bundle. The related-metadata module owns reference resolution, supersession
validation and derived relationships. SDK references must resolve to typed
evidence in the supplied bundle or batch; an observation cannot authenticate
its own nonexistent execution. Host references explicitly name namespace, kind,
identity and an optional known version. Host identities use framed, hashed graph
node IDs to distinguish versions without exposing physical keys as graph nodes.

`attach_metadata` imports producer history into a fresh consumer run and appends
observations. It binds the parent run, retains completeness gaps and never adopts
producer durability or reopens a terminal run. Failed batches perform no writes.
Existing tenant-bound persistence and immutable conflict checks apply. Returned
related metadata requires authorization for both its record and referenced
neighbors; physical keys and interaction references remain protected metadata.

The SDK records actual warning/error findings, rejected attempts and failures.
Retry/fallback recovery appends successors linked to actual accepted attempt
evidence. A successful attempt does not imply a durable successful outer run.
Repeated terminal failure handling retries persistence without inventing another
occurrence. Exceptions, message bodies, feedback text, vectors, credentials and
signed access URLs are excluded from these records.

OpenLineage remains pure and unchanged by default. Explicit
`include_metadata_summary=True` adds a versioned counts-only facet without
physical keys, turn content or feedback text.

## Consequences

Hosts explicitly supply feedback, turns and storage mappings. These records do
not grant permissions, approve evidence, save interaction memory, write storage
or trigger reprocessing. Resolution and supersession preserve history; consumers
must select the appropriate successor when presenting current state. Additional
metadata cannot repair incomplete source provenance or establish upstream audit
durability. New consumers accept mixed 1.0/1.1/1.2 records; old consumers must be
upgraded before reading envelopes containing the new record kinds.
