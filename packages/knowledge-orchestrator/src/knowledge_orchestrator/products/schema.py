"""Full-Core product export and bundle-only semantic reconstruction."""

import hashlib
from importlib.metadata import version

from entity_extract import ExtractionResult
from entity_extract.identity import digest
from entity_extract.ontology.engine import PROFILE, validate_core
from entity_extract.ontology.models import ValidationReport
from entity_extract.ontology.product_rdf import project_product_rdf
from entity_extract.ontology.product_schema import REVISION, resolve_product_schema


def effective_extractions(root, documents):
    from .verification import _path

    return [
        ExtractionResult.model_validate_json(
            _path(
                root,
                entry.get("knowledge_view", {}).get(
                    "extraction", entry["path"] + "/extraction.json"
                ),
            ).read_text()
        )
        for entry in documents
    ]


def validation_receipt(schema, report, mapping):
    return {
        "revision": REVISION,
        "schema_identity": schema.identity,
        "projection_revision": mapping["revision"],
        "engine": report.engine,
        "engine_version": report.engine_version,
        "profile": report.profile,
        "conforms": report.conforms,
        "data_sha256": report.data_sha256,
        "shapes_sha256": report.shapes_sha256,
        "validation_id": digest(
            {
                "schema": schema.identity,
                "data": report.data_sha256,
                "shapes": report.shapes_sha256,
                "engine": report.engine_version,
                "policy": report.policy,
            }
        ),
        "claim_count": len(mapping["claims"]),
    }


def export_schema(root, schema, documents, *, monitor, context, directory_name="schema"):
    from .builder import write_json

    directory = root / directory_name
    directory.mkdir()
    for name, text in [
        ("base-ontology.ttl", schema.base_ontology),
        ("base-shapes.ttl", schema.base_shapes),
        ("domain-ontology.ttl", schema.config.ontology),
        ("domain-shapes.ttl", schema.config.shapes),
        ("ontology.ttl", schema.ontology),
        ("shapes.ttl", schema.shapes),
    ]:
        (directory / name).write_text(text)
    write_json(directory / "config.json", schema.config)
    for uri, text in sorted(schema.config.dependencies.items()):
        name = hashlib.sha256(uri.encode()).hexdigest() + ".ttl"
        path = directory / "dependencies" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)
    with monitor.operation("knowledge_product.rdf.project", context=context):
        text, mapping = project_product_rdf(effective_extractions(root, documents), schema)
    (directory / "knowledge.ttl").write_text(text)
    write_json(directory / "mapping.json", mapping)
    try:
        with monitor.operation("knowledge_product.shacl.validate", context=context):
            report = validate_core(text, schema.shapes, ontology=schema.ontology)
    except Exception as error:
        write_json(
            directory / "failure.json",
            {
                "status": "failed",
                "error_type": type(error).__name__,
                "message": "Full SHACL Core validation did not complete",
            },
        )
        raise
    write_json(directory / "report.json", report)
    (directory / "report.ttl").write_text(report.report_graph)
    return validation_receipt(schema, report, mapping)


