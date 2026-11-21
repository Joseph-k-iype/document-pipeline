"""Compatibility alias for independent RDF support."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from entity_extract.ontology.models import (
        DependencyArtifact as DependencyArtifact,
    )
    from entity_extract.ontology.models import (
        ExtractionProfile as ExtractionProfile,
    )
    from entity_extract.ontology.models import (
        ExtractionScope as ExtractionScope,
    )
    from entity_extract.ontology.models import (
        OntologyBundle as OntologyBundle,
    )
    from entity_extract.ontology.models import (
        OntologyContract as OntologyContract,
    )
    from entity_extract.ontology.models import (
        OntologyDiagnostic as OntologyDiagnostic,
    )
    from entity_extract.ontology.models import (
        OntologyDiff as OntologyDiff,
    )
    from entity_extract.ontology.models import (
        OntologyTerm as OntologyTerm,
    )
    from entity_extract.ontology.models import (
        PropertyCandidate as PropertyCandidate,
    )
    from entity_extract.ontology.models import (
        ValidationReport as ValidationReport,
    )
    from entity_extract.ontology.models import (
        ValidationViolation as ValidationViolation,
    )
    from entity_extract.ontology.models import (
        _FrozenDict as _FrozenDict,
    )
    from entity_extract.ontology.models import (
        _FrozenList as _FrozenList,
    )
else:
    import sys

    from entity_extract.ontology import models as _implementation

    sys.modules[__name__] = _implementation
