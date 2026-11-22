"""Fenced, recoverable acceptance of evaluations and adaptive decisions.

Each advance accepts one phase. Calls interrupted before acceptance may repeat;
accepted results, candidate allowance and the next phase commit together.
"""

from __future__ import annotations

import time

from monitoring_audit.attempts import attempt_scope

from .capture import plain
from .context import AttemptObserver, invoke
from .contracts import Candidate, Decision, Evaluation, digest
from .provenance import ProvenanceGraph


def _key(state):
    return digest([state["active_recipe"], state["outputs"], state["plan"]["config_digest"]])


def _graph(context, state):
    return ProvenanceGraph(context.run_id, context.tenant_id, state["provenance"])


def _available(orchestrator, state):
    tried = set(state["tried"])
    if len(tried) >= orchestrator.config.budget.max_recipes:
        return ()
    return tuple(recipe for recipe in orchestrator.config.product.recipes if recipe.id not in tried)


def _configuration_edge(graph, state, target):
    if state.get("configuration_ref"):
        graph.edge(state["configuration_ref"]["id"], target, "informed")


async def _accept_evaluation(context, state, key):
    orchestrator = context.orchestrator
    accepted = state.get("evaluation_acceptances", {}).get(key)
    if accepted:
        context.mutate(lambda current: current.update(phase="decision", current_decision_key=key))
        return
    values = orchestrator._outputs(state)
    context.record(
        context.attempt_id,
        "evaluation_attempt",
        recipe_id=state["active_recipe"],
        evaluator_revision=orchestrator.evaluator_revision,
    )
    context.edge(context.run_id, context.attempt_id, "contains")
    for ref in state["outputs"].values():
        context.edge(ref["id"], context.attempt_id, "assessed_by")
    if orchestrator.evaluator:
        with attempt_scope(AttemptObserver(context)):
            evaluation = Evaluation.model_validate(
                await invoke(orchestrator.evaluator, values, context)
            )
    else:
        evaluation = next(
            (
                Evaluation.model_validate(value)
                for name, value in values.items()
                if name.endswith(".evaluation")
            ),
            Evaluation(),
        )
    if not orchestrator.config.product.allow_partial_outputs:
        incomplete = []
        for step in orchestrator.config.workflow.steps:
            for port, contract in step.outputs.items():
                name = step.id + "." + port
                if contract == "extraction" and name in values:
                    value = values[name]
                    output_state = (
                        value.get("state")
                        if isinstance(value, dict)
                        else getattr(value, "state", None)
                    )
                    if output_state != "complete":
                        incomplete.append("partial_output:" + name)
        if incomplete:
            evaluation = evaluation.model_copy(
                update={
                    "eligible": False,
                    "diagnostics": tuple(dict.fromkeys((*evaluation.diagnostics, *incomplete))),
                }
            )
    captured = await context.capture("evaluation", evaluation)
    current = context.state()
    candidate = Candidate(
        recipe_id=state["active_recipe"],
        outputs=state["outputs"],
        output_ports=tuple(values),
        evaluation=evaluation,
        provider_attempts=current["provider_attempts"],
        elapsed_seconds=time.time() - state["created_at"],
    )
    context.authorize("accept_evaluation", candidate.recipe_id)

    def accept(current):
        if key in current.setdefault("evaluation_acceptances", {}):
            return
        current["candidates"].append(candidate.model_dump(mode="json"))
        if candidate.recipe_id not in current["tried"]:
            current["tried"].append(candidate.recipe_id)
        graph = _graph(context, current)
        graph.record(
            candidate.id,
            "candidate",
            recipe_id=candidate.recipe_id,
            eligible=evaluation.eligible,
            error_code=candidate.error_code,
        )
        graph.edge(context.run_id, candidate.id, "contains")
        graph.edge(context.attempt_id, candidate.id, "evaluated_as")
        for ref in candidate.outputs.values():
            graph.edge(ref.id, candidate.id, "candidate_output")
        ref = captured.get("artifact")
        if ref:
            graph.edge(ref.id, candidate.id, "assessment_of")
        _configuration_edge(graph, current, candidate.id)
        current["evaluation_acceptances"][key] = {
            "candidate_id": candidate.id,
            "evaluation_ref": plain(ref),
        }
        current.update(phase="decision", current_decision_key=key, provenance=graph.data)

    context.mutate(accept)
    orchestrator._live_candidates[context.tenant_id, context.run_id, candidate.id] = dict(values)


