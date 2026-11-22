# Local RDF and ontology guidance

Ontology use is optional: install `entity-extract[ontology]` for pinned
`maplib==0.23.1` and `pyoxigraph>=0.5,<0.6`. Root client imports do not initialize
an RDF engine. Without an ontology, extraction uses explicit open vocabulary
IRIs such as `urn:knowledge-docs:open:class:person` and
`urn:knowledge-docs:open:property:works-at` rather than arbitrary unresolved terms.

```python
from entity_extract.ontology import OntologyManager, ExtractionScope

manager = OntologyManager()
bundle = manager.import_bundle(
    """
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
<urn:example:Person> a owl:Class ; rdfs:label "Person" .
<urn:example:paid> a owl:DatatypeProperty ;
    rdfs:domain <urn:example:Person> ; rdfs:label "paid" .
""",
    syntax="turtle",
    name="Payment vocabulary",
)
scope = ExtractionScope(class_uris=("urn:example:Person",))
profile = manager.compile_profile(bundle, scope=scope)
assert profile.classes[0].uri == "urn:example:Person"
# With an explicitly configured extraction provider:
# result = client.extract(source, ontology=bundle, class_uris=["urn:example:Person"])
```

`import_bundle(content, syntax="turtle", name="Ontology", dependencies=None)`
accepts text. Turtle, N-Triples, N-Quads, TriG, RDF/XML and JSON-LD are supported;
short syntax aliases include `ttl`, `nt`, `nq`, `jsonld`, `rdfxml` and `xml`.
`n3` accepts only the Turtle subset. The bundle retains source content,
normalized N-Quads, version/digest, local dependency artifacts, indexed terms and
diagnostics. Terms include class/property kind, label, definition, parents,
domain and range where declared. It is a bounded extraction vocabulary, not a
complete logical model of every RDF construct.

The manager defaults to 8 MiB input, 100000 triples, 30 seconds and import depth
8. Limits include imported dependencies. Time checks are cooperative around
native operations, not a hard subprocess kill. `owl:imports` resolves exclusively
through the supplied URI-to-content `dependencies` mapping; a URL is an identifier,
never an instruction to fetch. Missing local imports, XML DTD/entity declarations,
remote JSON-LD contexts and JSON-LD context imports are rejected. Dependency values are Turtle text and must declare `owl:versionIRI` or
`owl:versionInfo` on the imported ontology URI. Import depth/combined budgets apply;
network imports are never followed.

`validate_scope` requires every selected IRI to be a class in that exact bundle.
Omitting `class_uris` means all eligible classes; an explicit empty selection
means no selected classes. `compile_profile` returns scoped classes and available
property candidates. `context(bundle, query, limit=12, scope=...)` ranks local
terms by lexical overlap and scope, with deterministic URI ordering and bounded
parent inclusion. The extraction retriever adds its own pinned context selection
and omission metadata. Context selection is not evidence that every ontology term
was considered by a model.

The public `entity_extract.ontology.retrieval` module exposes
`LocalOntologyTermIndex`, `OntologyContextRetriever`, `ContextBudget` and typed
candidate/context views. Retrieval pins bundle/version and index revision,
retains unresolved/omitted candidate reasons and separates zero-overlap fallback
guidance from matched terms. The client's default context retrieval uses at most
40 terms, 12000 codepoints and 48000 UTF-8 bytes; it enables a deterministic
unmatched-term fallback for small vocabularies. A standalone `ContextBudget`
defaults to 40 terms, 200 candidates, 24000 codepoints and 96000 bytes, with
explicit source/schema/prefix and response-reserve accounting fields. These
limits describe context representations rather than the provider's token window.

`ontology_mode="guidance"` is the default: eligible known terms and explicit open
terms can coexist; unmapped terms remain visible. `strict` partitions vocabulary
violations into separate out-of-vocabulary findings instead of silently promoting
them into accepted claims. Selected class scopes are exact; strict property
eligibility also checks relation to selected domain/range context. Source evidence
requirements apply in either mode. Ontology membership cannot prove entailment.

`query(bundle, sparql)` supports local read-only SELECT and ASK. SERVICE, FROM,
updates and loading operations are blocked. Queries execute against supplied
bundle data; they do not contact endpoints. `diff(old, new)` reports quad additions
and removals plus diagnostics. Blank nodes use source-local encounter order;
graph-isomorphism equivalence is not inferred.

## Full SHACL Core

`OntologyManager.validate(data, shapes, syntax="turtle")` now runs **pySHACL** in a separate process. Install `entity-extract[shacl]` for validation alone, or `entity-extract[ontology]` for validation and Maplib/PyOxigraph ontology management. The custom subset is removed. Reports explicitly identify `pyshacl-core-v1`, the installed engine version, input hashes and execution policy. Historical reports keep their historical profile; they are not relabeled as full Core.

```python
from entity_extract.ontology import OntologyManager

report = OntologyManager(max_seconds=30).validate(data_turtle, shapes_turtle)
print(report.conforms, report.profile, report.engine_version)
for result in report.violations:
    print(result.focus_node, result.path, result.constraint, result.message)
# Complete RDF report: retains complex paths, severity and nested detail.
report_turtle = report.report_graph
```

This uses the engine's complete Core support, including logical operators, nested and qualified shapes, property pairs, numeric/string constraints and sequence/alternative/inverse/repeated paths. Tests include 29 pinned W3C Core fixtures; this is declared integration coverage, not an independent certification claim. The normalized violation list also retains nested results; use the RDF report's `sh:result` links when counting only top-level results.

