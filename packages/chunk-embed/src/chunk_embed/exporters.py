"""Pure optional interchange. Exporting never sends data to an external service."""

from __future__ import annotations

from uuid import NAMESPACE_URL, UUID, uuid5

from .provenance import ProvenanceBundle, SourceObject


def _metadata_summary(bundle, producer):
    from .lineage_schemas import CUSTOM_FACETS

    return {
        "_producer": producer,
        "_schemaURL": CUSTOM_FACETS["metadata_summary"]["$id"],
        "schemaVersion": "1.2",
        "recordCounts": {
            kind: sum(record.record_type == kind for record in bundle.records)
            for kind in ("user_feedback", "interaction", "_run_issue", "store_key_map")
        },
    }


def to_openlineage(
    bundle: ProvenanceBundle,
    *,
    namespace: str = "chunk-embed",
    job_name: str = "chunk-embed",
    include_metadata_summary: bool = False,
) -> dict:
    """Map a normalized bundle to an OpenLineage RunEvent-shaped dictionary.

    Host applications choose transport and metadata authorization. Dataset names
    use logical object identifiers; upstream URLs, text, and vectors are omitted.
    Non-UUID external run IDs receive a deterministic UUID and an original-ID facet.
    """
    original_id = bundle.context.run_id
    try:
        run_id = str(UUID(original_id))
    except ValueError:
        run_id = str(uuid5(NAMESPACE_URL, "chunk-embed:" + namespace + ":" + original_id))
    facet_base = {
        "_producer": "urn:chunk-embed:sdk:0.1.0",
        "_schemaURL": "https://openlineage.io/spec/2-0-2/OpenLineage.json#/$defs/RunFacet",
    }
    run_facet = {
        **facet_base,
        "originalRunId": original_id,
        "ingestionId": bundle.context.ingestion_id,
        "operationId": bundle.context.operation_id,
        "attemptId": bundle.context.attempt_id,
        "completeness": bundle.completeness,
        "durability": bundle.durability,
    }
    event_type = {
        "running": "RUNNING",
        "complete": "COMPLETE",
        "failed": "FAIL",
        "partial": "OTHER",
        "cancelled": "ABORT",
    }[bundle.status]
    inputs = []
    for record in bundle.records:
        if isinstance(record, SourceObject):
            inputs.append(
                {
                    "namespace": namespace + ":" + record.source_id,
                    "name": record.logical_object_id,
                    "facets": {
                        "version": {
                            **facet_base,
                            "_schemaURL": "https://openlineage.io/spec/2-0-2/OpenLineage.json#/$defs/DatasetFacet",
                            "datasetVersion": record.version,
                        }
                    },
                }
            )
    facets = {"chunkEmbedExecution": run_facet}
    if include_metadata_summary:
        facets["documentParserMetadata"] = _metadata_summary(bundle, "urn:chunk-embed:sdk:0.1.0")
    return {
        "eventType": event_type,
        "eventTime": (
            bundle.events[-1].occurred_at if bundle.events else bundle.context.created_at
        ).isoformat(),
        "run": {"runId": run_id, "facets": facets},
        "job": {"namespace": namespace, "name": job_name, "facets": {}},
        "inputs": inputs,
        "outputs": [
            {"namespace": namespace, "name": identifier, "facets": {}}
            for identifier in bundle.output_ids
        ],
        "producer": "urn:chunk-embed:sdk:0.1.0",
        "schemaURL": "https://openlineage.io/spec/2-0-2/OpenLineage.json#/$defs/RunEvent",
    }


export_openlineage = to_openlineage


