"""Conservative admission of formal interpretations, separate from quote grounding.

Exact native theorem conclusions and clear quantities remain admissible. A
matching quote and an agreeing model cannot establish a symbolic interpretation.
Unresolved interpretations retain evidence and history for a domain reviewer.
"""

import re
from decimal import Decimal, InvalidOperation

from .validation import SourceUncertainty
from .vocabulary import kind


class FormalReviewRequired(SourceUncertainty):
    repairable = False


FORMAL_KINDS = {
    "category",
    "functor",
    "map",
    "morphism",
    "algebra-object",
    "monad",
    "set",
    "symbol",
    "definition",
    "assumption",
}
NUMBERED = re.compile(r"^(Theorem|Lemma|Corollary|Proposition)\s+(?:[A-Z]?\d*(?:\.\d+)+|\d+)$")
GROWTH = re.compile(
    r"\b(?:quadratic|linear|exponential|polynomial|constant|logarithmic|factorial)\b|[OΘΩ]\s*\(",
    re.I,
)
SYMBOLIC = re.compile(r"[\u0370-\u03ff→⇒↦∘∈⊆⊗]|\b[A-Za-z]\s*\([^)]*\)\s*=")


def validate_admission(assertion, spans, entities, document):
    q = assertion.qualifiers
    subject = entities[assertion.subject_id]
    predicate = kind(assertion.predicate_uri)
    label = subject.label
    numbered = NUMBERED.fullmatch(label)
    if numbered and kind(subject.kind) != numbered[1].lower():
        raise FormalReviewRequired("A numbered statement requires its source-declared entity type")
    if q.semantic_status != "supported":
        return
    if predicate == "defined-as":
        if re.search(
            r"\b[A-Za-z][A-Za-z0-9]*_\([^)]{1,40}\)", label + " " + (assertion.literal or "")
        ):
            raise FormalReviewRequired("A symbolic mathematical definition requires domain review")
        support = {f.field: f for f in q.field_support}
        basis = " ".join(spans[i].quote for i in support["/predicate"].evidence_indices)
        if re.search(r"\b(?:assume|suppose|throughout)\b", basis, re.I):
            raise FormalReviewRequired(
                "An ambient assumption or property is not an established definition"
            )
    if numbered or predicate == "concludes":
        from .numbered import numbered_candidates
        from .source import Catalog

        pieces = [{"block_id": b.block_id, "start": 0, "text": b.text} for b in document.blocks]
        catalog = Catalog(document, pieces, pieces)
        selected, _ = numbered_candidates(document, None, catalog)
        matches = [c for c in selected if c.subject.label == label]
        if len(matches) != 1 or predicate != "concludes":
            raise FormalReviewRequired(
                "Numbered statements require a unique complete native then-conclusion; an interpreted relation requires domain review"
            )
        if re.search(
            r"[⊗⊠∘◦⊣⊢]|(?!↑)[\u2190-\u21ff]|\b(?:diagram|composite)\b",
            assertion.literal or "",
            re.I,
        ) or re.search(
            r"\bfollowing\s+(?:diagram|composite|equation)\b", " ".join(q.conditions), re.I
        ):
            raise FormalReviewRequired(
                "A source-selected diagram/composite still requires domain review of visual reading order and complete endpoints"
            )
        native = matches[0]
        if (
            assertion.literal != native.literal.value
            or native.conditions[0].value not in q.conditions
            or q.modality != "conditional"
            or q.polarity != "positive"
        ):
            raise FormalReviewRequired(
                "The complete native conclusion and local premises must be retained without interpretation"
            )
        return
    if predicate == "has-complexity" and not GROWTH.search(assertion.literal or ""):
        raise FormalReviewRequired(
            "Completeness and algebraic constructions are not computational growth bounds"
        )
    if predicate == "has-size" and kind(subject.kind) == "test-suite":
        support = {f.field: f for f in q.field_support}
        basis = " ".join(spans[i].quote for i in support["/literal"].evidence_indices)
        if re.search(r"\b(?:like before|again|as above|this example)\b", basis, re.I):
            raise FormalReviewRequired(
                "A deictic mathematical example count requires domain review of the named example and all fixed parameters"
            )
    if predicate in {"has-size", "has-accuracy", "has-similarity", "has-measurement"}:
        return  # Numeric value, unit and metric checks are enforced by validation.
    if predicate in {"has-value", "has-parameter"} and assertion.literal is not None:
        try:
            if Decimal(assertion.literal).is_finite():
                return
        except InvalidOperation:
            pass
    endpoints = [subject, *([entities[assertion.object_id]] if assertion.object_id else [])]
    text = " ".join([*(e.label for e in endpoints), assertion.literal or ""])
    if (
        predicate in {"maps-to", "extension-of", "equivalent-to", "assumes", "is-complete-for"}
        or any(kind(e.kind) in FORMAL_KINDS for e in endpoints)
        or re.match(r"(?:the\s+)?map\s+", label, re.I)
        or re.search(
            r"\b(?:functor|endofunctor|morphism|homomorphism|monad|coequaliser|equaliser|tensor|module|algebra|category|Kleisli|Eilenberg-Moore)\b",
            text,
            re.I,
        )
        or (
            predicate not in {"has-complexity", "has-bound", "has-limitation"}
            and SYMBOLIC.search(text)
        )
        or (
            predicate == "defined-as"
            and re.match(
                r"\s*(?:We\b|Since\b|Finally\b|By\b|Using\b)", assertion.literal or "", re.I
            )
        )
    ):
        raise FormalReviewRequired(
            "Symbolic/formal interpretation requires domain review; source overlap and model agreement do not establish its roles or meaning"
        )
