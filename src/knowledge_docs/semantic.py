"""Compatibility module owned by the independent entity-extract SDK."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from entity_extract.semantic import (
        AssertionDecision as AssertionDecision,
    )
    from entity_extract.semantic import (
        AssertionQualifiers as AssertionQualifiers,
    )
    from entity_extract.semantic import (
        AssertionRecord as AssertionRecord,
    )
    from entity_extract.semantic import (
        AssertionState as AssertionState,
    )
    from entity_extract.semantic import (
        AssertionValidity as AssertionValidity,
    )
    from entity_extract.semantic import (
        EntityRecord as EntityRecord,
    )
    from entity_extract.semantic import (
        GraphMutation as GraphMutation,
    )
    from entity_extract.semantic import (
        QualifiedQuantity as QualifiedQuantity,
    )
    from entity_extract.semantic import (
        SemanticRecord as SemanticRecord,
    )
    from entity_extract.semantic import (
        SupportGroup as SupportGroup,
    )
    from entity_extract.semantic import (
        TemporalInterval as TemporalInterval,
    )
    from entity_extract.semantic import (
        permits_positive_shortcut as permits_positive_shortcut,
    )
else:
    import sys

    from entity_extract import semantic as _implementation

    sys.modules[__name__] = _implementation
