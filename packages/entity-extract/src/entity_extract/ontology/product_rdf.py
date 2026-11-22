"""Lossless qualified RDF projection of canonical source claims."""

import json

from ..identity import digest
from ..structured.vocabulary import CLASS, PROPERTY
from .product_schema import NS, canonical_graph


def project_product_rdf(extractions, schema):
    """Return local Turtle (N-Triples subset) and an original-ID mapping.

    Relation tuples are reified records. They are never asserted as unconditional
    source facts, even when their current qualifiers permit a positive shortcut.
    """
    from rdflib import RDF, RDFS, Graph, Literal, Namespace, URIRef

    graph = Graph()
    kp = Namespace(NS)
    class_bindings = {CLASS + name: uri for name, uri in schema.config.class_bindings.items()}
    predicate_bindings = {
        PROPERTY + name: uri for name, uri in schema.config.predicate_bindings.items()
    }
    mapping = {
        "revision": "qualified-rdf-v1",
        "schema_identity": schema.identity,
        "documents": [],
        "entities": [],
        "claims": [],
        "evidence": [],
    }

    def node(kind, *identity):
        return URIRef(NS + "record:" + kind + ":" + digest(identity))

    def text(subject, predicate, value):
        graph.add((subject, predicate, Literal(value, normalize=False)))

    for result in extractions:
        document = result.document
        did = document.document_id
        doc = node("document", did)
        graph.add((doc, RDF.type, kp.Document))
        text(doc, kp.canonicalId, did)
        text(doc, kp.sourceSHA256, document.source.sha256)
        text(doc, kp.extractionId, result.id)
        mapping["documents"].append(
            {"document_id": did, "extraction_id": result.id, "rdf_id": str(doc)}
        )
        entities = {}
        for entity in result.entities:
            eid = node("entity", did, entity.id)
            entities[entity.id] = eid
            graph.add((eid, RDF.type, kp.Entity))
            graph.add((eid, RDF.type, URIRef(entity.kind)))
            graph.add((eid, kp.canonicalKind, URIRef(entity.kind)))
            text(eid, kp.canonicalId, entity.id)
            text(eid, RDFS.label, entity.label)
            graph.add((eid, kp.document, doc))
            bound_kind = class_bindings.get(entity.kind, entity.kind)
            if bound_kind != entity.kind:
                graph.add((eid, RDF.type, URIRef(bound_kind)))
            mapping["entities"].append(
                {
                    "document_id": did,
                    "entity_id": entity.id,
                    "rdf_id": str(eid),
                    "canonical_kind": entity.kind,
                    "bound_kind": bound_kind,
                }
            )
        evidence = {item.assertion_id: item for item in result.evidence}
        for claim in result.assertions:
            cid = node("claim", did, claim.id)
            graph.add((cid, RDF.type, kp.Claim))
            graph.add((cid, RDF.type, RDF.Statement))
            text(cid, kp.canonicalId, claim.id)
            graph.add((cid, kp.document, doc))
            graph.add((cid, RDF.subject, entities[claim.subject_id]))
            predicate = predicate_bindings.get(claim.predicate_uri, claim.predicate_uri)
            graph.add((cid, RDF.predicate, URIRef(predicate)))
            graph.add((cid, kp.canonicalPredicate, URIRef(claim.predicate_uri)))
            if claim.object_id is not None:
                obj = entities[claim.object_id]
            else:
                if claim.language and claim.datatype and claim.datatype != str(RDF.langString):
                    raise ValueError("Literal language and datatype conflict")
                obj = Literal(
                    claim.literal,
                    datatype=URIRef(claim.datatype)
                    if claim.datatype and not claim.language
                    else None,
                    lang=claim.language,
                    normalize=False,
                )
            graph.add((cid, RDF.object, obj))
            q = claim.qualifiers
            text(cid, kp.polarity, q.polarity if q else "unknown")
            text(cid, kp.modality, q.modality if q else "unknown")
            text(cid, kp.semanticStatus, q.semantic_status or "unassessed" if q else "unassessed")
            text(cid, kp.claimState, claim.state)
            text(cid, kp.ontologyVersion, claim.ontology_version)
            # Preserve the entire canonical qualifier/validity representation too.
            text(
                cid,
                kp.canonicalClaim,
                json.dumps(claim.model_dump(mode="json"), ensure_ascii=False, sort_keys=True),
            )
            spans = []
            for index, span in enumerate(evidence[claim.id].spans):
                sid = node("evidence", did, claim.id, index)
                spans.append(sid)
                graph.add((cid, kp.evidence, sid))
                graph.add((sid, RDF.type, kp.Evidence))
                graph.add((sid, kp.document, doc))
                for key in ("block_id", "start", "end", "quote"):
                    predicate = {
                        "block_id": kp.blockId,
                        "start": kp.start,
                        "end": kp.end,
                        "quote": kp.quote,
                    }[key]
                    text(sid, predicate, getattr(span, key))
                for ref in span.evidence_refs:
                    text(sid, kp.evidenceRef, ref)
                mapping["evidence"].append(
                    {
                        "document_id": did,
                        "assertion_id": claim.id,
                        "span_index": index,
                        "block_id": span.block_id,
                        "rdf_id": str(sid),
                    }
                )
            if q:
                for condition in q.conditions:
                    text(cid, kp.condition, condition)
                if q.scope_id:
                    text(cid, kp.scopeId, q.scope_id)
                for index, context in enumerate(q.context or ()):
                    ctx = node("context", did, claim.id, index)
                    graph.add((cid, kp.context, ctx))
                    graph.add((ctx, RDF.type, kp.Context))
                    text(ctx, kp.role, context.role)
                    text(ctx, RDF.value, context.value)
                    if context.entity_id:
                        graph.add((ctx, kp.entity, entities[context.entity_id]))
                for index, field in enumerate(q.field_support or ()):
                    support = node("field", did, claim.id, index)
                    graph.add((cid, kp.fieldSupport, support))
                    graph.add((support, RDF.type, kp.FieldSupport))
                    text(support, kp.field, field.field)
                    for evidence_index in field.evidence_indices:
                        graph.add((support, kp.evidence, spans[evidence_index]))
            mapping["claims"].append(
                {
                    "document_id": did,
                    "extraction_id": result.id,
                    "assertion_id": claim.id,
                    "rdf_id": str(cid),
                    "canonical_predicate": claim.predicate_uri,
                    "bound_predicate": str(graph.value(cid, RDF.predicate)),
                }
            )
    if not mapping["claims"]:
        raise ValueError("Product RDF requires nonempty effective claims")
    for values in (mapping[k] for k in ("documents", "entities", "claims", "evidence")):
        values.sort(key=lambda value: json.dumps(value, sort_keys=True))
    return canonical_graph(graph), mapping
