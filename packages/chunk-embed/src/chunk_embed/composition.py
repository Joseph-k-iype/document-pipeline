"""Atomic, content-free composition of immutable upstream processing evidence."""

from pydantic import ValidationError

from .errors import ConflictError, GovernanceError, ValidationFailure
from .provenance import AuditEvent, ProvenanceBundle, ProvenanceEdge, Record


def compose_provenance(consumer: ProvenanceBundle, *upstream: ProvenanceBundle) -> ProvenanceBundle:
    """Return a validated replacement, preserving the consumer's execution state.

    This performs no persistence, authorization, source verification or reconciliation.
    All imports succeed together or the original consumer remains untouched.
    """
    records: dict[str, Record] = {}
    events: dict[str, AuditEvent] = {}
    edges: dict[ProvenanceEdge, None] = {}
    missing: dict[str, None] = {}
    completeness = set()
    schema_version = consumer.schema_version
    seen: set[int] = set()
    for original in (consumer, *upstream):
        if id(original) in seen:
            continue
        seen.add(id(original))
        if not isinstance(original, ProvenanceBundle):
            raise ValidationFailure(
                "Imported provenance must be a typed bundle",
                stage="provenance",
                provenance=consumer,
            )
        try:
            # Frozen model_copy/model_construct callers can bypass validators.
            # Keep invalid nonfinite values intact so validators reject them;
            # JSON serialization would silently turn NaN/Infinity into null.
            bundle = ProvenanceBundle.model_validate(original.model_dump())
        except (ValidationError, ValueError, TypeError) as exc:
            raise ValidationFailure(
                "Imported provenance is invalid", stage="provenance", provenance=consumer
            ) from exc
        if bundle.context.tenant_id not in (None, consumer.context.tenant_id) or any(
            record.tenant_id not in (None, consumer.context.tenant_id) for record in bundle.records
        ):
            raise GovernanceError(
                "Imported provenance crosses tenant scope",
                stage="provenance",
                provenance=consumer,
            )
        for value in (*bundle.records, *bundle.events):
            collection = events if isinstance(value, AuditEvent) else records
            prior = collection.get(value.id)
            if prior is not None and prior != value:
                raise ConflictError(
                    "Immutable provenance identity conflict",
                    stage="provenance",
                    provenance=consumer,
                )
            if isinstance(value, AuditEvent):
                events[value.id] = value
            else:
                records[value.id] = value
        for edge in bundle.edges:
            edges[edge] = None
        missing.update(dict.fromkeys(bundle.missing_source_ids))
        completeness.add(bundle.completeness)
        schema_version = max(schema_version, bundle.schema_version)
    status = (
        "partial"
        if missing or "partial" in completeness
        else "unknown"
        if "unknown" in completeness
        else "complete"
    )
    return ProvenanceBundle.model_validate(
        {
            **{field: getattr(consumer, field) for field in type(consumer).model_fields},
            "schema_version": schema_version,
            "records": tuple(records.values()),
            "events": tuple(events.values()),
            "edges": tuple(edges),
            "completeness": status,
            "missing_source_ids": tuple(missing),
        }
    )
