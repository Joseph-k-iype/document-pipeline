# Independent document parser and data lineage

The standalone `document-parser` depends on lightweight `chunk-embed` contracts/provenance, avoiding a second shared package or an application-runtime dependency. Existing `knowledge_docs` imports delegate to the extracted implementation, retaining legacy single-engine generation inputs. New-format and composite artifacts use schema 1.1 while prior provenance records remain readable.

Source records, captured bytes, processing definitions, execution attempts and output materializations have distinct identities. Exact section fingerprints bind canonical extracted ranges; they do not claim original PDF byte offsets. Hybrid pages and Office renditions retain explicit derivation mappings rather than flattening provenance into one producer label.

Parsing/routing remain local and tokenizer-free. Anydoc's hosted OCR is excluded, LiteParse receives local assets, and optional native engines run with observed OS egress denial on the qualified platform. Profile qualification is bound to exact source/version/platform evidence; failures remain disabled. Host-supplied source labels and artifact references do not confer content access.
