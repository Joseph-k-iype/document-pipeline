"""Structured window execution through the existing bounded completion seam."""

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from ..errors import ValidationFailure
from ..identity import digest
from ..models import ModelOutput
from ..source_review import consistency_observations, numeric_observations, source_units
from .ambient import qualify_ambient
from .assembly import assemble
from .bounds import bound_candidates
from .conditions import qualify_conditions
from .focus import bibliography_blocks, focus_targets, qualify_scope
from .identity import qualify_named_identity
from .numbered import canonicalize_numbered, numbered_candidates
from .processing import missing_processing_candidates
from .prose import prose_candidates
from .quantified import quantified_candidates
from .quantities import qualify_numeric, qualify_source_modality
from .relations import qualify_source_types
from .source import Catalog, contextual_source
from .table_context import table_context
from .tables import table_candidates
from .validation import SourceUncertainty
from .vocabulary import PREDICATES
from .wire import CandidateBatch, Judgments


@dataclass
class StructuredWindow:
    output: ModelOutput
    admitted: list[dict]
    decisions: list[dict]
    cells: list[dict]
    rejected: list[dict]
    source_issues: list[dict]
    coverage: dict


def _parameter_conflict(proposal, entity_map, observations, document, units):
    if (
        proposal.predicate_uri.rsplit(":", 1)[-1] not in {"has-value", "has-parameter"}
        or proposal.literal is None
    ):
        return None
    context = proposal.qualifiers.context or ()
    label = " ".join(re.findall(r"[a-z0-9]+", entity_map[proposal.subject].label.casefold()))
    if proposal.predicate_uri.endswith(":has-parameter"):
        parameters = [c.value for c in context if c.role == "parameter"]
        if not parameters:
            return None
        label = " ".join(re.findall(r"[a-z0-9]+", parameters[0].casefold()))
    tables = {t.table_id: t for t in document.tables}
    evidence_blocks = {s.block_id for s in proposal.evidence}
    for observation in observations:
        if label != observation.parameter:
            continue
        table_role = observation.value_role.casefold()
        if observation.prose_value_role and any(
            role in table_role for role in ("default", "configured", "reported")
        ):
            if (observation.prose_value_role == "default") != ("default" in table_role):
                continue
        # A default is not a conflicting override, nor an unrelated experiment.
        roles = [c.value.casefold() for c in context if c.role == "value_role"]
        if any("default" in role for role in roles) != (
            "default" in observation.value_role.casefold()
        ):
            continue
        source_blocks = {s["block_id"] for uid in observation.unit_ids for s in units[uid]["spans"]}
        if not evidence_blocks.intersection(source_blocks):
            continue
        table = tables[observation.table_id]
        owners = [
            value.casefold()
            for role, value, _ in table_context(document, table, parameter=True)
            if role in {"owner", "model", "system"}
        ]
        if observation.prose_owner and owners and observation.prose_owner.casefold() not in owners:
            continue
        explicit_scope = [
            c.value.casefold() for c in context if c.role in {"owner", "model", "system", "dataset"}
        ]
        prose = " ".join(units[observation.unit_ids[0]]["text"].casefold().split())
        if explicit_scope and any(
            value not in prose and value not in owners for value in explicit_scope
        ):
            continue
        try:
            if Decimal(proposal.literal) in {
                Decimal(observation.prose_value),
                Decimal(observation.table_value),
            }:
                return observation.issue().description
        except InvalidOperation:
            pass
    return None


