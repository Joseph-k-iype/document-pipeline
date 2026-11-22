"""Exercise structured generation and repairs through the public SDK interface."""

import json

import pytest
from entity_extract import ExtractionClient
from entity_extract.providers import Completion


class StructuredFixture:
    capabilities = {"provider": "fixture", "model": "structured-fixture", "remote": False}

    def __init__(self, *, wrong_endpoint=False, omit_assessment=False):
        self.wrong_endpoint = wrong_endpoint
        self.omit_assessment = omit_assessment

    async def complete_json(self, system, user, schema, **kwargs):
        p = json.loads(user)
        stage = p["stage"]
        if stage in {"structured_generate", "structured_repair", "structured_coverage"}:
            if stage == "structured_coverage":
                return Completion({"candidates": []}, "structured-fixture", {})
            eid = next(
                e["id"] for e in p["evidence_catalog"] if "Alice works at Acme." in e["text"]
            )

            def term(label, kind):
                return {"label": label, "kind": kind, "evidence_ids": [eid]}

            bad = self.wrong_endpoint and stage == "structured_generate"
            return Completion(
                {
                    "candidates": [
                        {
                            "id": "c0",
                            "subject": term("Alice", "person"),
                            "predicate": "works-at",
                            "object": term("Alice", "person")
                            if bad
                            else term("Acme", "organization"),
                            "literal": None,
                            "conditions": [],
                            "context": [],
                            "evidence_ids": [eid],
                            "polarity": "positive",
                            "modality": "asserted",
                        }
                    ]
                },
                "structured-fixture",
                {"total_tokens": 1},
            )
        if stage == "structured_assess":
            return Completion(
                {
                    "decisions": []
                    if self.omit_assessment
                    else [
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
                            "reason": "Alice is explicitly employed by Acme.",
                        }
                        for c in p["candidates"]
                    ]
                },
                "structured-fixture",
                {},
            )
        raise AssertionError(stage)


def test_public_structured_strategy_produces_an_evidenced_atomic_relation():
    r = ExtractionClient({"strategy": "structured"}, provider=StructuredFixture()).extract(
        "Alice works at Acme."
    )
    assert len(r.assertions) == 1
    a = r.assertions[0]
    entities = {e.id: e for e in r.entities}
    assert (
        entities[a.subject_id].label,
        a.predicate_uri.rsplit(":", 1)[-1],
        entities[a.object_id].label,
    ) == ("Alice", "works-at", "Acme")
    assert a.qualifiers.semantic_status == "supported"
    assert r.semantic_report.decisions[0].status == "supported"
    assert not any(":reports-" in c.predicate_uri for c in r.assertions)
    from entity_extract.writing import validate_grounding

    validate_grounding(r)


def test_wrong_endpoint_is_repaired_and_the_replacement_reassessed():
    r = ExtractionClient(
        {"strategy": "structured"}, provider=StructuredFixture(wrong_endpoint=True)
    ).extract("Alice works at Acme.")
    a = r.assertions[0]
    assert next(e.label for e in r.entities if e.id == a.object_id) == "Acme"
    assert r.semantic_report.decisions[0].repair_rounds == 1


def test_incomplete_semantic_assessment_fails_the_operation():
    from entity_extract.errors import ValidationFailure

    with pytest.raises(ValidationFailure, match="assessment"):
        ExtractionClient(
            {"strategy": "structured"}, provider=StructuredFixture(omit_assessment=True)
        ).extract("Alice works at Acme.")


def test_persistence_cannot_accept_an_unbound_structured_assessment():
    from entity_extract.writing import validate_grounding

    result = ExtractionClient({"strategy": "structured"}, provider=StructuredFixture()).extract(
        "Alice works at Acme."
    )
    corrupted = result.model_copy(
        update={"semantic_report": result.semantic_report.model_copy(update={"decisions": ()})}
    )
    with pytest.raises(ValueError, match="semantic|Structured"):
        validate_grounding(corrupted)


def test_failed_semantic_reference_checks_do_not_count_a_nearby_quote_as_a_fact():
    from entity_extract.structured.evaluation import evaluate_reference_cases

    r = ExtractionClient({"strategy": "structured"}, provider=StructuredFixture()).extract(
        "Alice works at Acme."
    )
    report = evaluate_reference_cases(
        r,
        [
            {
                "id": "employment",
                "predicates": ["works-at"],
                "subject": ["Alice"],
                "object": ["Acme"],
                "expected": "supported",
            },
            {
                "id": "wrong-company",
                "predicates": ["works-at"],
                "subject": ["Alice"],
                "object": ["Other"],
                "expected": "supported",
            },
        ],
    )
    assert report["matched"] == 1 and report["required"] == 2 and not report["passed"]
    assert report["cases"][1]["status"] == "missing"


