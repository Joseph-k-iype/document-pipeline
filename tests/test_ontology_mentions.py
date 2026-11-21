"""Public local mention detection, with real RDF imports and no model calls."""

import subprocess
import sys
import textwrap

import pytest

pytest.importorskip("maplib")
pytest.importorskip("pyoxigraph")

from knowledge_docs import DocumentClient
from knowledge_docs.errors import InputValidationError, ValidationFailure
from knowledge_docs.ontology import OntologyManager
from knowledge_docs.ontology.mentions import (
    OntologyMentionDetector,
    OntologyMentionOptions,
    validate_ontology_mentions,
)
from knowledge_docs.ontology.models import ExtractionScope

PREFIX = """@prefix ex: <urn:example:> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix skos: <http://www.w3.org/2004/02/skos/core#> .
"""


def document(text):
    return DocumentClient().parse(text.encode(), media_type="text/plain")


def test_class_property_hints_and_named_instances_preserve_exact_repeated_unicode_mentions():
    ontology = OntologyManager().import_bundle(
        PREFIX
        + """
ex:Company a owl:Class; rdfs:label "Company"@en .
ex:supplies a owl:ObjectProperty; rdfs:label "supplies" .
ex:Acme a ex:Company; rdfs:label "Acme"@en; skos:altLabel "ACME" .
"""
    )
    source = document("🙂 Acme supplies Company. ACME Acme")
    detector = OntologyMentionDetector()
    result = detector.detect(source, ontology)
    assert result == detector.detect(source, ontology)
    assert result.complete is True and result.state == "complete"
    assert result.document_generation_id == source.generation_id
    assert result.ontology_version_id == ontology.version_id
    assert [(m.start, m.end, m.quote) for m in result.mentions] == [
        (2, 6, "Acme"),
        (7, 15, "supplies"),
        (16, 23, "Company"),
        (25, 29, "ACME"),
        (30, 34, "Acme"),
    ]
    assert [m.candidates[0].kind for m in result.mentions] == [
        "instance",
        "property",
        "class",
        "instance",
        "instance",
    ]
    assert result.mentions[0].candidates[0].class_uris == ["urn:example:Company"]
    assert result.mentions[0].candidates[0].language == "en"
    assert all(m.resolution == "unresolved" for m in result.mentions)
    assert all(
        source.blocks[0].text[m.start : m.end] == m.quote == m.surface for m in result.mentions
    )
    assert not hasattr(result, "assertions") and not hasattr(result, "entities")


def test_ambiguity_nested_labels_named_graphs_and_class_scope_preserve_all_rdf_candidates():
    ontology = OntologyManager().import_bundle(
        PREFIX
        + """
ex:Company a owl:Class; rdfs:label "Company" .
ex:Place a owl:Class; rdfs:label "Place" .
ex:LongPlace a ex:Place; rdfs:label "New York" .
ex:ShortPlace a ex:Place; rdfs:label "York" .
ex:One a ex:Company; rdfs:label "Shared" .
ex:Two a ex:Place; rdfs:label "Shared" .
ex:Child a owl:Class; rdfs:subClassOf ex:Company; rdfs:label "Child" .
ex:ChildInstance a ex:Child; rdfs:label "ChildCorp" .
ex:graph { ex:One skos:altLabel "Shared"@en . }
""",
        syntax="trig",
    )
    source = document("Shared New York Company Place Child ChildCorp")
    detector = OntologyMentionDetector()
    result = detector.detect(source, ontology)
    shared = result.mentions[0]
    assert shared.ambiguous and {c.uri for c in shared.candidates} == {
        "urn:example:One",
        "urn:example:Two",
    }
    assert {c.graph_name for c in shared.candidates} == {None, "urn:example:graph"}
    assert [m.quote for m in result.mentions] == [
        "Shared",
        "New York",
        "York",
        "Company",
        "Place",
        "Child",
        "ChildCorp",
    ]
    selected = detector.detect(
        source, ontology, scope=ExtractionScope(class_uris=["urn:example:Company"])
    )
    assert [m.quote for m in selected.mentions] == ["Shared", "Company"]
    assert not selected.mentions[0].ambiguous
    assert {c.uri for c in selected.mentions[0].candidates} == {"urn:example:One"}
    assert (
        validate_ontology_mentions(selected, source, ontology, scope=selected.extraction_scope)
        == selected
    )
    with pytest.raises(InputValidationError):
        detector.detect(source, ontology, scope=ExtractionScope(class_uris=["urn:missing"]))