async def extract_window(
    client, document, primary, call, *, ontology=None, class_uris=None, ontology_context=None
):
    excluded_bibliography = bibliography_blocks(document)
    primary = [p for p in primary if p["block_id"] not in excluded_bibliography]
    admitted = contextual_source(document, primary, limit=client.config.structured_context_chars)
    table = table_candidates(document, primary)
    admitted.extend(p for p in table.admitted if p not in admitted)
    table_blocks = {t.block_id for t in document.tables}
    prose = [p for p in primary if p["block_id"] not in table_blocks]
    catalog = Catalog(document, [p for p in admitted if p["block_id"] not in table_blocks], prose)
    units = source_units(document)
    observations = consistency_observations(document, units)
    numeric = numeric_observations(document, units)
    source_issues = [
        {
            "page": units[i.unit_ids[0]]["page"],
            "description": i.description,
            "block_ids": list(
                dict.fromkeys(s["block_id"] for uid in i.unit_ids for s in units[uid]["spans"])
            ),
        }
        for i in observations
    ]
    entity_list = list(table.output.entities)
    assertion_list = list(table.output.assertions)
    decisions = []
    rejected = []
    supported_candidates = []
    candidate_ids: set[str] = set()
    identity_remaps = []
    entity_map = {e.local_id: e for e in entity_list}
    for index, a in enumerate(assertion_list):
        conflict = _parameter_conflict(a, entity_map, numeric, document, units)
        if conflict:
            assertion_list[index] = a.model_copy(
                update={
                    "qualifiers": a.qualifiers.model_copy(
                        update={"semantic_status": "needs_review"}
                    )
                }
            )
            for cell in table.cells:
                if cell.get("proposal_index") == index:
                    cell.update(status="needs_review", reason=conflict)
        try:
            client._validate(
                ModelOutput(entities=(entity_map[a.subject],), assertions=(assertion_list[index],)),
                document,
                admitted,
                ontology,
                class_uris,
            )
        except SourceUncertainty as error:
            conflict = str(error)
            assertion_list[index] = a.model_copy(
                update={
                    "qualifiers": a.qualifiers.model_copy(
                        update={"semantic_status": "needs_review"}
                    )
                }
            )
            for cell in table.cells:
                if cell.get("proposal_index") == index:
                    cell.update(status="needs_review", reason=conflict)
        decisions.append(
            {
                "status": "needs_review" if conflict else "supported",
                "method": "native_table",
                "reason": conflict or "Exact native row/column/header mapping",
                "repair_rounds": 0,
            }
        )

    seeded, skipped_numbered = numbered_candidates(document, primary, catalog)
    quantified, skipped_quantified = quantified_candidates(document, primary, catalog)
    numbered = tuple(seeded)
    seeded.extend(quantified)

    base = {
        "evidence_catalog": catalog.rows,
        "ontology": ontology_context or {},
        "predicate_object_roles": PREDICATES,
        "required_context": "Preserve hypotheses and experiment scope; primary entries determine the facts to extract.",
    }

    if admitted.reference_diagnostics:
        base["unresolved_references"] = admitted.reference_diagnostics

    async def process_small(batch):
        ids = [c.id for c in batch]
        if len(ids) != len(set(ids)):
            raise ValidationFailure("Structured candidates contain duplicate identities")
        pending = {c.id: c for c in batch}
        rounds = 0
        histories: dict[str, list[dict]] = {cid: [] for cid in pending}
        while pending:
            errors = {}
            uncertain = set()
            nonrepairable = set()
            assembled = {}
            valid = []
            for cid, candidate in pending.items():
                history = histories[cid]
                value = candidate.model_dump(mode="json")
                history.append(
                    {
                        "id": digest([value, rounds]),
                        "predecessor_id": history[-1]["id"] if history else None,
                        "round": rounds,
                        "candidate": value,
                    }
                )
                try:
                    qualified = qualify_scope(
                        qualify_ambient(
                            qualify_source_modality(
                                qualify_numeric(
                                    qualify_source_types(
                                        canonicalize_numbered(
                                            qualify_named_identity(candidate, catalog), numbered
                                        )
                                    ),
                                    catalog,
                                ),
                                catalog,
                            ),
                            catalog,
                        ),
                        catalog,
                    )
                    qualified = qualify_conditions(qualified, catalog)
                    if qualified != candidate:
                        candidate = qualified
                        pending[cid] = candidate
                        value = candidate.model_dump(mode="json")
                        history.append(
                            {
                                "id": digest([value, rounds]),
                                "predecessor_id": history[-1]["id"],
                                "round": rounds,
                                "candidate": value,
                                "reason": "Applied source-selected statement and qualifiers",
                            }
                        )
                    output = assemble(candidate, catalog)
                    client._validate(output, document, admitted, ontology, class_uris)
                    assembled[cid] = output
                    valid.append(candidate)
                except ValidationFailure as error:
                    errors[cid] = str(error)
                    if isinstance(error, SourceUncertainty):
                        uncertain.add(cid)
                        if not getattr(error, "repairable", True):
                            nonrepairable.add(cid)
            judgments = {}
            if valid:
                result = await call(
                    "structured_assess",
                    {**base, "candidates": [c.model_dump(mode="json") for c in valid]},
                    Judgments,
                )
                returned = [d.id for d in result.decisions]
                if len(returned) != len(set(returned)) or set(returned) != {c.id for c in valid}:
                    raise ValidationFailure(
                        "Structured assessment omitted or invented candidate IDs"
                    )
                judgments = {d.id: d for d in result.decisions}
            repair = {}
            for cid, candidate in pending.items():
                judgment = judgments.get(cid)
                retry = cid in errors or bool(
                    judgment
                    and (
                        judgment.outcome == "repair_required"
                        or (judgment.outcome == "supported" and not judgment.supported)
                    )
                )
                if (
                    retry
                    and cid not in nonrepairable
                    and rounds < min(client.config.max_repairs, 2)
                ):
                    repair[cid] = candidate
                    errors[cid] = errors.get(cid) or (
                        judgment.explanation if judgment else "Invalid candidate"
                    )
                    continue
                if cid not in assembled:
                    if cid in uncertain:
                        try:
                            output = assemble(candidate, catalog, status="needs_review")
                            client._validate(output, document, admitted, ontology, class_uris)
                        except ValidationFailure as error:
                            errors[cid] += "; structurally invalid unresolved candidate: " + str(
                                error
                            )
                        else:
                            entity_list.extend(output.entities)
                            assertion_list.extend(output.assertions)
                            decisions.append(
                                {
                                    "status": "needs_review",
                                    "method": "source_rule",
                                    "reason": errors[cid],
                                    "repair_rounds": rounds,
                                    "candidate_history": histories[cid],
                                }
                            )
                            continue
                    rejected.append(
                        {
                            "candidate_id": cid,
                            "reason": errors[cid],
                            "original": histories[cid][0]["candidate"],
                            "candidate_history": histories[cid],
                        }
                    )
                    continue
                if judgment is None:
                    raise ValidationFailure("Structured assessment is missing")
                supported = judgment.supported
                reason = judgment.explanation
                output = assembled[cid]
                assertion = output.assertions[0]
                conflict = _parameter_conflict(
                    assertion, {e.local_id: e for e in output.entities}, numeric, document, units
                )
                if conflict:
                    supported = False
                    reason = conflict
                status = "supported" if supported else "needs_review"
                if supported:
                    supported_candidates.append(candidate.model_dump(mode="json"))
                assertion = assertion.model_copy(
                    update={
                        "qualifiers": assertion.qualifiers.model_copy(
                            update={"semantic_status": status}
                        )
                    }
                )
                entity_list.extend(output.entities)
                assertion_list.append(assertion)
                decisions.append(
                    {
                        "status": status,
                        "method": "model_assessed",
                        "reason": reason,
                        "repair_rounds": rounds,
                        "candidate_history": histories[cid],
                    }
                )
            if not repair:
                break
            fixed = await call(
                "structured_repair",
                {
                    **base,
                    "candidates": [c.model_dump(mode="json") for c in repair.values()],
                    "errors": errors,
                },
                CandidateBatch,
            )
            returned = [c.id for c in fixed.candidates]
            if len(returned) != len(set(returned)) or set(returned) != set(repair):
                raise ValidationFailure("Structured repair omitted or invented candidate IDs")
            pending = {c.id: c for c in fixed.candidates}
            rounds += 1

    async def process(batch):
        if len({c.id for c in batch}) != len(batch):
            raise ValidationFailure("Structured candidates contain duplicate identities")
        allocated = []
        for candidate in batch:
            original_id = candidate.id
            allocated_id = original_id
            collision = 0
            while allocated_id in candidate_ids:
                allocated_id = (
                    "candidate-" + digest([original_id, len(candidate_ids), collision])[:24]
                )
                collision += 1
            candidate_ids.add(allocated_id)
            if allocated_id != original_id:
                identity_remaps.append({"original_id": original_id, "allocated_id": allocated_id})
                candidate = candidate.model_copy(update={"id": allocated_id})
            allocated.append(candidate)
        for start in range(0, len(allocated), 4):
            await process_small(allocated[start : start + 4])

    await process(seeded)
    focused = focus_targets(catalog)
    base["preselected_candidates"] = supported_candidates.copy()
    if prose and any(p["text"].strip() for p in prose):
        generated = await call("structured_generate", base, CandidateBatch)
        await process(generated.candidates)

        await process(missing_processing_candidates(catalog, supported_candidates))
        await process(prose_candidates(catalog))
        await process(bound_candidates(catalog))
        recovered = await call(
            "structured_coverage",
            {
                **base,
                "existing_candidates": supported_candidates,
                "focus_only": bool(focused),
                "focus_targets": focused,
                "excluded_candidate_count": len(rejected)
                + sum(d["status"] != "supported" for d in decisions),
            },
            CandidateBatch,
        )
        await process(
            [
                c.model_copy(update={"id": "recovery-" + digest(c.id)[:24]})
                for c in recovered.candidates
            ]
        )
    return StructuredWindow(
        ModelOutput(entities=tuple(entity_list), assertions=tuple(assertion_list)),
        admitted,
        decisions,
        table.cells,
        rejected,
        source_issues,
        {
            "numbered_candidates": len(numbered),
            **({"candidate_identity_remaps": identity_remaps} if identity_remaps else {}),
            **(
                {"unresolved_references": admitted.reference_diagnostics}
                if admitted.reference_diagnostics
                else {}
            ),
            "skipped_numbered_statements": skipped_numbered,
            "quantified_candidates": len(quantified),
            "skipped_quantities": skipped_quantified,
            "primary_blocks": list(dict.fromkeys(p["block_id"] for p in primary)),
            "generated_claims": len(assertion_list),
            "rejected_candidates": len(rejected),
            "source_context_blocks": list(dict.fromkeys(p["block_id"] for p in admitted)),
        },
    )
