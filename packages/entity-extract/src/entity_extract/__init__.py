"""Independent extraction SDK. Optional backends are loaded only when selected."""

__version__ = "0.1.0"
from .client import ExtractionClient, ExtractionPolicy
from .config import ExtractionConfig
from .grounding import QuoteGroundingProvider
from .incremental import IncrementalPlan, IncrementalResult
from .metadata import MetadataBundle
from .models import ExtractionResult
from .pipeline import ExtractionPipeline
from .providers import HTTPCompletionProvider

__all__ = [
    "ExtractionClient",
    "ExtractionPolicy",
    "ExtractionConfig",
    "QuoteGroundingProvider",
    "ExtractionResult",
    "IncrementalPlan",
    "IncrementalResult",
    "MetadataBundle",
    "HTTPCompletionProvider",
    "ExtractionPipeline",
]
