import knowledge_orchestrator as ko
import pytest


def fixture(*, planner=None, evaluator=None, config=None, stores=None, capture=None):
    calls = []

    async def process(inputs, context, config):
        calls.append(config.get("suffix", ""))
        return {"result": inputs["source"].decode() + config.get("suffix", "")}

    registry = ko.PluginRegistry().register(
        ko.StepPlugin(
            id="process",
            revision="1",
            execute=process,
            inputs={"source": "bytes"},
            outputs={"result": "text"},
        )
    )
    config = config or ko.OrchestratorConfig(
        workflow=ko.WorkflowDefinition(
            id="f",
            steps=(
                ko.StepSpec(
                    id="p",
                    plugin="process",
                    inputs={"source": "$source"},
                    outputs={"result": "text"},
                ),
            ),
        ),
        product=ko.ProductSpec(
            id="p",
            goals=("retrieval",),
            recipes=(
                ko.Recipe(id="base"),
                ko.Recipe(id="better", parameters={"p": {"suffix": "!"}}),
            ),
            dataset_ref="gold",
        ),
        capture=capture or ko.CapturePolicy(),
    )

    async def evaluate(outputs, context):
        return ko.Evaluation(
            gates=(
                ko.GateResult(
                    id="retrieval",
                    category="retrieval",
                    passed=outputs["p.result"].endswith("!"),
                    basis="benchmark",
                ),
            ),
            dataset_ref="gold",
        )

    return ko.Orchestrator(
        config,
        registry=registry,
        evaluator=evaluator or evaluate,
        evaluator_revision="1",
        planner=planner,
        run_store=stores,
    ), calls


def test_adaptation_captures_candidates_and_original_sources():
    orchestrator, calls = fixture()
    result = orchestrator.run(b"hello")
    assert calls == ["", "!"]
    assert result.selected.recipe_id == "better"
    assert result.quality_status == "qualified"
    assert result.execution_status == "complete" and result.ready_for_review
    assert result.capture_status == "complete" and result.durability == "memory"
    assert orchestrator.load_artifact(result.selected.outputs["p.result"]) == "hello!"
    assert any(r["record_type"] == "decision" for r in result.provenance["records"])
    assert orchestrator.resume(result.run_id) == result


def test_regression_retains_previous_eligible_candidate_and_planner_cannot_invent_recipe():
    async def evaluate(outputs, context):
        return ko.Evaluation(eligible=outputs["p.result"] == "hello", diagnostics=("needs_review",))

    orchestrator, _ = fixture(evaluator=evaluate)
    report = orchestrator.run(b"hello")
    assert report.selected.recipe_id == "base"
    assert report.quality_status == "provisional"

    async def malicious(candidates, available, context):
        return ko.Decision(action="next_recipe", recipe_id="unregistered")

    orchestrator, calls = fixture(planner=malicious)
    report = orchestrator.run(b"hello")
    assert calls == [""]
    assert report.stopping_reason == "invalid_planner_decision"


def test_resume_reuses_only_unchanged_stage_dependencies():
    calls = []

    async def prepare(inputs, context, config):
        calls.append("prepare")
        return {"out": inputs["source"].decode()}

    async def change(inputs, context, config):
        calls.append("change")
        return {"out": inputs["in"] + config.get("suffix", "")}

    registry = (
        ko.PluginRegistry()
        .register(
            ko.StepPlugin(
                id="prepare",
                revision="1",
                execute=prepare,
                inputs={"source": "bytes"},
                outputs={"out": "text"},
            )
        )
        .register(
            ko.StepPlugin(
                id="change",
                revision="1",
                execute=change,
                inputs={"in": "text"},
                outputs={"out": "text"},
            )
        )
    )
    config = ko.OrchestratorConfig(
        workflow=ko.WorkflowDefinition(
            id="f",
            steps=(
                ko.StepSpec(
                    id="a", plugin="prepare", inputs={"source": "$source"}, outputs={"out": "text"}
                ),
                ko.StepSpec(
                    id="b", plugin="change", inputs={"in": "a.out"}, outputs={"out": "text"}
                ),
            ),
        ),
        product=ko.ProductSpec(
            id="p",
            goals=("retrieval",),
            recipes=(
                ko.Recipe(id="first"),
                ko.Recipe(id="second", parameters={"b": {"suffix": "!"}}),
            ),
        ),
    )
    orchestrator = ko.Orchestrator(config, registry=registry)
    result = orchestrator.run(b"hello")
    assert calls == ["prepare", "change", "change"]
    assert any(e["relation"] == "reused_by" for e in result.provenance["edges"])


@pytest.mark.asyncio
async def test_batch_is_bounded_and_independent_failures_are_reported():
    orchestrator, _ = fixture()
    reports = [r async for r in orchestrator.aiter_batch([b"one", object(), b"three"])]
    assert len(reports) == 3
    assert sum(r.execution_status == "failed" for r in reports) == 1


def test_exports_and_lineage_recheck_host_authority():
    orchestrator, _ = fixture()
    report = orchestrator.run(b"hello")
    assert "payloads" not in orchestrator.export_run(report.run_id)
    orchestrator.authorizer = lambda **kw: kw["action"] != "export_payloads"
    with pytest.raises(PermissionError):
        orchestrator.export_run(report.run_id, include_payloads=True)


def test_conditional_branches_skip_without_inventing_outputs():
    async def no(inputs, context, config):
        return {"out": False}

    async def wrong(inputs, context, config):
        raise AssertionError("Conditional step must not execute")

    registry = (
        ko.PluginRegistry()
        .register(
            ko.StepPlugin(
                id="no",
                revision="1",
                execute=no,
                inputs={"source": "bytes"},
                outputs={"out": "bool"},
            )
        )
        .register(ko.StepPlugin(id="wrong", revision="1", execute=wrong))
    )
    config = ko.OrchestratorConfig(
        workflow=ko.WorkflowDefinition(
            id="f",
            steps=(
                ko.StepSpec(
                    id="a", plugin="no", inputs={"source": "$source"}, outputs={"out": "bool"}
                ),
                ko.StepSpec(id="b", plugin="wrong", when=ko.Condition(source="a.out", equals=True)),
            ),
        ),
        product=ko.ProductSpec(id="p"),
    )
    report = ko.Orchestrator(config, registry=registry).run(b"hello")
    assert report.execution_status == "complete"
    assert any(r.get("status") == "skipped" for r in report.provenance["records"])
