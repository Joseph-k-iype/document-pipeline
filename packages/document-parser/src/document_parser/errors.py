"""Stable, content-free exception envelopes for every SDK boundary."""

from typing import Any

from chunk_embed.errors import SDKError


class DocumentSDKError(SDKError):
    code = "sdk_error"
    retryable = False
    provenance: Any = None

    def __init__(
        self,
        message: str,
        *,
        stage: str = "processing",
        details: dict | None = None,
        provenance=None,
        partial_result=None,
    ):
        super().__init__(message)
        self.stage = stage
        self.details = details or {}
        self.provenance = provenance
        self.partial_result = partial_result

    def as_dict(self) -> dict:
        return {
            "code": self.code,
            "message": str(self),
            "stage": self.stage,
            "retryable": self.retryable,
        }


class InputValidationError(DocumentSDKError):
    code = "invalid_input"


class OntologyUploadRequiredError(InputValidationError):
    code = "ontology_upload_required"


class UnsupportedFormatError(InputValidationError):
    code = "unsupported_format"


class ResourceLimitError(DocumentSDKError):
    code = "resource_limit"


class ProviderCapacityUnavailableError(ResourceLimitError):
    code = "provider_capacity_unavailable"
    retryable = True


class DeadlineExceededError(ResourceLimitError):
    code = "deadline_exceeded"


class ProcessingCancelledError(DocumentSDKError):
    code = "cancelled"


class EncryptedDocumentError(InputValidationError):
    code = "encrypted_document"


class ParserError(DocumentSDKError):
    code = "parser_error"


class EngineUnavailableError(ParserError):
    code = "engine_unavailable"


class EvidenceIntegrityError(DocumentSDKError):
    code = "evidence_integrity"


class SecurityPolicyError(DocumentSDKError):
    code = "policy_denied"


class AdapterError(DocumentSDKError):
    code = "adapter_error"
    retryable = True


class ConflictError(DocumentSDKError):
    code = "revision_conflict"


class ValidationFailure(DocumentSDKError):
    code = "validation_failed"


class CapabilityUnavailableError(DocumentSDKError):
    code = "capability_unavailable"