def test_formula_literal_and_conditions_can_be_selected_without_model_transcription():
    class Theorem(StructuredFixture):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            if p["stage"] == "structured_generate":
                entries = p["evidence_catalog"]
                header = next(e["id"] for e in entries if e["text"].strip().startswith("Theorem"))
                premise = next(e["id"] for e in entries if e["text"].strip().startswith("Let"))
                conclusion = next(e["id"] for e in entries if e["text"].strip().startswith("Then"))
                return Completion(
                    {
                        "candidates": [
                            {
                                "id": "theorem",
                                "subject": {
                                    "label": "Theorem 1.1",
                                    "kind": "theorem",
                                    "evidence_ids": [header],
                                },
                                "predicate": "concludes",
                                "object": None,
                                "literal": {"value": None, "evidence_ids": [conclusion]},
                                "conditions": [{"value": None, "evidence_ids": [premise]}],
                                "context": [],
                                "evidence_ids": [premise, conclusion],
                                "polarity": "positive",
                                "modality": "conditional",
                            }
                        ]
                    },
                    "structured-fixture",
                    {},
                )
            return await super().complete_json(system, user, schema, **kwargs)

    result = ExtractionClient({"strategy": "structured"}, provider=Theorem()).extract(
        "Theorem 1.1. Let c be a state cover. Then c^(↑k+1) is complete for S."
    )
    assert result.assertions[0].literal.strip() == "Then c^(↑k+1) is complete for S."
    assert result.assertions[0].qualifiers.conditions[0].strip() == "Let c be a state cover."


def test_ocr_only_claims_remain_explicitly_unresolved_without_native_corroboration():
    from chunk_embed.documents import ChunkDocument

    doc = ChunkDocument.from_text("Alice works at Acme.")
    doc = doc.model_copy(
        update={"blocks": [doc.blocks[0].model_copy(update={"extensions": {"ocr_derived": True}})]}
    )
    r = ExtractionClient({"strategy": "structured"}, provider=StructuredFixture()).extract(doc)
    assert r.assertions[0].qualifiers.semantic_status == "needs_review"
    assert r.assertions[0].state == "needs_review"
    assert r.semantic_report.decisions[0].method == "source_rule"


def test_reference_direction_equivalence_is_explicit_not_a_symmetric_word_match():
    from entity_extract.structured.evaluation import evaluate_reference_cases

    r = ExtractionClient({"strategy": "structured"}, provider=StructuredFixture()).extract(
        "Alice works at Acme."
    )
    cases = [
        {
            "id": "employer",
            "predicates": ["employs"],
            "inverse_predicates": ["works-at"],
            "subject": ["Acme"],
            "object": ["Alice"],
            "expected": "supported",
        }
    ]
    assert evaluate_reference_cases(r, cases)["passed"]


def test_structured_repairs_stop_after_two_rounds():
    class NeverFixed(StructuredFixture):
        repairs = 0

        async def complete_json(self, system, user, schema, **kwargs):
            stage = json.loads(user)["stage"]
            if stage == "structured_repair":
                self.repairs += 1
                user = json.dumps({**json.loads(user), "stage": "structured_generate"})
            return await super().complete_json(system, user, schema, **kwargs)

    provider = NeverFixed(wrong_endpoint=True)
    result = ExtractionClient(
        {"strategy": "structured", "max_repairs": 3}, provider=provider
    ).extract("Alice works at Acme.")
    assert provider.repairs == 2
    assert not result.assertions
    assert result.semantic_report.rejected
    assert len(result.semantic_report.rejected[0].candidate_history) == 3


def test_structured_calls_obey_the_shared_operation_budget():
    from entity_extract.errors import ResourceLimitError

    with pytest.raises(ResourceLimitError):
        ExtractionClient(
            {"strategy": "structured", "max_calls": 1}, provider=StructuredFixture()
        ).extract("Alice works at Acme.")


def test_reference_checks_polarity_and_modality_when_required():
    from entity_extract.structured.evaluation import evaluate_reference_cases

    r = ExtractionClient({"strategy": "structured"}, provider=StructuredFixture()).extract(
        "Alice works at Acme."
    )
    case = {
        "id": "employment",
        "predicates": ["works-at"],
        "subject": ["Alice"],
        "object": ["Acme"],
        "polarity": "negative",
        "modality": "possible",
    }
    assert not evaluate_reference_cases(r, [case])["passed"]


