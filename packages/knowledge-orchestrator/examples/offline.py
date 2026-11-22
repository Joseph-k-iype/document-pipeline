"""Run native SDK composition and adaptive typed branching without network access.

Install the package and its four SDK dependencies, then run this file directly.
Only bounded status metadata is printed; source and captured bodies remain protected.
"""

from knowledge_orchestrator import (
    Condition,
    Evaluation,
    GateResult,
    Orchestrator,
    OrchestratorConfig,
    PluginRegistry,
    ProductSpec,
    Recipe,
    StepPlugin,
    StepSpec,
    WorkflowDefinition,
    default_workflow,
)
from pydantic import BaseModel


class Description(BaseModel):
    text: str
    revision: int


def valid_description(value):
    Description.model_validate(value)
    return True


async def describe(inputs, context, config):
    value = Description(text=inputs["source"].decode("utf-8"), revision=1)
    return {"record": value.model_dump(), "expand": config.get("expand", False)}


async def detail(inputs, context, config):
    return {"text": Description.model_validate(inputs["record"]).text + " [reviewed]"}


async def join(inputs, context, config):
    return {"text": inputs["detail"] or Description.model_validate(inputs["record"]).text}


async def assess(outputs, context):
    # This deterministic demonstration is a heuristic, not benchmark evidence.
    return Evaluation(
        gates=(
            GateResult(
                id="review_marker",
                category="retrieval",
                passed=outputs["join.text"].endswith(" [reviewed]"),
                basis="heuristic",
                evaluator_revision="offline-marker-v1",
            ),
        )
    )


def adaptive_orchestrator():
    registry = PluginRegistry().register_schema("description-v1", valid_description)
    for plugin in (
        StepPlugin(
            id="describe",
            revision="1",
            execute=describe,
            inputs={"source": "bytes"},
            outputs={"record": "description-v1", "expand": "bool"},
        ),
        StepPlugin(
            id="detail",
            revision="1",
            execute=detail,
            inputs={"record": "description-v1"},
            outputs={"text": "text"},
        ),
        StepPlugin(
            id="join",
            revision="1",
            execute=join,
            inputs={"record": "description-v1", "detail": "text"},
            outputs={"text": "text"},
        ),
    ):
        registry.register(plugin)
    workflow = WorkflowDefinition(
        id="offline-adaptive",
        revision="1",
        steps=(
            StepSpec(
                id="describe",
                plugin="describe",
                inputs={"source": "$source"},
                outputs={"record": "description-v1", "expand": "bool"},
            ),
            StepSpec(
                id="detail",
                plugin="detail",
                inputs={"record": "describe.record"},
                outputs={"text": "text"},
                when=Condition(source="describe.expand", equals=True),
            ),
            StepSpec(
                id="join",
                plugin="join",
                inputs={"record": "describe.record", "detail": "detail.text"},
                outputs={"text": "text"},
                optional_inputs=("detail",),
            ),
        ),
    )
    return Orchestrator(
        OrchestratorConfig(
            workflow=workflow,
            product=ProductSpec(
                id="offline-product",
                goals=("retrieval",),
                recipes=(
                    Recipe(id="baseline"),
                    Recipe(id="expanded", parameters={"describe": {"expand": True}}),
                ),
            ),
        ),
        registry=registry,
        evaluator=assess,
        evaluator_revision="offline-marker-v1",
    )


def main():
    source = b"Northwind supplies sensors.\n\nThese sensors measure temperature."
    native = Orchestrator(
        OrchestratorConfig(workflow=default_workflow(), product=ProductSpec(id="native"))
    )
    report = native.run(source)
    outputs = native.result_outputs(report)
    assert outputs["parse.result"].document is not None
    assert outputs["chunk.result"].chunk_set.chunks
    assert report.capture_status == "complete"
    assert report.quality_status == "provisional"
    print("native:", report.execution_status, report.quality_status, report.capture_status)

    adaptive = adaptive_orchestrator()
    report = adaptive.run(source)
    assert report.selected.recipe_id == "expanded"
    assert len(report.candidates) == 2
    assert report.capture_status == "complete"
    assert adaptive.result_outputs(report)["join.text"].endswith(" [reviewed]")
    metadata = adaptive.export_run(report.run_id)
    assert "payloads" not in metadata
    assert adaptive.lineage(report.run_id)["records"]
    print("adaptive:", report.execution_status, report.quality_status, report.capture_status)


if __name__ == "__main__":
    main()
