"""Configurable, evidence-preserving knowledge orchestration."""

from .adapters import builtin_registry, default_workflow
from .capture import FileArtifactStore, MemoryArtifactStore
from .context import BudgetExhausted, ExecutionPolicy, StepContext
from .contracts import (
    ArtifactRef,
    Candidate,
    CapturePolicy,
    Condition,
    Decision,
    Evaluation,
    ExecutionPlan,
    GateResult,
    OrchestratorConfig,
    ProductSpec,
    Recipe,
    RunBudget,
    RunContext,
    RunReport,
    StepSpec,
    WorkflowDefinition,
)
from .core import Orchestrator
from .dependencies import DependencyIndex, DependencyRecord
from .plugins import PluginRegistry, StepPlugin
from .sinks import GraphStagingSink, MemoryStagingSink
from .stores import MemoryRunStore, PostgresRunStore
from .updates import UpdateAction, UpdatePlan, UpdateReport

__all__ = [
    "ArtifactRef",
    "Candidate",
    "CapturePolicy",
    "Condition",
    "Decision",
    "Evaluation",
    "ExecutionPlan",
    "GateResult",
    "OrchestratorConfig",
    "ProductSpec",
    "Recipe",
    "RunBudget",
    "RunReport",
    "StepSpec",
    "WorkflowDefinition",
    "RunContext",
    "PluginRegistry",
    "StepPlugin",
    "BudgetExhausted",
    "ExecutionPolicy",
    "StepContext",
    "Orchestrator",
    "FileArtifactStore",
    "MemoryArtifactStore",
    "MemoryRunStore",
    "PostgresRunStore",
    "builtin_registry",
    "default_workflow",
    "MemoryStagingSink",
    "GraphStagingSink",
    "UpdateAction",
    "UpdatePlan",
    "UpdateReport",
    "DependencyIndex",
    "DependencyRecord",
]
