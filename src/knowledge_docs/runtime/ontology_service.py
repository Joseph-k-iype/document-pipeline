"""Runtime composition for isolated RDF operations and pinned vocabulary context.

Projection attempts use unique concrete indices. A failed attempt is an orphan,
never a mutable shared index or a reason to silently switch retrieval backends.
"""

import hashlib
import json
import re
import threading
import uuid
from itertools import chain

from ..adapters.ontology_elastic import ElasticOntologyTermIndex
from ..errors import (
    CapabilityUnavailableError,
    ConflictError,
    EvidenceIntegrityError,
    InputValidationError,
    ResourceLimitError,
    UnsupportedFormatError,
    ValidationFailure,
)
from ..identity import digest
from ..ontology.models import DependencyArtifact, OntologyBundle, ValidationReport
from ..ontology.retrieval import LocalOntologyTermIndex, OntologyContextRetriever
from .artifacts import ArtifactRef
from .ontology_worker import OntologyExecutor, WorkerLimits


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def _record_digest(records):
    result = hashlib.sha256()
    for record in records:
        result.update(_canonical(record))
        result.update(b"\n")
    return result.hexdigest()


class OntologyService:
    def __init__(self, runtime):
        self.runtime = runtime
        self._retrievers: dict[tuple[str, str, str], OntologyContextRetriever] = {}
        self._projection_lock = threading.Lock()

    def _executor(self, principal):
        manager = self.runtime.ontologies
        return OntologyExecutor(
            self.runtime.artifacts,
            tenant_id=principal.tenant_id,
            limits=WorkerLimits(
                max_input_bytes=getattr(manager, "max_input_bytes", 8 * 1024 * 1024),
                max_triples=getattr(manager, "max_triples", 100000),
                wall_seconds=getattr(manager, "max_seconds", 30),
                max_import_depth=getattr(manager, "max_import_depth", 8),
            ),
        )

    def _put(self, text, principal):
        if not isinstance(text, str):
            raise InputValidationError("RDF input must be text", stage="ontology")
        return self.runtime.artifacts.put(
            text.encode(),
            tenant_id=principal.tenant_id,
            kind="ontology-inputs",
            content_type="application/octet-stream",
        )

    @staticmethod
    def _dependencies(supplied):
        normalized = {}
        for uri, value in (supplied or {}).items():
            if not isinstance(uri, str):
                raise InputValidationError(
                    "Ontology dependency identifiers must be IRIs", stage="ontology"
                )
            if isinstance(value, (dict, DependencyArtifact)):
                artifact = DependencyArtifact.model_validate(value)
                if artifact.uri != uri or artifact.version_id != digest(artifact.content):
                    raise EvidenceIntegrityError(
                        "Registered dependency identity does not match its content",
                        stage="ontology",
                    )
                if artifact.syntax.lower() not in {"turtle", "ttl"}:
                    raise UnsupportedFormatError(
                        "Registered OWL imports currently require Turtle artifacts",
                        stage="ontology",
                    )
                value = artifact.content
            if not isinstance(value, str):
                raise InputValidationError(
                    "Registered dependencies must contain local RDF text", stage="ontology"
                )
            normalized[uri] = value
        return normalized

    def import_bundle(self, request, principal) -> OntologyBundle:
        request = dict(request)
        request["dependencies"] = self._dependencies(request.get("dependencies"))
        if getattr(self.runtime.adapters, "ontology", None) is not None:
            return self.runtime.ontologies.import_bundle(**request)
        if set(request) - {"content", "syntax", "name", "dependencies"} or "content" not in request:
            raise InputValidationError(
                "Ontology import requires content and supported options", stage="ontology"
            )
        content = self._put(request["content"], principal)
        dependencies = {
            uri: self._put(value, principal) for uri, value in request["dependencies"].items()
        }
        result = self._executor(principal).import_bundle(
            content,
            syntax=request.get("syntax", "turtle"),
            name=request.get("name", "Ontology"),
            dependencies=dependencies,
        )
        return OntologyBundle.model_validate_json(self.runtime.artifacts.get(result))

    def upload(
        self,
        filename,
        payload,
        principal,
        *,
        name=None,
        syntax=None,
        ontology_id=None,
        base_version=None,
        dependencies=None,
    ):
        if not isinstance(payload, bytes) or not payload:
            raise InputValidationError("Upload a nonempty ontology file", stage="ontology")
        if len(payload) > min(
            self.runtime.settings.max_upload_bytes, self._executor(principal).limits.max_input_bytes
        ):
            raise ResourceLimitError("Ontology file exceeds byte budget", stage="ontology")
        if not isinstance(filename, str) or not filename or len(filename) > 500:
            raise InputValidationError("Ontology upload requires a filename", stage="ontology")
        filename = filename.replace("\\", "/").rsplit("/", 1)[-1]
        if not syntax:
            extension = filename.rsplit(".", 1)[-1].lower()
            syntax = {
                "ttl": "turtle",
                "n3": "n3",
                "nt": "ntriples",
                "nq": "nquads",
                "trig": "trig",
                "rdf": "rdf/xml",
                "owl": "rdf/xml",
                "xml": "rdf/xml",
                "json": "json-ld",
                "jsonld": "json-ld",
            }.get(extension)
            if not syntax:
                raise UnsupportedFormatError(
                    "Select the RDF syntax for this file", stage="ontology"
                )
        try:
            content = payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise InputValidationError(
                "Ontology files must use UTF-8 text", stage="ontology"
            ) from exc
        request = {
            "content": content,
            "syntax": syntax,
            "dependencies": dependencies,
            "ontology_id": ontology_id,
            "base_version": base_version,
        }
        if name is not None:
            request["name"] = name
        elif not ontology_id:
            request["name"] = filename
        return self.import_version(request, principal, filename=filename, payload=payload)

    def import_version(self, request, principal, *, filename="ontology.ttl", payload=None):
        """Persist the immutable bundle, file receipt and family head atomically."""
        from .client import now

        request = dict(request)
        ontology_id = request.pop("ontology_id", None)
        base_version = request.pop("base_version", None)
        if bool(ontology_id) != bool(base_version):
            raise InputValidationError(
                "Appending a version requires ontology_id and base_version together",
                stage="ontology",
            )
        current = self.runtime._get("ontology", ontology_id, principal) if ontology_id else None
        if current:
            if current["payload"]["version_id"] != base_version:
                raise ConflictError("Ontology family has a newer version; reload before uploading")
            request.setdefault("name", current["payload"]["name"])
        if "name" in request and (
            not isinstance(request["name"], str)
            or not request["name"].strip()
            or len(request["name"]) > 500
        ):
            raise InputValidationError(
                "Ontology name must be 1 to 500 characters", stage="ontology"
            )
        bundle = self.import_bundle(request, principal)
        ontology_id = ontology_id or bundle.ontology_id
        if current is None and self.runtime.ledger.get(
            "ontology", ontology_id, tenant=principal.tenant_id
        ):
            raise ConflictError("Ontology family exists; select it and provide its base_version")
        if self.runtime.ledger.get(
            "ontology_version", bundle.version_id, tenant=principal.tenant_id
        ):
            raise ConflictError("This ontology version already exists and is immutable")
        value = {**bundle.model_dump(), "ontology_id": ontology_id}
        source = self.runtime.artifacts.put(
            payload if payload is not None else bundle.content.encode("utf-8"),
            tenant_id=principal.tenant_id,
            kind="ontology-originals",
            content_type="application/octet-stream",
        )
        receipt = {
            "ontology_id": ontology_id,
            "version_id": bundle.version_id,
            "source": {"filename": filename, "artifact": source.model_dump()},
            "uploaded_at": now(),
            "base_version": base_version,
            "actor_id": principal.actor_id,
        }
        self.runtime.ledger.put_records(
            [
                dict(
                    kind="ontology",
                    id=ontology_id,
                    payload=value,
                    expected_revision=current["revision"] if current else 0,
                    parents=[bundle.version_id],
                ),
                dict(
                    kind="ontology_version",
                    id=bundle.version_id,
                    payload=value,
                    expected_revision=0,
                    parents=list(bundle.imports.values())
                    + ([base_version] if base_version else []),
                ),
                dict(
                    kind="ontology_upload",
                    id=bundle.version_id,
                    payload=receipt,
                    expected_revision=0,
                ),
            ],
            tenant=principal.tenant_id,
            actor=principal.actor_id,
        )
        return {
            **value,
            **receipt,
            "id": ontology_id,
            "term_count": len(bundle.terms),
            "profile": self.runtime.ontologies.compile_profile(bundle).model_dump(),
        }

    def version_detail(self, version_id, principal):
        value = self.runtime._get("ontology_version", version_id, principal)["payload"]
        receipt = self.runtime.ledger.get("ontology_upload", version_id, tenant=principal.tenant_id)
        return {
            **value,
            **(receipt["payload"] if receipt else {}),
            "id": value["ontology_id"],
            "term_count": len(value["terms"]),
        }

    def versions(self, ontology_id, principal):
        self.runtime._get("ontology", ontology_id, principal)
        items = []
        for row in self.runtime._iter_records("ontology_version", principal):
            if row["payload"]["ontology_id"] == ontology_id:
                value = self.version_detail(row["id"], principal)
                items.append(
                    {
                        key: value[key]
                        for key in (
                            "ontology_id",
                            "version_id",
                            "name",
                            "syntax",
                            "term_count",
                            "source",
                            "uploaded_at",
                            "base_version",
                        )
                        if key in value
                    }
                )
        return {"items": sorted(items, key=lambda item: item.get("uploaded_at", ""), reverse=True)}

    def source(self, version_id, principal):
        value = self.version_detail(version_id, principal)
        if "source" not in value:
            return value["content"].encode("utf-8")
        return self.runtime.artifacts.get(ArtifactRef.model_validate(value["source"]["artifact"]))

    def compare(self, version_id, base_version, principal):
        current = self.runtime._get("ontology_version", version_id, principal)["payload"]
        base = self.runtime._get("ontology_version", base_version, principal)["payload"]
        if current["ontology_id"] != base["ontology_id"]:
            raise InputValidationError(
                "Compare versions from the same ontology family", stage="ontology"
            )
        return self.runtime.ontologies.diff(
            OntologyBundle.model_validate(base), OntologyBundle.model_validate(current)
        ).model_dump()

    def validate(self, data, shapes, syntax, principal) -> ValidationReport:
        custom = getattr(self.runtime.adapters, "validator", None)
        custom_ontology = getattr(self.runtime.adapters, "ontology", None)
        validator = self.runtime.validator
        if (
            custom is not None
            or custom_ontology is not None
            or validator is not self.runtime.ontologies
        ):
            return validator.validate(data, shapes, syntax=syntax)
        data_ref = self._put(data, principal) if isinstance(data, str) else data
        shapes_ref = shapes if isinstance(shapes, ArtifactRef) else self._put(shapes, principal)
        result = self._executor(principal).validate(data_ref, shapes_ref, syntax=syntax)
        return ValidationReport.model_validate_json(self.runtime.artifacts.get(result))

    def validate_fragments(self, ref_iter, shapes, syntax, principal) -> ValidationReport:
        """Validate immutable fragments without joining the release in the caller."""
        validator = self.runtime.validator
        custom = (
            getattr(self.runtime.adapters, "validator", None) is not None
            or getattr(self.runtime.adapters, "ontology", None) is not None
            or validator is not self.runtime.ontologies
        )
        if custom:
            validate = getattr(validator, "validate_fragments", None)
            if not callable(validate):
                raise CapabilityUnavailableError(
                    "Configured validator lacks explicit RDF fragment capability"
                )
            shapes_ref = shapes if isinstance(shapes, ArtifactRef) else self._put(shapes, principal)
            return validate(
                ref_iter,
                shapes_ref,
                syntax=syntax,
                artifacts=self.runtime.artifacts,
                tenant_id=principal.tenant_id,
            )
        shapes_ref = shapes if isinstance(shapes, ArtifactRef) else self._put(shapes, principal)
        result = self._executor(principal).validate(ref_iter, shapes_ref, syntax=syntax)
        return ValidationReport.model_validate_json(self.runtime.artifacts.get(result))

    def retriever(self, bundle, principal) -> OntologyContextRetriever:
        factory = getattr(self.runtime.adapters, "ontology_retriever_factory", None)
        if factory is not None:
            return factory(bundle, principal)
        if not self.runtime.settings.elasticsearch_url:
            return OntologyContextRetriever(
                bundle, index=LocalOntologyTermIndex(bundle, include_unmatched=True)
            )
        terms = sorted(bundle.terms, key=lambda term: term.uri)
        if len({term.uri for term in terms}) != len(terms):
            raise InputValidationError("Ontology term IRIs must be unique", stage="ontology")
        revision = _record_digest(
            chain(
                [
                    {
                        "algorithm": "ontology-projection-v3-label-and-english",
                        "ontology_version_id": bundle.version_id,
                    }
                ],
                (term.model_dump(mode="json") for term in terms),
            )
        )
        key = (principal.tenant_id, bundle.version_id, revision)
        with self._projection_lock:
            if key not in self._retrievers:
                self._retrievers[key] = self._reuse_projection(
                    bundle, principal, revision
                ) or self._build_projection(bundle, principal, revision)
            return self._retrievers[key]

    def _elastic_client(self):
        factory = getattr(self.runtime.adapters, "ontology_elasticsearch_client_factory", None)
        if factory is not None:
            client = factory(self.runtime.settings.elasticsearch_url)
        else:
            from elasticsearch import Elasticsearch

            client = Elasticsearch(
                self.runtime.settings.elasticsearch_url, request_timeout=30, max_retries=2
            )
        return client

    def _reuse_projection(self, bundle, principal, revision):
        ledger = getattr(self.runtime, "ledger", None)
        if ledger is None or not hasattr(ledger, "scan_records"):
            # Custom ledgers without immutable scans rebuild after restart.
            return None
        cursor = None
        while True:
            page = ledger.scan_records(
                "ontology_projection",
                tenant=principal.tenant_id,
                state="ready",
                cursor=cursor,
                limit=100,
            )
            for row in page.items:
                receipt = row["payload"]
                if (
                    receipt.get("ontology_version_id") != bundle.version_id
                    or receipt.get("projection_revision") != revision
                ):
                    continue
                artifact = ArtifactRef.model_validate(receipt["artifact"])
                pinned = json.loads(self.runtime.artifacts.get(artifact))
                if pinned != {key: value for key, value in receipt.items() if key != "artifact"}:
                    raise EvidenceIntegrityError(
                        "Ontology projection receipt differs from its immutable artifact"
                    )
                prefix = (
                    f"kdocs-ontology-{digest(principal.tenant_id)[:16]}-"
                    f"{digest(bundle.version_id)[:16]}-{revision[:16]}-"
                )
                index = receipt.get("concrete_index", "")
                if (
                    not re.fullmatch(re.escape(prefix) + r"[0-9a-f]{16}", index)
                    or receipt.get("tenant_id") != principal.tenant_id
                ):
                    raise EvidenceIntegrityError(
                        "Ontology projection receipt has the wrong concrete identity"
                    )
                projection = ElasticOntologyTermIndex(
                    self._elastic_client(), index, revision=revision, tenant_id=principal.tenant_id
                )
                expected, count = self._verify_projection(projection, bundle)
                if (
                    receipt.get("projection_digest") != expected
                    or receipt.get("term_count") != count
                ):
                    raise EvidenceIntegrityError(
                        "Ontology projection readiness receipt has an invalid content identity"
                    )
                return OntologyContextRetriever(bundle, index=projection)
            if page.next_cursor is None:
                if not page.complete:
                    raise ValidationFailure("Ontology projection receipt scan is incomplete")
                return None
            cursor = page.next_cursor

    def _build_projection(self, bundle, principal, revision):
        client = self._elastic_client()
        index = (
            f"kdocs-ontology-{digest(principal.tenant_id)[:16]}-"
            f"{digest(bundle.version_id)[:16]}-{revision[:16]}-{uuid.uuid4().hex[:16]}"
        )
        projection = ElasticOntologyTermIndex(
            client, index, revision=revision, tenant_id=principal.tenant_id
        )
        result = client.indices.create(
            index=index,
            mappings=projection.mapping(),
            settings={"number_of_shards": 1, "number_of_replicas": 0},
        )
        if not result.get("acknowledged"):
            raise ValidationFailure("Ontology projection creation was not acknowledged")
        page = []
        for record in projection.projection_records(bundle):
            page.extend([{"index": {"_index": index, "_id": digest(record["uri"])}}, record])
            if len(page) >= 1000:
                self._bulk(client, page)
                page = []
        if page:
            self._bulk(client, page)
        refreshed = client.indices.refresh(index=index)
        if refreshed.get("_shards", {}).get("failed", 0):
            raise ValidationFailure("Ontology projection refresh contains failed shards")
        if not client.indices.put_settings(index=index, settings={"index.blocks.write": True}).get(
            "acknowledged"
        ):
            raise ValidationFailure("Ontology projection seal was not acknowledged")
        expected, count = self._verify_projection(projection, bundle)
        receipt = {
            "state": "ready",
            "tenant_id": principal.tenant_id,
            "ontology_version_id": bundle.version_id,
            "projection_revision": revision,
            "concrete_index": index,
            "term_count": count,
            "projection_digest": expected,
        }
        artifact = self.runtime.artifacts.put(
            _canonical(receipt),
            tenant_id=principal.tenant_id,
            kind="ontology-projections",
            content_type="application/json",
        )
        self.runtime._save(
            "ontology_projection",
            index,
            {**receipt, "artifact": artifact.model_dump()},
            principal,
            parents=[bundle.version_id],
            expected_revision=0,
        )
        return OntologyContextRetriever(bundle, index=projection)

    @staticmethod
    def _verify_projection(projection, bundle):
        client, index = projection.client, projection.index
        settings = client.indices.get_settings(
            index=index, name="index.blocks.write", flat_settings=True
        )
        if (
            set(settings) != {index}
            or str(settings[index]["settings"].get("index.blocks.write", "false")).lower() != "true"
        ):
            raise ValidationFailure("Ontology projection is not a sealed concrete index")
        expected = _record_digest(projection.projection_records(bundle))
        if client.count(index=index)["count"] != len(bundle.terms):
            raise ValidationFailure(
                "Ontology projection term count does not match the pinned bundle"
            )
        observed = hashlib.sha256()
        count, after = 0, None
        while True:
            options = {
                "index": index,
                "size": 500,
                "query": {"match_all": {}},
                "sort": [{"uri": "asc"}],
                "source": True,
            }
            if after is not None:
                options["search_after"] = after
            hits = client.search(**options)["hits"]["hits"]
            for hit in hits:
                value = hit["_source"]
                if after is not None and hit["sort"][0] <= after[0]:
                    raise ValidationFailure("Ontology projection verification did not advance")
                after = hit["sort"]
                observed.update(_canonical(value))
                observed.update(b"\n")
                count += 1
                if count > len(bundle.terms):
                    raise ValidationFailure("Ontology projection contains unexpected terms")
            if len(hits) < 500:
                break
        if count != len(bundle.terms) or observed.hexdigest() != expected:
            raise ValidationFailure(
                "Ontology projection content digest does not match the pinned bundle"
            )
        return expected, count

    @staticmethod
    def _bulk(client, operations):
        response = client.bulk(operations=operations, refresh=False)
        if response.get("errors") or any(
            entry["index"].get("status", 500) >= 300 for entry in response.get("items", [])
        ):
            raise ValidationFailure("Ontology projection contains failed bulk items")
        if len(response.get("items", [])) != len(operations) // 2:
            raise ValidationFailure("Ontology projection bulk acknowledgement is incomplete")
