"""Automatic review must correct semantics, not merely quote matching."""

import json

import pytest
from entity_extract import ExtractionClient
from entity_extract.providers import Completion


class BadExtraction:
    capabilities = {"remote": False, "model": "fixture", "provider": "fixture"}

    async def complete_json(self, system, user, schema, **kwargs):
        b = json.loads(user)["blocks"][0]
        text = b["text"]
        span = {
            "block_id": b["block_id"],
            "start": b["start"],
            "end": b["start"] + len(text),
            "quote": text,
        }
        return Completion(
            {
                "entities": [
                    {
                        "local_id": "a",
                        "label": "Alice and Bob",
                        "class_uri": "urn:knowledge-docs:open:class:person",
                        "evidence": [span],
                    }
                ],
                "assertions": [
                    {
                        "subject": "a",
                        "predicate_uri": "urn:knowledge-docs:open:property:authored-by",
                        "object": "a",
                        "evidence": [span],
                    }
                ],
            },
            "fixture",
            {},
        )


class RubberStamp:
    capabilities = {"remote": False, "model": "review-fixture", "provider": "fixture"}

    async def complete_json(self, system, user, schema, **kwargs):
        p = json.loads(user)
        if p["stage"] in ("review_entities", "review_claims"):
            content = {
                "decisions": [
                    {
                        "id": i["id"],
                        "action": "retain",
                        "reason": "Rubber stamp fixture.",
                        "replacement_kind": None,
                    }
                    for i in p["items"]
                ]
            }
        elif p["stage"] == "review_coverage":
            content = {"unit_ids": list(p["units"]), "entities": []}
        else:
            content = {"issues": []}
        return Completion(content, "review-fixture", {"total_tokens": 1})


def test_automatic_review_rejects_self_authorship_and_corrects_group_type():
    from entity_extract.source_review import SourceReviewClient

    result = ExtractionClient({"strategy": "llm_joint"}, provider=BadExtraction()).extract(
        "Alice and Bob authored a paper."
    )
    review = SourceReviewClient(provider=RubberStamp()).review(result)
    assert review.document["claims"][0]["action"] == "exclude"
    assert review.document["entities"][0]["action"] == "exclude"
    assert review.document["entity_additions"][0]["kind"].endswith(":person-group")
    assert review.document["additions"][0]["literal"] == "Alice and Bob authored a paper."
    assert review.provider_calls


@pytest.mark.asyncio
async def test_review_fails_closed_on_missing_decisions_and_blocks_unconsented_remote_calls():
    from entity_extract.source_review import SourceReviewClient

    result = await ExtractionClient({"strategy": "llm_joint"}, provider=BadExtraction()).aextract(
        "Alice and Bob authored a paper."
    )

    class Incomplete(RubberStamp):
        async def complete_json(self, system, user, schema, **kwargs):
            response = await super().complete_json(system, user, schema, **kwargs)
            if "decisions" in response.content:
                response.content["decisions"] = []
            return response

    with pytest.raises(ValueError, match="decisions"):
        await SourceReviewClient(provider=Incomplete()).areview(result)
    remote = RubberStamp()
    remote.capabilities = {**remote.capabilities, "remote": True}
    with pytest.raises(PermissionError):
        await SourceReviewClient(provider=remote).areview(result)


@pytest.mark.asyncio
async def test_source_reviewer_rejects_unconfigured_model_without_retry():
    from entity_extract.source_review import SourceReviewClient

    result = await ExtractionClient({"strategy": "llm_joint"}, provider=BadExtraction()).aextract(
        "Alice and Bob authored a paper."
    )

    class Substitution(RubberStamp):
        async def complete_json(self, *args, **kwargs):
            response = await super().complete_json(*args, **kwargs)
            return Completion(response.content, "unconfigured-model", {})

    reviewer = SourceReviewClient(provider=Substitution())
    with pytest.raises(ValueError, match="SecurityPolicyError"):
        await reviewer.areview(result)
    assert all(call["attempt"] == 1 for call in reviewer.last_calls)


def test_entities_recovered_by_coverage_are_assessed_and_group_types_are_guarded():
    from entity_extract.source_review import SourceReviewClient

    result = ExtractionClient({"strategy": "llm_joint"}, provider=BadExtraction()).extract(
        "Alice and Bob authored a paper."
    )

    class Recover(RubberStamp):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            if p["stage"] == "review_coverage":
                unit = next(iter(p["units"]))
                return Completion(
                    {
                        "unit_ids": [unit],
                        "entities": [{"label": "Alice and Bob", "kind": "person", "unit_id": unit}],
                    },
                    "review-fixture",
                    {},
                )
            return await super().complete_json(system, user, schema, **kwargs)

    reviewed = SourceReviewClient(provider=Recover()).review(result)
    assert all(e["kind"].endswith(":person-group") for e in reviewed.document["entity_additions"])
    assert any(c["request"].get("origin") == "coverage_proposal" for c in reviewed.provider_calls)


