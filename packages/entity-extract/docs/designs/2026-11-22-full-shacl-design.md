# Full SHACL Core and ontology in knowledge products

Status: approved and implemented. Final verification: 1,002 tests passed, 11 skipped; seven package builds and offline installed-wheel export/replay passed. See the adjacent implementation review for findings and evidence.

## Intent

Replace the SDK's custom SHACL subset with a maintained full SHACL Core implementation, and make ontology use and SHACL validation observable, required parts of the end-to-end product journey. Keep the repository as seven importable SDKs with package-owned examples and documentation.

SHACL conformance checks the declared RDF structure and constraints. Source-grounding checks, semantic assessment, reference coverage and human approval remain separate results. A constraint failure must never be repaired by inventing a missing source fact.

## Decisions confirmed by the user

1. Use **pySHACL**, rather than Apache Jena, for the replacement.
2. Block the success manifest and source acknowledgements on nonconformance or validator failure; retain diagnostics.
3. Ship a bundled SDK ontology and shapes, with caller-supplied domain files supported.
4. Domain ontologies and shapes **extend**, rather than replace, the SDK base contract.
5. Enable ontology and SHACL validation by default for every new local and live product. Preserve historical verification behavior for existing bundles.

## Current gaps verified in source

- `ontology/manager.py::OntologyManager.validate` always calls `validate_subset`; `ontology/models.py::ValidationReport` defaults to `sdk-shacl-subset-v1`.
- The optional Jena adapter requires host artifact-store and executor factories for which this repository supplies no implementations. It is not an operating default validator.
- Direct extraction accepts an ontology, but `structured/runtime.py` supplies an empty ontology context and `structured/assembly.py` emits only fixed SDK class/property IRIs.
- Orchestrator extraction adapters do not forward ontology or selected class scope to extraction, including incremental extraction.
- The product integration has no ontology/shapes configuration, RDF knowledge export, SHACL gate or SHACL replay.
- Existing GraphRAG projections deliberately preserve claims with qualifiers and evidence. They cannot be replaced by unqualified positive edges without changing meaning.

## Approaches considered

**Chosen: pySHACL behind a small SDK validation interface.** It fits the Python installation model and provides the full Core constraint components, including logical constraints, nested/qualified shapes, property pairs, numeric ranges and complex property paths. Its RDFLib dependencies are confined to explicit validation/ontology/product integrations. No Java installation is needed.

**Alternative: Apache Jena.** Jena implements SHACL Core and SPARQL constraints, but this checkout's existing adapter is incomplete and requires Java plus a deployed executable and host execution boundary. Maintaining two operational backends would add a second installation, isolation and parity surface without meeting an additional user requirement. Do not make Jena a required runtime or silently fall back to it.

**Rejected: extend the handwritten subset.** This retains the maintenance and conformance problem the user asked to remove.

Target the W3C SHACL Recommendation's Core semantics, not an SDK-selected subset. SHACL Advanced Features, JavaScript, remote graph validation and rule-driven graph rewriting are outside this change.

## Ownership and dependencies

`entity-extract` owns the full validation adapter, immutable ontology/shapes artifacts, bundled base schema, term bindings and evidence-preserving RDF projection. `knowledge-orchestrator.products` owns journey composition, export gating, manifest declarations and verification. Existing evaluation and monitoring interfaces remain in use.

Keep core imports free of optional engine initialization and network access. Add pySHACL through an explicit validation extra and include the required validation and ontology extras in the product integration. The base installation of unrelated SDKs must not gain a mandatory validator dependency. Update development dependencies/lock and wheel package data so the installed example works without checkout source files.

Keep the existing `OntologyManager.validate(data, shapes, syntax=...)` call usable, but execute full pySHACL validation and return an accurately named profile. The custom subset must no longer be an active or fallback validator. Read support for historical subset reports does not imply rerunning them as full Core. Do not expand or advertise the unfinished Jena host implementation.

## Ontology through extraction

Package a versioned base ontology for the current SDK entity kinds, predicate roles and qualified claim/evidence contract. Package its companion SHACL shapes. The local fixture and environment-based live journey select them without requiring user documents, a database, Java or network ontology retrieval.

Resolve and pin the combined base/domain ontology and shapes before provider calls. Accept caller-supplied local artifacts and locally supplied dependency content; never treat an IRI or `owl:imports` declaration as permission to fetch. Record source digests, normalized content, effective versions, selected class scope and term bindings.

The structured generation, assessment, repair and omission requests must receive the bounded applicable ontology context. Preserve current canonical SDK entity kinds and predicate roles so the source-meaning checks remain enforceable; they are not arbitrary model-chosen URIs. For a domain schema, an explicit, validated binding maps a canonical kind or predicate to a declared domain term. Do not infer equivalence merely from matching labels, local names or a model assertion. Reject ambiguous, undeclared or role-incompatible bindings before paid processing. Callers provide the bindings when their schema uses different IRIs.

