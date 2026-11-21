"""Compatibility alias for independent RDF support."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from entity_extract.ontology.validation import (
        XSD as XSD,
    )
    from entity_extract.ontology.validation import (
        valid_lexical as valid_lexical,
    )
    from entity_extract.ontology.validation import (
        validate_subset as validate_subset,
    )
else:
    import sys

    from entity_extract.ontology import validation as _implementation

    sys.modules[__name__] = _implementation
