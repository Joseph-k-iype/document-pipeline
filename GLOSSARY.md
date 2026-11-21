# Knowledge Products

A knowledge product brings source documents, evidence, reviewed assertions and searchable knowledge together for an authorized audience.

## Language

**Knowledge product**:
A governed collection of source material and reviewed knowledge made available to an authorized audience. Its published versions are releases.
_Avoid_: A graph alone, a vector index alone

**Evidence**:
An identifiable part of an original source that can be inspected to assess a claim. Its location and precision are explicit.
_Avoid_: Proof of truth, model confidence

**Candidate assertion**:
A proposed relationship or literal-valued statement awaiting an applicable review decision.
_Avoid_: Verified fact, accepted assertion

**Source claim**:
A statement attributed to an original source, retaining the conditions, uncertainty, dates and speaker needed to preserve its meaning. Source support does not establish that the statement is true about the world.
_Avoid_: Unqualified fact, ground truth

**Support assessment**:
An assessment of whether identified source evidence supports a particular claim. It is separate from a publication decision and may remain inconclusive.
_Avoid_: Truth certificate, human verification

**Policy approval**:
Acceptance under the applicable publication policy. It does not imply a person verified the assertion.
_Avoid_: Human verification

**Human verification**:
An explicit review decision by an authorized person concerning an assertion and its evidence.
_Avoid_: Automatic approval, model agreement

**Release**:
An immutable published version of a knowledge product. Access remains subject to current permissions.
_Avoid_: Editable draft, permanent access grant

**Ontology version**:
An immutable uploaded version of a vocabulary and its definitions used as optional interpretation context.
_Avoid_: Model-discovered vocabulary, editable ontology

**Wiki page**:
A maintained presentation of reviewed knowledge with citations to original evidence. It is derived knowledge, not an independent source corroborating its own claims.
_Avoid_: Original evidence, automatically verified fact

**Context bundle**: A bounded, version-pinned selection of definitions, source claims, excerpts and explicitly selected derived knowledge. Each item retains provenance and current access requirements.

**Interaction memory**: An explicitly saved, scoped and independently versioned interaction record, private by default and retained until deleted. It is separate from documentary evidence and corpus releases.

**Memory tombstone**: A durable serving denial installed before asynchronous erasure. It suppresses stale restored graph/search content and does not prove backup erasure.

**Resolution decision**: An immutable reviewed mapping among existing entity IDs. Accepting or reversing it preserves original nodes and assertion endpoints.

**Wiki edition**: A sealed search projection and manifest of published page versions bound to one source release. Its publication does not mutate that release.

**Semantic qualification**: A passed evaluation against representative curator-adjudicated labels, pinned variants and explicit thresholds. Synthetic oracle receipts establish scorer behavior only.

**Embedding operation**: A governed activity associating ordered source inputs with document or query vectors under current processing permissions. Its outcome retains the execution evidence; producing a vector does not publish a release.

**Accepted output**: The immutable result selected for an input and producer identity under the host's acceptance rules. Reusing it requires current permission and retains both the original producer and the current consumer's evidence.

**Source record**: An identifiable versioned entry from an upstream file, database or API. Captured bytes and processing executions retain their own identities.

**Document section**: An ordered part of a parsed document, with a structural location and references to its exact content and evidence. Its identity belongs to a document generation.

**Rendition**: A derived representation of a source, such as an Office document rendered as PDF. Locations in a rendition are not automatically locations in the original source.

**Derivation mapping**: Recorded correspondence between output content and the input entities or ranges from which it was produced.

**Materialization receipt**: Host-observed evidence that specified output versions were written to a destination. It does not itself perform or authorize a write.

**Provenance composition**: The combination of upstream evidence with a consumer's evidence, retaining original producer identities and the consumer's independent execution identity. Composition does not establish permission to access sources or resolve missing evidence.

**Provenance completeness**: The known coverage of upstream evidence: complete, unknown or partial. Known gaps remain partial when combined with other evidence; unknown coverage cannot support a complete claim.

**Monitoring observation**: A measured or observed fact about processing, used to understand behavior and operational health. Its absence does not prove that work did not occur.

**Audit record**: An attributable record of an action and its known outcome under an applicable policy. Recorded intent does not establish successful execution.

**Audit checkpoint**: A point at which required audit evidence is submitted for persistence. A checkpoint inside a larger transaction is committed only when that transaction commits.

**User feedback**: A host-observed rating, flag or correction concerning identified output versions. It is neither evidence approval nor an instruction to reprocess. Text remains in protected artifacts.

**Interaction**: One explicitly recorded user, assistant, agent or tool turn with declared consumed and produced entities. It contains references, not message bodies, and does not create interaction memory.

**Run issue**: An immutable observation of a processing problem with a stable issue identity and occurrence evidence. Recovery, resolution and dismissal append linked observations; they do not erase the original occurrence or imply durable acceptance.

**Storage mapping**: A host-declared association between one logical entity/version and a physical key in a named store and namespace. Several mappings may coexist; a storage version is distinct from the logical source version. Recording it performs no write.

**Lineage reference**: A typed SDK identity resolved against supplied evidence, or an explicitly namespaced host identity. A declared host identity is not SDK verification, and an unknown version remains unknown.

**Accepted window**: An immutable accepted extraction result for a bounded source region, including the supporting assessments, context and producer evidence needed to assess reuse. Its reuse remains subject to current permissions and valid dependencies.

**Graph materialization plan**: An exact ordered proposal to persist identified candidate versions into a graph namespace from a pinned baseline revision. Execution receipts describe what was applied; the plan itself grants no write or publication authority.

**Evidence projection**: A derived serving representation of extracted entities and source claims that retains their canonical identities and original evidence mappings. Its retrieval structures do not add source support or approve claims.

**Incremental extraction plan**: A reviewable decision about which accepted source-window computations remain eligible for a changed source and which require extraction. It does not grant reuse permission or change reviewed knowledge.