Carry the ontology, exact scope, bindings and version through ordinary and incremental orchestrator extraction. Changes to ontology, shapes, bindings or validation policy invalidate reuse of a prior successful schema validation; a resumed run must retain its original pinned inputs.

The extraction's canonical tuple remains unchanged. A domain binding is declared schema interpretation, not extra source evidence. Export the bound domain term alongside the canonical term and retain both in the mapping sidecar so consumers can trace the interpretation back to the original assertion. Record the ontology context actually used; exporting an unused ontology file does not count as integration.

## RDF contract and validation scope

Project the **supported effective view** to a portable RDF graph. Keep raw candidates, rejected histories and unresolved views as existing diagnostic artifacts; do not silently promote them through schema conformance.

Represent each claim by its own stable IRI and statement record containing subject, predicate and object-or-literal. Retain canonical and bound vocabulary identities, polarity, modality, all conditions, typed context, source/document identity, original claim ID and evidence/field-support links. Entities retain their canonical kinds, mapped domain classes where declared, labels and original IDs. Evidence includes block identity, exact offsets, quotes and source identity.

Conditional, negative, contextual and uncertain statements must not be emitted as unconditional positive subject/predicate/object facts. The base shapes validate the qualified claim representation; domain shapes can constrain its mapped entities and claim records using ordinary Core paths. The documentation must show this representation explicitly so a caller does not assume a flattened property graph. No additional flattened fact export is included.

Use recorded literal datatype/language metadata when present; otherwise preserve the source literal as a string. Do not guess numeric types, coerce lexical values or discard units just to pass a shape. Any future typed numeric projection needs a separately declared lossless mapping.

Validate the complete assembled product graph so cross-document constraints are meaningful, while preserving document and claim identities. Base shapes require the shared entity/claim/evidence structure and target the actual nonempty supported claim population. Domain shapes are merged additively. Do not weaken shared shapes through identifier collisions, deactivation, replacement lists or redefining base terms. Validate reserved-namespace collisions before processing.

## Full validation execution

Use pySHACL to validate the shapes and data and retain its RDF validation report. Normalize the public report without losing focus nodes, paths, offending values, source shapes, constraint components, messages, severity or nested report detail. Preserve complex result paths as RDF structures, not a lossy string substitute. Record engine/version, Core profile, effective schema digests and validation input identity.

Use explicit inference policy `none` initially, with SHACL's required class/subclass semantics still applying. Do not run an OWL reasoner or create inferred source claims. Leave future optional inference outside the first implementation.

Keep execution local, bounded by input/triple limits, a deadline and bounded result output. Load RDF from supplied bytes rather than URLs. Disable remote imports, JavaScript, advanced rules and remote graph modes. Reject executable non-Core shape features rather than silently running them. Use a separate worker process with a termination deadline so validation does not rely on cooperative cancellation inside native/library operations. Normalize and preflight supplied RDF before the worker receives it; the worker consumes local graphs and denies Python network operations. This is a portable SDK execution guard, not an OS/container sandbox or a guarantee against a compromised native dependency. Deployment-level process isolation remains the host's responsibility. Do not add OS-specific sandbox prerequisites or narrow the SDK's existing Python/platform compatibility as part of this change. This boundary is an adapter to an existing full engine, not a second constraint evaluator.

Distinguish:

- A complete conforming report.
- A complete nonconforming report with shape results.
- Invalid RDF or ill-formed shapes.
- Validator unavailability, exception, timeout or resource exhaustion.

Only the first can pass the product schema gate. Unsupported configured extensions and engine errors must not yield a fabricated `conforms=true` report. Preserve warnings/info and use strict engine conformance initially rather than silently suppressing severities.

## Journey and bundle

The new journey is: resolve/pin schemas → capture sources → parse → chunk → embed → extract with ontology → existing semantic/structural evaluations → assemble qualified RDF → validate full Core → export verified bundle → acknowledge with actual receipts → install final manifest.

Required export artifacts include the base and domain ontology/shapes plus local dependencies, effective combined schemas, term bindings, qualified RDF data graph, canonical-to-RDF mapping, full RDF SHACL report and a normalized summary. Existing sources, chunks, embeddings, raw/effective extractions, GraphRAG, evaluations, orchestration, lineage and audit artifacts remain.

The final manifest binds the schema revision, source artifacts and checksums, projection revision, engine/version/profile, validation policy and report identity to this product's document/run IDs. Monitoring and audit record resolution, projection and validation as actual operations. Successful source receipts include the successful schema validation identity.

