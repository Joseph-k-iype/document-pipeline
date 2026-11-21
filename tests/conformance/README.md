# Adapter semantic conformance

Run `PYTHONPATH=src .venv/bin/pytest tests/conformance -q`.
The cases enter through `DocumentClient.parse` and `DocumentClient.chunk`, including injected typed plugins. The central reports are also available from `knowledge_docs.conformance` for adapter authors. Reports expose issue codes and paths; SDK gates raise `EvidenceIntegrityError` without source text.

Parsers must preserve source/access identity, configured producer ID/version, `digest(options)`, and the canonical `generation(source, options, engine, version)` identity. Evidence producers, pages and table/cell links must resolve. Exact region geometry requires displayed-page coordinates and a region-capable producer. Identity normalization must preserve raw text; an explicit `exact_raw_offsets` claim for changed text requires a monotonic normalized-to-raw boundary map. Honest engine normalization without that claim remains eligible with its lower precision. These checks cannot establish that plausible coordinates or model output correspond to the original pixels.

Chunks must preserve canonical spans, native Unicode character/UTF-8 byte counts, source/policy/evidence identity, parent membership, complete block coverage and explicit header/footer exclusions. Context is kept separate from source display text and must fit the configured native embedding budget. Custom chunk generation IDs may identify their own algorithm, but every member must belong to the declared chunk generation and immutable parse generation.

## Deployment-specific engine qualification

Real isolated Docling and MinerU Python SDK workers have now been provisioned. See [the pinned profiles, goldens, audits, launcher and reproduction instructions](../../deployment/parser_sdk/README.md). The reference process remains free of SDK, model and tokenizer packages; transitive tokenizer dependencies exist only in isolated workers and guarded entrypoints must never execute.

| Engine profile | Current status |
| --- | --- |
| Docling 2.151.1 Heron ONNX / TableFormer FAST V1 / macOS OCR | All five local public-SDK fixtures passed, zero tokenizer/network attempts; broader qualification pending |
| MinerU 4.2.3 Flash ONNX CPU | All five local public-SDK fixtures passed, zero tokenizer/network attempts; page precision; broader qualification pending |
| MinerU 4.2.3 Basic ONNX CPU | Failed rotated text recall; not activated |
| Marker / Unstructured | Not provisioned or model-qualified |
| Native/PyPDF/PyMuPDF | Core regression tested; deployment qualification pending |

`available` means registered/configured. `readiness=configured` does not imply a live health probe. `qualification=local_fixture_passed` requires a deployment-bound manifest and pinned content digest, and describes only the five synthetic local fixture cases. Ordinary bridge registration leaves qualification pending.

An engine qualification record must pin source checksums, expected text/table cell strings and geometry precision, engine and wire version, model identity, readiness result, hardware and observed result. An empty fixture list must never count as success. Reference-process qualification must inspect installed distributions and reject tokenizer packages. Heavy engine provisioning belongs in separate isolated deployments. The public capability manifest includes resource class, supported parse requirements, deployment identity and model revision (unknown when absent); `DocumentClient.inspect_option_contracts()` supplies parse/chunk JSON schemas for generated clients.

## Recorded verification — 2026-11-20

- Red reproduction: 30 public parse/chunk typed-corruption cases were accepted before the semantic gate. Capability manifests/options, semantic partial-sentence parents, source offset bounds, unlinked exact cell precision and the missing optional-native-layout manifest each had separate failing reproductions before repair.
- Shared workspace full Python suite after integration: **205 passed, 21 skipped**. Skipped service/engine integrations are not qualification evidence.
- Frontend suite after scope, upload-requirement and cursor navigation changes: **23 passed**; TypeScript/Vite production build passed (existing bundle-size warnings).
- Final isolated wheel build succeeded with Hatchling 1.33.0. A separate clean venv installed only the core wheel and its core dependencies; `python -I` public processing and shared conformance passed with socket connection/DNS calls denied. Installed distributions excluded tokenizers, tiktoken, transformers, torch, sentence-transformers, sentencepiece and enterprise clients. The clean registry exposed manifests for all seven declared parsers.
- Changed Python files passed Ruff and targeted mypy. Broader engine/model qualification remains pending as listed above; the separately recorded local SDK fixture profiles passed.
