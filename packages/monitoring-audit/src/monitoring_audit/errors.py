"""Safe, backend-neutral monitoring and audit failures."""


class MonitoringError(Exception):
    """Base exception; messages must never include source or credential data."""


class MetadataError(MonitoringError):
    """Invalid bounded metadata or configuration."""


class AuditPersistenceError(MonitoringError):
    """An audit checkpoint could not be persisted."""


class AuditAuthorizationError(MonitoringError):
    """Trusted authorization did not permit an audit action."""


class CapabilityUnavailableError(MonitoringError):
    """An optional dependency is not installed."""
