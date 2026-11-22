"""Reproducible status views retain canonical claim identities and raw lineage."""

from ..identity import digest, identifier
from ..metadata import KGRun, MetadataBundle
from ..writing import validate_grounding
from .contracts import report_status


def select_view(result, status):
    validate_report(result)
    assertions = [a for a in result.assertions if a.qualifiers.semantic_status == status]
    ids = {a.id for a in assertions}
    entity_ids = {v for a in assertions for v in (a.subject_id, a.object_id) if v}
    entity_ids.update(
        c.entity_id for a in assertions for c in a.qualifiers.context or () if c.entity_id
    )
    entities = [e for e in result.entities if e.id in entity_ids]
    mentions = [m for m in result.mentions if m.entity_id in entity_ids]
    evidence = [e for e in result.evidence if e.assertion_id in ids]
    fingerprint = digest(
        {"parent_result": result.id, "view": status, "revision": "structured-view-v1"}
    )
    rid = identifier("extraction", fingerprint, entities, assertions, evidence)
    ctx = result.provenance.context.model_copy(
        update={
            "run_id": identifier("structured-view-run", result.id, status),
            "operation_id": identifier("structured-view-operation", result.id, status),
            "parent_run_id": result.provenance.context.run_id,
        }
    )
    provenance = result.provenance.model_copy(
        update={
            "context": ctx,
            "manifest_id": identifier(
                "structured-view-provenance", result.provenance.manifest_id, fingerprint
            ),
            "parent_manifest_id": result.provenance.manifest_id,
            "output_ids": (rid,),
        }
    )
    records = tuple(
        r
        for r in result.metadata.records
        if r.record_type not in {"graph_node", "graph_edge", "kg_run"}
    )
    records += (
        KGRun(
            id=identifier("structured-view-metadata", rid),
            strategy="structured_view",
            state="complete",
            input_ids=(result.id,),
            output_ids=(rid,),
            run_id=ctx.run_id,
            operation_id=ctx.operation_id,
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            corpus_id=ctx.corpus_id,
            created_at=ctx.created_at,
        ),
    )
    report = result.semantic_report.model_copy(
        update={
            "status": "passed" if status == "supported" and assertions else "needs_review",
            "decisions": tuple(d for d in result.semantic_report.decisions if d.claim_id in ids),
            "table_cells": tuple(
                c for c in result.semantic_report.table_cells if c.claim_id in ids
            ),
            "rejected": (),
        }
    )
    selected = result.model_copy(
        update={
            "id": rid,
            "fingerprint": fingerprint,
            "entities": tuple(entities),
            "mentions": tuple(mentions),
            "assertions": tuple(assertions),
            "evidence": tuple(evidence),
            "assessments": tuple(a for a in result.assessments if a.assertion_id in ids),
            "metadata": MetadataBundle(records=records, edges=result.metadata.edges),
            "provenance": provenance,
            "semantic_report": report,
            "resolved_config": {
                **result.resolved_config,
                "structured_view": status,
                "parent_result_id": result.id,
            },
        }
    )
    validate_grounding(selected)
    return selected


def validate_report(result):
    validate_grounding(result)


def check_report(result):
    report = result.semantic_report
    if report is None:
        raise ValueError("Structured semantic report is missing")
    expected = report_status(
        result.assertions, report.table_cells, report.rejected, result.coverage, result.state
    )
    if report.status != expected:
        raise ValueError(
            "Structured semantic report status differs from claims, cells and processing state"
        )
    decisions = {d.claim_id: d for d in report.decisions}
    if len(decisions) != len(report.decisions) or set(decisions) != {
        a.id for a in result.assertions
    }:
        raise ValueError("Structured semantic decisions differ from claims")
    assessments = {a.assertion_id: a.verdict for a in result.assessments}
    for a in result.assertions:
        status = a.qualifiers.semantic_status if a.qualifiers else None
        if decisions[a.id].status != status or (
            status == "needs_review" and a.state != "needs_review"
        ):
            raise ValueError("Structured semantic state differs from assessment")
        if status == "supported" and assessments.get(a.id) != "supported":
            raise ValueError("Structured supported claim has no supported assessment")
        if ":reports-" in a.predicate_uri:
            raise ValueError("Source reports cannot count as structured claims")
    entities = {e.id: e for e in result.entities}
    native = {c.claim_id for c in report.table_cells if c.claim_id}
    for assertion in result.assertions:
        decision = decisions[assertion.id]
        if decision.method == "native_table":
            if assertion.id not in native or decision.candidate_history or decision.repair_rounds:
                raise ValueError(
                    "Native table decision has invalid candidate history or cell binding"
                )
        else:
            _check_history(decision.candidate_history, decision.repair_rounds, assertion, entities)
    for rejected in report.rejected:
        _check_history(rejected.candidate_history, None)
        if (
            rejected.original != rejected.candidate_history[0]["candidate"]
            or rejected.candidate_id != rejected.original["id"]
        ):
            raise ValueError("Rejected candidate history differs from original identity")
    seen = set()
    for cell in report.table_cells:
        key = (cell.table_id, cell.row, cell.column)
        if key in seen or (
            cell.claim_id
            and (cell.claim_id not in decisions or decisions[cell.claim_id].status != cell.status)
        ):
            raise ValueError("Structured cell accounting is duplicated or unbound")
        seen.add(key)


