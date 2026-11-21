# Primary sources for a real financial validation run

Researched 2026-11-20. This note identifies official artifacts and the limits on what they can validate. It does not report a pipeline execution. No providers, credentials, `.env` files, or large datasets were accessed for this research.

## Recommended bounded input set

Use the pinned FIBO release as the vocabulary source, four to six original BCBS documents as the natural-language corpus, and optionally the smallest FinBench dataset for a separate structured graph exercise. These input types exercise different things: FIBO supplies formal definitions; BCBS supplies authentic regulatory prose; FinBench supplies synthetic financial relationships. FinBench must not be described as observed customer transactions or ground truth for regulatory interpretation. This recommendation is an inference from the official source descriptions below.

## FIBO release and import closure

The official release page identifies **Q3 2026**, tag `master_2026Q3`, released 20 October 2026. The official GitHub ref API resolves that tag to commit **`2d73435a4419b66b7c9f44cb9763e35fe8ac7890`**. Prefer the commit for reproducibility; `master`, `latest`, and canonical ontology IRIs can change. [Release](https://github.com/edmcouncil/fibo/releases/tag/master_2026Q3), [tag ref API](https://api.github.com/repos/edmcouncil/fibo/git/ref/tags/master_2026Q3).

Useful official download endpoints:

| Purpose | Exact URL |
| --- | --- |
| Pinned complete source archive | https://github.com/edmcouncil/fibo/archive/2d73435a4419b66b7c9f44cb9763e35fe8ac7890.zip |
| GitHub archive service equivalent | https://codeload.github.com/edmcouncil/fibo/zip/2d73435a4419b66b7c9f44cb9763e35fe8ac7890 |
| Pinned production loader | https://raw.githubusercontent.com/edmcouncil/fibo/2d73435a4419b66b7c9f44cb9763e35fe8ac7890/AboutFIBOProd.rdf |
| Pinned local import mapping catalog | https://raw.githubusercontent.com/edmcouncil/fibo/2d73435a4419b66b7c9f44cb9763e35fe8ac7890/catalog-v001.xml |
| Pinned example substantive ontology | https://raw.githubusercontent.com/edmcouncil/fibo/2d73435a4419b66b7c9f44cb9763e35fe8ac7890/BE/LegalEntities/LegalPersons.rdf |

The archive URLs follow GitHub's source archive endpoints; the ref, raw loader, catalog, and example RDF were inspected during research. The archive itself was not downloaded in this background task. FIBO's official OWL page says production releases are quarterly and provides a download button in EDMConnect; public GitHub artifacts avoid depending on that community download UI. [Official OWL page](https://spec.edmcouncil.org/fibo/page/owl).

**Parsing the loader alone is not importing FIBO.** `AboutFIBOProd.rdf` primarily declares `owl:imports`, using canonical, unversioned FIBO IRIs. Its own abstract says it loads the latest production ontologies and excludes metadata and domain load files. The catalog maps these canonical IRIs to relative `.rdf` files in the repository. A reproducible ingestion should recursively follow imports through the local catalog/archive and keep a visited set; it should not silently dereference FIBO imports to today's network versions. Ordinary RDF parsing does not imply an OWL import resolver. The latter sentence is an implementation inference from the explicit import declarations, not a claim that this repository already resolves them. [Production loader](https://raw.githubusercontent.com/edmcouncil/fibo/master_2026Q3/AboutFIBOProd.rdf), [catalog](https://raw.githubusercontent.com/edmcouncil/fibo/master_2026Q3/catalog-v001.xml).

External dependencies also matter. The inspected `LegalPersons.rdf` explicitly imports several **OMG Commons** ontologies, including AnnotationVocabulary, ContextualDesignators, DatesAndTimes, Organizations, PartiesAndSituations, RegulatoryAgencies, and RolesAndCompositions. FIBO's tool guide separately warns that **OMG LCC** resources are fetched over the web. Thus a union of FIBO repository files alone should be labelled a FIBO-local corpus, not a proved complete import closure. Report unresolved imports and distinguish declared references from loaded definitions. [LegalPersons RDF](https://raw.githubusercontent.com/edmcouncil/fibo/master_2026Q3/BE/LegalEntities/LegalPersons.rdf), [official loading guide](https://spec.edmcouncil.org/fibo/page/ontology-tools).

Official versioned external artifacts are listed by OMG; do not assume that the currently displayed version is automatically the version intended by every FIBO import:

- [Commons 1.3 machine-readable artifact table](https://www.omg.org/spec/Commons/1.3) lists date-pinned RDFs under `https://www.omg.org/spec/Commons/20250801/`, e.g. [Organizations.rdf](https://www.omg.org/spec/Commons/20250801/Organizations.rdf) and [AnnotationVocabulary.rdf](https://www.omg.org/spec/Commons/20250801/AnnotationVocabulary.rdf).
- [LCC 1.2 artifact table](https://www.omg.org/spec/LCC/1.2) lists date-pinned RDFs under `https://www.omg.org/spec/LCC/20211101/`, e.g. [CountryRepresentation.rdf](https://www.omg.org/spec/LCC/20211101/Countries/CountryRepresentation.rdf) and [LanguageRepresentation.rdf](https://www.omg.org/spec/LCC/20211101/Languages/LanguageRepresentation.rdf).

FIBO source identifies its code license as **MIT**; preserve copyright and permission notices when redistributing substantial material. [Pinned README](https://raw.githubusercontent.com/edmcouncil/fibo/master_2026Q3/README.md), [license declaration in production loader](https://raw.githubusercontent.com/edmcouncil/fibo/master_2026Q3/AboutFIBOProd.rdf).

## Authentic public regulatory prose

All six documents below are BCBS publications hosted by BIS. Their downloadable PDFs were resolved from their official publication pages and verified by the web tool as PDFs. Older familiar BIS URLs such as `/publ/bcbs239.pdf` now redirect to publication HTML in this session; use the explicit new PDF links below and check the actual response MIME type and bytes when collecting artifacts.

| Publication | Official HTML and exact PDF download | Corpus value and limits |
| --- | --- | --- |
| Principles for effective risk data aggregation and risk reporting, 9 Jan 2013, 28 pages | [HTML](https://www.bis.org/publications/201301-guidelines-principles-effective-risk-data-aggregation-and-risk-reporting), [PDF](https://www.bis.org/publications/201301-guidelines-principles-effective-risk-data-aggregation-and-risk-reporting.pdf) | Risk aggregation, completeness, timeliness, reporting, governance. Official page marks it Current. |
| Corporate governance principles for banks, 8 Jul 2015, 43 pages | [HTML](https://www.bis.org/publications/201507-guidelines-corporate-governance-principles-banks), [PDF](https://www.bis.org/publications/201507-guidelines-corporate-governance-principles-banks.pdf) | Boards, senior management, risk governance, control functions. Official page marks it Current. |
| Stress testing principles, 17 Oct 2018, 15 pages | [HTML](https://www.bis.org/publications/201810-guidelines-stress-testing-principles), [PDF](https://www.bis.org/publications/201810-guidelines-stress-testing-principles.pdf) | Stress testing objectives, governance, methods, resources, documentation; distinguish bank and authority roles. |
| Principles for operational resilience, 31 Mar 2021, 12 pages | [HTML](https://www.bis.org/publications/202103-guidelines-principles-operational-resilience), [PDF](https://www.bis.org/publications/202103-guidelines-principles-operational-resilience.pdf) | Operational failures, disruptions, critical operations, business continuity. Official page marks it Current. |
| Voluntary disclosure of sovereign exposures, 11 Nov 2021, 13 pages | [HTML](https://www.bis.org/publications/202111-standards-voluntary-disclosure-sovereign-exposures), [PDF](https://www.bis.org/publications/202111-standards-voluntary-disclosure-sovereign-exposures.pdf) | Exposure, jurisdiction, currency, accounting classifications; templates give a table extraction challenge. Page marks it Consolidated and explains that national supervisors determine mandatory use. |
| Basel III: Finalising post-crisis reforms, 7 Dec 2017, 162 pages | [HTML](https://www.bis.org/publications/201712-standards-basel-iii-finalising-post-crisis-reforms), [PDF](https://www.bis.org/publications/201712-standards-basel-iii-finalising-post-crisis-reforms.pdf) | Rich credit risk, operational risk, leverage and capital concepts. Larger document; page marks it Consolidated into the Basel Framework. |

The first four total 98 PDF pages and are a practical small authentic corpus. Their relevance to extraction is a research recommendation, not an evaluation result. The documents are supervisory standards/guidelines and should retain publication dates, status and provenance; do not present this frozen collection as a complete statement of current national law. Public download availability does not itself grant a blanket redistribution license.

## LDBC FinBench availability, license, suitability

The official benchmark page describes FinBench as a graph database benchmark for financial anti-fraud and risk-control scenarios. Its Transaction Workload includes complex neighborhood reads and continuous insert/delete operations. The official generator describes its output as labelled directed property graphs produced by **simulation**. [Benchmark](https://ldbcouncil.org/benchmarks/finbench/), [generator](https://github.com/ldbc/ldbc_finbench_datagen).

The [official dataset page](https://ldbcouncil.org/benchmarks/finbench/datasets/) offers the following public downloads:

| Scale factor | Listed size | Exact download |
| --- | --- | --- |
| 0.01 | 6 MB | https://datasets.ldbcouncil.org/finbench/sf0.01.tar.gz |
| 0.1 | 66 MB | https://datasets.ldbcouncil.org/finbench/sf0.1.tar.gz |
| 0.3 | 202 MB | https://datasets.ldbcouncil.org/finbench/sf0.3.tar.gz |
| 1 | 679 MB | https://datasets.ldbcouncil.org/finbench/sf1.tar.gz |

A HEAD request on SF0.01 returned HTTP 200, `Content-Type: application/x-tar`, `Content-Length: 6516867`, last-modified 21 June 2023, and ETag `06bce4d133b95ade5e0d4d3bdfe7da5e` on 2026-11-20. This is availability/metadata verification, not a checksum or inspection of archive contents. No dataset was downloaded by this research task. Larger SF3 and SF10 artifacts are listed but are unnecessary for a bounded validation. The dataset page does not provide explicit version or license text for the downloadable archives.

License distinctions:

- The **generator code** is Apache-2.0, with its [LICENSE.txt](https://github.com/ldbc/ldbc_finbench_datagen/blob/main/LICENSE.txt) and notice in the official repository.
- The published **specification PDF** explicitly declares CC BY 4.0. [Stable v0.1.0 PDF](https://arxiv.org/pdf/2306.15975), [current hosted PDF](https://ldbcouncil.org/ldbc_finbench_docs/ldbc-finbench-specification.pdf).
- These sources do **not establish an explicit separate license for pre-generated dataset archives**. Do not automatically transfer the generator or specification license to those archive contents. For a local validation, record this licensing uncertainty; redistribution or a public benchmark claim requires resolving the relevant terms.

Version mismatch is another limit: the hosted latest PDF is `0.2.0-alpha`, while the arXiv specification is `0.1.0`, the generator README recommends the `v0.1.0` branch for stable use, and the small published archive's observed modification date is in 2023. Pin the actual downloaded bytes and inspect their schema before choosing adapter fields; do not treat the current main-branch schema as guaranteed compatible. [Hosted PDF](https://ldbcouncil.org/ldbc_finbench_docs/ldbc-finbench-specification.pdf), [stable PDF](https://arxiv.org/pdf/2306.15975), [generator README](https://github.com/ldbc/ldbc_finbench_datagen).

FinBench is well suited to a separate CSV/property-graph import and financial relationship/query exercise. It does not establish the accuracy of natural-language document extraction, FIBO mappings, fraud detection, or real-world financial decisions. A manual correspondence between FinBench and FIBO would itself be a new mapping artifact to validate; the official pages inspected here do not claim an existing normative alignment. These are explicit inferences from its documented benchmark purpose.

## Evidence to retain in the execution report

Record source URL, fetch timestamp, final response URL, MIME type, byte length and SHA-256 for every consumed artifact. For FIBO, also record the commit, loaded file count, triples/classes/properties, import traversal policy, and unresolved external imports. For documents, retain document and page anchors for extracted claims. Report actual measured extraction/mapping outcomes separately from source availability and local structural checks. These are validation recommendations rather than claims about any completed run.

## Follow-up: prepared bounded ontology closure

The official [Q3 release API](https://api.github.com/repos/edmcouncil/fibo/releases/tags/master_2026Q3) returns an empty `assets` array, with source archive endpoints only. The pinned source tree contains RDF/XML for the target FBC ontologies. Candidate date/release-specific Turtle URLs on the official specification site were inaccessible during this research; therefore **no official Q3 Turtle zip was established**. The prepared FIBO Turtle files below are explicitly local format conversions, not official released Turtle bytes.

Prepared local files under `.knowledge_docs/real-finance/ontology-inputs/`:

- `closure-manifest.json`: canonical ontology IRI, original source URL, actual declared version IRIs, original/converted SHA-256, bytes, triples, depth, and imports for every loaded file.
- `original/FIBO/`: unmodified RDF/XML bytes copied from the official downloaded Q3 source archive, pinned to commit `2d73435a4419b66b7c9f44cb9763e35fe8ac7890`.
- `original/Commons/`: original official date-pinned Turtle responses downloaded from OMG's [Commons 1.3 normative artifact table](https://www.omg.org/spec/Commons/1.3), under `https://www.omg.org/spec/Commons/20250801/`.
- `turtle/`: individually serialized Turtle files retaining all import declarations and namespace IRIs. Entry point: `turtle/FIBO/FBC/FunctionalEntities/RegulatoryAgencies.ttl`.
- `regulatory-agencies-closure.ttl`: graph union of all loaded files, retaining imports. Import resolvers should still use manifest mappings rather than resolving to current remote resources.
- `build_closure.py`: the preparation method, operating only inside the input artifact directory.

The root is `https://spec.edmcouncil.org/fibo/ontology/FBC/FunctionalEntities/RegulatoryAgencies/`. Preparation loaded **54 files**, **1,258,228 original bytes**, and **11,704 union triples**, at maximum breadth-first import depth **4**. All import IRIs declared by these files resolve to loaded entries; there are **zero unresolved imports**. The union is **1,157,521 bytes** with SHA-256 `3ee601644e766344b44ad2933913b0cf5bad49f1ceac770f139a07b258430e91`. Limits were 8 MiB aggregate original bytes, 100,000 triples and import depth 8. Although the preparation supports official LCC 1.2 artifacts if needed, this specific root's actual recursive imports required **no LCC files**. These figures describe local preparation; they are not SDK ingestion results.

The conversion avoids general XML entity expansion: it accepts exactly one internal `rdf:RDF` DOCTYPE subset consisting only of literal absolute HTTP(S) IRI entity declarations; rejects external, parameter, nested, duplicate, non-IRI and undeclared entities; removes the checked subset; and performs a single substitution pass for those namespace macros. The replacement values cannot contain entity references. Built-in XML entities remain for normal XML parsing. The resulting XML is parsed and serialized using RDFLib without enabling an external entity resolver. Original bytes are retained separately. This is a narrow artifact preparation step, **not a change to the SDK's safe XML parser policy**.

Verification reparsed all 54 individual Turtle artifacts and confirmed their recorded triple counts. A separate graph-isomorphism check matched 53 of 54 in the initial preparation; the reason and replacement artifacts are recorded below. Every declared import IRI is included in the manifest. Commons 1.3 was an explicit external-version selection from an official release table; FIBO's canonical unversioned imports themselves do not prove that specific version selection. This assumption and each artifact's actual version IRI are recorded rather than inventing a FIBO-specific dependency version.

### Corrected lexical fidelity and Maplib separation

At the user's requirement, the current preparation helper uses **PyOxigraph** for RDF parsing/serialization and RDFC-1.0 graph canonicalization; the authoritative SDK ingestion/query engine remains **Maplib**. No SDK code or backend was changed by this research task. The initial derived artifacts and active manifest were preserved, while the corrected preparation was written separately to `.knowledge_docs/real-finance/ontology-inputs-pyoxigraph/`.

The initial conversion's Commons Locations mismatch was confirmed as decimal literal lexical normalization: original decimal terms such as `"90"^^xsd:decimal` and `"180"^^xsd:decimal` became `"90.0"^^xsd:decimal` and `"180.0"^^xsd:decimal` (also negative bounds). Although these denote equal numeric values, they are different RDF terms, and the initial Turtle therefore failed exact canonical graph comparison. PyOxigraph preserves those lexical forms.

The corrected directory contains all **54** original byte-identical source artifacts, all **54** new individual Turtle artifacts, `closure-manifest.json`, `equivalence-report.json`, the conversion helper, and a new union. All **54 of 54** per-document RDFC-1.0 canonical graph comparisons pass between original source parses and converted Turtle; all source and derived hashes match the new manifest; every original hash also matches the preserved first manifest; and zero imports are unresolved. The corrected union has **11,704 triples**, **2,311,357 bytes**, and SHA-256 **`6faa7a60ef9ff422b8e5673ee6a7268afc556676a418feb53e45b14c5409cc5c`**. It remains below the stated limits. This is artifact equivalence verification, not proof of financial correctness.

`build_closure.py --verify-existing` is read-only and does not rewrite artifacts or manifests. `--output-dir` selects an existing directory for verification. A preparation requires explicit `--prepare --output-dir <new-directory>` and refuses an existing output manifest, preserving the active accepted artifacts. All parsers consume explicit local bytes and an explicit format/base IRI; imports are queued and fetched explicitly by the preparation logic, never implicitly by the RDF parser. Simple namespace macro checks passed a valid internal absolute-IRI macro plus five rejected cases: external DOCTYPE, external entity, parameter entity, nested reference, and undeclared reference.

### FinancialServicesEntities closure for bank definitions

The RegulatoryAgencies closure has **no bank-named named `owl:Class` definitions**. For bank-oriented guidance a second closure was prepared from the actual pinned ontology `https://spec.edmcouncil.org/fibo/ontology/FBC/FunctionalEntities/FinancialServicesEntities/`, using the generalized helper's explicit `--root` argument. Its [official pinned source](https://raw.githubusercontent.com/edmcouncil/fibo/2d73435a4419b66b7c9f44cb9763e35fe8ac7890/FBC/FunctionalEntities/FinancialServicesEntities.rdf) defines `Bank`, `BankHoldingCompany`, `CentralBank`, `ClearingBank`, `CommercialBank`, `DevelopmentBank`, and `InvestmentBank`, plus `BankingProduct` and `BankingService`.

Artifacts are in `.knowledge_docs/real-finance/ontology-financial-services/`; entry point is `turtle/FIBO/FBC/FunctionalEntities/FinancialServicesEntities.ttl`. The new manifest and equivalence report confirm **65 files**, **1,658,788 original bytes**, **15,314 union triples**, maximum import depth **5**, **zero unresolved imports**, and **65/65** exact per-document RDFC-1.0 canonical equivalence checks with all recorded original/derived hashes verified. The union `financial-services-entities-closure.ttl` is **3,060,699 bytes** with SHA-256 **`0ac5820a6e34b9003ea11a3656f931b1eab2710b0d4bf5ff8fa123a24e1bd3a9`**. It uses the same pinned FIBO commit and official Commons 1.3 artifacts; this closure additionally requires the actual official [LCC 1.2 LanguageRepresentation RDF](https://www.omg.org/spec/LCC/20211101/Languages/LanguageRepresentation.rdf) and [CountryRepresentation RDF](https://www.omg.org/spec/LCC/20211101/Countries/CountryRepresentation.rdf). The two closures share 53 ontology documents; only the RegulatoryAgencies root itself is exclusive to the first closure, while 12 documents are exclusive to the financial-services closure. It remains within 8 MiB original bytes, 100,000 triples and import depth 8. The previously accepted 54-file RegulatoryAgencies artifact manifests and Turtle bytes were preserved.
