"""Compatibility alias for independent RDF support."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from entity_extract.ontology.mentions import (
        _EXCLUDED_TYPES as _EXCLUDED_TYPES,
    )
    from entity_extract.ontology.mentions import (
        _LABELS as _LABELS,
    )
    from entity_extract.ontology.mentions import (
        _PROPERTY_TYPES as _PROPERTY_TYPES,
    )
    from entity_extract.ontology.mentions import (
        MATCHER as MATCHER,
    )
    from entity_extract.ontology.mentions import (
        MentionKind as MentionKind,
    )
    from entity_extract.ontology.mentions import (
        OntologyLexicalMention as OntologyLexicalMention,
    )
    from entity_extract.ontology.mentions import (
        OntologyMentionCandidate as OntologyMentionCandidate,
    )
    from entity_extract.ontology.mentions import (
        OntologyMentionDetector as OntologyMentionDetector,
    )
    from entity_extract.ontology.mentions import (
        OntologyMentionDiagnostic as OntologyMentionDiagnostic,
    )
    from entity_extract.ontology.mentions import (
        OntologyMentionOptions as OntologyMentionOptions,
    )
    from entity_extract.ontology.mentions import (
        OntologyMentionResult as OntologyMentionResult,
    )
    from entity_extract.ontology.mentions import (
        _continues as _continues,
    )
    from entity_extract.ontology.mentions import (
        validate_ontology_mentions as validate_ontology_mentions,
    )
else:
    import sys

    from entity_extract.ontology import mentions as _implementation

    sys.modules[__name__] = _implementation
