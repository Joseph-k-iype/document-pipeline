"""Compatibility alias for independent RDF support."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from entity_extract.ontology.manager import (
        OWL as OWL,
    )
    from entity_extract.ontology.manager import (
        RDF as RDF,
    )
    from entity_extract.ontology.manager import (
        RDFS as RDFS,
    )
    from entity_extract.ontology.manager import (
        SH as SH,
    )
    from entity_extract.ontology.manager import (
        SKOS as SKOS,
    )
    from entity_extract.ontology.manager import (
        OntologyManager as OntologyManager,
    )
    from entity_extract.ontology.manager import (
        _backend as _backend,
    )
    from entity_extract.ontology.manager import (
        _jsonld_preflight as _jsonld_preflight,
    )
else:
    import sys

    from entity_extract.ontology import manager as _implementation

    sys.modules[__name__] = _implementation
