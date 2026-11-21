"""Independent metadata-only monitoring and transactional audit SDK."""

from .audit import AuditClient, MemoryAuditSink
from .config import MonitoringAuditConfig, RuleConfig
from .contracts import AuditContext, AuditRecord
from .monitor import Monitor, context_callable, extracted_carrier, inject_carrier
from .postgres import PostgresAuditSink

__version__ = "0.1.0"
__all__ = [
    "AuditClient",
    "AuditContext",
    "AuditRecord",
    "MemoryAuditSink",
    "Monitor",
    "MonitoringAuditConfig",
    "PostgresAuditSink",
    "RuleConfig",
    "context_callable",
    "extracted_carrier",
    "inject_carrier",
]
