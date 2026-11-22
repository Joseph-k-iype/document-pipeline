"""Serializable ontology contracts; no ontology backend imported at module import time."""

from pydantic import Field, field_validator, model_serializer, model_validator

from ..contracts import Contract


class _FrozenList(list):
    def _deny(self, *args, **kwargs):
        raise TypeError("Ontology artifacts are immutable")

    __setitem__ = __delitem__ = __iadd__ = __imul__ = _deny
    append = clear = extend = insert = pop = remove = reverse = sort = _deny


class _FrozenDict(dict):
    def _deny(self, *args, **kwargs):
        raise TypeError("Ontology artifacts are immutable")

    __setitem__ = __delitem__ = __ior__ = _deny
    clear = pop = popitem = setdefault = update = _deny


def freeze_value(value):
    if isinstance(value, dict):
        return _FrozenDict({key: freeze_value(item) for key, item in value.items()})
    if isinstance(value, list):
        return _FrozenList(freeze_value(item) for item in value)
    return value


class OntologyContract(Contract):
    @model_validator(mode="after")
    def _freeze_collections(self):
        for name in type(self).model_fields:
            value = getattr(self, name)
            if isinstance(value, (list, dict)):
                object.__setattr__(self, name, freeze_value(value))
        return self


class ExtractionScope(OntologyContract):
    """An exact asserted-class selection; None permits all pinned classes."""

    class_uris: list[str] | None = Field(default=None, min_length=1, max_length=2000)

    @field_validator("class_uris")
    @classmethod
    def canonical_classes(cls, value):
        return sorted(set(value)) if value is not None else None


class OntologyDiagnostic(OntologyContract):
    code: str
    message: str
    severity: str = "info"


class OntologyTerm(OntologyContract):
    uri: str
    label: str
    kind: str
    definition: str = ""
    parents: list[str] = Field(default_factory=list)
    domain: list[str] = Field(default_factory=list)
    range: list[str] = Field(default_factory=list)
    labels: list[str] = Field(default_factory=list)
    definitions: list[str] = Field(default_factory=list)


class DependencyArtifact(OntologyContract):
    uri: str
    version_id: str
    content: str
    syntax: str = "turtle"


class OntologyBundle(OntologyContract):
    ontology_id: str
    version_id: str
    name: str
    syntax: str
    content: str
    terms: list[OntologyTerm]
    diagnostics: list[OntologyDiagnostic] = Field(default_factory=list)
    imports: dict[str, str] = Field(default_factory=dict)
    dependencies: list[DependencyArtifact] = Field(default_factory=list)
    nquads: str
    blank_node_scope: str
    schema_identity: str | None = None
    term_bindings: dict | None = None

    @model_serializer(mode="wrap")
    def legacy_bundle_dump(self, handler):
        value = handler(self)
        for name in ("schema_identity", "term_bindings"):
            if value.get(name) is None:
                value.pop(name, None)
        return value


class PropertyCandidate(OntologyContract):
    uri: str
    label: str
    domain: list[str]
    range: list[str]
    required: bool = False


class ExtractionProfile(OntologyContract):
    ontology_version_id: str
    valid_uris: list[str]
    classes: list[OntologyTerm]
    properties: list[PropertyCandidate]
    diagnostics: list[OntologyDiagnostic]
    inference: str = "asserted-rdf-only; no OWL required-field inference"


class ValidationViolation(OntologyContract):
    focus_node: str
    path: str | None = None
    value: str | None = None
    source_shape: str
    constraint: str
    message: str
    severity: str = "http://www.w3.org/ns/shacl#Violation"


class ValidationReport(OntologyContract):
    conforms: bool
    violations: list[ValidationViolation] = Field(default_factory=list)
    profile: str = "sdk-shacl-subset-v1"
    unsupported: list[str] = Field(default_factory=list)
    engine: str | None = None
    engine_version: str | None = None
    report_graph: str | None = None
    data_sha256: str | None = None
    shapes_sha256: str | None = None
    policy: dict | None = None

    @model_serializer(mode="wrap")
    def legacy_serialization(self, handler):
        value = handler(self)
        for name in (
            "engine",
            "engine_version",
            "report_graph",
            "data_sha256",
            "shapes_sha256",
            "policy",
        ):
            if value.get(name) is None:
                value.pop(name, None)
        return value


class OntologyDiff(OntologyContract):
    added: list[str]
    removed: list[str]
    diagnostics: list[str] = Field(default_factory=list)
