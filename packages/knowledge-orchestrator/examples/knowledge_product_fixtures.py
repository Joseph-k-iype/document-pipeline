"""Deterministic providers for the checked-in corpus; no model quality claim."""

import hashlib
import json

from entity_extract.providers import Completion


class FixtureEmbeddings:
    capabilities = {"provider": "gateway", "model": "fixture-embedding-v1", "remote": False}

    async def aembed(self, texts, **kwargs):
        return {
            "model": "fixture-embedding-v1",
            "data": [
                {
                    "index": i,
                    "embedding": [v / 255 for v in hashlib.sha256(text.encode()).digest()[:8]],
                }
                for i, text in enumerate(texts)
            ],
        }


class FixtureCompletion:
    capabilities = {"provider": "fixture", "model": "fixture-extraction-v1", "remote": False}

    async def complete_json(self, system, user, schema, *, context):
        payload = json.loads(user)
        if payload["stage"].startswith("structured_"):
            return self._structured(payload)
        block = payload["blocks"][0]
        text = block["text"]
        if payload["stage"] != "extract" or text.strip() != "Alice works at Acme.":
            raise ValueError("Local fixtures support only the supplied synthetic corpus")
        offset = block.get("start", 0)

        def evidence(start, end):
            return [
                {
                    "block_id": block["block_id"],
                    "start": offset + start,
                    "end": offset + end,
                    "quote": text[start:end],
                }
            ]

        return Completion(
            {
                "entities": [
                    {
                        "local_id": "alice",
                        "label": "Alice",
                        "class_uri": "urn:knowledge-docs:open:class:person",
                        "evidence": evidence(0, 5),
                    },
                    {
                        "local_id": "acme",
                        "label": "Acme",
                        "class_uri": "urn:knowledge-docs:open:class:organization",
                        "evidence": evidence(15, 19),
                    },
                ],
                "assertions": [
                    {
                        "subject": "alice",
                        "predicate_uri": "urn:knowledge-docs:open:property:works-at",
                        "object": "acme",
                        "evidence": evidence(0, 19),
                    }
                ],
            },
            "fixture-extraction-v1",
            {},
        )

    def _structured(self, payload):
        stage = payload["stage"]
        if stage == "structured_coverage":
            return Completion({"candidates": []}, self.capabilities["model"], {})
        if stage == "structured_assess":
            return Completion(
                {
                    "decisions": [
                        {
                            "id": c["id"],
                            "outcome": "supported",
                            "subject_correct": True,
                            "predicate_correct": True,
                            "value_correct": True,
                            "modality_correct": True,
                            "scope_complete": True,
                            "conditions_complete": True,
                            "polarity_correct": True,
                            "reason": "Deterministic fixture: Alice explicitly works at Acme.",
                        }
                        for c in payload["candidates"]
                    ]
                },
                self.capabilities["model"],
                {},
            )
        if stage != "structured_generate":
            raise ValueError("Synthetic fixture does not require semantic repair")
        selected = next(
            (
                row
                for row in payload["evidence_catalog"]
                if row["text"].strip() == "Alice works at Acme."
            ),
            None,
        )
        if selected is None:
            raise ValueError("Local fixtures support only the supplied synthetic corpus")
        eid = selected["id"]
        return Completion(
            {
                "candidates": [
                    {
                        "id": "employment",
                        "subject": {"label": "Alice", "kind": "person", "evidence_ids": [eid]},
                        "predicate": "works-at",
                        "object": {"label": "Acme", "kind": "organization", "evidence_ids": [eid]},
                        "literal": None,
                        "conditions": [],
                        "context": [],
                        "evidence_ids": [eid],
                        "polarity": "positive",
                        "modality": "asserted",
                    }
                ]
            },
            self.capabilities["model"],
            {},
        )
