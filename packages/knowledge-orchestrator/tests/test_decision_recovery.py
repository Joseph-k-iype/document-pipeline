"""Accepted controller results survive worker replacement without repeated model work."""

import json

import knowledge_orchestrator as ko
import pytest
from knowledge_orchestrator.capture import MemoryArtifactStore
from knowledge_orchestrator.stores import MemoryRunStore


class WorkerDied(BaseException):
    """Simulate process loss outside ordinary callback error handling."""


class CrashAfterAcceptance(MemoryRunStore):
    def __init__(self):
        super().__init__()
        self.after_phase = None

    def update(self, *args, **kwargs):
        state = super().update(*args, **kwargs)
        if state.get("phase") == self.after_phase:
            self.after_phase = None
            raise WorkerDied()
        return state


def setup_controller(*, planner=None, evaluator=None):
    counts = {"evaluation": [], "planner": []}

    async def process(inputs, context, config):
        return {"text": inputs["source"].decode() + config.get("suffix", "")}

    async def assess(outputs, context):
        counts["evaluation"].append(outputs["p.text"])
        return ko.Evaluation(
            gates=(
                ko.GateResult(
                    id="retrieval",
                    category="retrieval",
                    passed=outputs["p.text"].endswith("!"),
                ),
            )
        )

    async def plan(candidates, remaining, context):
        counts["planner"].append(tuple(candidate.recipe_id for candidate in candidates))
        return ko.Decision(
            action="next_recipe", recipe_id=remaining[0].id, rationale="private planner rationale"
        )

    registry = ko.PluginRegistry().register(
        ko.StepPlugin(
            id="process",
            revision="1",
            execute=process,
            inputs={"source": "bytes"},
            outputs={"text": "text"},
        )
    )
    config = ko.OrchestratorConfig(
        workflow=ko.WorkflowDefinition(
            id="workflow",
            steps=(
                ko.StepSpec(
                    id="p",
                    plugin="process",
                    inputs={"source": "$source"},
                    outputs={"text": "text"},
                ),
            ),
        ),
        product=ko.ProductSpec(
            id="product",
            goals=("retrieval",),
            recipes=(
                ko.Recipe(id="base"),
                ko.Recipe(id="alternate", parameters={"p": {"suffix": "!"}}),
            ),
        ),
        budget=ko.RunBudget(max_recipes=2),
    )
    store, artifacts = CrashAfterAcceptance(), MemoryArtifactStore()

    def worker():
        return ko.Orchestrator(
            config,
            registry=registry,
            evaluator=evaluator or assess,
            evaluator_revision="assessment-v1",
            planner=planner or plan,
            planner_revision="planning-v1",
            run_store=store,
            artifact_store=artifacts,
        )

    return worker, store, counts


@pytest.mark.asyncio
@pytest.mark.parametrize("accepted_phase", ["decision", "apply_decision"])
async def test_accepted_controller_result_survives_crash_and_preserves_alternate(accepted_phase):
    # Repeating accepted evaluation or planning would consume another recipe/call.
    worker, store, counts = setup_controller()
    original = worker()
    run = original.start(b"hello")
    await original.aadvance(run)  # step
    store.after_phase = accepted_phase
    with pytest.raises(WorkerDied):
        for _ in range(3):
            await original.aadvance(run)
    assert store.get(run, "local")["phase"] == accepted_phase
    replacement = worker()
    report = await replacement.aresume(run)
    assert [candidate.recipe_id for candidate in report.candidates] == ["base", "alternate"]
    assert report.selected.recipe_id == "alternate"
    assert counts["evaluation"] == ["hello", "hello!"]
    assert counts["planner"] == [("base",)]
    assert "private planner rationale" not in json.dumps(report.provenance)


@pytest.mark.asyncio
@pytest.mark.parametrize("recipe", ["base", "outside-catalog"])
async def test_planner_cannot_repeat_or_invent_recipe(recipe):
    async def malicious(candidates, remaining, context):
        return ko.Decision(
            action="next_recipe", recipe_id=recipe, rationale="private invalid reason"
        )

    worker, _, counts = setup_controller(planner=malicious)
    report = await worker().arun(b"hello")
    assert report.stopping_reason == "invalid_planner_decision"
    assert [candidate.recipe_id for candidate in report.candidates] == ["base"]
    assert counts["evaluation"] == ["hello"]
    assert "private invalid reason" not in json.dumps(report.provenance)


