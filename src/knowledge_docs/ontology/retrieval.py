"""Compatibility alias for independent RDF support."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from entity_extract.ontology.retrieval import (
        ContextBudget as ContextBudget,
    )
    from entity_extract.ontology.retrieval import (
        ContextCandidate as ContextCandidate,
    )
    from entity_extract.ontology.retrieval import (
        LocalOntologyTermIndex as LocalOntologyTermIndex,
    )
    from entity_extract.ontology.retrieval import (
        OntologyContextRetriever as OntologyContextRetriever,
    )
    from entity_extract.ontology.retrieval import (
        OntologyContextView as OntologyContextView,
    )
    from entity_extract.ontology.retrieval import (
        OntologyTermIndex as OntologyTermIndex,
    )
    from entity_extract.ontology.retrieval import (
        TermCandidates as TermCandidates,
    )
    from entity_extract.ontology.retrieval import (
        term_scope_classes as term_scope_classes,
    )
    from entity_extract.ontology.retrieval import (
        term_search_text as term_search_text,
    )
else:
    import sys

    from entity_extract.ontology import retrieval as _implementation

    sys.modules[__name__] = _implementation
