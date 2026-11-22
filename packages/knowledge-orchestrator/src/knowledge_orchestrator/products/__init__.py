"""Optional seven-SDK product composition. Install knowledge-orchestrator[product]."""

from .builder import ProductClients, create_product
from .config import CompletionConfig, KnowledgeProductConfig
from .replay import replay_product_review
from .reviews import ProductReview, apply_product_review, load_product_extractions
from .verification import verify_product

__all__ = [
    "CompletionConfig",
    "KnowledgeProductConfig",
    "ProductClients",
    "ProductReview",
    "apply_product_review",
    "load_product_extractions",
    "create_product",
    "verify_product",
    "replay_product_review",
]
