"""Compatibility module owned by the independent entity-extract SDK."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from entity_extract.graphs.falkor import (
        FalkorGraph as FalkorGraph,
    )
    from entity_extract.graphs.falkor import (
        __all__ as __all__,
    )
else:
    import sys

    from entity_extract.graphs import falkor as _implementation

    sys.modules[__name__] = _implementation