def _check_history(history, repair_rounds, assertion=None, entities=None):
    from pydantic import TypeAdapter

    from .wire import Candidate, LiteralCandidate

    if not history:
        raise ValueError("Structured candidate history is missing")
    predecessor = None
    previous_round = 0
    identity = None
    terminal = None
    for entry in history:
        value = entry.get("candidate")
        round_index = entry.get("round")
        if (
            type(round_index) is not int
            or not previous_round <= round_index <= min(previous_round + 1, 2)
            or (predecessor is None and round_index != 0)
        ):
            raise ValueError("Structured candidate history has invalid repair rounds")
        if (
            entry.get("id") != digest([value, round_index])
            or entry.get("predecessor_id") != predecessor
        ):
            raise ValueError("Structured candidate history hash or predecessor is invalid")
        try:
            terminal = TypeAdapter(Candidate).validate_python(value)
        except ValueError as error:
            raise ValueError(
                "Structured candidate history has an invalid complete candidate"
            ) from error
        if identity is not None and terminal.id != identity:
            raise ValueError("Structured candidate history changes operational identity")
        identity = terminal.id
        predecessor = entry["id"]
        previous_round = round_index
    if repair_rounds is not None and previous_round != repair_rounds:
        raise ValueError("Structured candidate history differs from repair-round count")
    if terminal is None:
        raise ValueError("Structured candidate history is empty")
    if assertion is None:
        return

    def normal(value):
        return " ".join(value.split())

    if (
        normal(terminal.subject.label) != normal(entities[assertion.subject_id].label)
        or terminal.subject.kind != entities[assertion.subject_id].kind.rsplit(":", 1)[-1]
        or terminal.predicate != assertion.predicate_uri.rsplit(":", 1)[-1]
    ):
        raise ValueError("Terminal candidate history differs from accepted subject/predicate")
    if terminal.object is not None:
        if (
            not assertion.object_id
            or normal(terminal.object.label) != normal(entities[assertion.object_id].label)
            or terminal.object.kind != entities[assertion.object_id].kind.rsplit(":", 1)[-1]
        ):
            raise ValueError("Terminal candidate history differs from accepted object")
    elif isinstance(terminal, LiteralCandidate):
        if assertion.object_id or (
            terminal.literal.value is not None
            and normal(terminal.literal.value) != normal(assertion.literal)
        ):
            raise ValueError("Terminal candidate history differs from accepted literal")
    else:
        raise ValueError("Terminal candidate history has no accepted value")
    q = assertion.qualifiers
    if (
        terminal.modality != q.modality
        or terminal.polarity != q.polarity
        or len(terminal.conditions) != len(q.conditions)
        or len(terminal.context) != len(q.context)
    ):
        raise ValueError("Terminal candidate history differs from accepted qualifiers")
    if any(
        c.value is not None and normal(c.value) != normal(value)
        for c, value in zip(terminal.conditions, q.conditions, strict=True)
    ) or any(
        c.role != value.role or normal(c.value) != normal(value.value)
        for c, value in zip(terminal.context, q.context, strict=True)
    ):
        raise ValueError("Terminal candidate history differs from accepted qualifier fields")
