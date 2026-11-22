"""Optional source-quote adapter for providers that cannot compute exact offsets."""

from __future__ import annotations

import copy
import json
import re
import unicodedata
from collections import Counter
from datetime import datetime
from typing import Literal

from monitoring_audit.attempts import capture_payload
from pydantic import ValidationError

from .errors import ValidationFailure
from .models import AssertionProposal, EntityProposal
from .providers import Completion


def _indexed(text):
    characters, positions = [], []
    for index, char in enumerate(text):
        for normalized in unicodedata.normalize("NFKC", char):
            if not normalized.isspace():
                characters.append(normalized)
                positions.append(index)
    return "".join(characters), positions


def _locate(quote, blocks, preferred=None):
    needle, _ = _indexed(quote)
    if not needle:
        raise ValidationFailure("Evidence quote is empty")
    matches = []
    for block in blocks:
        haystack, positions = _indexed(block["text"])
        start = haystack.find(needle)
        while start >= 0:
            first, last = positions[start], positions[start + len(needle) - 1] + 1
            if _indexed(block["text"][first:last])[0] == needle:
                matches.append((block, first, last))
            start = haystack.find(needle, start + 1)
    preferred_matches = [m for m in matches if m[0]["block_id"] == preferred]
    selected = preferred_matches if preferred_matches else matches
    if len(selected) != 1:
        raise ValidationFailure("Evidence quote is absent or ambiguous in admitted source")
    block, start, end = selected[0]
    offset = block.get("start", 0)
    return {
        "block_id": block["block_id"],
        "start": offset + start,
        "end": offset + end,
        "quote": block["text"][start:end],
        "evidence_refs": [],
    }


