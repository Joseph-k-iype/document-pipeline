"""Optional Maplib-backed RDF bundles and explicitly bounded SHACL validation."""

from .manager import OntologyManager
from .models import (
    ExtractionProfile,
    ExtractionScope,
    OntologyBundle,
    OntologyDiagnostic,
    OntologyDiff,
    OntologyTerm,
    ValidationReport,
    ValidationViolation,
)

__all__ = [
    "OntologyManager",
    "OntologyBundle",
    "OntologyTerm",
    "ValidationReport",
    "ExtractionProfile",
    "ExtractionScope",
    "OntologyDiagnostic",
    "OntologyDiff",
    "ValidationViolation",
]