Shapes receive Meta-SHACL checking. Invalid shapes, parsing failures, missing dependencies, timeouts and exhausted limits raise an error; they are distinct from a completed `conforms=False` report. Default limits are 8 MiB combined RDF input, 100,000 triples and 30 seconds. Output is bounded too. The worker is terminated at its deadline. The historical Jena adapter is not selected by this path and no Java runtime is required.

Validation takes local text, with remote imports, JSON-LD context fetching, XML DTD/entities, SPARQL/JS extensions, advanced rules and remote endpoints disabled. Inference expansion is `none`; SHACL's normal class/subclass handling still applies. The worker denies Python network/process calls, which is an SDK execution guard rather than an operating-system sandbox. The deployment host owns stronger process isolation.

## Product ontology and domain schemas

Every new `create_product` journey resolves a packaged, versioned SDK ontology and shapes before provider calls. The effective supported extraction is projected to qualified RDF and validated before source acknowledgements and the success manifest. The product extra installs the required ontology/validation dependencies. Existing core imports still initialize no RDF engine.

```python
from entity_extract.ontology.product_schema import ProductSchema
from knowledge_orchestrator.products import KnowledgeProductConfig, create_product

schema = ProductSchema.from_files(
    ontology="domain-ontology.ttl",
    shapes="domain-shapes.ttl",
    class_bindings={"person": "urn:domain:Human"},
    predicate_bindings={"works-at": "urn:domain:employer"},
)
config = KnowledgeProductConfig.from_env(".env")
manifest = create_product(
    "documents",
    ".products/domain",
    config=config,
    product_schema=schema,
    allow_remote=True,
)
print(manifest["schema_validation"])
```

The ontology in this example must explicitly declare `urn:domain:Human` as an OWL/RDFS class and `urn:domain:employer` as an object property. Bindings use canonical SDK kind/predicate names, are immutable once resolved, and cannot change resource/literal predicate roles. Ontology labels alone never establish equivalence. `class_uris` optionally selects canonical classes or explicitly bound domain classes. `dependencies` supplies local Turtle content for explicitly versioned imported schemas.

Domain schema files **add** constraints. They cannot redefine reserved SDK vocabulary or shapes, deactivate base shapes or remove shared claim/evidence requirements. The schema's identity includes configuration, base resources, engine version and validation policy. Structured generation, assessment, repairs and coverage receive the bounded ontology context and declared bindings. Orchestration captures that exact dependency, and changed schemas invalidate incremental extraction reuse.

## Qualified RDF representation

The namespace `urn:knowledge-sdk:product:v1:` describes source claim records. A claim has `rdf:subject`, `rdf:predicate` and `rdf:object`, plus `kp:canonicalPredicate`, `kp:polarity`, `kp:modality`, `kp:condition`, `kp:context`, `kp:fieldSupport` and exact `kp:evidence`. Entities retain their original kind and an explicitly bound domain type. Literals retain declared datatype/language and lexical form; absent datatype metadata stays a string. Numeric types are not guessed from source text.

The graph does not assert these tuples as unconditional facts. For example, a measurement conditional on an experiment remains a claim with that context. Domain shapes should target mapped entities or qualified claim records. A constraint on the employer's type can use a sequence path through `rdf:object` on the relevant employment claim; a constraint on its subject can traverse `rdf:subject`. No flattening silently discards a condition or negative polarity.

`schema/knowledge.ttl` contains the combined product graph, and `schema/mapping.json` connects each RDF record to its canonical document/entity/claim/evidence IDs. `schema/` also includes base/domain/effective ontology and shapes, local dependencies, configuration, full RDF validation report and normalized report. They are all manifest-checksummed. The validation receipt records the engine, policy-derived identity, graph/shapes digests, claim count and outcome; source receipts reference its validation identity.

`verify_product` reconstructs this graph from effective extractions and exported schema inputs, checks the mapping and captured extraction dependency, then reruns the recorded full engine version without provider calls. Bundles can be moved and verified without original sources or credentials. Historical products report SHACL as `not_performed` under their original protocol. A schema-enabled bundle cannot lose its marker/artifacts and silently use that fallback. Checksums and reconstruction establish consistency; publisher authenticity needs independent host trust.

A nonconforming graph retains its reports and completed processing diagnostics, but has no success manifest or source acknowledgements. Shape conformance never establishes factual accuracy, completeness or publication approval; existing semantic/reference checks remain separate.

## RDF term fidelity and review amendments

Schema assembly and bundle comparison preserve typed literal lexical forms: `"01"^^xsd:integer` and `"1"^^xsd:integer` remain different RDF terms. Plain strings and explicit `xsd:string` use their shared RDF 1.1 identity without changing their text. Graph comparison tolerates triple ordering and blank-node labels, but never erases a different numeric lexeme. See [RDF 1.1 literals](https://www.w3.org/TR/rdf11-concepts/#section-Graph-Literal). Binding sidecars include both full canonical and bound vocabulary IRIs, and bindings never match unrelated IRIs by suffix. Applicable bound definitions remain in scoped request context within the declared budget.

For supported legacy source-review amendments of schema-enabled products, `review-schema/` holds a separately validated derived graph and `review_schema_validation` links to the original receipt. Original source acknowledgements and processing schema artifacts remain unchanged. Structured products continue to use their captured extraction/repair protocol.