def _verify_schema(
    root,
    manifest,
    *,
    directory_name="schema",
    receipt_key="schema_validation",
    documents=None,
    parent=None,
):
    from .verification import _load, _path

    documents = manifest["documents"] if documents is None else documents
    receipt = manifest.get(receipt_key)
    has_files = any(str(a["path"]).startswith(f"{directory_name}/") for a in manifest["artifacts"])
    if receipt is None:
        if has_files or any(
            "schema_validation_id" in d["acknowledgement"] for d in manifest["documents"]
        ):
            raise ValueError("Schema validation protocol marker is missing")
        return {"status": "not_performed", "profile": None, "conforms": None}
    from entity_extract.ontology.rdf_terms import local_graph
    from rdflib.compare import isomorphic

    if receipt.get("revision") != REVISION or receipt.get("profile") != PROFILE:
        raise ValueError("Unsupported schema validation protocol")
    if receipt.get("engine") != "pyshacl" or receipt.get("engine_version") != version("pyshacl"):
        raise ValueError("SHACL verification requires the recorded engine version")
    directory = _path(root, directory_name)
    schema = resolve_product_schema(_load(directory / "config.json"))
    expected_files = {
        f"{directory_name}/config.json",
        f"{directory_name}/knowledge.ttl",
        f"{directory_name}/mapping.json",
        f"{directory_name}/report.json",
        f"{directory_name}/report.ttl",
    }
    for name, text in [
        ("base-ontology.ttl", schema.base_ontology),
        ("base-shapes.ttl", schema.base_shapes),
        ("domain-ontology.ttl", schema.config.ontology),
        ("domain-shapes.ttl", schema.config.shapes),
        ("ontology.ttl", schema.ontology),
        ("shapes.ttl", schema.shapes),
    ]:
        expected_files.add(f"{directory_name}/" + name)
        if _path(root, f"{directory_name}/" + name).read_text() != text:
            raise ValueError("Schema artifact differs from pinned base/domain inputs")
    for uri, text in schema.config.dependencies.items():
        name = f"{directory_name}/dependencies/" + hashlib.sha256(uri.encode()).hexdigest() + ".ttl"
        expected_files.add(name)
        if _path(root, name).read_text() != text:
            raise ValueError("Schema dependency differs from pinned input")
    actual_files = {
        a["path"] for a in manifest["artifacts"] if a["path"].startswith(f"{directory_name}/")
    }
    if actual_files != expected_files:
        raise ValueError("Schema artifact inventory is incomplete or ambiguous")
    extractions = effective_extractions(root, documents)
    text, mapping = project_product_rdf(extractions, schema)
    if _load(directory / "mapping.json") != mapping or not isomorphic(
        local_graph((directory / "knowledge.ttl").read_text()),
        local_graph(text),
    ):
        raise ValueError("RDF projection does not reproduce from the effective extraction")
    # Schema provenance must be actual extraction input, not only export decoration.
    for entry in documents:
        run = _load(_path(root, entry["path"] + "/orchestration.json"))
        contexts = [
            run["payloads"][c["artifact"]["id"]]
            for c in run["captures"]
            if c["kind"] == "extraction_ontology" and c.get("artifact")
        ]
        expected = {
            "ontology": schema.bundle.model_dump(mode="json"),
            "class_uris": list(schema.class_uris) if schema.class_uris is not None else None,
        }
        if not contexts or any(c != expected for c in contexts):
            raise ValueError("Schema ontology is not the captured extraction dependency")
    stored = ValidationReport.model_validate(_load(directory / "report.json"))
    report = validate_core(text, schema.shapes, ontology=schema.ontology)
    if (
        not report.conforms
        or not stored.conforms
        or stored.model_dump(exclude={"report_graph"})
        != report.model_dump(exclude={"report_graph"})
    ):
        raise ValueError("SHACL report does not reproduce")
    for data in (stored.report_graph, (directory / "report.ttl").read_text()):
        if not isomorphic(
            local_graph(data),
            local_graph(report.report_graph),
        ):
            raise ValueError("SHACL RDF report does not reproduce")
    expected_receipt = validation_receipt(schema, report, mapping)
    if parent is not None:
        expected_receipt["parent_validation_id"] = parent
    if receipt != expected_receipt:
        raise ValueError("Schema validation receipt differs from the verified outcome")
    return receipt


def verify_schema(root, manifest):
    has_review = "review_schema_validation" in manifest
    has_files = any(a["path"].startswith("review-schema/") for a in manifest["artifacts"])
    if has_review != has_files or has_review and "semantic_review" not in manifest:
        raise ValueError("Review schema validation protocol is incomplete")
    documents = manifest["documents"]
    if has_review:
        # Manual review derives a second graph; immutable source receipts still
        # refer to the original processing validation and raw extractions.
        documents = [
            {k: v for k, v in entry.items() if k != "knowledge_view"} for entry in documents
        ]
    original = _verify_schema(root, manifest, documents=documents)
    if "schema_validation" in manifest and any(
        d["acknowledgement"].get("schema_validation_id") != original["validation_id"]
        for d in manifest["documents"]
    ):
        raise ValueError("Schema validation acknowledgement receipt is missing")
    if has_review:
        derived = _verify_schema(
            root,
            manifest,
            directory_name="review-schema",
            receipt_key="review_schema_validation",
            parent=original["validation_id"],
        )
        return {**original, "review": derived}
    return original
