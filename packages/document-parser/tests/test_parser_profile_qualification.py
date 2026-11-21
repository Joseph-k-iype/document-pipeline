import inspect
import json
import platform

import pytest
from chunk_embed.identity import digest
from document_parser import ParserClient, ParserConfig
from document_parser.errors import EvidenceIntegrityError
from document_parser.qualification import ADAPTER_REVISION, configuration_digest, sdk_digest


def test_receipts_bind_configuration_and_recheck_files_without_fabricating_calls(tmp_path):
    config = ParserConfig(engine="native_text")
    client = ParserClient(config)
    plugin = client.registry.get("native_text")
    receipt = {
        "engine_id": "native_text",
        "engine_version": plugin.capabilities.version,
        "adapter_revision": ADAPTER_REVISION,
        "adapter_sha256": digest(
            __import__("pathlib").Path(inspect.getfile(type(plugin))).read_bytes()
        ),
        "sdk_sha256": sdk_digest(),
        "config_digest": configuration_digest(config),
        "platform": platform.system(),
        "machine": platform.machine(),
        "fixtures": [{"passed": True}],
        "qualification": "local_fixture_passed",
        "checks": {
            k: True
            for k in (
                "sdk_normalization",
                "source_fidelity",
                "native_egress_denied",
                "tokenizer_guard",
            )
        },
    }
    path = tmp_path / "receipt.json"
    path.write_text(json.dumps(receipt))
    plugin.qualification_path = path
    plugin.qualification_sha256 = digest(path.read_bytes())
    plugin.qualification_receipt = receipt
    client.parse(b"Qualified configuration", media_type="text/plain")
    with pytest.raises(EvidenceIntegrityError):
        client.parse(
            b"Changed configuration",
            media_type="text/plain",
            config={"engine": "native_text", "include_hidden": True},
        )
    path.write_text("{}")
    with pytest.raises(EvidenceIntegrityError) as error:
        client.parse(b"Changed receipt", media_type="text/plain")
    assert not error.value.provenance.external_service_calls


@pytest.mark.skipif(platform.system() != "Darwin", reason="Native policy profile is macOS")
def test_qualification_probe_uses_guarded_child_with_unsandboxed_supervisor():
    from document_parser.sources import capture
    from document_parser.workers import EgressProbe, invoke

    config = ParserConfig()
    payload, source = capture(b"control", config, media_type="text/plain")
    assert invoke(EgressProbe(), payload, source, config, 10).reason == "native_egress_denied"
