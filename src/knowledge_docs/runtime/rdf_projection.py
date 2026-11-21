"""Bounded immutable N-Quads fragments for an intended approved instance dataset.

The caller supplies a complete, authorized paged assertion scan. This generator
checks each batch and pinned sealed graph revision; it does not certify that a
caller-supplied bounded prefix includes the complete intended release.
"""

import json

from ..errors import (
    CapabilityUnavailableError,
    ConflictError,
    ResourceLimitError,
    ValidationFailure,
)
from ..semantic import AssertionQualifiers, AssertionRecord, permits_positive_shortcut

RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
RDF_LANG_STRING = "http://www.w3.org/1999/02/22-rdf-syntax-ns#langString"
APPROVED = {"human_verified", "policy_approved"}


def iter_instance_rdf_fragments(
    graph,
    assertion_batches,
    *,
    artifacts,
    tenant_id,
    expected_revision,
    max_batch_assertions=200,
    max_fragment_bytes=4 * 1024 * 1024,
    check_current=None,
):
    try:
        import pyoxigraph as ox
    except ImportError as exc:
        raise CapabilityUnavailableError(
            "RDF instance serialization requires the ontology extra"
        ) from exc
    if not 1 <= max_batch_assertions <= 200 or max_fragment_bytes <= 0:
        raise ValueError(
            "Instance fragment budgets must be positive and batches at most 200 assertions"
        )
    lookup = getattr(graph, "entities_by_ids", None)
    if not callable(lookup):
        raise CapabilityUnavailableError(
            "Graph adapter requires bounded entity lookup for instance RDF"
        )

    def current():
        if check_current:
            check_current()
        if graph.head() != {"revision": expected_revision, "state": "sealed"}:
            raise ConflictError("Pinned sealed graph changed during instance RDF staging")

    current()
    for batch in assertion_batches:
        current()
        if not isinstance(batch, (list, tuple)) or len(batch) > max_batch_assertions:
            raise ResourceLimitError("Instance assertion batch exceeds its explicit staging budget")
        if not batch:
            continue
        ids = set()
        for assertion in batch:
            if assertion.get("state") not in APPROVED:
                raise ValidationFailure(
                    "Only approved assertions may enter intended instance validation"
                )
            if not assertion.get("id") or not assertion.get("subject_id"):
                raise ValidationFailure("Instance assertion lacks required graph identity")
            ids.add(assertion["subject_id"])
            if assertion.get("object_id"):
                ids.add(assertion["object_id"])
        entities = lookup(sorted(ids))
        by_id = {entity["id"]: entity for entity in entities}
        if set(by_id) != ids or len(entities) != len(by_id):
            raise ValidationFailure("Instance endpoints lack unique pinned entity definitions")
        current()
        lines: list[str] = []
        seen_types: set[str] = set()
        byte_count = 0

        def add(quad, lines=lines):
            nonlocal byte_count
            line = str(quad) + " .\n"
            byte_count += len(line.encode("utf-8"))
            if byte_count > max_fragment_bytes:
                raise ResourceLimitError("Instance RDF fragment exceeds its native byte budget")
            lines.append(line)

        try:
            for assertion in batch:
                subject = ox.NamedNode("urn:kdocs:entity:" + assertion["subject_id"])
                value: ox.NamedNode | ox.Literal
                if assertion.get("object_id"):
                    value = ox.NamedNode("urn:kdocs:entity:" + assertion["object_id"])
                else:
                    literal = assertion.get("literal", "")
                    if not isinstance(literal, str):
                        raise ValidationFailure(
                            "Instance literal requires its original lexical text"
                        )
                    language, datatype = assertion.get("language"), assertion.get("datatype")
                    if language and datatype not in (None, "", RDF_LANG_STRING):
                        raise ValidationFailure(
                            "Instance literal has conflicting language and datatype"
                        )
                    value = (
                        ox.Literal(literal, language=language)
                        if language
                        else ox.Literal(
                            literal, datatype=ox.NamedNode(datatype) if datatype else None
                        )
                    )
                assertion_graph = ox.NamedNode("urn:kdocs:assertion:" + assertion["id"])
                qualified = None
                if any(
                    assertion.get(name) is not None
                    for name in ("schema_version", "qualifiers", "validity", "support_groups")
                ):
                    qualified = AssertionRecord.model_validate(assertion)
                # Legacy assertions deliberately retain their historic dataset.
                # Versioned assertions are always reified, including unknowns.
                if qualified is not None:

                    def reify(predicate, object, assertion_graph=assertion_graph):
                        add(
                            ox.Quad(
                                assertion_graph, ox.NamedNode(predicate), object, assertion_graph
                            )
                        )

                    rdf = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
                    reify(RDF_TYPE, ox.NamedNode(rdf + "Statement"))
                    reify(rdf + "subject", subject)
                    reify(rdf + "predicate", ox.NamedNode(assertion["predicate_uri"]))
                    reify(rdf + "object", value)
                    qualifiers = qualified.qualifiers or AssertionQualifiers()
                    reify("urn:kdocs:polarity", ox.Literal(qualifiers.polarity))
                    reify("urn:kdocs:modality", ox.Literal(qualifiers.modality))
                    if qualifiers.attribution is not None:
                        reify("urn:kdocs:attribution", ox.Literal(qualifiers.attribution))
                    for condition in qualifiers.conditions:
                        reify("urn:kdocs:condition", ox.Literal(condition))
                    # This lossless payload retains quantities, supporting refs,
                    # valid and recorded time, and alternative support groups.
                    reify(
                        "urn:kdocs:assertionJSON",
                        ox.Literal(
                            json.dumps(
                                qualified.model_dump(mode="json"),
                                ensure_ascii=False,
                                sort_keys=True,
                                separators=(",", ":"),
                            ),
                            datatype=ox.NamedNode(rdf + "JSON"),
                        ),
                    )
                if qualified is None or permits_positive_shortcut(qualified):
                    add(
                        ox.Quad(
                            subject,
                            ox.NamedNode(assertion["predicate_uri"]),
                            value,
                            assertion_graph,
                        )
                    )
                for entity_id in (assertion["subject_id"], assertion.get("object_id")):
                    if entity_id and entity_id not in seen_types:
                        kind = by_id[entity_id].get("kind")
                        if not isinstance(kind, str) or not kind:
                            raise ValidationFailure(
                                "Instance endpoint lacks its pinned asserted class IRI"
                            )
                        add(
                            ox.Quad(
                                ox.NamedNode("urn:kdocs:entity:" + entity_id),
                                ox.NamedNode(RDF_TYPE),
                                ox.NamedNode(kind),
                            )
                        )
                        seen_types.add(entity_id)
        except (TypeError, ValueError, KeyError) as exc:
            raise ValidationFailure("Instance RDF terms are invalid for the pinned graph") from exc
        current()
        yield artifacts.put(
            "".join(lines).encode("utf-8"),
            tenant_id=tenant_id,
            kind="instance-rdf-fragments",
            content_type="application/n-quads",
        )
    current()
