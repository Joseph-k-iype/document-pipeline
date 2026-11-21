"""Content-free errors; failures carry the collected execution provenance."""


class SDKError(Exception):
    code = "sdk_error"
    retryable = False

    def __init__(self, message, *, stage="processing", details=None, provenance=None):
        super().__init__(message)
        self.stage = stage
        self.details = details or {}
        self.provenance = provenance

    def as_dict(self):
        return {
            "code": self.code,
            "message": str(self),
            "stage": self.stage,
            "retryable": self.retryable,
        }


class ConfigurationError(SDKError):
    code = "configuration_error"


class ValidationFailure(SDKError):
    code = "validation_failed"


class EvidenceIntegrityError(ValidationFailure):
    code = "evidence_integrity"


class CapabilityUnavailableError(SDKError):
    code = "capability_unavailable"


class GovernanceError(SDKError):
    code = "policy_denied"


class AuditPersistenceError(SDKError):
    code = "audit_persistence_failed"


class ProviderError(SDKError):
    code = "provider_error"


class ResourceLimitError(SDKError):
    code = "resource_limit"


class ConflictError(SDKError):
    code = "conflict"


class CancelledError(SDKError):
    code = "cancelled"
