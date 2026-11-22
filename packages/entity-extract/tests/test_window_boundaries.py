"""Window boundaries must not turn ordinary source words into false entities."""

import json
from types import SimpleNamespace

import pytest
from entity_extract import ExtractionClient


@pytest.mark.asyncio
@pytest.mark.parametrize("word", ["Kleisli", "Eilenberg-Moore", "Συνάρτηση"])
async def test_public_extraction_keeps_words_intact_at_character_and_byte_boundaries(word):
    class Observer:
        capabilities = {"provider": "fixture", "model": "fixture", "remote": False}

        def __init__(self):
            self.pieces = []

        async def complete_json(self, system, user, schema, **kwargs):
            self.pieces.extend(json.loads(user)["blocks"])
            return SimpleNamespace(
                content={"entities": [], "assertions": []}, model="fixture", usage={}
            )

    text = "a " * 63 + word + " category and another word."
    provider = Observer()
    result = await ExtractionClient(
        {"strategy": "llm_joint", "window_chars": 128, "window_bytes": 128}, provider=provider
    ).aextract(text)
    pieces = sorted(provider.pieces, key=lambda p: p["start"])
    assert "".join(p["text"] for p in pieces) == text
    assert any(word in p["text"] for p in pieces)
    assert all(len(p["text"]) <= 128 and len(p["text"].encode()) <= 128 for p in pieces)
    assert all(text[p["start"] : p["start"] + len(p["text"])] == p["text"] for p in pieces)
    assert result.state == "complete"


def test_many_layout_blocks_are_split_to_the_actual_serialized_request_budget():
    from chunk_embed.contracts import ContentBlock
    from chunk_embed.documents import ChunkDocument
    from entity_extract import ExtractionClient
    from entity_extract.providers import Completion

    class WireBudget:
        capabilities = {"provider": "fixture", "model": "fixture", "remote": False}

        def __init__(self):
            self.requests = []

        def request_metadata(self, system, user, schema):
            blocks = json.loads(user)["blocks"]
            return {
                "input_digest": "0" * 64,
                "request_codepoints": 4000 + len(blocks) * 1000,
                "request_bytes": 4000 + len(blocks) * 1000,
            }

        async def complete_json(self, system, user, schema, **kwargs):
            payload = json.loads(user)
            assert self.request_metadata(system, user, schema)["request_codepoints"] + 8000 <= 16000
            self.requests.append(payload["blocks"])
            return Completion({"entities": [], "assertions": []}, "fixture", {})

    document = ChunkDocument.from_text(" ".join(["cell"] * 20))
    document = document.model_copy(
        update={
            "blocks": [
                ContentBlock(
                    block_id=f"b{i}",
                    text="cell",
                    raw_text="cell",
                    reading_order=i,
                    evidence_refs=[f"e{i}"],
                )
                for i in range(20)
            ]
        }
    )
    provider = WireBudget()
    result = ExtractionClient(
        {"strategy": "llm_joint", "max_input_codepoints": 16000}, provider=provider
    ).extract(document)
    assert result.state == "complete"
    assert {b["block_id"] for request in provider.requests for b in request} == {
        f"b{i}" for i in range(20)
    }
    assert all(len(request) <= 4 for request in provider.requests)


def test_optional_unknown_wire_measurements_keep_native_frame_checks():
    from types import SimpleNamespace

    from entity_extract import ExtractionClient

    class UnknownWire:
        capabilities = {"provider": "fixture", "model": "fixture", "remote": False}

        def request_metadata(self, *args):
            return {"input_digest": "0" * 64, "request_codepoints": None, "request_bytes": None}

        async def complete_json(self, *args, **kwargs):
            return SimpleNamespace(
                content={"entities": [], "assertions": []}, model="fixture", usage={}
            )

    assert (
        ExtractionClient({"strategy": "llm_joint"}, provider=UnknownWire())
        .extract("Original source.")
        .state
        == "complete"
    )
