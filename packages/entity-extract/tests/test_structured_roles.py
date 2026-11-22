"""Reject copied fields whose endpoint roles do not form the source relationship."""

import json

import pytest
from entity_extract import ExtractionClient
from entity_extract.providers import Completion
from test_structured_strategy import StructuredFixture


@pytest.mark.parametrize(
    "source,subject,subject_kind,predicate,target,target_kind,literal",
    [
        ("It uses retrieval.", "It", "system", "uses", "retrieval", "method", None),
        (
            "The document is segmented, embedded by Vectorizer Li et al. [2020] and stored using SearchDB.",
            "The document",
            "dataset",
            "uses",
            "SearchDB",
            "software",
            None,
        ),
        (
            "Method A exhibited superior performance in a case study.",
            "Method A",
            "method",
            "has-capability",
            "exhibited superior performance",
            "task",
            None,
        ),
        (
            "Question answering uses Orion.",
            "Question answering",
            "task",
            "has-capability",
            "Orion",
            "model",
            None,
        ),
        (
            "Every image is given an identifier.",
            "Every image",
            "concept",
            "has-capability",
            "given an identifier",
            "task",
            None,
        ),
        ("The tool uses retrieval.", "The tool", "system", "uses", "retrieval", "method", None),
        (
            "Researchers fine-tune language models to be RAG-aware.",
            "language models",
            "model",
            "has-property",
            None,
            None,
            "fine-tune language models to be RAG-aware",
        ),
        (
            "We split documents into chunks.",
            "We split documents into chunks",
            "dataset",
            "has-property",
            None,
            None,
            "chunks",
        ),
        (
            "[2025] is used for retrieval.",
            "[2025]",
            "publication",
            "used-for",
            "retrieval",
            "task",
            None,
        ),
        (
            "Table 7: All settings",
            "Table 7",
            "publication",
            "defined-as",
            None,
            None,
            "All settings",
        ),
        ("Nova handles retrieval.", "Nova", "system", "has-capability", "Nova", "system", None),
        (
            "A chunk is embedded using Vectorizer.",
            "chunk",
            "dataset",
            "uses",
            "Vectorizer",
            "model",
            None,
        ),
        (
            "Nova and Atlas are quantized.",
            "Nova and Atlas",
            "model",
            "has-property",
            None,
            None,
            "quantized",
        ),
        (
            "We evaluate Nova for retrieval.",
            "Nova",
            "system",
            "has-capability",
            None,
            None,
            "We evaluate Nova for retrieval",
        ),
        ("We use Nova for retrieval.", "We", "person-group", "uses", "Nova", "system", None),
        (
            "Nova is used for classification.",
            "Nova",
            "system",
            "uses",
            "classification",
            "task",
            None,
        ),
        (
            "For short files, limit = 2; for long files, limit = 4.",
            "limit",
            "parameter",
            "has-value",
            None,
            None,
            "limit = 2; for long files, limit = 4",
        ),
        (
            "limit means the minimum number of neighbors needed for a point to be considered a core point.",
            "limit",
            "parameter",
            "has-value",
            None,
            None,
            "the minimum number of neighbors needed for a point to be considered a core point",
        ),
    ],
)
def test_source_words_do_not_make_invalid_roles_supported(
    source, subject, subject_kind, predicate, target, target_kind, literal
):
    class Copied(StructuredFixture):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            if p["stage"] == "structured_coverage":
                return Completion({"candidates": []}, "structured-fixture", {})
            if p["stage"] in {"structured_generate", "structured_repair"}:
                eid = p["evidence_catalog"][0]["id"]
                candidate = {
                    "id": "c0",
                    "subject": {"label": subject, "kind": subject_kind, "evidence_ids": [eid]},
                    "predicate": predicate,
                    "object": {"label": target, "kind": target_kind, "evidence_ids": [eid]}
                    if target
                    else None,
                    "literal": {"value": literal, "evidence_ids": [eid]} if literal else None,
                    "conditions": [],
                    "context": [],
                    "evidence_ids": [eid],
                    "polarity": "positive",
                    "modality": "asserted",
                }
                if p["stage"] == "structured_repair":
                    candidate = p["candidates"][0]
                return Completion({"candidates": [candidate]}, "structured-fixture", {})
            return await super().complete_json(system, user, schema, **kwargs)

    result = ExtractionClient({"strategy": "structured"}, provider=Copied()).extract(source)
    assert not any(a.predicate_uri.endswith(":" + predicate) for a in result.assertions)
    assert all(a.predicate_uri.endswith(":processed-with") for a in result.assertions)
    assert result.semantic_report.rejected


def test_explicit_conditional_parameter_assignments_retain_each_value_and_condition():
    class Omitted(StructuredFixture):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            if p["stage"] in {"structured_generate", "structured_coverage"}:
                return Completion({"candidates": []}, "structured-fixture", {})
            return await super().complete_json(system, user, schema, **kwargs)

    r = ExtractionClient({"strategy": "structured"}, provider=Omitted()).extract(
        "For files with 2 pages or fewer: neighbor_limit = 3\n"
        "For files with more than 2 pages: neighbor_limit = 5"
    )
    assert {(a.literal, tuple(a.qualifiers.conditions)) for a in r.assertions} == {
        ("3", ("For files with 2 pages or fewer",)),
        ("5", ("For files with more than 2 pages",)),
    }
    assert all(a.qualifiers.modality == "conditional" for a in r.assertions)
    assert all(a.qualifiers.semantic_status == "supported" for a in r.assertions)