def test_integer_numbered_references_resolve_outside_primary_window():
    from chunk_embed.documents import ChunkDocument
    from entity_extract.structured.source import contextual_source

    doc = ChunkDocument.from_text("Title")
    block = doc.blocks[0]
    blocks = [
        block.model_copy(update={"block_id": str(i), "text": text})
        for i, text in enumerate(
            [
                "Title",
                "Definition 1. A cover reaches each state.",
                "Theorem 2. By Definition 1, c is complete.",
            ]
        )
    ]
    doc = doc.model_copy(update={"blocks": blocks})
    context = contextual_source(doc, [{"block_id": "2", "start": 0, "text": blocks[2].text}])
    assert any(p["block_id"] == "1" for p in context)


def test_repaired_claim_retains_structured_candidate_history():
    r = ExtractionClient(
        {"strategy": "structured"}, provider=StructuredFixture(wrong_endpoint=True)
    ).extract("Alice works at Acme.")
    history = r.semantic_report.decisions[0].candidate_history
    assert len(history) == 2
    assert history[0]["candidate"]["object"]["label"] == "Alice"
    assert history[1]["candidate"]["object"]["label"] == "Acme"
    assert history[0]["id"] != history[1]["id"]
    assert history[1]["predecessor_id"] == history[0]["id"]


def test_large_candidate_sets_are_assessed_and_repaired_in_small_complete_batches():
    class Many(StructuredFixture):
        sizes = []

        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            response = await super().complete_json(system, user, schema, **kwargs)
            if p["stage"] == "structured_generate":
                c = response.content["candidates"][0]
                response.content["candidates"] = [{**c, "id": f"c{i}"} for i in range(12)]
            elif p["stage"] == "structured_repair":
                self.sizes.append(len(p["candidates"]))
                c = response.content["candidates"][0]
                response.content["candidates"] = [{**c, "id": old["id"]} for old in p["candidates"]]
            return response

    provider = Many(wrong_endpoint=True)
    r = ExtractionClient({"strategy": "structured"}, provider=provider).extract(
        "Alice works at Acme."
    )
    assert provider.sizes == [4, 4, 4]
    assert r.assertions


def test_context_prefers_explicit_reference_lists_and_excludes_future_assumptions():
    from chunk_embed.documents import ChunkDocument
    from entity_extract.structured.source import contextual_source

    doc = ChunkDocument.from_text("Title")
    b = doc.blocks[0]
    texts = [
        "Title",
        "Introduction.",
        "Assumption 1. Finite.",
        "Assumption 2. Observable.",
        "Theorem 3. Under Assumptions 1 and 2, complete.",
        "Assumption 4. A future unrelated domain.",
    ]
    blocks = [b.model_copy(update={"block_id": str(i), "text": t}) for i, t in enumerate(texts)]
    doc = doc.model_copy(update={"blocks": blocks})
    intro = contextual_source(doc, [{"block_id": "1", "start": 0, "text": texts[1]}])
    assert not any("Assumption " in p["text"] for p in intro)
    context = contextual_source(doc, [{"block_id": "4", "start": 0, "text": texts[4]}])
    assert {"2", "3"}.issubset({p["block_id"] for p in context})
    assert not any(p["block_id"] == "5" for p in context)


def test_coverage_does_not_count_rejected_originals_as_represented_facts():
    class Coverage(StructuredFixture):
        async def complete_json(self, system, user, schema, **kwargs):
            payload = json.loads(user)
            if payload["stage"] == "structured_repair":
                user = json.dumps({**payload, "stage": "structured_generate"})
            elif payload["stage"] == "structured_coverage":
                if payload["existing_candidates"]:
                    return Completion({"candidates": []}, "structured-fixture", {})
                self.wrong_endpoint = False
                user = json.dumps({**payload, "stage": "structured_generate"})
            return await super().complete_json(system, user, schema, **kwargs)

    result = ExtractionClient(
        {"strategy": "structured"}, provider=Coverage(wrong_endpoint=True)
    ).extract("Alice works at Acme.")
    assert result.assertions and all(
        a.qualifiers.semantic_status == "supported" for a in result.assertions
    )
    assert result.semantic_report.rejected


