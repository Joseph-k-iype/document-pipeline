# ADR 0002 — Maplib RDF authority and explicit SHACL profiles

Accepted, 2026-11-20; supersedes the original RDFLib requirement.

Maplib owns RDF querying and compiled ontology guidance. PyOxigraph supplies RDF term parsing/serialization and optional disk-backed union staging; it does not replace Maplib's ontology API. Original RDF bundles remain authoritative and preserve named graphs, literal datatypes/language tags, original bytes and scoped blank nodes.

Ontology/vocabulary, shapes, extraction profiles and imported instances have distinct versions. No implicit imports or remote JSON-LD context fetching is allowed. N3 is restricted to its RDF/Turtle-compatible subset; formulas/rules/variables are rejected. There is no general OWL inference.

The default validator explicitly reports `sdk-shacl-subset-v1` and rejects unsupported constraints. Full SHACL Core can use an operator-installed pinned Apache Jena CLI, validating the intended instance union while retaining named-graph source artifacts. SPARQL, JS and rule execution are excluded. Maplib's enterprise validation license boundary remains explicit.