def test_default_review_keeps_relations_as_candidates_and_exports_their_full_context():
    from entity_extract.source_review import SourceReviewClient
    from knowledge_product_fixtures import FixtureCompletion

    result = ExtractionClient({"strategy": "llm_joint"}, provider=FixtureCompletion()).extract(
        "Alice works at Acme."
    )
    extra = result.document.blocks[0].model_copy(
        update={
            "block_id": "additional-source",
            "text": "A separately recorded method uses eight samples in each training batch.",
        }
    )
    result = result.model_copy(
        update={
            "document": result.document.model_copy(
                update={"blocks": (*result.document.blocks, extra)}
            )
        }
    )

    class NoSelection(RubberStamp):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            if p["stage"] == "review_coverage":
                return Completion({"unit_ids": [], "entities": []}, "review-fixture", {})
            return await super().complete_json(system, user, schema, **kwargs)

    reviewed = SourceReviewClient(provider=NoSelection()).review(result)
    assert reviewed.document["additions"][0]["literal"].startswith(result.document.blocks[0].text)
    assert reviewed.document["claims"][0]["action"] == "exclude"
    assert "source-report policy" in reviewed.document["claims"][0]["reason"]
    assert any(extra.text in a["literal"] for a in reviewed.document["additions"])
    opted_in = SourceReviewClient(
        provider=NoSelection(), config={"claim_policy": "reviewed_relations"}
    ).review(result)
    assert opted_in.document["claims"][0]["action"] == "retain"


@pytest.mark.parametrize(
    ("description", "status"),
    [
        ("Different settings have different results.", "compatible"),
        ("There is no inconsistency detected between table and prose.", "incompatible"),
    ],
)
def test_consistency_proposals_are_adjudicated_and_compatible_passages_are_not_issues(
    description, status
):
    from entity_extract.source_review import SourceReviewClient

    result = ExtractionClient({"strategy": "llm_joint"}, provider=BadExtraction()).extract(
        "Alice and Bob authored a paper."
    )

    class FalseConflict(RubberStamp):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            if p["stage"] == "review_conflicts":
                return Completion(
                    {
                        "issues": [
                            {
                                "unit_ids": [next(iter(p["units"]))],
                                "description": description,
                            }
                        ]
                    },
                    "review-fixture",
                    {},
                )
            if p["stage"] == "adjudicate_conflicts":
                return Completion(
                    {
                        "judgments": [
                            {
                                "id": i["id"],
                                "status": status,
                                "reason": "Complementary settings are not contradictory.",
                            }
                            for i in p["items"]
                        ]
                    },
                    "review-fixture",
                    {},
                )
            return await super().complete_json(system, user, schema, **kwargs)

    reviewed = SourceReviewClient(provider=FalseConflict()).review(result)
    assert not reviewed.document["source_issues"]
    assert any(c["stage"] == "adjudicate_conflicts" for c in reviewed.provider_calls)


def test_numeric_source_differences_do_not_depend_on_model_arithmetic():
    from types import SimpleNamespace as S

    from entity_extract.source_review import consistency_observations

    def table(block_id, rows):
        return S(
            block_id=block_id,
            cells=[
                S(row=r, column=c, text=text)
                for r, row in enumerate(rows)
                for c, text in enumerate(row)
            ],
        )

    doc = S(
        tables=[
            table("params", [["Parameter", "Value"], ["learning rate\n_", "8.00E-06"]]),
            table("accuracy", [["Model", "Accuracy @0.9", "Accuracy @0.95"]]),
        ]
    )
    units = {
        "u0": {
            "kind": "paragraph",
            "text": "We use a learning rate of 0.00008. The highest threshold – 0.9 is reported.",
            "spans": [{"block_id": "prose"}],
        },
        "u1": {"kind": "table", "text": "parameter table", "spans": [{"block_id": "params"}]},
        "u2": {"kind": "table", "text": "accuracy table", "spans": [{"block_id": "accuracy"}]},
    }
    issues = consistency_observations(doc, units)
    assert len(issues) == 2
    assert "0.00008" in issues[0].description and "8.00E-06" in issues[0].description
    assert issues[0].unit_ids == ("u0", "u1")
    assert "@0.95" in issues[1].description
    units["u0"]["text"] = "A learning rate of 0.000008 was used."
    assert not consistency_observations(doc, units)
