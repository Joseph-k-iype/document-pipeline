# Local Python SDK parser profiles

The standalone [document-parser SDK](../../README.md) adds native
Office/HTML, Anydoc and LiteParse profiles with bounded process workers and conversion
lineage. Evaluate them with `qualify_document_parser.py --config PROFILE.json --manifest
MANIFEST.json --output RESULT.json`. The parent supervises memory; direct engine workers
inherit macOS native egress denial. Each fixture needs explicit fidelity expectations;
optional `expected_order` and `expected_table_shapes` measure those dimensions separately.
Receipts bind exact code/configuration/assets. Existing bridge results below do not
establish OS-level isolation or qualify those deployments for automatic SDK activation.
See [new integration evidence](results/sdk-integrations.json).

These are isolated CPU SDK workers, connected to the ordinary `ParserBridge`. The reference Python environment never imports their SDKs or tokenizer packages. They are local development services bound to `127.0.0.1`, with serial requests and a 16 MiB request limit; this launcher does not provide production supervision, authentication, queueing or concurrency controls.

On 2026-11-20, macOS 27.2.1 arm64 / CPython 3.12.12:

| Profile | SDK | Five local fixture results | Precision | Activation |
| --- | --- | --- | --- | --- |
| Docling Heron ONNX + FAST TableFormer V1 + macOS OCR | docling-slim 2.151.1; docling-ibm-models 4.0.4 | 5/5 passed | region | qualified local profile |
| MinerU Flash ONNX CPU | MinerU 4.2.3 | 5/5 passed | page | qualified local profile |
| MinerU Basic ONNX CPU | MinerU 4.2.3 | 4/5; rotated text recall failed | page | disabled |

`results/*.json` records each result, timing, source digest, model file digest, immutable repository revision and guard audit. The supplied five small, synthetic, single-page PDFs cover native policy text, raster scan, numeric table, a 90-degree rotated page, and French/Spanish/German text. They do not establish accuracy on a representative corpus, formula support, all scripts, poor scans, multi-page complexity, concurrency, capacity or crash recovery. Docling's first cold scanned execution took about 54 seconds; the report contains subsequent warm timings. General qualification remains pending. Public capabilities say `local_fixture_passed`, not production-qualified; readiness remains `configured` because stored evidence is not a live probe.

The historical bridge qualification calls ran through the former application host and the configured bridge wire normalizers, artifact conformance and native-size chunking. Every expected text fragment and exact numeric table cell was checked. MinerU provides page-level evidence here; its coordinates are not advertised as exact source regions. SDK 4.2.3's structured renderer emits lossy Markdown tables. The worker instead carries the SDK's unchanged typed MiddleJson HTML table body after matching page/table membership and geometry. The standard normalizer constructs cells from that actual HTML; no cells are guessed.

## Optional isolated worker provisioning

Run from the repository root. `uv` and Python 3.12 must already be available. The locks pin complete environment versions for this platform. Do not install these locks into the reference `.venv`.

```sh
uv venv --python 3.12 .tools/parser-qualification/docling-venv
uv pip sync --python .tools/parser-qualification/docling-venv/bin/python --index-url https://pypi.org/simple deployment/parser_sdk/docling.requirements.txt
uv venv --python 3.12 .tools/parser-qualification/mineru-venv
uv pip sync --python .tools/parser-qualification/mineru-venv/bin/python --index-url https://pypi.org/simple deployment/parser_sdk/mineru.requirements.txt
.tools/parser-qualification/docling-venv/bin/python deployment/parser_sdk/provision.py --profile docling
.tools/parser-qualification/mineru-venv/bin/python deployment/parser_sdk/provision.py --profile mineru-flash
python3 deployment/parser_sdk/configure.py
python3 deployment/parser_sdk/services.py start
python3 deployment/parser_sdk/services.py status
```

Models download only from the official `docling-project` and `opendatalab` repositories at immutable commits in `*.profile.json`. Every required asset is size/SHA256 verified before a worker starts. Docling uses local TableFormer V1 explicitly; V2 and VLM are excluded. macOS OCR is platform-specific. MinerU's model distribution includes dormant formula model assets; formula execution may request a tokenizer and then fails closed. Formula inputs are unqualified.

The SDK workers contain transitive tokenizer dependencies. `tokenizer_guard.py` installs constructor and entrypoint traps before importing either SDK. No tokenizer executes during the passing fixture runs. The audit records attempted entrypoint names without source text. A prohibited tokenizer or Python outbound socket attempt fails the current and subsequent parses until restart. Offline model settings are set before SDK import; inference does not fetch models. This is entrypoint instrumentation and a Python socket guard, not an OS network sandbox.

`configure.py` emits ignored absolute local profiles, pinned deployment qualification manifests, `local-services.json`, and `qualified-bridges.env` under `.tools/parser-qualification`. It does not edit `.env`. The deployment manifests bind the original local evidence to endpoint, profile version, model revisions, features, profile checksum and worker checksums. The launcher refuses changed configuration/worker files; the reference registry refuses a missing/mutated qualification digest or mismatched bridge. Regenerate configuration and rerun the goldens whenever deployment changes; copying a passed report does not qualify another machine.

For current standalone qualification use `qualify_document_parser.py` with a
`document_parser.ParserConfig` JSON file and the matching fixture manifest:

```sh
.venv/bin/python deployment/parser_sdk/qualify_document_parser.py \
  --config examples/parser-pypdf-evaluation.json \
  --manifest deployment/parser_sdk/goldens/native-text-pdf.manifest.json \
  --output .tools/parser-qualification/current-results.json
```

The selected engine and profile must match the manifest. This command runs only
explicitly selected engines and never provisions assets. Native/bridge engine
requirements and limitations are documented in the document-parser SDK. The old
application-host `qualify.py` entry point and API activation flow were removed.
`configure.py` and the worker launcher remain optional bridge-deployment assets;
consume their configuration through an explicit SDK `ParserProfile` rather than
an application `.env` or API. Governed orchestration currently rejects these
subprocess bridges, so the end-to-end product example uses native parser routes.

Primary sources: [Docling package](https://pypi.org/project/docling-slim/2.151.1/), [Docling model package](https://pypi.org/project/docling-ibm-models/4.0.4/), [Docling source](https://github.com/docling-project/docling), [MinerU SDK](https://opendatalab.github.io/MinerU/usage/sdk_api/), [MinerU tiers](https://opendatalab.github.io/MinerU/usage/tiers/), [MinerU model sources](https://opendatalab.github.io/MinerU/usage/model_source/).
