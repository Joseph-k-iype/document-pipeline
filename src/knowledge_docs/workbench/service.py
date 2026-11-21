"""Workbench composition aliases; all operations live in the reusable SDK."""

from ..runtime.client import DocumentRuntime as WorkbenchService
from ..runtime.client import RuntimeSettings as Settings

__all__ = ["WorkbenchService", "Settings"]