def test_numeric_source_qualifier_is_preserved_automatically_and_assessed():
    class Quantity(StructuredFixture):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            if p["stage"] == "structured_generate":
                eid = next(e["id"] for e in p["evidence_catalog"] if "2000" in e["text"])
                return Completion(
                    {
                        "candidates": [
                            {
                                "id": "size",
                                "subject": {
                                    "label": "Corpus",
                                    "kind": "dataset",
                                    "evidence_ids": [eid],
                                },
                                "predicate": "has-size",
                                "object": None,
                                "literal": {"value": "2000", "evidence_ids": [eid]},
                                "context": [
                                    {
                                        "role": "unit",
                                        "value": "question-answer pairs",
                                        "evidence_ids": [eid],
                                    }
                                ],
                                "conditions": [],
                                "evidence_ids": [eid],
                                "polarity": "positive",
                                "modality": "asserted",
                            }
                        ]
                    },
                    "structured-fixture",
                    {},
                )
            if p["stage"] == "structured_assess":
                assert any(
                    c["role"] == "scope" and c["value"] == "approximately"
                    for c in p["candidates"][0]["context"]
                )
            return await super().complete_json(system, user, schema, **kwargs)

    r = ExtractionClient({"strategy": "structured"}, provider=Quantity()).extract(
        "Corpus has approximately 2000 question-answer pairs."
    )
    a = r.assertions[0]
    assert a.literal == "2000"
    assert any(c.role == "scope" and c.value == "approximately" for c in a.qualifiers.context)


def test_explicit_numbered_conclusion_is_not_lost_when_generation_omits_it():
    class Omission(StructuredFixture):
        async def complete_json(self, system, user, schema, **kwargs):
            if json.loads(user)["stage"] == "structured_generate":
                return Completion({"candidates": []}, "structured-fixture", {})
            return await super().complete_json(system, user, schema, **kwargs)

    r = ExtractionClient({"strategy": "structured"}, provider=Omission()).extract(
        "Theorem 1.1. Let c be a state cover. Then c is complete."
    )
    assert len(r.assertions) == 1
    a = r.assertions[0]
    assert a.predicate_uri.endswith(":concludes") and a.literal == "Then c is complete."
    assert a.qualifiers.modality == "conditional"
    assert a.qualifiers.conditions == ["Let c be a state cover."]


@pytest.mark.parametrize("symbol", ["\u0000", "\ue000", "\ufffd"])
def test_unmapped_native_control_symbols_cannot_gain_automatic_support(symbol):
    class Unknown(StructuredFixture):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            if p["stage"] == "structured_generate":
                eid = next(e["id"] for e in p["evidence_catalog"] if "Symbol" in e["text"])
                return Completion(
                    {
                        "candidates": [
                            {
                                "id": "symbol",
                                "subject": {
                                    "label": "Symbol",
                                    "kind": "symbol",
                                    "evidence_ids": [eid],
                                },
                                "predicate": "defined-as",
                                "object": None,
                                "literal": {"value": symbol, "evidence_ids": [eid]},
                                "conditions": [],
                                "context": [],
                                "evidence_ids": [eid],
                                "polarity": "positive",
                                "modality": "asserted",
                            }
                        ]
                    },
                    "structured-fixture",
                    {},
                )
            if p["stage"] == "structured_repair":
                return Completion({"candidates": p["candidates"]}, "structured-fixture", {})
            return await super().complete_json(system, user, schema, **kwargs)

    r = ExtractionClient({"strategy": "structured"}, provider=Unknown()).extract(
        "Symbol is " + symbol + "."
    )
    assert r.assertions[0].qualifiers.semantic_status == "needs_review"


def test_expected_conflict_reference_rejects_supported_alternative_leakage():
    from entity_extract.knowledge_evaluation import from_extraction
    from entity_extract.structured.evaluation import _score

    r = ExtractionClient({"strategy": "structured"}, provider=StructuredFixture()).extract(
        "Alice works at Acme."
    )
    snapshot = from_extraction(r)
    subject = snapshot.entities[0].model_copy(
        update={"label": "learning rate", "types": ("urn:knowledge-docs:open:class:parameter",)}
    )
    base = snapshot.claims[0]
    claims = tuple(
        base.model_copy(
            update={
                "id": str(i),
                "subject_id": subject.id,
                "object_id": None,
                "predicate": "urn:knowledge-docs:open:property:has-value",
                "literal": value,
                "qualifiers": {
                    "semantic_status": status,
                    "polarity": "positive",
                    "modality": "asserted",
                    "context": [],
                    "conditions": [],
                },
            }
        )
        for i, (value, status) in enumerate(
            [("0.002", "needs_review"), ("0.001", "needs_review"), ("0.002", "supported")]
        )
    )
    snapshot = snapshot.model_copy(update={"entities": (subject,), "claims": claims})
    case = {
        "id": "conflict",
        "predicates": ["has-value"],
        "parameter": ["learning rate"],
        "expected": "source_conflict",
        "alternatives": ["0.002", "0.001"],
    }
    assert not _score(snapshot, [case])["passed"]


