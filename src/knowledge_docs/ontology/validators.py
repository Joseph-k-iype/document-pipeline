"""Compatibility alias for independent RDF support."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from entity_extract.ontology.validators import (
        JenaValidator as JenaValidator,
    )
else:
    import sys

    from entity_extract.ontology import validators as _implementation

    sys.modules[__name__] = _implementation