@pytest.mark.parametrize(
    "options,expected_code",
    [
        ({"max_text_codepoints": 3}, "text_budget"),
        ({"max_text_utf8_bytes": 3}, "text_budget"),
        ({"max_matches": 1}, "match_budget"),
        ({"max_character_steps": 1}, "work_budget"),
        ({"max_aliases": 1}, "alias_budget"),
        ({"max_alias_codepoints": 2}, "alias_length_budget"),
        ({"max_lexicon_codepoints": 2}, "lexicon_budget"),
    ],
)
def test_explicit_partial_budgets_never_scan_or_match_beyond_source_admission(
    options, expected_code
):
    ontology = OntologyManager().import_bundle(
        PREFIX
        + """
ex:A a owl:Class; rdfs:label "Acme" .
ex:B a owl:Class; rdfs:label "Beta" .
"""
    )
    source = document("Acme Beta Acme")
    result = OntologyMentionDetector().detect(
        source, ontology, options=OntologyMentionOptions(**options)
    )
    assert not result.complete and result.state == "partial"
    assert expected_code in {d.code for d in result.diagnostics}
    assert (
        validate_ontology_mentions(
            result, source, ontology, options=OntologyMentionOptions(**options)
        )
        == result
    )
    if expected_code == "text_budget":
        assert result.mentions == []
        assert result.scanned_codepoints <= 3 and result.scanned_utf8_bytes <= 3


def test_exact_unicode_aliases_do_not_casefold_normalize_or_match_inside_words():
    ontology = OntologyManager().import_bundle(
        PREFIX
        + """
ex:Street a owl:Class; rdfs:label "Straße" .
ex:Accent a owl:Class; rdfs:label "é" .
ex:US a owl:Class; rdfs:label "US" .
ex:Base a owl:Class; rdfs:label "e" .
"""
    )
    source = document("😀 Straße STRASSE é é e US RUSSIA US_suffix US\u200dother")
    result = OntologyMentionDetector().detect(source, ontology)
    assert [m.quote for m in result.mentions] == ["Straße", "é", "e", "US"]
    assert result.mentions[0].start == 2
    assert result.mentions[1].end - result.mentions[1].start == 2
    assert all(source.blocks[0].text[m.start : m.end] == m.quote for m in result.mentions)
    assert all(m.evidence_refs == source.blocks[0].evidence_refs for m in result.mentions)


def test_synthetic_headers_footers_code_and_non_labels_are_excluded_by_default():
    ontology = OntologyManager().import_bundle(
        PREFIX
        + """
ex:Acme a owl:Class; rdfs:label "Acme" .
ex:NoLabel a owl:Class; rdfs:comment "NotAnAlias" .
ex:Concept a skos:Concept; skos:prefLabel "Concept" .
ex:Acme skos:hiddenLabel "HIDDEN" .
"""
    )
    source = document("Acme NoLabel NotAnAlias Concept HIDDEN")
    base = source.blocks[0]
    blocks = [base] + [
        base.model_copy(update={"block_id": kind, "type": kind})
        for kind in ["header", "footer", "code"]
    ]
    blocks.append(base.model_copy(update={"block_id": "synthetic", "synthetic": True}))
    source = source.model_copy(update={"blocks": blocks})
    result = OntologyMentionDetector().detect(source, ontology)
    assert result.complete is True
    assert [(m.block_id, m.quote) for m in result.mentions] == [(base.block_id, "Acme")]
    assert result.diagnostics[0].code == "excluded_blocks" and result.diagnostics[0].count == 4
    enabled = OntologyMentionDetector().detect(
        source,
        ontology,
        options=OntologyMentionOptions(
            include_headers_footers=True,
            include_code=True,
            include_hidden_labels=True,
            include_skos_concepts=True,
        ),
    )
    assert [m.quote for m in enabled.mentions] == ["Acme", "Concept", "HIDDEN"] * 4
    assert "synthetic" not in {m.block_id for m in enabled.mentions}
    concept = next(m for m in enabled.mentions if m.quote == "Concept")
    assert concept.candidates[0].kind == "skos_concept"


