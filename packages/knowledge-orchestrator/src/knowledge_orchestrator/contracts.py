"""Versioned, non-executing workflow and run contracts."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator


def uid() -> str:
    return str(uuid4())


def now() -> str:
    return datetime.now(UTC).isoformat()


def digest(value: Any) -> str:
    if isinstance(value, bytes):
        return hashlib.sha256(value).hexdigest()
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


class Contract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    schema_version: str = "1.0"


class Condition(Contract):
    source: str
    path: tuple[str, ...] = ()
    equals: Any = True


class StepSpec(Contract):
    id: str = Field(min_length=1, pattern=r"^[A-Za-z0-9_-]+$")
    plugin: str = Field(min_length=1)
    inputs: dict[str, str] = Field(default_factory=dict)
    outputs: dict[str, str] = Field(default_factory=dict)
    config: dict[str, Any] = Field(default_factory=dict)
    after: tuple[str, ...] = ()
    when: Condition | None = None
    optional_inputs: tuple[str, ...] = ()

    def dependencies(self) -> set[str]:
        refs = list(self.inputs.values()) + ([self.when.source] if self.when else [])
        return set(self.after) | {ref.split(".", 1)[0] for ref in refs if not ref.startswith("$")}


class WorkflowDefinition(Contract):
    id: str = Field(min_length=1)
    revision: str = "1"
    steps: tuple[StepSpec, ...] = ()

    @model_validator(mode="after")
    def validate_graph(self):
        nodes = {s.id: s for s in self.steps}
        if len(nodes) != len(self.steps):
            raise ValueError("Step identities must be unique")
        for step in self.steps:
            for dep in step.dependencies():
                if dep not in nodes:
                    raise ValueError(f"Unknown step dependency: {dep}")
            for ref in (*step.inputs.values(), *((step.when.source,) if step.when else ())):
                if ref.startswith("$"):
                    if ref != "$source":
                        raise ValueError("Only $source is a supported external port")
                else:
                    owner, sep, port = ref.partition(".")
                    if not sep or port not in nodes[owner].outputs:
                        raise ValueError(f"Unknown output port: {ref}")
        self.order()
        return self

    def order(self) -> tuple[str, ...]:
        done: list[str] = []
        pending = list(self.steps)
        while pending:
            ready = [s for s in pending if s.dependencies() <= set(done)]
            if not ready:
                raise ValueError("Workflow contains a cycle")
            for step in ready:
                done.append(step.id)
                pending.remove(step)
        return tuple(done)


class Recipe(Contract):
    id: str = Field(min_length=1)
    revision: str = "1"
    parameters: dict[str, dict[str, Any]] = Field(default_factory=dict)


class ProductSpec(Contract):
    id: str = Field(min_length=1)
    revision: str = "1"
    goals: tuple[Literal["retrieval", "extraction"], ...] = ("retrieval", "extraction")
    recipes: tuple[Recipe, ...] = (Recipe(id="baseline"),)
    required_gates: tuple[str, ...] = ()
    allow_partial_outputs: bool = False
    dataset_ref: str | None = None
    ontology_ref: str | None = None
    annotations: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def unique_recipes(self):
        if (
            not self.goals
            or not self.recipes
            or len({r.id for r in self.recipes}) != len(self.recipes)
        ):
            raise ValueError("Goals and uniquely identified recipes are required")
        return self


class RunBudget(Contract):
    max_recipes: int = Field(default=3, ge=1, le=100)
    concurrency: int = Field(default=2, ge=1, le=128)
    max_remediation_waves: int = Field(default=1, ge=0, le=1)
    deadline_seconds: float = Field(default=900, gt=0)
    max_provider_attempts: int = Field(default=256, ge=0)
    max_spend: float | None = Field(default=None, gt=0)
    batch_max_documents: int = Field(default=1000, ge=1)
    batch_max_bytes: int = Field(default=256 * 1024 * 1024, ge=1)


class CapturePolicy(Contract):
    mode: Literal["full", "metadata"] = "full"
    exclude: tuple[str, ...] = ()
    required: tuple[str, ...] = ()
    redact_fields: tuple[str, ...] = ()
    retention_seconds: int | None = Field(default=None, gt=0)
    max_artifact_bytes: int = Field(default=64 * 1024 * 1024, gt=0)


class RunContext(Contract):
    actor_id: str | None = None
    workspace_id: str | None = None
    corpus_id: str | None = None
    ingestion_id: str | None = None
    source_refs: tuple[str, ...] = ()
    interaction_ref: str | None = None
    annotations: dict[str, Any] = Field(default_factory=dict)


class OrchestratorConfig(Contract):
    workflow: WorkflowDefinition
    product: ProductSpec
    budget: RunBudget = Field(default_factory=RunBudget)
    capture: CapturePolicy = Field(default_factory=CapturePolicy)

    @classmethod
    def from_config(cls, value):
        if isinstance(value, cls):
            return cls.model_validate_json(value.model_dump_json())
        if not isinstance(value, dict):
            path = Path(value)
            if path.suffix.lower() in {".yaml", ".yml"}:
                import yaml

                value = yaml.safe_load(path.read_text())
            else:
                value = json.loads(path.read_text())

        def check(item):
            if isinstance(item, dict):
                for key, child in item.items():
                    if key.lower() in {
                        "api_key",
                        "password",
                        "authorization",
                        "secret",
                        "access_token",
                    }:
                        raise ValueError(
                            "Inject execution secrets; do not persist them in configuration"
                        )
                    check(child)
            elif isinstance(item, (list, tuple)):
                for child in item:
                    check(child)

        check(value)
        return cls.model_validate(value)


class ArtifactRef(Contract):
    id: str
    sha256: str
    size_bytes: int = Field(ge=0)
    kind: str
    media_type: str = "application/json"
    expires_at: float | None = None
    redacted: bool = False
    original_sha256: str | None = None


class GateResult(Contract):
    id: str
    category: Literal["structural", "retrieval", "extraction"] = "structural"
    passed: bool | None = None
    basis: Literal["heuristic", "model", "benchmark"] = "heuristic"
    value: float | None = None
    evaluator_revision: str = "1"
    evidence_refs: tuple[str, ...] = ()


class Evaluation(Contract):
    eligible: bool = True
    gates: tuple[GateResult, ...] = ()
    diagnostics: tuple[str, ...] = ()
    dataset_ref: str | None = None

    def satisfies(self, product: ProductSpec) -> bool:
        gates = {g.id: g for g in self.gates}
        if any(key not in gates or gates[key].passed is not True for key in product.required_gates):
            return False
        return self.eligible and all(
            any(g.category == goal and g.passed is True for g in self.gates)
            for goal in product.goals
        )

    def qualified(self, product: ProductSpec) -> bool:
        return bool(
            self.dataset_ref
            and product.dataset_ref == self.dataset_ref
            and self.satisfies(product)
            and all(
                any(
                    g.category == goal and g.basis == "benchmark" and g.passed is True
                    for g in self.gates
                )
                for goal in product.goals
            )
            and all(g.basis == "benchmark" for g in self.gates if g.id in product.required_gates)
        )


class Decision(Contract):
    action: Literal["stop", "next_recipe", "review"]
    recipe_id: str | None = None
    rationale: str = "configured_policy"


class ExecutionPlan(Contract):
    id: str
    config: OrchestratorConfig
    config_digest: str
    plugin_pins: dict[str, str]
    source_sha256: str


class Candidate(Contract):
    id: str = Field(default_factory=uid)
    recipe_id: str
    outputs: dict[str, ArtifactRef] = Field(default_factory=dict)
    output_ports: tuple[str, ...] = ()
    evaluation: Evaluation = Field(default_factory=Evaluation)
    provider_attempts: int = 0
    elapsed_seconds: float = 0
    error_code: str | None = None


class RunReport(Contract):
    run_id: str
    tenant_id: str
    plan_id: str
    execution_status: Literal["complete", "partial", "failed", "cancelled", "suspended"]
    quality_status: Literal["qualified", "assessed", "provisional", "failed"]
    capture_status: Literal["complete", "partial", "unknown"]
    durability: Literal["memory", "durable"]
    selected: Candidate | None = None
    candidates: tuple[Candidate, ...] = ()
    stopping_reason: str
    provider_attempts: int = 0
    usage: dict[str, float] = Field(default_factory=dict)
    cost: float | None = None
    ready_for_review: bool = False
    provenance: dict[str, Any] = Field(default_factory=dict)
    captures: tuple[dict[str, Any], ...] = ()
    receipt_refs: tuple[str, ...] = ()
    uncertain_effects: tuple[str, ...] = ()