def to_openlineage_events(
    bundle: ProvenanceBundle,
    *,
    namespace="document-parser",
    job_name="document-pipeline",
    include_metadata_summary=False,
) -> list[dict]:
    """Pure stage-aware export. Dataset names are stable opaque logical identities."""
    from .identity import digest
    from .provenance import ArtifactVersion, ProcessingDefinition

    bundle = ProvenanceBundle.model_validate(bundle.model_dump())
    producer = "urn:document-parser:sdk:0.1.0"
    try:
        root_id = str(UUID(bundle.context.run_id))
    except ValueError:
        root_id = str(uuid5(NAMESPACE_URL, namespace + ":" + bundle.context.run_id))
    schema = "https://openlineage.io/spec/2-0-2/OpenLineage.json#/$defs/RunEvent"
    artifacts = {r.id: r for r in bundle.records if isinstance(r, ArtifactVersion)}
    definitions = {r.id: r for r in bundle.records if isinstance(r, ProcessingDefinition)}

    # These content-addressed custom schemas ship in schemas/openlineage.
    def facet(name, values):
        from .lineage_schemas import CUSTOM_FACETS

        definition = CUSTOM_FACETS[name]
        return {"_producer": producer, "_schemaURL": definition["$id"], **values}

    def datasets(ids):
        output = []
        for identity in sorted(set(ids)):
            artifact = artifacts.get(identity)
            if artifact is None:
                continue
            output.append(
                {
                    "namespace": namespace,
                    "name": "artifact:"
                    + digest(
                        (
                            bundle.context.tenant_id,
                            artifact.logical_artifact_id,
                            artifact.artifact_kind,
                        )
                    ),
                    "facets": {
                        "version": {
                            "_producer": producer,
                            "_schemaURL": "https://openlineage.io/spec/facets/1-0-0/DatasetVersionDatasetFacet.json#/$defs/DatasetVersionDatasetFacet",
                            "datasetVersion": artifact.content_sha256,
                        },
                        "documentParserArtifact": facet(
                            "artifact",
                            {
                                "artifactId": artifact.id,
                                "kind": artifact.artifact_kind,
                                "sourceVersionId": artifact.source_version_id,
                            },
                        ),
                    },
                }
            )
        return output

    def event(state, run_id, name, when, inputs, outputs, facets):
        return {
            "eventType": state,
            "eventTime": when.isoformat(),
            "run": {"runId": run_id, "facets": facets},
            "job": {"namespace": namespace, "name": name, "facets": {}},
            "inputs": datasets(inputs),
            "outputs": datasets(outputs),
            "producer": producer,
            "schemaURL": schema,
        }

    terminal = {
        "complete": "COMPLETE",
        "failed": "FAIL",
        "cancelled": "ABORT",
        "running": "RUNNING",
        "partial": "OTHER",
    }[bundle.status]
    execution = facet(
        "execution",
        {
            "originalRunId": bundle.context.run_id,
            "ingestionId": bundle.context.ingestion_id,
            "completeness": bundle.completeness,
            "durability": bundle.durability,
        },
    )
    captured = [r.id for r in artifacts.values() if r.artifact_kind == "captured"]
    root_facets = {"documentParserExecution": execution}
    if include_metadata_summary:
        root_facets["documentParserMetadata"] = _metadata_summary(bundle, producer)
    events = [
        event(
            "START",
            root_id,
            job_name,
            bundle.context.created_at,
            captured,
            [],
            root_facets,
        )
    ]
    for edge in bundle.edges:
        if edge.relation != "executed_as" or edge.parent_id not in definitions:
            continue
        definition = definitions[edge.parent_id]
        operation = edge.child_id
        stage_events = [
            e
            for e in bundle.events
            if e.operation_id == operation and e.run_id == bundle.context.run_id
        ]
        if not stage_events:
            continue
        stage_id = str(
            uuid5(NAMESPACE_URL, namespace + ":" + bundle.context.run_id + ":" + operation)
        )
        parent = {
            "_producer": producer,
            "_schemaURL": "https://openlineage.io/spec/facets/1-0-0/ParentRunFacet.json#/$defs/ParentRunFacet",
            "run": {"runId": root_id},
            "job": {"namespace": namespace, "name": job_name},
        }
        stage = facet(
            "stage",
            {
                "operationId": operation,
                "definitionId": definition.id,
                "configDigest": definition.config_digest,
            },
        )
        generated = {
            e.child_id
            for e in bundle.edges
            if e.parent_id == operation and e.relation == "generated"
        }
        if definition.name == "chunk":
            generated.update(r.id for r in artifacts.values() if r.artifact_kind == "chunked")
        if definition.name == "embed":
            generated.update(r.id for r in artifacts.values() if r.artifact_kind == "embedded")
        inputs = {
            e.parent_id
            for e in bundle.edges
            if e.child_id in generated and e.parent_id in artifacts
        }
        events.append(
            event(
                "START",
                stage_id,
                definition.name,
                stage_events[0].occurred_at,
                inputs,
                [],
                {"parent": parent, "documentParserStage": stage},
            )
        )
        last = stage_events[-1]
        state = (
            "FAIL"
            if last.event_type.endswith("failed")
            else (
                "ABORT"
                if last.event_type.endswith("cancelled")
                else "COMPLETE"
                if any(e.event_type.endswith("accepted") for e in stage_events)
                else "RUNNING"
            )
        )
        events.append(
            event(
                state,
                stage_id,
                definition.name,
                last.occurred_at,
                inputs,
                generated,
                {"parent": parent, "documentParserStage": stage},
            )
        )
    end = bundle.events[-1].occurred_at if bundle.events else bundle.context.created_at
    events.append(
        event(
            terminal,
            root_id,
            job_name,
            end,
            captured,
            bundle.output_ids,
            root_facets,
        )
    )
    return events