def test_candidate_budget_omits_whole_ambiguous_match_instead_of_selecting_one_resource():
    ontology = OntologyManager().import_bundle(
        PREFIX
        + """
ex:A a owl:Class; rdfs:label "Shared" .
ex:B a owl:Class; rdfs:label "Shared" .
"""
    )
    result = OntologyMentionDetector().detect(
        document("Shared"), ontology, options=OntologyMentionOptions(max_candidates_per_match=1)
    )
    assert result.state == "partial" and result.mentions == []
    assert result.diagnostics[0].code == "candidate_budget"


def test_alias_budget_cannot_make_an_incomplete_ambiguous_alias_appear_unique():
    ontology = OntologyManager().import_bundle(
        PREFIX
        + """
ex:A a owl:Class; rdfs:label "Shared" .
ex:B a owl:Class; rdfs:label "Shared" .
"""
    )
    result = OntologyMentionDetector().detect(
        document("Shared"), ontology, options=OntologyMentionOptions(max_aliases=1)
    )
    assert result.state == "partial" and result.mentions == []
    assert result.diagnostics[0].code == "alias_budget"


def test_source_reading_order_controls_partial_budget_admission():
    ontology = OntologyManager().import_bundle(PREFIX + 'ex:A a owl:Class; rdfs:label "Acme" .')
    source = document("Acme")
    first = source.blocks[0].model_copy(update={"block_id": "first", "reading_order": 0})
    second = first.model_copy(update={"block_id": "second", "reading_order": 1})
    source = source.model_copy(update={"blocks": [second, first]})
    result = OntologyMentionDetector().detect(
        source, ontology, options=OntologyMentionOptions(max_text_codepoints=4)
    )
    assert [m.block_id for m in result.mentions] == ["first"]
    assert result.state == "partial"


@pytest.mark.parametrize(
    "corruption",
    [
        "generation",
        "ontology",
        "scope",
        "quote",
        "uri",
        "alias",
        "kind",
        "class",
        "graph",
        "duplicate",
        "complete",
    ],
)
def test_injected_detector_conformance_rejects_unpinned_or_forged_mentions(corruption):
    ontology = OntologyManager().import_bundle(
        PREFIX
        + """
ex:C a owl:Class; rdfs:label "Company" .
ex:A a ex:C; rdfs:label "Acme" .
"""
    )
    source = document("Acme Company")
    result = OntologyMentionDetector().detect(source, ontology)
    value = result.model_dump()
    if corruption == "generation":
        value["document_generation_id"] = "other"
    elif corruption == "ontology":
        value["ontology_version_id"] = "other"
    elif corruption == "scope":
        value["extraction_scope"] = {"class_uris": ["urn:example:C"]}
    elif corruption == "quote":
        value["mentions"][0]["quote"] = "wrong"
    elif corruption == "duplicate":
        value["mentions"].append(value["mentions"][0])
    elif corruption == "complete":
        value["complete"] = False
    else:
        target = value["mentions"][0]["candidates"][0]
        field, replacement = {
            "uri": ("uri", "javascript:forged"),
            "alias": ("alias", "wrong"),
            "kind": ("kind", "class"),
            "class": ("class_uris", ["urn:wrong"]),
            "graph": ("graph_name", "urn:wrong"),
        }[corruption]
        target[field] = replacement
    with pytest.raises(ValidationFailure):
        validate_ontology_mentions(value, source, ontology)


