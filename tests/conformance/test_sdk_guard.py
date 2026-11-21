"""Worker guard tests use synthetic modules; the reference environment imports no SDK/tokenizer."""

import importlib.util
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest


def test_worker_tokenizer_entrypoints_fail_closed_and_record_attempts(monkeypatch):
    path = Path(__file__).parents[2] / "deployment/parser_sdk/tokenizer_guard.py"
    if not path.exists():
        pytest.fail("Isolated SDK tokenizer execution guard is missing")
    spec = importlib.util.spec_from_file_location("worker_tokenizer_guard", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    tokenizers = ModuleType("tokenizers")
    tokenizers.Tokenizer = type(
        "Tokenizer", (), {"from_buffer": classmethod(lambda cls, data: object())}
    )
    transformers = ModuleType("transformers")
    transformers.AutoTokenizer = type(
        "AutoTokenizer", (), {"from_pretrained": classmethod(lambda cls, path: object())}
    )
    transformers.PreTrainedTokenizerBase = type(
        "PreTrainedTokenizerBase", (), {"encode": lambda self, text: [1]}
    )
    audit = module.install_tokenizer_guard(
        importer=lambda name: {"tokenizers": tokenizers, "transformers": transformers}.get(
            name, SimpleNamespace()
        )
    )
    with pytest.raises(module.TokenizerUseBlocked):
        tokenizers.Tokenizer.from_buffer(b"{}")
    with pytest.raises(module.TokenizerUseBlocked):
        transformers.AutoTokenizer.from_pretrained("unused")
    with pytest.raises(module.TokenizerUseBlocked):
        transformers.PreTrainedTokenizerBase().encode("source")
    assert len(audit) == 3
    assert all("source" not in str(item) for item in audit)


def test_sdk_worker_rejects_missing_or_modified_pinned_model_assets(tmp_path):
    import hashlib

    path = Path(__file__).parents[2] / "deployment/parser_sdk/worker.py"
    if not path.exists():
        pytest.fail("Pinned isolated SDK worker readiness validator is missing")
    spec = importlib.util.spec_from_file_location("qualification_worker", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    asset = tmp_path / "model.bin"
    asset.write_bytes(b"original model")
    manifest = [
        {
            "repo_id": "docling-project/test",
            "revision": "a" * 40,
            "directory": str(tmp_path),
            "files": [
                {
                    "path": "model.bin",
                    "bytes": asset.stat().st_size,
                    "sha256": hashlib.sha256(asset.read_bytes()).hexdigest(),
                }
            ],
        }
    ]
    module.verify_assets(manifest)
    asset.write_bytes(b"corrupted model")
    with pytest.raises(ValueError, match="checksum"):
        module.verify_assets(manifest)
    asset.unlink()
    with pytest.raises(ValueError, match="missing"):
        module.verify_assets(manifest)


def test_mineru_worker_preserves_sdk_table_body_html_instead_of_lossy_markdown():
    path = Path(__file__).parents[2] / "deployment/parser_sdk/worker.py"
    spec = importlib.util.spec_from_file_location("qualification_export_worker", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if not hasattr(module, "export_mineru"):
        pytest.fail("Pinned MinerU table-body bridge export is missing")
    bbox = [0.1, 0.2, 0.9, 0.8]
    html = "<table><tr><td>1,250.00</td></tr></table>"
    sdk = SimpleNamespace(
        structured_content=lambda: {
            "pages": [
                {
                    "page_idx": 0,
                    "blocks": [{"type": "table", "bbox": bbox, "content": "| 1,250.00 |"}],
                }
            ]
        },
        to_dict=lambda: {
            "pages": [
                {
                    "page_idx": 0,
                    "blocks": [
                        {
                            "type": "table",
                            "bbox": bbox,
                            "content": [{"type": "table_body", "content": html}],
                        }
                    ],
                }
            ]
        },
    )
    exported = module.export_mineru(sdk)
    assert exported["pages"][0]["blocks"][0]["content"] == html
    sdk.to_dict = lambda: {"pages": [{"page_idx": 0, "blocks": []}]}
    with pytest.raises(ValueError, match="table"):
        module.export_mineru(sdk)
