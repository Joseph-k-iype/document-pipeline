"""Pinned additive product schemas and explicit canonical/domain bindings."""

import hashlib
from functools import lru_cache
from importlib.resources import files

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..identity import digest
from ..structured.vocabulary import CLASS, KINDS, PREDICATES, PROPERTY
from .manager import OntologyManager
from .models import OntologyBundle, freeze_value
from .rdf_terms import local_graph

NS = "urn:knowledge-sdk:product:v1:"
REVISION = "knowledge-product-schema-v1"


class ProductSchema(BaseModel):
    """Local Turtle extensions. Bindings use canonical kind/predicate names."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    ontology: str = Field(default="", max_length=2_000_000)
    shapes: str = Field(default="", max_length=2_000_000)
    dependencies: dict[str, str] = Field(default_factory=dict, max_length=64)
    class_bindings: dict[str, str] = Field(default_factory=dict, max_length=len(KINDS))
    predicate_bindings: dict[str, str] = Field(default_factory=dict, max_length=len(PREDICATES))
    class_uris: tuple[str, ...] | None = Field(default=None, min_length=1, max_length=len(KINDS))

    @model_validator(mode="after")
    def immutable_bindings(self):
        for name in ("dependencies", "class_bindings", "predicate_bindings"):
            object.__setattr__(self, name, freeze_value(getattr(self, name)))
        return self

    @classmethod
    def from_files(cls, *, ontology=None, shapes=None, **kwargs):
        from pathlib import Path

        return cls(
            ontology=Path(ontology).read_text() if ontology else "",
            shapes=Path(shapes).read_text() if shapes else "",
            **kwargs,
        )


class ResolvedProductSchema(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    revision: str = REVISION
    config: ProductSchema
    identity: str
    base_ontology: str
    base_shapes: str
    base_ontology_sha256: str
    base_shapes_sha256: str
    ontology: str
    shapes: str
    bundle: OntologyBundle
    class_uris: tuple[str, ...] | None

    def guidance(self):
        return {
            "schema_identity": self.identity,
            "class_bindings": self.config.class_bindings,
            "predicate_bindings": self.config.predicate_bindings,
        }


def canonical_graph(graph):
    from rdflib.compare import to_canonical_graph

    return "".join(sorted(to_canonical_graph(graph).serialize(format="nt").splitlines(True)))


def _extension(text, config):
    graph = local_graph(text)
    if any(str(s).startswith((NS, CLASS, PROPERTY)) for s, _, _ in graph):
        raise ValueError("Domain schema cannot redefine reserved SDK terms or shapes")
    if text:
        imported = OntologyManager().import_bundle(text, dependencies=config.dependencies)
        # Imported normalized quads may have named dependency graphs; use their union.
        graph = local_graph(imported.nquads, "nquads")
        if any(str(s).startswith((NS, CLASS, PROPERTY)) for s, _, _ in graph):
            raise ValueError("Imported domain schema cannot redefine reserved SDK terms")
    return graph


@lru_cache(maxsize=32)
def _resolved_json(encoded):
    from rdflib import RDF, Namespace, URIRef

    config = ProductSchema.model_validate_json(encoded)
    resource = files("entity_extract.ontology").joinpath("resources")
    base_ontology = resource.joinpath("product-ontology.ttl").read_text()
    base_shapes = resource.joinpath("product-shapes.ttl").read_text()
    ontology_graph = local_graph(base_ontology) + _extension(config.ontology, config)
    shapes_graph = local_graph(base_shapes) + _extension(config.shapes, config)
    owl = Namespace("http://www.w3.org/2002/07/owl#")
    rdfs = Namespace("http://www.w3.org/2000/01/rdf-schema#")
    for mapping, allowed, role in [
        (config.class_bindings, KINDS, "class"),
        (config.predicate_bindings, PREDICATES, "property"),
    ]:
        if len(set(mapping.values())) != len(mapping):
            raise ValueError("Domain term bindings must be unambiguous")
        for name, target in mapping.items():
            if (
                name not in allowed
                or not isinstance(target, str)
                or not target
                or len(target) > 2000
                or ":" not in target
                or any(c.isspace() for c in target)
            ):
                raise ValueError("Invalid canonical/domain term binding")
            types = set(ontology_graph.objects(URIRef(target), RDF.type))
            expected = (
                {owl.Class, rdfs.Class}
                if role == "class"
                else {RDF.Property, owl.ObjectProperty, owl.DatatypeProperty}
            )
            if not types.intersection(expected):
                raise ValueError("Binding target must be a declared ontology " + role)
            if role == "property" and (
                (PREDICATES[name] == "resource" and owl.DatatypeProperty in types)
                or (PREDICATES[name] == "literal" and owl.ObjectProperty in types)
            ):
                raise ValueError("Binding changes the canonical predicate object role")
    reverse = {v: CLASS + k for k, v in config.class_bindings.items()}
    scope = tuple(reverse.get(uri, uri) for uri in config.class_uris) if config.class_uris else None
    if scope is not None and not set(scope).issubset({CLASS + k for k in KINDS}):
        raise ValueError("Product class scope must select canonical or explicitly bound classes")
    ontology = canonical_graph(ontology_graph)
    shapes = canonical_graph(shapes_graph)
    from .engine import POLICY, validate_core

    preflight = validate_core("", shapes, ontology=ontology)
    identity = digest(
        {
            "revision": REVISION,
            "config": config.model_dump(),
            "base_ontology": base_ontology,
            "base_shapes": base_shapes,
            "validation_policy": POLICY,
            "engine_version": preflight.engine_version,
        }
    )
    resolved = ResolvedProductSchema(
        config=config,
        identity=identity,
        base_ontology=base_ontology,
        base_shapes=base_shapes,
        base_ontology_sha256=hashlib.sha256(base_ontology.encode()).hexdigest(),
        base_shapes_sha256=hashlib.sha256(base_shapes.encode()).hexdigest(),
        ontology=ontology,
        shapes=shapes,
        bundle=OntologyManager()
        .import_bundle(ontology, dependencies=config.dependencies)
        .model_copy(
            update={
                "schema_identity": identity,
                "term_bindings": {
                    "classes": config.class_bindings,
                    "predicates": config.predicate_bindings,
                },
            }
        ),
        class_uris=scope,
    )
    return resolved.model_dump_json()


def resolve_product_schema(config=None):
    """Resolve before provider calls. Cached results are detached for each caller."""
    config = ProductSchema.model_validate(config or {})
    return ResolvedProductSchema.model_validate_json(_resolved_json(config.model_dump_json()))
