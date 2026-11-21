"""Offline mechanics example. Oracle replay does not measure real model quality."""

import argparse
import json
from pathlib import Path
from types import SimpleNamespace

from chunk_embed.provenance import ExecutionContext
from entity_extract import ExtractionClient
from entity_extract.evaluation import EvaluationClient
from entity_extract.metadata import MetricDefinition
from entity_extract.qualification import (
    AcceptanceThreshold,
    ExperimentRunner,
    ExtractionVariant,
    QualificationDataset,
)


class FixtureProvider:
    """Explicit synthetic responses for this tiny fixture set; no provider network."""

    capabilities = {
        "provider": "synthetic-oracle",
        "model": "fixture-replay-v1",
        "model_revision": "fixture-only-v1",
        "remote": False,
    }

    async def complete_json(self, system, user, schema, *, context):
        payload = json.loads(user)
        stage = payload["stage"]
        if stage == "verify":
            content = {
                "assessments": [
                    {"assertion_id": a["id"], "verdict": "supported"} for a in payload["assertions"]
                ]
            }
        elif stage == "critique":
            content = {"actions": []}
        else:
            block = payload["blocks"][0]
            text, base = block["text"], block.get("start", 0)
            person, company = ("Élodie", "Élan") if "Élodie" in text else ("Alice", "Acme")

            def span(start, end):
                return {
                    "block_id": block["block_id"],
                    "start": base + start,
                    "end": base + end,
                    "quote": text[start:end],
                }

            entities = [
                {
                    "local_id": local,
                    "label": label,
                    "class_uri": "urn:knowledge-docs:open:class:" + kind,
                    "evidence": [span(text.rindex(label), text.rindex(label) + len(label))],
                }
                for local, label, kind in (
                    ("person", person, "person"),
                    ("company", company, "organization"),
                )
            ]
            if "company described later" in text:
                end = text.index(".\n") + 1
                start = text.rindex("The company")
                support = [span(0, end), span(start, len(text))]
            else:
                start = text.rindex(person)
                support = [span(start, len(text))]
            assertion = {
                "subject": "person",
                "object": "company",
                "literal": None,
                "predicate_uri": "urn:knowledge-docs:open:property:"
                + ("joined" if "joined" in text else "works-at"),
                "evidence": support,
            }
            if "does not" in text:
                assertion["qualifiers"] = {"polarity": "negative", "modality": "asserted"}
            if "2020" in text:
                assertion["validity"] = {"source_times": [{"value": "2020", "precision": "year"}]}
            content = {
                "entities": entities,
                "assertions": [] if stage == "entities" else [assertion],
            }
        # Usage remains unknown. We do not invent token counts or costs.
        return SimpleNamespace(content=content, model="fixture-replay-v1", usage={})


def fixture_score(result, label):
    """Check independent declared expectations after SDK validation, one case/unit."""
    expected_count = (
        label.get("strict_count", 1)
        if result.resolved_config["ontology_mode"] == "strict"
        else label.get("guidance_count", 1)
    )
    if len(result.assertions) != expected_count:
        return 0.0, 1, 0
    if expected_count == 0:
        return float(bool(result.out_of_vocabulary)), 1, 0
    assertion = result.assertions[0]
    labels = {entity.id: entity.label for entity in result.entities}
    evidence = next(e for e in result.evidence if e.assertion_id == assertion.id)
    checks = [
        labels[assertion.subject_id] == label["subject"],
        labels[assertion.object_id] == label["object"],
        len(evidence.spans) == label["spans"],
        (assertion.qualifiers.polarity if assertion.qualifiers else "unknown") == label["polarity"],
    ]
    if "evidence_start" in label:
        checks.append(evidence.spans[0].start == label["evidence_start"])
    if "year" in label:
        checks.append(
            bool(
                assertion.validity
                and assertion.validity.valid_time is None
                and assertion.validity.source_times
                and assertion.validity.source_times[0].value == label["year"]
                and assertion.validity.source_times[0].precision == label["precision"]
            )
        )
    return float(all(checks)), 1, 0


def run_fixture(dataset):
    clients = {
        strategy + ":" + mode: ExtractionClient(
            {"strategy": strategy, "ontology_mode": mode}, provider=FixtureProvider()
        )
        for strategy in ("llm_joint", "llm_staged", "agentic_deep")
        for mode in ("guidance", "strict")
    }
    variants = tuple(
        ExtractionVariant.from_client(name, "1", client) for name, client in clients.items()
    )
    definition = MetricDefinition(
        id="fixture-expectation-v1",
        name="fixture_expectation_match",
        created_at=None,
        meaning="Exact reviewable fixture expectations after source validation; mechanics only",
        scorer_revision="fixture-expectations-v1",
        tenant_id="fixture",
    )
    evaluator = EvaluationClient([(definition, fixture_score)], authorize=lambda *args: True)
    return ExperimentRunner(
        clients, evaluators={"extraction": evaluator}, authorize=lambda *args: True
    ).run(
        dataset,
        variants,
        context=ExecutionContext(tenant_id="fixture"),
        thresholds=(
            AcceptanceThreshold(
                category="extraction", metric_id=definition.id, direction="higher", value=1.0
            ),
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dataset", type=Path, default=Path(__file__).parent / "fixtures" / "qualification-v1.json"
    )
    parser.add_argument(
        "--output", type=Path, help="Explicit protected output path for full report"
    )
    options = parser.parse_args()
    report = run_fixture(QualificationDataset.model_validate_json(options.dataset.read_text()))
    if options.output:
        options.output.write_text(report.model_dump_json(indent=2) + "\n")
    print(
        json.dumps(
            {
                "comparison_id": report.comparison_id,
                "scope": report.scope,
                "qualified": report.qualified,
                "cases": len(report.outcomes),
                "thresholds_met": sum(t.met is True for t in report.threshold_results),
                "usage_complete": report.usage_complete,
            }
        )
    )