def test_typed_missing_reference_does_not_substitute_an_unrelated_theorem():
    from chunk_embed.documents import ChunkDocument
    from entity_extract.structured.source import contextual_source

    doc = ChunkDocument.from_text("Title")
    b = doc.blocks[0]
    texts = [
        "Title",
        "Theorem 1. A different result.",
        "Theorem 2. By Definition 1, c is complete.",
    ]
    blocks = [b.model_copy(update={"block_id": str(i), "text": t}) for i, t in enumerate(texts)]
    doc = doc.model_copy(update={"blocks": blocks})
    selected = contextual_source(doc, [{"block_id": "2", "start": 0, "text": texts[2]}])
    assert not any(p["block_id"] == "1" for p in selected)
    assert {
        "kind": "Definition",
        "number": "1",
        "status": "missing",
    } in selected.reference_diagnostics


def test_generated_candidate_can_reuse_a_seed_id_without_breaking_local_mentions():
    class Duplicate(StructuredFixture):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            if p["stage"] == "structured_generate":
                return Completion(
                    {"candidates": p["preselected_candidates"]}, "structured-fixture", {}
                )
            return await super().complete_json(system, user, schema, **kwargs)

    r = ExtractionClient({"strategy": "structured"}, provider=Duplicate()).extract(
        "Theorem 1.1. Let c be a state cover. Then c is complete."
    )
    assert len(r.assertions) == 1
    assert any(c.get("candidate_identity_remaps") for c in r.semantic_report.coverage)


def test_source_value_can_cross_contiguous_sentence_catalog_fragments():
    from chunk_embed.documents import ChunkDocument
    from entity_extract.structured.source import Catalog

    doc = ChunkDocument.from_text("A uses X et al. [2023] for retrieval.")
    b = doc.blocks[0]
    catalog = Catalog(
        doc,
        [{"block_id": b.block_id, "start": 0, "text": b.text}],
        [{"block_id": b.block_id, "start": 0, "text": b.text}],
    )
    assert catalog.copied("A uses X et al. [2023] for retrieval.", list(catalog.spans)) == b.text


def test_explicit_source_counts_are_structured_even_when_generation_omits_them():
    class Omission(StructuredFixture):
        async def complete_json(self, system, user, schema, **kwargs):
            if json.loads(user)["stage"] == "structured_generate":
                return Completion({"candidates": []}, "structured-fixture", {})
            return await super().complete_json(system, user, schema, **kwargs)

    source = "Our dataset consists of 8 documents. The test set has 100 question-answer pairs. Training produced approximately 2000 question-answer pairs. Text is divided into chunks of 1000 characters. Retrieval fetches the top 10 chunks."
    r = ExtractionClient({"strategy": "structured"}, provider=Omission()).extract(source)
    assert {a.literal for a in r.assertions} == {"8", "100", "2000", "1000", "10"}
    assert all(a.predicate_uri.endswith(":has-size") for a in r.assertions)
    assert all(any(c.role == "unit" for c in a.qualifiers.context) for a in r.assertions)
    training = next(a for a in r.assertions if a.literal == "2000")
    assert any(
        c.role == "scope" and "approximately" in c.value for c in training.qualifiers.context
    )