@pytest.mark.parametrize("expression", ["1/2", "2 * n", "2-3", "2^(n+1)", "2 – 3"])
def test_conditional_parameter_expression_cannot_become_a_numeric_prefix(expression):
    class Omitted(StructuredFixture):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            if p["stage"] in {"structured_generate", "structured_coverage"}:
                return Completion({"candidates": []}, "structured-fixture", {})
            return await super().complete_json(system, user, schema, **kwargs)

    r = ExtractionClient({"strategy": "structured"}, provider=Omitted()).extract(
        "If enabled: alpha = " + expression
    )
    assert not r.assertions


@pytest.mark.parametrize("expression", ["1/2", "2 * n", "2-3", "2^(n+1)", "2 – 3"])
def test_declared_parameter_expression_is_not_a_scalar_prefix(expression):
    from chunk_embed.documents import ChunkDocument
    from document_parser.contracts import TableArtifact, TableCell
    from entity_extract.structured.quantified import quantified_candidates
    from entity_extract.structured.source import Catalog

    doc = ChunkDocument.from_text("alpha = " + expression)
    prose = doc.blocks[0]
    text = "Parameter\tValue\nalpha\t9"
    table_block = prose.model_copy(update={"block_id": "parameters", "text": text, "type": "table"})
    table = TableArtifact(
        table_id="parameters-table",
        block_id="parameters",
        cells=[
            TableCell(row=r, column=c, text=v)
            for r, line in enumerate(text.splitlines())
            for c, v in enumerate(line.split("\t"))
        ],
    )
    doc = doc.model_copy(update={"blocks": (prose, table_block), "tables": (table,)})
    primary = [{"block_id": prose.block_id, "start": 0, "text": prose.text}]
    candidates, _ = quantified_candidates(doc, primary, Catalog(doc, primary, primary))
    assert not candidates


@pytest.mark.parametrize(
    "source,subject,subject_kind,predicate,target,target_kind",
    [
        (
            "A chunk is embedded using Vectorizer.",
            "chunk",
            "dataset",
            "processed-with",
            "Vectorizer",
            "model",
        ),
        ("Corpus uses BIO tagging.", "Corpus", "dataset", "uses", "BIO tagging", "method"),
        (
            "Nova (Language and Vision Assistant) model performs captioning.",
            "Nova (Language and Vision Assistant) model",
            "model",
            "used-for",
            "captioning",
            "task",
        ),
        (
            "Rock and Roll is a model for audio.",
            "Rock and Roll",
            "model",
            "used-for",
            "audio",
            "task",
        ),
    ],
)
def test_grounded_resource_roles_preserve_conventions_and_singular_names(
    source, subject, subject_kind, predicate, target, target_kind
):
    class Passive(StructuredFixture):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            if p["stage"] == "structured_repair":
                return Completion({"candidates": p["candidates"]}, "structured-fixture", {})
            if p["stage"] == "structured_generate":
                eid = p["evidence_catalog"][0]["id"]
                return Completion(
                    {
                        "candidates": [
                            {
                                "id": "c",
                                "subject": {
                                    "label": subject,
                                    "kind": subject_kind,
                                    "evidence_ids": [eid],
                                },
                                "predicate": predicate,
                                "object": {
                                    "label": target,
                                    "kind": target_kind,
                                    "evidence_ids": [eid],
                                },
                                "literal": None,
                                "evidence_ids": [eid],
                                "conditions": [],
                                "context": [],
                                "polarity": "positive",
                                "modality": "asserted",
                            }
                        ]
                    },
                    "structured-fixture",
                    {},
                )
            return await super().complete_json(system, user, schema, **kwargs)

    r = ExtractionClient({"strategy": "structured"}, provider=Passive()).extract(source)
    assert len(r.assertions) == 1
    assert r.assertions[0].predicate_uri.endswith(":" + predicate)
    assert r.assertions[0].qualifiers.semantic_status == "supported"


def test_evidence_catalog_does_not_detach_a_citation_from_its_named_method():
    from chunk_embed.documents import ChunkDocument
    from entity_extract.structured.source import Catalog

    d = ChunkDocument.from_text(
        "Nova Kim et al. [2025] is used for retrieval. It clusters records."
    )
    b = d.blocks[0]
    pieces = [{"block_id": b.block_id, "start": 0, "text": b.text}]
    cat = Catalog(d, pieces, pieces)
    assert cat.rows[0]["text"].strip() == "Nova Kim et al. [2025] is used for retrieval."
    assert len(cat.rows) == 2


@pytest.mark.parametrize(
    "source,first,second",
    [
        (
            "We created 50 questions about images, and another 50 questions about tables.",
            ["images"],
            ["tables"],
        ),
        (
            "We collected 8 documents about images, tables, and graphs, and another 4 documents about text.",
            ["images", "tables", "graphs"],
            ["text"],
        ),
        (
            "We collected 8 documents from 2023, 2024 and 2025, and another 4 documents from 2026.",
            ["2023", "2024", "2025"],
            ["2026"],
        ),
        (
            "We collected 8 documents from January 1, 2024 onward, and another 4 documents from 2026.",
            ["January", "2024", "onward"],
            ["2026"],
        ),
    ],
)
def test_parallel_source_counts_keep_separate_cohort_scope(source, first, second):
    class Omitted(StructuredFixture):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            if p["stage"] in {"structured_generate", "structured_coverage"}:
                return Completion({"candidates": []}, "structured-fixture", {})
            return await super().complete_json(system, user, schema, **kwargs)

    r = ExtractionClient({"strategy": "structured"}, provider=Omitted()).extract(source)
    assert len(r.assertions) == 2
    scopes = [
        next(c.value for c in a.qualifiers.context if c.role == "scope") for a in r.assertions
    ]
    assert any(all(t in s for t in first) and not any(t in s for t in second) for s in scopes)
    assert any(all(t in s for t in second) and not any(t in s for t in first) for s in scopes)