def test_detector_remains_offline_without_tokenizer_rdflib_or_executable_aliases():
    script = textwrap.dedent("""
        import maplib
        import pyoxigraph
        import builtins
        import socket
        forbidden = {"spacy", "transformers", "gliner", "tokenizers", "sentencepiece", "tiktoken", "rdflib"}
        original_import = builtins.__import__
        def guarded_import(name, *args, **kwargs):
            if name.split(".")[0].lower() in forbidden:
                raise AssertionError("Forbidden optional NLP import: " + name)
            return original_import(name, *args, **kwargs)
        builtins.__import__ = guarded_import
        def network_denied(*args, **kwargs):
            raise AssertionError("Recognition attempted network access")
        socket.create_connection = network_denied
        socket.socket.connect = network_denied
        from knowledge_docs import DocumentClient
        from knowledge_docs.ontology import OntologyManager
        from knowledge_docs.ontology.mentions import OntologyMentionDetector, validate_ontology_mentions
        rdf = '<urn:C> a <http://www.w3.org/2002/07/owl#Class>; <http://www.w3.org/2000/01/rdf-schema#label> "(a+)+$" .'
        bundle = OntologyManager().import_bundle(rdf)
        source = DocumentClient().parse(b"(a+)+$ aaaaaaaaaaaaaaaa!", media_type="text/plain")
        before = bundle.model_dump_json(), source.model_dump_json()
        result = OntologyMentionDetector().detect(source, bundle)
        assert [mention.quote for mention in result.mentions] == ["(a+)+$"]
        assert result.complete
        assert validate_ontology_mentions(result, source, bundle) == result
        assert before == (bundle.model_dump_json(), source.model_dump_json())
    """)
    completed = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=30
    )
    assert completed.returncode == 0, completed.stderr


def test_missing_labels_never_infer_uri_tail_and_empty_sources_return_no_facts():
    ontology = OntologyManager().import_bundle(PREFIX + "ex:NoLabel a owl:Class .")
    result = OntologyMentionDetector().detect(document("NoLabel"), ontology)
    assert result.complete is True and result.mentions == []
    empty = OntologyMentionDetector().detect(
        document("NoLabel").model_copy(update={"blocks": []}), ontology
    )
    assert empty.complete is True and empty.mentions == []


def test_punning_multiple_asserted_types_and_optional_skos_aliases_remain_lexical():
    ontology = OntologyManager().import_bundle(
        PREFIX
        + """
ex:A a owl:Class; rdfs:label "A" .
ex:B a owl:Class; rdfs:label "B" .
ex:C a owl:Class, ex:A, ex:B; rdfs:label "Both"; skos:altLabel "Alias"@fr .
"""
    )
    source = document("Both Alias")
    detector = OntologyMentionDetector()
    result = detector.detect(source, ontology)
    assert {c.kind for c in result.mentions[0].candidates} == {"class", "instance"}
    instance = next(c for c in result.mentions[0].candidates if c.kind == "instance")
    assert instance.class_uris == ["urn:example:A", "urn:example:B"]
    assert result.mentions[0].ambiguous is True
    no_alias = detector.detect(
        source, ontology, options=OntologyMentionOptions(include_skos_aliases=False)
    )
    assert [m.quote for m in no_alias.mentions] == ["Both"]


def test_rdf_literal_escapes_are_decoded_without_losing_language_or_exact_offsets():
    ontology = OntologyManager().import_bundle(
        PREFIX
        + r"""
ex:C a owl:Class; rdfs:label "Acme \"Labs\""@en .
"""
    )
    source = document('🙂 Acme "Labs"')
    result = OntologyMentionDetector().detect(source, ontology)
    assert [(m.start, m.end, m.quote) for m in result.mentions] == [(2, 13, 'Acme "Labs"')]
    assert result.mentions[0].candidates[0].alias == 'Acme "Labs"'
    assert result.mentions[0].candidates[0].language == "en"


def test_supplied_dependency_labels_participate_without_loading_any_remote_resource():
    dependency = (
        PREFIX
        + """
ex:Base a owl:Ontology; owl:versionIRI <urn:version:base> .
ex:Company a owl:Class; rdfs:label "Company" .
ex:Acme a ex:Company; rdfs:label "Acme" .
"""
    )
    ontology = OntologyManager().import_bundle(
        PREFIX + "ex:Root a owl:Ontology; owl:imports <urn:example:Base> .",
        dependencies={"urn:example:Base": dependency},
    )
    result = OntologyMentionDetector().detect(document("Acme Company"), ontology)
    assert [m.candidates[0].kind for m in result.mentions] == ["instance", "class"]
    assert result.ontology_version_id == ontology.version_id