@pytest.mark.asyncio
async def test_candidate_lineage_reaches_output_evaluation_and_decision_inputs():
    worker, _, _ = setup_controller()
    orchestrator = worker()
    report = await orchestrator.arun(b"hello")
    lineage = orchestrator.lineage(report.run_id, report.selected.id)
    records = lineage["records"]
    assert report.selected.outputs["p.text"].id in {record["id"] for record in records}
    assert any(record["record_type"] == "evaluation_attempt" for record in records)
    assert any(record.get("kind") == "evaluation" for record in records)
    decisions = [
        record for record in report.provenance["records"] if record["record_type"] == "decision"
    ]
    assert len(decisions) == 2
    for decision in decisions:
        inputs = orchestrator.lineage(report.run_id, decision["id"])["records"]
        assert any(record["record_type"] == "candidate" for record in inputs)
        assert any(record.get("kind") == "configuration" for record in inputs)
    assert any(record["record_type"] == "stop_decision" for record in report.provenance["records"])


@pytest.mark.asyncio
async def test_unaccepted_evaluator_request_is_repeated_and_both_attempts_remain_charged():
    from monitoring_audit.attempts import capture_payload, provider_attempt

    invocations = []

    async def evaluate(outputs, context):
        async with provider_attempt(
            {"model": "explicit-local", "provider": "test", "remote": False}
        ):
            invocations.append(outputs["p.text"])
            await capture_payload("request", {"text": outputs["p.text"]})
            await capture_payload("response.normalized", {"passed": True})
        if len(invocations) == 1:
            raise WorkerDied()
        return ko.Evaluation(
            gates=(ko.GateResult(id="retrieval", category="retrieval", passed=True),)
        )

    worker, _, _ = setup_controller(evaluator=evaluate)
    original = worker()
    run = original.start(b"hello")
    await original.aadvance(run)
    with pytest.raises(WorkerDied):
        await original.aadvance(run)
    report = await worker().aresume(run)
    assert invocations == ["hello", "hello"]
    assert report.provider_attempts == 2
    assert len(report.candidates) == 1
    assert sum(item["kind"] == "request" for item in report.captures) == 2


@pytest.mark.asyncio
async def test_unaccepted_planner_request_repeats_without_repeating_accepted_assessment():
    from monitoring_audit.attempts import capture_payload, provider_attempt

    planning = []

    async def planner(candidates, remaining, context):
        async with provider_attempt(
            {"model": "explicit-local", "provider": "test", "remote": False}
        ):
            planning.append(candidates[0].recipe_id)
            await capture_payload("request", {"available": [recipe.id for recipe in remaining]})
            await capture_payload("response.normalized", {"recipe": "alternate"})
        if len(planning) == 1:
            raise WorkerDied()
        return ko.Decision(action="next_recipe", recipe_id="alternate")

    worker, _, counts = setup_controller(planner=planner)
    original = worker()
    run = original.start(b"hello")
    await original.aadvance(run)
    await original.aadvance(run)
    with pytest.raises(WorkerDied):
        await original.aadvance(run)
    report = await worker().aresume(run)
    assert planning == ["base", "base"]
    assert counts["evaluation"] == ["hello", "hello!"]
    assert report.provider_attempts == 2
    assert [candidate.recipe_id for candidate in report.candidates] == ["base", "alternate"]


@pytest.mark.asyncio
async def test_metadata_capture_preserves_live_outputs_of_earlier_eligible_candidate():
    async def evaluate(outputs, context):
        return ko.Evaluation(eligible=outputs["p.text"] == "hello")

    worker, _, _ = setup_controller()
    original = worker()
    orchestrator = ko.Orchestrator(
        original.config.model_copy(update={"capture": ko.CapturePolicy(mode="metadata")}),
        registry=original.registry,
        evaluator=evaluate,
        evaluator_revision="regression-v1",
    )
    report = await orchestrator.arun(b"hello")
    assert report.selected.recipe_id == "base"
    assert report.selected.outputs == {}
    assert report.selected.output_ports == ("p.text",)
    assert orchestrator.result_outputs(report) == {"p.text": "hello"}
    assert orchestrator.result_outputs(
        report.candidates[1],
        run_id=report.run_id,
    ) == {"p.text": "hello!"}
    assert report.capture_status == "partial"
