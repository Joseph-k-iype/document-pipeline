import knowledge_orchestrator as ko
import pytest


def test_workflow_validates_cycles_and_ports_before_execution():
    parse = ko.StepSpec(
        id="parse", plugin="parse", inputs={"source": "$source"}, outputs={"document": "document"}
    )
    flow = ko.WorkflowDefinition(id="default", steps=(parse,))
    assert flow.order() == ("parse",)
    with pytest.raises(ValueError, match="cycle"):
        ko.WorkflowDefinition(
            id="cycle",
            steps=(
                ko.StepSpec(id="a", plugin="a", inputs={"x": "b.out"}, outputs={"out": "text"}),
                ko.StepSpec(id="b", plugin="b", inputs={"x": "a.out"}, outputs={"out": "text"}),
            ),
        )
    with pytest.raises(ValueError, match="port"):
        ko.WorkflowDefinition(
            id="bad",
            steps=(parse, ko.StepSpec(id="x", plugin="x", inputs={"value": "parse.missing"})),
        )


def test_config_roundtrip_and_finite_defaults():
    config = ko.OrchestratorConfig.model_validate(
        {"workflow": {"id": "x", "steps": []}, "product": {"id": "p", "goals": ["retrieval"]}}
    )
    assert config.model_validate_json(config.model_dump_json()) == config
    assert config.budget.max_recipes == 3
    assert config.budget.concurrency == 2
    assert config.capture.mode == "full"
    with pytest.raises(ValueError):
        ko.RunBudget(max_recipes=0)
    with pytest.raises(ValueError):
        ko.RunBudget(deadline_seconds=float("inf"))


def test_explicit_plugin_registry_rejects_incompatible_inputs():
    async def execute(inputs, context, config):
        return {"value": "ok"}

    registry = ko.PluginRegistry()
    registry.register(
        ko.StepPlugin(
            id="custom",
            revision="1",
            inputs={"source": "bytes"},
            outputs={"value": "text"},
            execute=execute,
        )
    )
    flow = ko.WorkflowDefinition(
        id="f",
        steps=(
            ko.StepSpec(
                id="step", plugin="custom", inputs={"source": "$source"}, outputs={"value": "text"}
            ),
        ),
    )
    registry.validate(flow)
    with pytest.raises(ValueError, match="registered"):
        registry.validate(
            ko.WorkflowDefinition(id="f", steps=(ko.StepSpec(id="step", plugin="missing"),))
        )
