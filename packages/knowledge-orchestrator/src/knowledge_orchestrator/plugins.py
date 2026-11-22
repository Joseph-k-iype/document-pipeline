"""Explicit trusted extension registration; configuration never imports code."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from .contracts import WorkflowDefinition, digest


@dataclass(frozen=True)
class StepPlugin:
    id: str
    revision: str
    execute: Callable[..., Any]
    inputs: dict[str, str] = field(default_factory=dict)
    outputs: dict[str, str] = field(default_factory=dict)
    resource: str = "native"
    captures: tuple[str, ...] = ("step_input", "step_output")
    effect: Literal["read", "idempotent", "external"] = "read"
    reconcile: Callable[..., Any] | None = None
    configuration_digest: str = ""
    dependencies_complete: bool = False

    @property
    def fingerprint(self):
        if not self.revision:
            raise ValueError("Plugin revision is required for recovery")
        return digest(
            {
                "id": self.id,
                "revision": self.revision,
                "inputs": self.inputs,
                "outputs": self.outputs,
                "resource": self.resource,
                "effect": self.effect,
                "configuration": self.configuration_digest,
                "dependencies_complete": self.dependencies_complete,
            }
        )


class PluginRegistry:
    def __init__(self):
        self._plugins: dict[str, StepPlugin] = {}
        self._schemas = {
            "any": lambda value: True,
            "bytes": lambda value: isinstance(value, bytes),
            "text": lambda value: isinstance(value, str),
            "string": lambda value: isinstance(value, str),
            "bool": lambda value: type(value) is bool,
            "integer": lambda value: type(value) is int,
            "number": lambda value: type(value) in (int, float),
            "parsed": lambda value: isinstance(value, dict) or hasattr(value, "document"),
            "chunked": lambda value: isinstance(value, dict) or hasattr(value, "chunk_set"),
            "embedded": lambda value: isinstance(value, dict) or hasattr(value, "items"),
            "extraction": lambda value: isinstance(value, dict) or hasattr(value, "assertions"),
            "evaluation": lambda value: isinstance(value, dict) or hasattr(value, "gates"),
        }

    def register_schema(self, name, validator):
        if name in self._schemas:
            raise ValueError("Artifact schema already registered")
        self._schemas[name] = validator
        return self

    def validate_value(self, schema, value):
        if schema not in self._schemas or self._schemas[schema](value) is not True:
            raise ValueError(f"Artifact violates registered schema: {schema}")

    def register(self, plugin: StepPlugin):
        if plugin.id in self._plugins:
            raise ValueError("Plugin already registered")
        _ = plugin.fingerprint
        self._plugins[plugin.id] = plugin
        return self

    def get(self, id: str) -> StepPlugin:
        if id not in self._plugins:
            raise ValueError(f"Plugin is not registered: {id}")
        return self._plugins[id]

    def inspect_capabilities(self):
        return [
            {
                "id": p.id,
                "revision": p.revision,
                "resource": p.resource,
                "inputs": dict(p.inputs),
                "outputs": dict(p.outputs),
                "captures": p.captures,
                "effect": p.effect,
            }
            for p in self._plugins.values()
        ]

    def validate(self, workflow: WorkflowDefinition, *, required_capture=()):
        nodes = {s.id: s for s in workflow.steps}
        for step in workflow.steps:
            plugin = self.get(step.plugin)
            if plugin.outputs != step.outputs:
                raise ValueError(f"Output port contracts differ for {step.id}")
            if set(plugin.inputs) != set(step.inputs):
                raise ValueError(f"Input port contracts differ for {step.id}")
            for port, ref in step.inputs.items():
                actual = (
                    "bytes"
                    if ref == "$source"
                    else nodes[ref.split(".")[0]].outputs[ref.split(".", 1)[1]]
                )
                if plugin.inputs[port] not in {"any", actual}:
                    raise ValueError(f"Incompatible input port {step.id}.{port}")
            if not set(step.optional_inputs) <= set(step.inputs):
                raise ValueError("Optional input is not an input port")
            if any(
                t not in self._schemas for t in (*plugin.inputs.values(), *plugin.outputs.values())
            ):
                raise ValueError("Plugin port uses an unregistered artifact schema")
            import fnmatch

            relevant = [
                kind
                for kind in required_capture
                if kind.startswith(("step_input", "step_output"))
                or (plugin.resource == "model" and kind.startswith(("request", "response")))
            ]
            if any(
                not any(fnmatch.fnmatchcase(capability, required) for capability in plugin.captures)
                for required in relevant
            ):
                raise ValueError(f"Plugin {plugin.id} lacks required capture capability")
