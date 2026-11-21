"""Compatibility module owned by the independent entity-extract SDK."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from entity_extract.intelligence.extraction import (
        EXTRACTION_CACHE_VERSION as EXTRACTION_CACHE_VERSION,
    )
    from entity_extract.intelligence.extraction import (
        EXTRACTION_INSTRUCTIONS as EXTRACTION_INSTRUCTIONS,
    )
    from entity_extract.intelligence.extraction import (
        OPEN_EXTRACTION_INSTRUCTIONS as OPEN_EXTRACTION_INSTRUCTIONS,
    )
    from entity_extract.intelligence.extraction import (
        QUALIFICATION_INSTRUCTIONS as QUALIFICATION_INSTRUCTIONS,
    )
    from entity_extract.intelligence.extraction import (
        AssertionGrounding as AssertionGrounding,
    )
    from entity_extract.intelligence.extraction import (
        CandidateAssertionSet as CandidateAssertionSet,
    )
    from entity_extract.intelligence.extraction import (
        DiscoveredVocabularyTerm as DiscoveredVocabularyTerm,
    )
    from entity_extract.intelligence.extraction import (
        ExtractedAssertion as ExtractedAssertion,
    )
    from entity_extract.intelligence.extraction import (
        ExtractionWindow as ExtractionWindow,
    )
    from entity_extract.intelligence.extraction import (
        Extractor as Extractor,
    )
    from entity_extract.intelligence.extraction import (
        GroundingDecision as GroundingDecision,
    )
    from entity_extract.intelligence.extraction import (
        Mention as Mention,
    )
    from entity_extract.intelligence.extraction import (
        ModelExtraction as ModelExtraction,
    )
    from entity_extract.intelligence.extraction import (
        OpenRouter as OpenRouter,
    )
    from entity_extract.intelligence.extraction import (
        RelationEvidenceAssessment as RelationEvidenceAssessment,
    )
    from entity_extract.intelligence.extraction import (
        WindowBoundaryLink as WindowBoundaryLink,
    )
    from entity_extract.intelligence.extraction import (
        WindowFailure as WindowFailure,
    )
    from entity_extract.intelligence.extraction import (
        WindowManifestEntry as WindowManifestEntry,
    )
    from entity_extract.intelligence.extraction import (
        WindowSpan as WindowSpan,
    )
    from entity_extract.intelligence.extraction import (
        is_open_term as is_open_term,
    )
else:
    import sys

    from entity_extract.intelligence import extraction as _implementation

    sys.modules[__name__] = _implementation