async def _accept_decision(context, state, key):
    orchestrator = context.orchestrator
    if key in state.get("decision_acceptances", {}):
        context.mutate(
            lambda current: current.update(phase="apply_decision", current_decision_key=key)
        )
        return
    candidates = tuple(Candidate.model_validate(item) for item in state["candidates"])
    candidate = next(
        candidate
        for candidate in reversed(candidates)
        if candidate.recipe_id == state["active_recipe"]
    )
    remaining = _available(orchestrator, state)
    satisfied = candidate.error_code is None and candidate.evaluation.satisfies(
        orchestrator.config.product
    )
    if satisfied:
        decision = Decision(action="stop", rationale="quality_targets_met")
    elif remaining:
        decision = Decision(
            action="next_recipe", recipe_id=remaining[0].id, rationale="unmet_quality_targets"
        )
    else:
        decision = Decision(action="review", rationale="configured_recipes_exhausted")
    context.record(
        context.attempt_id,
        "decision_attempt",
        recipe_id=state["active_recipe"],
        planner_revision=orchestrator.planner_revision,
    )
    context.edge(context.run_id, context.attempt_id, "contains")
    await context.capture(
        "decision_input",
        {
            "candidates": candidates,
            "available_recipes": remaining,
            "product": orchestrator.config.product,
        },
    )
    proposed, valid = decision, True
    custom = bool(orchestrator.planner and not satisfied)
    if custom:
        with attempt_scope(AttemptObserver(context)):
            proposed = await invoke(orchestrator.planner, candidates, remaining, context)
        try:
            decision = Decision.model_validate(proposed)
        except (ValueError, TypeError):
            valid = False
    if valid:
        valid = (
            decision.action == "next_recipe" and decision.recipe_id in {r.id for r in remaining}
        ) or (decision.action in {"stop", "review"} and decision.recipe_id is None)
    captured = await context.capture("decision", proposed)
    # Arbitrary proposed rationale belongs in its protected artifact, not metadata.
    reason = (
        "invalid_planner_decision"
        if not valid
        else "planner_stop"
        if custom and decision.action == "stop"
        else "review_required"
        if custom and decision.action == "review"
        else "planner_next_recipe"
        if custom
        else decision.rationale
    )
    accepted = Decision(
        action=decision.action if valid else "stop",
        recipe_id=decision.recipe_id if valid else None,
        rationale=reason,
    )
    decision_id = "decision:" + key

    def accept(current):
        if key in current.setdefault("decision_acceptances", {}):
            return
        graph = _graph(context, current)
        graph.record(
            decision_id,
            "decision",
            action=accepted.action,
            recipe_id=accepted.recipe_id,
            validated=valid,
            selected_from=tuple(recipe.id for recipe in remaining),
            rationale_ref=captured["artifact"].id if captured.get("artifact") else None,
        )
        graph.edge(context.run_id, decision_id, "contains")
        graph.edge(context.attempt_id, decision_id, "informed")
        for assessment in candidates:
            graph.edge(assessment.id, decision_id, "informed")
        _configuration_edge(graph, current, decision_id)
        if captured.get("artifact"):
            graph.edge(captured["artifact"].id, decision_id, "explained")
        for recipe in remaining:
            alternative_id = "alternative:" + digest([key, recipe.id])
            chosen = valid and accepted.action == "next_recipe" and accepted.recipe_id == recipe.id
            graph.record(
                alternative_id,
                "recipe_alternative",
                recipe_id=recipe.id,
                status="selected" if chosen else "rejected",
            )
            graph.edge(decision_id, alternative_id, "selected" if chosen else "rejected")
        if not valid or accepted.action != "next_recipe":
            stop_id = "stop:" + key
            graph.record(stop_id, "stop_decision", reason=reason, action=accepted.action)
            graph.edge(decision_id, stop_id, "stopped_by")
        current["decision_acceptances"][key] = {
            "id": decision_id,
            "decision": accepted.model_dump(mode="json"),
            "valid": valid,
        }
        current.update(phase="apply_decision", current_decision_key=key, provenance=graph.data)

    context.mutate(accept)


def _apply_decision(context, state, key):
    orchestrator = context.orchestrator
    accepted = state["decision_acceptances"][key]
    decision = Decision.model_validate(accepted["decision"])
    # Recheck current catalog/allowance at the point where the new recipe is accepted.
    valid = accepted["valid"] and (
        decision.action != "next_recipe"
        or decision.recipe_id in {r.id for r in _available(orchestrator, state)}
    )
    if not valid:
        orchestrator._finish(context, "invalid_planner_decision")
    elif decision.action == "next_recipe":

        def apply(current):
            current.update(active_recipe=decision.recipe_id, cursor=0, outputs={}, phase="steps")
            current["decision_acceptances"][key]["applied"] = True

        context.mutate(apply)
        orchestrator._live_outputs.pop((context.tenant_id, context.run_id), None)
    elif orchestrator.sinks and any(
        candidate["evaluation"]["eligible"] and not candidate.get("error_code")
        for candidate in state["candidates"]
    ):

        def apply(current):
            current.update(phase="sinks", stopping_reason=decision.rationale)
            current["decision_acceptances"][key]["applied"] = True

        context.mutate(apply)
    else:
        orchestrator._finish(context, decision.rationale)


async def advance_decision(context):
    """Accept evaluation, accept a decision, or apply that accepted decision."""
    state = context.state()
    key = _key(state)
    if state["phase"] == "steps":
        await _accept_evaluation(context, state, key)
    elif state["phase"] == "decision":
        await _accept_decision(context, state, key)
    elif state["phase"] == "apply_decision":
        _apply_decision(context, state, key)
    else:
        raise ValueError("Controller cannot advance this phase")
