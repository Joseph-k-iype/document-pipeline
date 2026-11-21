"""Exact, hash-bound qualification receipts. No installation or model loading."""

import hashlib
import json
import platform
from pathlib import Path

from chunk_embed.identity import digest

from .errors import EvidenceIntegrityError

ADAPTER_REVISION = "document-parser-cir-1.1-v1"


def configuration_digest(config):
    values = config.model_dump(
        exclude={
            "require_qualified",
            "require_durable_audit",
            "strategy",
            "engine",
            "target_pages",
            "engine_priority",
            "max_fallback_attempts",
            "concurrency",
            "deadline_seconds",
        }
    )
    for profile in values["profiles"]:
        profile.pop("qualification_manifest", None)
        profile.pop("qualification_sha256", None)
    return digest(values)


def sdk_digest():
    import chunk_embed
    import pydantic

    root = Path(__file__).parent
    shared = Path(chunk_embed.__file__).parent
    return digest(
        {
            "parser": {
                str(p.relative_to(root)): digest(p.read_bytes()) for p in sorted(root.rglob("*.py"))
            },
            "shared": {
                str(p.relative_to(shared)): digest(p.read_bytes())
                for p in sorted(shared.rglob("*.py"))
            },
            "pydantic_version": pydantic.__version__,
        }
    )


def asset_digests(plugin, config):
    assets = {}
    if getattr(plugin, "tessdata_path", None):
        for language in config.ocr_languages:
            path = Path(plugin.tessdata_path) / (language + ".traineddata")
            assets["tesseract:" + language] = digest(path.read_bytes())
    if getattr(plugin, "executable", None):
        assets["converter"] = digest(Path(plugin.executable).read_bytes())
    return assets


def verify_runtime(plugin, config):
    receipt = getattr(plugin, "qualification_receipt", None)
    if receipt is None:
        return
    import inspect

    # Re-read before every worker call. Model assets and adapter files may have
    # changed since construction; an old receipt must not authorize new code.
    receipt = load_qualification(
        plugin.qualification_path,
        plugin.qualification_sha256,
        engine_id=plugin.capabilities.engine_id,
        engine_version=plugin.capabilities.version,
        adapter_file=inspect.getfile(type(plugin)),
    )
    if receipt.get("config_digest") != configuration_digest(config):
        raise EvidenceIntegrityError("Configuration differs from qualified profile")
    if receipt.get("asset_digests", {}) != asset_digests(plugin, config):
        raise EvidenceIntegrityError("Qualified local assets changed")


def load_qualification(path, expected_sha256, *, engine_id, engine_version, adapter_file):
    payload = Path(path).read_bytes()
    if not expected_sha256 or hashlib.sha256(payload).hexdigest() != expected_sha256:
        raise EvidenceIntegrityError("Qualification manifest digest mismatch")
    value = json.loads(payload)
    if (
        value.get("engine_id") != engine_id
        or value.get("engine_version") != engine_version
        or value.get("adapter_revision") != ADAPTER_REVISION
    ):
        raise EvidenceIntegrityError("Qualification profile or version mismatch")
    if value.get("adapter_sha256") != digest(Path(adapter_file).read_bytes()):
        raise EvidenceIntegrityError("Qualified adapter source changed")
    if value.get("sdk_sha256") != sdk_digest():
        raise EvidenceIntegrityError("Qualified SDK source changed")
    if value.get("platform") != platform.system() or value.get("machine") != platform.machine():
        raise EvidenceIntegrityError("Qualification belongs to another platform")
    checks = value.get("checks", {})
    if not all(
        checks.get(k) is True
        for k in ("sdk_normalization", "source_fidelity", "native_egress_denied", "tokenizer_guard")
    ):
        raise EvidenceIntegrityError("Qualification did not pass required checks")
    if not value.get("fixtures"):
        raise EvidenceIntegrityError("Qualification fixture evidence is missing")
    if value.get("qualification") != "local_fixture_passed" or any(
        fixture.get("passed") is not True for fixture in value["fixtures"]
    ):
        raise EvidenceIntegrityError("Qualification has failing fixture evidence")
    return value
