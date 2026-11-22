"""Optional Maplib-backed RDF bundles and explicitly bounded SHACL validation."""

from .engine import validate_core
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
from .product_rdf import project_product_rdf
from .product_schema import ProductSchema, ResolvedProductSchema, resolve_product_schema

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
    "ProductSchema",
    "ResolvedProductSchema",
    "resolve_product_schema",
    "project_product_rdf",
    "validate_core",
]