@pytest.mark.parametrize(
    "predicate,literal,subject_kind",
    [
        ("has-size", "Corpus contains 100 question-answer pairs.", "dataset"),
        ("has-parameter", "Corpus contains 100 question-answer pairs.", "system"),
    ],
)
def test_prose_wrapper_cannot_replace_an_atomic_count_or_named_parameter(
    predicate, literal, subject_kind
):
    class Wrapper(StructuredFixture):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            if p["stage"] == "structured_generate":
                eid = next(e["id"] for e in p["evidence_catalog"] if "Corpus" in e["text"])
                return Completion(
                    {
                        "candidates": [
                            {
                                "id": "wrapper",
                                "subject": {
                                    "label": "Corpus",
                                    "kind": subject_kind,
                                    "evidence_ids": [eid],
                                },
                                "predicate": predicate,
                                "object": None,
                                "literal": {"value": literal, "evidence_ids": [eid]},
                                "conditions": [],
                                "context": [],
                                "evidence_ids": [eid],
                                "polarity": "positive",
                                "modality": "asserted",
                            }
                        ]
                    },
                    "structured-fixture",
                    {},
                )
            if p["stage"] == "structured_repair":
                return Completion({"candidates": p["candidates"]}, "structured-fixture", {})
            return await super().complete_json(system, user, schema, **kwargs)

    r = ExtractionClient({"strategy": "structured"}, provider=Wrapper()).extract(
        "Corpus contains 100 question-answer pairs."
    )
    assert all(a.literal == "100" for a in r.assertions)
    assert r.semantic_report.rejected


@pytest.mark.parametrize("number", ["1,000", "1 000", "1\u202f000", "1\u00a0000"])
def test_grouped_source_numerals_cannot_become_partial_count_tokens(number):
    class Omission(StructuredFixture):
        async def complete_json(self, system, user, schema, **kwargs):
            if json.loads(user)["stage"] == "structured_generate":
                return Completion({"candidates": []}, "structured-fixture", {})
            return await super().complete_json(system, user, schema, **kwargs)

    r = ExtractionClient({"strategy": "structured"}, provider=Omission()).extract(
        "Corpus contains " + number + " questions."
    )
    assert not any(a.literal == "000" for a in r.assertions)


def test_missing_essential_local_definition_prevents_automatic_theorem_support():
    class Missing(StructuredFixture):
        async def complete_json(self, system, user, schema, **kwargs):
            stage = json.loads(user)["stage"]
            if stage in {"structured_generate", "structured_coverage"}:
                return Completion({"candidates": []}, "structured-fixture", {})
            if stage == "structured_repair":
                return Completion(
                    {"candidates": json.loads(user)["candidates"]}, "structured-fixture", {}
                )
            return await super().complete_json(system, user, schema, **kwargs)

    r = ExtractionClient({"strategy": "structured"}, provider=Missing()).extract(
        "Theorem 2. Let c satisfy Definition 1. Then c is complete."
    )
    assert r.assertions[0].qualifiers.semantic_status == "needs_review"
    assert r.semantic_report.coverage[0]["unresolved_references"] == [
        {"kind": "Definition", "number": "1", "status": "missing"}
    ]


def test_repair_feedback_names_failed_checks_even_when_model_reason_sounds_positive():
    class Contradictory(StructuredFixture):
        checks = 0

        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            response = await super().complete_json(system, user, schema, **kwargs)
            if p["stage"] == "structured_assess":
                self.checks += 1
                if self.checks == 1:
                    response.content["decisions"][0]["value_correct"] = False
                    response.content["decisions"][0]["reason"] = (
                        "The source explicitly supports the relation."
                    )
            if p["stage"] == "structured_repair":
                assert "value_correct" in " ".join(p["errors"].values())
            return response

    r = ExtractionClient({"strategy": "structured"}, provider=Contradictory()).extract(
        "Alice works at Acme."
    )
    assert r.assertions[0].qualifiers.semantic_status == "supported"
    assert r.semantic_report.decisions[0].repair_rounds == 1


def test_explicit_potential_limitation_modality_is_retained_before_assessment():
    class Potential(StructuredFixture):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            if p["stage"] == "structured_generate":
                eid = p["evidence_catalog"][0]["id"]
                return Completion(
                    {
                        "candidates": [
                            {
                                "id": "limitation",
                                "subject": {
                                    "label": "Cluster algorithm",
                                    "kind": "algorithm",
                                    "evidence_ids": [eid],
                                },
                                "predicate": "has-limitation",
                                "object": None,
                                "literal": {
                                    "value": "might not always separate repeated elements.",
                                    "evidence_ids": [eid],
                                },
                                "conditions": [],
                                "context": [],
                                "evidence_ids": [eid],
                                "polarity": "positive",
                                "modality": "asserted",
                            }
                        ]
                    },
                    "structured-fixture",
                    {},
                )
            if p["stage"] == "structured_assess":
                assert p["candidates"][0]["modality"] == "possible"
            return await super().complete_json(system, user, schema, **kwargs)

    r = ExtractionClient({"strategy": "structured"}, provider=Potential()).extract(
        "Cluster algorithm might not always separate repeated elements."
    )
    assert r.assertions[0].qualifiers.modality == "possible"
