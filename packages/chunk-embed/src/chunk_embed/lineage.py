"""Pure integrity checks for versioned lineage references, without content access."""

from typing import Any

from .provenance import (
    ArtifactVersion,
    DerivationMapping,
    DocumentSection,
    OutputMaterialization,
    RunItem,
    SectionFingerprint,
    SourceObject,
    SourceRecord,
)


def validate_lineage(bundle):
    from .related import validate_related

    validate_related(bundle)
    records: dict[str, Any] = {}
    for record in bundle.records:
        if record.id in records and records[record.id] != record:
            raise ValueError("Immutable lineage record identifier conflicts")
        records[record.id] = record
        if record.tenant_id not in (None, bundle.context.tenant_id):
            raise ValueError("Lineage metadata crosses tenant scope")
    nodes = set(records) | {n for edge in bundle.edges for n in (edge.parent_id, edge.child_id)}
    nodes.update((bundle.context.run_id, bundle.context.operation_id))
    nodes.update(
        block for r in records.values() if isinstance(r, DocumentSection) for block in r.block_ids
    )

    def typed(identity, expected):
        if not isinstance(records.get(identity), expected):
            raise ValueError("Dangling or incorrectly typed lineage reference")

    for record in records.values():
        if isinstance(record, SourceRecord):
            for identity in record.source_object_ids:
                typed(identity, SourceObject)
        elif isinstance(record, DocumentSection):
            typed(record.fingerprint_id, SectionFingerprint)
            fingerprint = records[record.fingerprint_id]
            if fingerprint.source_version_id != record.source_version_id:
                raise ValueError("Section fingerprint belongs to another source version")
            if record.parent_id:
                typed(record.parent_id, DocumentSection)
            seen, current = {record.id}, record.parent_id
            while current:
                if current in seen:
                    raise ValueError("Document section ancestry contains a cycle")
                seen.add(current)
                typed(current, DocumentSection)
                current = records[current].parent_id
        elif isinstance(record, DerivationMapping):
            if not set((*record.input_ids, *record.output_ids)) <= nodes:
                raise ValueError("Derivation mapping has dangling endpoints")
        elif isinstance(record, OutputMaterialization):
            for identity in record.artifact_ids:
                typed(identity, ArtifactVersion)
        elif isinstance(record, RunItem):
            for identity in record.source_record_ids:
                typed(identity, SourceRecord)
            for identity in record.parent_item_ids:
                typed(identity, RunItem)