Do not acknowledge any source event or write the success manifest if any required semantic/structural evaluation fails, RDF assembly fails, or SHACL is nonconforming/incomplete. Keep safely exported diagnostics for completed processing and the validation report. Do not automatically edit a claim or shape to turn the result green.

## Portable verification and compatibility

For new schema-enabled bundles, `verify_product` verifies checksums and existing replay, reconstructs the RDF projection from verified supported extractions plus the exported bindings, and reruns full Core validation against only bundled schema artifacts. Compare graph/report semantics without depending on incidental blank-node labels or serialization order. Rehashing an independently modified graph, mapping or report must not bypass reconstruction against the canonical extraction and declared schema. Embedded base-schema content must match the installed pinned SDK schema revision.

Self-contained verification establishes internal consistency, not authenticity against replacement of every input and manifest together. Preserve that existing trust model; do not add signing infrastructure, key management, external publication registries or a new authenticity API as part of this change. A host requiring publisher authenticity must independently anchor the manifest it accepts.

Verification must work after relocation outside the original run directory, without credentials, private inputs, a checkout, network access or paid provider calls. Required validator version compatibility must be explicit; unavailable/incompatible execution cannot be labeled verified.

Historical manifests lacking the new schema declaration retain their historical checks. Report their SHACL status as not performed under that protocol; do not relabel old structural or subset success as full Core validation. Once a new bundle declares the schema protocol, missing required schema fields/artifacts are errors and cannot trigger a legacy fallback. Reject inconsistent removal of markers when new-protocol artifacts/receipts still exist. This is not a promise to detect a fully coherent replacement of the entire bundle without independent host trust.

## Validation and acceptance

- Adapter tests for the Core components omitted by the old subset: logical operators, nested/qualified shapes, numeric bounds, language constraints, property pairs and every property-path family. Include conforming and nonconforming RDF, malformed shapes and native report preservation.
- Use pinned, license-compatible upstream Core conformance fixtures, with documented scope; distinguish tested coverage from certification claims.
- Demonstrate that a real ontology/binding/scope reaches structured generation, assessment, repair, omission and incremental extraction, and that incompatible bindings fail before provider calls.
- Assert the RDF faithfully preserves conditional/negative claims, contexts, datatypes, exact evidence and cross-document identity, with no shortcut that changes meaning.
- Assert domain schemas add constraints without replacing/deactivating base requirements.
- Run the local journey with all seven installed SDKs and network access blocked; require a nonempty targeted graph and actual full-engine validation.
- Exercise schema nonconformance, malformed schemas, missing engine, timeouts and tampering. Each failure retains useful diagnostics but produces no success manifest or acknowledgements.
- Reload a copied bundle after removing its original input/example directories; verify all checksums, schema artifacts, RDF mappings, reports, lineage and receipts with credentials absent and network blocked.
- Keep historical bundle/report compatibility tests explicit, reject inconsistent marker removal, and document the existing internal-consistency trust boundary.
- Run package tests, static checks, configured PostgreSQL checks, all seven builds and clean-wheel example execution.
- Exercise live provider wiring with mocked HTTP. Paid calls are not part of this change's automatic tests; a credentialed live run remains an explicitly invoked operation.

## Boundaries and builder decisions

This is an SDK change, not a microservice deployment, Fuseki server, ontology editor, automatic domain-ontology generation, OWL reasoning service or publication workflow. No eighth package, app/UI, restored private PDFs, generated product archive or credentials belong in source control. Preserve the existing `.env` files.

Builder decisions include exact configuration/type names, package data layout, internal worker IPC, schema version spelling and deterministic RDF node naming. Public invariants above are binding. Follow the existing package boundaries, preserve historic serialization where the new fields are absent, and verify behavior through public SDK APIs.

## Fresh builder check and author calls

A fresh reader identified two material ambiguities before implementation planning. Both are resolved explicitly above: bundled checksums verify consistency rather than publisher authenticity, preserving the existing trust boundary without adding a signing feature; the execution boundary is a portable graph-only process with library-network guards and a hard deadline, not a new OS sandbox deployment requirement. These are proposed author calls for the user's design review. No runtime code, dependencies or environment files have been changed during discovery.

## Primary references

- [W3C SHACL Recommendation](https://www.w3.org/TR/shacl/): Core constraints, paths, conformance and validation reports.
- [pySHACL feature matrix](https://github.com/RDFLib/pySHACL/blob/master/FEATURES.md): full Core component coverage in the chosen implementation.
- [pySHACL API](https://github.com/RDFLib/pySHACL#python-module-use): graph/report return values, inference and execution feature controls.
- [Apache Jena SHACL](https://jena.apache.org/documentation/shacl/): considered alternative engine and deployment requirements.