class QuoteGroundingProvider:
    """Ask for quotations and derive source offsets without weakening validation.

    Only formatting differences (Unicode NFKC and whitespace) are aligned. Source
    bytes are unchanged and returned evidence is always the exact original slice.
    Repeated quotes require an unambiguous supplied block; otherwise they fail.
    The underlying provider's real HTTP calls remain under ordinary SDK attempt
    accounting and capture. No extra provider request or retry is hidden here.
    """

    revision = "unique-source-quote-v6"

    def __init__(
        self,
        provider,
        *,
        quote_catalog=False,
        invalid_candidates="raise",
        max_entities=None,
        max_assertions=None,
    ):
        self.provider = provider
        self.max_entities = max_entities
        self.max_assertions = max_assertions
        for limit in (max_entities, max_assertions):
            if limit is not None and (
                isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200
            ):
                raise ValueError("Generation candidate limits must be integers from 1 to 200")
        self.quote_catalog = quote_catalog
        if invalid_candidates not in {"raise", "omit"}:
            raise ValueError("Unknown invalid-candidate policy")
        self.invalid_candidates = invalid_candidates

    @property
    def capabilities(self):
        return {
            **self.provider.capabilities,
            "quote_grounding": self.revision,
            "quote_catalog": self.quote_catalog,
            "invalid_candidates": self.invalid_candidates,
            "generation_limits": {
                k: v
                for k, v in (("entities", self.max_entities), ("assertions", self.max_assertions))
                if v is not None
            },
        }

    def _request(self, system, user, schema):
        payload = json.loads(user)
        if payload.get("stage") not in {
            "extract",
            "entities",
            "relations",
            "repair",
            "reconcile",
        } or "EvidenceSpan" not in schema.get("$defs", {}):
            return system, user, schema, None
        wire = copy.deepcopy(schema)
        for name, limit in (("entities", self.max_entities), ("assertions", self.max_assertions)):
            if limit is not None and name in wire.get("properties", {}):
                wire["properties"][name]["maxItems"] = limit
        open_mode = not payload.get("ontology", {}).get("terms")
        if open_mode:
            for model, field, kind in (
                ("EntityProposal", "class_uri", "class"),
                ("AssertionProposal", "predicate_uri", "property"),
            ):
                prop = wire.get("$defs", {}).get(model, {}).get("properties", {}).get(field)
                if prop is not None:
                    prop["pattern"] = (
                        f"^urn:knowledge-docs:open:{kind}:[a-z][a-z0-9]*(?:-[a-z0-9]+)*$"
                    )
                    prop["maxLength"] = len(f"urn:knowledge-docs:open:{kind}:") + 64
        if self.quote_catalog:
            catalog: list[dict] = []
            for block in payload.get("blocks", []):
                text = block["text"]
                start = 0
                boundaries = [m.end() for m in re.finditer(r"(?<=[.!?])\s+", text)] + [len(text)]
                for boundary in boundaries:
                    while start < boundary:
                        end = min(boundary, start + 700)
                        if end < boundary:
                            split = text.rfind(" ", start + 1, end)
                            if split > start:
                                end = split + 1
                        if text[start:end].strip():
                            catalog.append(
                                {
                                    "id": f"q{len(catalog)}",
                                    "block_id": block["block_id"],
                                    "start": block.get("start", 0) + start,
                                    "end": block.get("start", 0) + end,
                                    "text": text[start:end],
                                }
                            )
                        start = end
            if not catalog:
                raise ValidationFailure("No admitted evidence is available")
            wire["$defs"]["EvidenceSpan"] = {
                "type": "object",
                "properties": {"quote_id": {"type": "string", "enum": [q["id"] for q in catalog]}},
                "required": ["quote_id"],
            }
            payload["evidence_catalog"] = catalog
            instruction = (
                "\nEvidence protocol: cite one or more quote_id values from evidence_catalog. "
                "The SDK supplies exact source text and offsets for each chosen ID. Do not copy quotes or compute offsets. "
                "Entity labels MUST be verbatim source surfaces appearing in the selected catalog entries. "
                "Do not invent paper entities or use generic subjects such as 'this paper' unless that exact surface occurs. "
                "Every assertion subject/object local ID must identify an evidenced entity in this response. "
                "Literal values and qualifiers must be copied verbatim from selected evidence, never paraphrased. "
                "Cover significant definitions, theorem hypotheses and conclusions, dataset/evaluation scope, methods, parameters, numerical tables and limitations. Preserve all conditions in source text. Do not spend the claim budget on bibliography titles while omitting the paper findings. Prefer attributed full source statements to vague predicates, isolated scores, or diagram fragments. Abstain on contradictions or insufficient evidence."
            )
            return (
                system + instruction,
                json.dumps(payload, ensure_ascii=False),
                wire,
                {
                    "blocks": payload["blocks"],
                    "catalog": {q["id"]: q for q in catalog},
                    "open_mode": open_mode,
                    "existing_entity_ids": [
                        m["local_id"] for m in payload.get("mentions", []) if "local_id" in m
                    ]
                    if payload.get("stage") == "relations"
                    else [],
                },
            )
        span = wire["$defs"]["EvidenceSpan"]
        for field in ("start", "end", "evidence_refs"):
            span["properties"].pop(field, None)
        span["required"] = [
            f for f in span.get("required", []) if f not in {"start", "end", "evidence_refs"}
        ]
        span["properties"]["quote"]["maxLength"] = 500
        instruction = (
            "\nEvidence protocol: return block_id and a SHORT VERBATIM quote from ONE supplied block. "
            "Do not compute offsets or evidence_refs. They are derived by the SDK. "
            "Never use ellipses, paraphrases, omitted words, combined passages or invented titles in quotes. "
            "Preserve wording and punctuation; copy line breaks as escaped newlines. "
            "Entity labels must be copied from the quoted source. "
            "Prefer a few significant, well-supported claims to exhaustive unsupported output. "
            "Every referenced subject/object local ID must have an evidenced entity in this response."
        )
        return (
            system + instruction,
            user,
            wire,
            {
                "blocks": payload.get("blocks", []),
                "catalog": None,
                "open_mode": open_mode,
                "existing_entity_ids": [
                    m["local_id"] for m in payload.get("mentions", []) if "local_id" in m
                ]
                if payload.get("stage") == "relations"
                else [],
            },
        )

    def request_metadata(self, system, user, schema):
        system, user, schema, _ = self._request(system, user, schema)
        method = getattr(self.provider, "request_metadata", None)
        if method is not None:
            return method(system, user, schema)
        from .identity import digest

        return {"input_digest": digest([system, user, schema])}

    async def complete_json(self, system, user, schema, *, context):
        system, user, schema, admitted = self._request(system, user, schema)
        response = await self.provider.complete_json(system, user, schema, context=context)
        if admitted is None:
            return response
        blocks = admitted["blocks"]
        content = copy.deepcopy(response.content)
        aligned = 0
        rejected_entities, rejected_assertions = [], []

        def align(item, *, entity):
            nonlocal aligned
            if admitted.get("open_mode"):
                from .intelligence.extraction import is_open_term

                field = "class_uri" if entity else "predicate_uri"
                kind: Literal["class", "property"] = "class" if entity else "property"
                if not is_open_term(item.get(field, ""), kind):
                    raise ValidationFailure(
                        "Candidate uses a disallowed open vocabulary identifier"
                    )
            spans = []
            for span in item.get("evidence", []):
                if admitted["catalog"] is not None:
                    selected = admitted["catalog"].get(span.get("quote_id"))
                    if selected is None:
                        raise ValidationFailure("Unknown source quote ID")
                    spans.append(
                        {
                            "block_id": selected["block_id"],
                            "start": selected["start"],
                            "end": selected["end"],
                            "quote": selected["text"],
                            "evidence_refs": [],
                        }
                    )
                else:
                    spans.append(_locate(span["quote"], blocks, span.get("block_id")))
            if not spans:
                raise ValidationFailure("Candidate has no source evidence")
            if entity and item.get("label") and not any(item["label"] in s["quote"] for s in spans):
                item["label"] = _locate(
                    item["label"],
                    [{"block_id": str(i), "text": s["quote"]} for i, s in enumerate(spans)],
                )["quote"]
            source_spans = [{"block_id": str(i), "text": s["quote"]} for i, s in enumerate(spans)]
            joined = " ".join(s["quote"] for s in spans)
            if not entity:

                def copied(value):
                    if value in joined:
                        return value
                    return _locate(value, source_spans)["quote"]

                if item.get("literal") is not None:
                    item["literal"] = copied(item["literal"])
                qualifiers = item.get("qualifiers")
                if qualifiers:
                    qualifiers["conditions"] = [copied(v) for v in qualifiers.get("conditions", [])]
                    if qualifiers.get("attribution"):
                        qualifiers["attribution"] = copied(qualifiers["attribution"])
                    if qualifiers.get("supporting_refs"):
                        raise ValidationFailure("Provider invented qualifier evidence references")
                    for amount in qualifiers.get("quantities", []):
                        for key in ("value", "unit"):
                            if amount.get(key):
                                amount[key] = copied(amount[key])
                        if amount.get("supporting_refs"):
                            raise ValidationFailure(
                                "Provider invented quantity evidence references"
                            )
                validity = item.get("validity")
                if validity:
                    for source_time in validity.get("source_times") or []:
                        if source_time.get("value") not in joined or source_time.get(
                            "evidence_refs"
                        ):
                            raise ValidationFailure("Source time is absent from admitted evidence")
                    for name in ("valid_time", "recorded_time"):
                        interval = validity.get(name)
                        if interval:
                            for name in ("start", "end"):
                                if interval.get(name):
                                    instant = datetime.fromisoformat(
                                        interval[name].replace("Z", "+00:00")
                                    )
                                    if (
                                        instant.isoformat() not in joined
                                        and instant.isoformat().replace("+00:00", "Z") not in joined
                                    ):
                                        raise ValidationFailure(
                                            "Temporal value is absent from source"
                                        )
            item["evidence"] = spans
            parsed = (EntityProposal if entity else AssertionProposal).model_validate(item)
            aligned += len(spans)
            return parsed.model_dump(mode="json")

        accepted_entities = []
        local_counts = Counter(item.get("local_id") for item in content.get("entities", []))
        for item in content.get("entities", []):
            try:
                if local_counts[item.get("local_id")] != 1:
                    raise ValidationFailure(
                        "Duplicate local entity IDs make assertion endpoints ambiguous"
                    )
                accepted_entities.append(align(item, entity=True))
            except (ValidationFailure, ValidationError):
                if self.invalid_candidates == "raise":
                    raise
                rejected_entities.append(item.get("local_id"))
        identities = {e.get("local_id") for e in accepted_entities}
        if not content.get("entities"):
            identities.update(admitted.get("existing_entity_ids", []))
        accepted_assertions = []
        for index, item in enumerate(content.get("assertions", [])):
            try:
                if (
                    item.get("subject") not in identities
                    or item.get("object") is not None
                    and item["object"] not in identities
                ):
                    raise ValidationFailure("Claim depends on an unsupported entity")
                accepted_assertions.append(align(item, entity=False))
            except (ValidationFailure, ValidationError):
                if self.invalid_candidates == "raise":
                    raise
                rejected_assertions.append(index)
        content["entities"] = accepted_entities
        content["assertions"] = accepted_assertions
        await capture_payload(
            "grounding.alignment",
            {
                "revision": self.revision,
                "aligned_spans": aligned,
                "quote_catalog": self.quote_catalog,
                "invalid_candidates": self.invalid_candidates,
                "rejected_entity_ids": rejected_entities,
                "rejected_assertion_indices": rejected_assertions,
            },
        )
        return Completion(
            content,
            response.model,
            response.usage,
            getattr(response, "request_id", None),
            getattr(response, "response_bytes", None),
        )
